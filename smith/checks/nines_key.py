"""NineS (the travel guide) and Key (the kitchen coach): two chat bots with no money.

Nothing here is above a warning, with one exception: Key spending far more
than usual on AI calls in one day (a runaway bill) is critical.

Whether each one is alive and on the right version is heartbeat.py's job.
This module watches:

NineS (home folder NineS)
  - new ERROR / CRITICAL lines in logs\\nines.log (too many in a day);
  - logs\\service.err.log: the launcher starting NineS again and again, or
    saying it could not set NineS up;
  - logs\\service.stderr.log (normally empty) filling up;
  - the daily database backup in data\\backups getting old.

Key (home folder Key_v1.0.0, code in the folder CURRENT names)
  - new ERROR / CRITICAL lines in data\\bot.err.log, and that file starting
    over (it is emptied each time Key starts) three times in an hour;
  - the cost of its AI calls, read from a private COPY of data\\agent.db
    (table anthropic_usage): today's total, this month's total, failing calls.

Private data: NineS's database holds places and chat and is never opened.
From Key's database only times, costs, ok flags and (redacted) error text are read.
"""

from __future__ import annotations

import os
import re
import sqlite3
import time

from smith import fleetmap, plans, util

NINES = "NineS"
KEY = "Key"

HOUR_S = 3600.0
DAY_S = 86400.0
EXPECTED_RESTART_S = 900.0    # Key starting within 15 minutes after a scheduled start is no news (1.1.2)
TMP = ("data", "tmp")
KEY_DB_COPY = "key_agent.db"
MAX_COPY_BYTES = 64_000_000
COPY_TRIES = 2
MAX_ROWS = 20000
AWAKE_GAP_S = 1800.0          # a longer gap between looks means the PC (or Smith) was off

# "2026-11-25 20:45:50,191 [ERROR] nines.backup: ..."   (NineS: level in brackets)
NINES_ERR = re.compile(r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d[,.]\d+ \[(ERROR|CRITICAL)\] (.*)$")
# "2026-11-25 23:55:16,795 ERROR key.usage: ..."         (Key: no brackets)
KEY_ERR = re.compile(r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d[,.]\d+ (ERROR|CRITICAL) (.*)$")
EXITED = re.compile(r"exited with code\s+(-?\d+)", re.I)
LAUNCHER_TROUBLE = ("there is no run.py there", ".venv missing", "could not prepare")
NORMAL_EXIT_CODES = (0, -1)   # 0 = asked to restart, -1 = stopped by the restart script


# ---- small helpers -----------------------------------------------------------

def _section(ctx, name: str) -> dict:
    cfg = ctx.cfg.get(name) if util.is_dict(ctx.cfg) else None
    return cfg if util.is_dict(cfg) else {}


def _n(section, key: str, default: float) -> float:
    """A positive number from the settings, or the default if the setting is rubbish."""
    value = util.num(section.get(key)) if util.is_dict(section) else None
    return value if value is not None and value > 0 else float(default)


def _part(ctx, agent: str, part: str, fn, *args) -> None:
    """Run one part of a check. A surprise in one part must not hide the others."""
    try:
        fn(ctx, *args)
    except Exception as exc:
        ctx.flag(f"{agent.lower()}.check.{part}", "Smith", "warning",
                 f"I could not finish one of my checks on {agent}",
                 f"Something in {agent}'s files confused me ({type(exc).__name__}). My other checks still ran. Tell Claude.",
                 confirm=3)


def _alive(ctx, name: str) -> bool:
    # An agent that is off by schedule or starting has state "off"/"starting", so checks that need it
    # alive simply skip (1.1.2).
    info = ctx.agents.get(name) if util.is_dict(ctx.agents) else None
    if util.is_dict(info) and info.get("state"):
        return info.get("state") == "ok"
    hb = fleetmap.heartbeat(ctx.root, name, ctx.now)
    return bool(hb.get("found")) and hb.get("age_s") is not None and hb["age_s"] <= 300


def _words(ctx, name: str, extra: list) -> None:
    """Add a few plain words to the daily summary line, only while the agent is running."""
    info = ctx.agents.get(name) if util.is_dict(ctx.agents) else None
    if not util.is_dict(info) or info.get("state") != "ok" or not extra:
        return
    info["words"] = plans.running_words(info, extra)


def _count_words(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def _log_errors(ctx, agent: str, tag: str, path, pattern, limit: float, advice: str) -> int:
    """Count new ERROR lines. Returns how many were seen in the last day.

    One flag while there are more than ``limit`` in a day, not one message per line.
    Below that, each look with new errors leaves one note for the daily summary.
    """
    mem = ctx.mem(tag)
    hits = []
    for line in ctx.new_lines(tag, path):
        match = pattern.match(line)
        if match:
            hits.append(match.group(2))
    if hits:
        mem["last"] = util.quote_line(hits[-1], 160)
        mem["last_at"] = ctx.now
    in_day = ctx.rate(tag, len(hits), DAY_S)
    quoted = mem.get("last") if isinstance(mem.get("last"), str) else ""
    said = f' The newest one says: "{quoted}".' if quoted else ""
    if in_day > limit:
        ctx.flag(f"{tag}.errors", agent, "warning", f"{agent} is logging a lot of errors",
                 f"{agent} wrote {_count_words(in_day, 'error', 'errors')} to its log in the last 24 hours "
                 f"(a normal day has none, and I speak up above {int(limit)}).{said} "
                 f"No money is involved. {advice}",
                 ctx.rel(path))
    elif hits:
        ctx.event(f"{tag}.error.{util.sha(hits[-1])}.{int(ctx.now)}", agent, "info",
                  f"{agent} logged {_count_words(len(hits), 'error', 'errors')}",
                  f"{said.strip()} One now and then is normal. Nothing to do.".strip(),
                  ctx.rel(path))
    return in_day


# ---- NineS -------------------------------------------------------------------

def _nines_log(ctx, home, cfg, out: dict) -> None:
    out["errors_day"] = _log_errors(
        ctx, NINES, "nines.log", home / "logs" / "nines.log", NINES_ERR, _n(cfg, "log_errors_per_day", 3),
        "Ask NineS something in Discord to see if it still answers, and tell Claude if the errors keep coming.")


def _nines_service(ctx, home, cfg, out: dict) -> None:
    path = home / "logs" / "service.err.log"
    mem = ctx.mem("nines.service")
    exits = 0
    trouble = None
    for line in ctx.new_lines("nines.service", path):
        match = EXITED.search(line)
        if match:
            exits += 1
            try:
                code = int(match.group(1))
            except ValueError:
                code = None
            mem["last_code"] = code
            if code is not None and code not in NORMAL_EXIT_CODES:
                ctx.event(f"nines.exit.{util.sha(line)}", NINES, "info",
                          "NineS stopped by itself and was started again",
                          f"Its launcher says NineS ended with code {code} (a planned restart shows 0 or -1) "
                          "and started it again 10 seconds later. Once is not a worry.",
                          ctx.rel(path))
            continue
        low = line.lower()
        if any(word in low for word in LAUNCHER_TROUBLE):
            trouble = line
    if trouble is not None:
        mem["trouble"] = util.quote_line(trouble, 180)

    limit = _n(cfg, "restart_loop_per_hour", 3)
    in_hour = ctx.rate("nines.exits", exits, HOUR_S)
    if in_hour >= limit:
        code = mem.get("last_code")
        code_words = f" The last time it ended with code {code}." if isinstance(code, int) and not isinstance(code, bool) else ""
        ctx.flag("nines.restart_loop", NINES, "warning", "NineS keeps restarting",
                 f"NineS stopped and was started again {in_hour} times in the last hour (normally 0 to 2 times a day)."
                 f"{code_words} It is probably crashing each time it starts. No money is involved. Tell Claude.",
                 ctx.rel(path))
    out["restarts_hour"] = in_hour

    if ctx.rate("nines.launcher", 1 if trouble is not None else 0, HOUR_S) >= 1:
        quoted = mem.get("trouble") if isinstance(mem.get("trouble"), str) else ""
        said = f' It wrote: "{quoted}".' if quoted else ""
        ctx.flag("nines.launcher", NINES, "warning", "NineS's launcher could not set NineS up properly",
                 f"The small program that starts NineS reported a problem in the last hour.{said} "
                 "NineS may not be running, or may be running an older copy of itself. Tell Claude.",
                 ctx.rel(path))


def _nines_stderr(ctx, home, cfg, out: dict) -> None:
    """service.stderr.log is emptied at each start and is normally 0 bytes. Only its size is looked at."""
    path = home / "logs" / "service.stderr.log"
    size = util.size(path)
    mem = ctx.mem("nines.stderr")
    if size is None:
        mem.pop("size", None)
        ctx.rate("nines.stderr", 0, HOUR_S)
        return
    old = util.num(mem.get("size"))
    mem["size"] = size
    if old is None:
        grew = 0                       # first sight: remember, do not judge what is already there
    elif size < old:
        grew = size                    # emptied by a restart, then written again
    else:
        grew = size - int(old)
    limit = _n(cfg, "stderr_bytes_per_hour", 20000)
    in_hour = ctx.rate("nines.stderr", int(grew), HOUR_S)
    if in_hour > limit:
        ctx.flag("nines.stderr.growing", NINES, "warning", "NineS is writing a lot of error output",
                 f"NineS's crash file is normally empty. It grew by about {in_hour // 1000:,} KB in the last hour "
                 f"and is now {size // 1000:,} KB. NineS is probably failing over and over. No money is involved. Tell Claude.",
                 ctx.rel(path))
    elif size > 0:
        ctx.flag("nines.stderr.present", NINES, "info", "NineS wrote something to its crash file",
                 "That file is normally empty. A little text there is usually a one-off complaint. Nothing to do unless NineS misbehaves.",
                 ctx.rel(path), confirm=2)


def _nines_backup(ctx, home, cfg, out: dict) -> None:
    folder = home / "data" / "backups"
    mem = ctx.mem("nines.backup")
    last_look = util.num(mem.get("last_look"))
    awake = util.num(mem.get("awake_since"))
    if last_look is None or awake is None or ctx.now - last_look > AWAKE_GAP_S or awake > ctx.now:
        awake = mem["awake_since"] = ctx.now
    mem["last_look"] = ctx.now

    newest = None
    try:
        files = list(folder.glob("nines_companion-*.db"))
    except OSError:
        files = []
    for item in files:
        stamp = util.mtime(item)
        if stamp is not None and (newest is None or stamp > newest[0]):
            newest = (stamp, item)
    if newest is None:
        return                          # no backups at all: nothing to compare with, so say nothing
    age = max(0.0, ctx.now - newest[0])
    out["backup_age"] = age

    if not _alive(ctx, NINES):
        return                          # NineS is not running: heartbeat.py already says so
    # NineS looks once an hour whether a backup is due. Give it time after it starts or the PC wakes.
    started = util.mtime(home / "logs" / "service.err.log") or 0.0
    settle = _n(cfg, "backup_settle_s", 5400)
    if ctx.now - max(awake, min(started, ctx.now)) < settle:
        return
    warn_after = _n(cfg, "backup_stale_s", 180000)
    note_after = min(_n(cfg, "backup_note_s", 108000), warn_after)
    if age <= note_after:
        return
    level = "warning" if age > warn_after else "info"
    ctx.flag("nines.backup.stale", NINES, level, "NineS has not backed up its memory lately",
             f"NineS copies its database once a day. The newest copy is {util.age_words(age)} old. "
             "NineS still works, but if its database were damaged now, the travel history since then would be lost. "
             "Tell Claude if this does not clear by tomorrow.",
             ctx.rel(newest[1]), confirm=2, stale=True)


def run_nines(ctx) -> None:
    home = fleetmap.home(ctx.root, NINES)
    if not home.is_dir():
        return                          # heartbeat.py reports a missing folder
    cfg = _section(ctx, "nines")
    out: dict = {}
    _part(ctx, NINES, "log", _nines_log, home, cfg, out)
    _part(ctx, NINES, "service", _nines_service, home, cfg, out)
    _part(ctx, NINES, "stderr", _nines_stderr, home, cfg, out)
    _part(ctx, NINES, "backup", _nines_backup, home, cfg, out)

    words = []
    if out.get("restarts_hour", 0) >= 3:
        words.append("restarting again and again")
    errors = out.get("errors_day") or 0
    if errors:
        words.append(_count_words(errors, "error", "errors") + " logged in the last day")
    if out.get("backup_age") is not None:
        words.append(f"last backup {util.age_words(out['backup_age'])} ago")
    _words(ctx, NINES, words)


# ---- Key -----------------------------------------------------------------------

def _key_log(ctx, home, cfg, out: dict) -> None:
    path = home / "data" / "bot.err.log"
    mem = ctx.mem("key.log")
    size = util.size(path)
    old = util.num(mem.get("size"))
    restarted = size is not None and old is not None and size < old
    if size is None:
        mem.pop("size", None)
    else:
        mem["size"] = size

    # The log is emptied every time Key starts, so "it got smaller" means "Key was started again".
    in_hour = ctx.rate("key.restarts", 1 if restarted else 0, HOUR_S)
    limit = _n(cfg, "restart_loop_per_hour", 3)
    plan = plans.plan_for(ctx, KEY)
    if plans.windowed(plan):
        normally = f"normally only at its scheduled starts, {plans.start_times(plan)}"
    else:
        normally = "normally once every day or two"
    if in_hour >= limit:
        ctx.flag("key.restart_loop", KEY, "warning", "Key keeps restarting",
                 f"Key was started again {in_hour} times in the last hour ({normally}). "
                 "If you are not installing or restarting it yourself, it is probably crashing. No money is involved. Tell Claude.",
                 ctx.rel(path))
    elif restarted and plans.recent_start(plan, ctx.now, EXPECTED_RESTART_S) is not None:
        pass                            # Windows started Key at its scheduled time: that is no news
    elif restarted:
        ctx.event(f"key.restarted.{int(ctx.now)}", KEY, "info", "Key was restarted",
                  "Its log started over, which happens each time Key starts. Nothing to do if you, Claude or a PC restart did it.",
                  ctx.rel(path))
    out["restarts_hour"] = in_hour

    out["errors_day"] = _log_errors(
        ctx, KEY, "key.log", path, KEY_ERR, _n(cfg, "log_errors_per_day", 3),
        "Ask Key something in Discord to see if it still answers, and tell Claude if the errors keep coming.")


def _sig(path):
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (st.st_size, st.st_mtime_ns)


def _drop_copy(ctx) -> None:
    for suffix in ("", "-wal", "-shm", "-journal"):
        ctx.store.remove(*TMP, KEY_DB_COPY + suffix)


def _open_copy(ctx, src):
    """A connection to a private copy of Key's database, 'missing', or None if it could not be done this look."""
    src = str(src)
    if not os.path.exists(src):
        return "missing"
    for _ in range(COPY_TRIES):
        before = (_sig(src), _sig(src + "-wal"))
        if before[0] is None:
            return None
        if before[0][0] + (before[1][0] if before[1] else 0) > MAX_COPY_BYTES:
            return None
        _drop_copy(ctx)
        try:
            copied = ctx.store.copy_in(src, *TMP, KEY_DB_COPY)
            if copied is None:
                return "missing"
            # Nearly all of Key's recent rows live in the -wal file, so it must travel with the database.
            ctx.store.copy_in(src + "-wal", *TMP, KEY_DB_COPY + "-wal")
        except OSError:
            _drop_copy(ctx)
            return None
        if (_sig(src), _sig(src + "-wal")) != before:
            continue                    # Key wrote while I copied: take it again
        conn = None
        try:
            conn = sqlite3.connect(str(copied), timeout=1.0)
            conn.execute("SELECT count(*) FROM sqlite_master").fetchone()
            return conn
        except sqlite3.Error:
            if conn is not None:
                try:
                    conn.close()
                except sqlite3.Error:
                    pass
            _drop_copy(ctx)
            return None
    _drop_copy(ctx)
    return None


def _month_keys(now: float) -> tuple:
    t = time.localtime(now)
    prev = (t.tm_year, t.tm_mon - 1) if t.tm_mon > 1 else (t.tm_year - 1, 12)
    return f"{t.tm_year:04d}-{t.tm_mon:02d}", f"{prev[0]:04d}-{prev[1]:02d}"


def _day_start(now: float) -> float:
    t = time.localtime(now)
    try:
        return time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 0, 0, 0, 0, 0, -1))
    except (OverflowError, ValueError):
        return now - DAY_S


def _cost(value) -> float:
    v = util.num(value)
    return v if v is not None and v > 0 else 0.0


def _read_usage(conn, now: float) -> dict | None:
    """Totals from anthropic_usage (one row per AI call). None if the table is not there."""
    found = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='anthropic_usage'").fetchone()
    if not found:
        return None
    month, prev_month = _month_keys(now)
    row = conn.execute("SELECT count(*), sum(cost) FROM anthropic_usage WHERE month_key = ?", (month,)).fetchone()
    res = {"month_calls": int(util.num(row[0]) or 0), "month_cost": _cost(row[1]),
           "day_calls": 0, "day_cost": 0.0, "failed_hour": 0, "last_error": ""}
    day_start = _day_start(now)
    oldest_needed = min(day_start, now - HOUR_S) - DAY_S
    cur = conn.execute("SELECT created_at, cost, ok, error FROM anthropic_usage WHERE month_key IN (?, ?) "
                       "ORDER BY id DESC LIMIT ?", (month, prev_month, MAX_ROWS))
    for created_at, cost, ok, error in cur:
        when = util.parse_iso(created_at)
        if when is None:
            continue
        if when < oldest_needed:
            break
        if when >= day_start:
            res["day_calls"] += 1
            res["day_cost"] += _cost(cost)
        failed = (ok == 0 or ok is False or ok == "0") and ok is not None
        if failed and now - HOUR_S < when <= now + 300:
            res["failed_hour"] += 1
            if not res["last_error"] and error is not None:
                res["last_error"] = util.quote_line(error, 140)
    return res


def _key_spend(ctx, home, cfg, out: dict) -> None:
    src = home / "data" / "agent.db"
    mem = ctx.mem("key.db")
    conn = _open_copy(ctx, src)
    if conn == "missing":
        mem["bad"] = 0
        return
    usage = None
    ok = False
    if conn is not None:
        try:
            usage = _read_usage(conn, ctx.now)
            ok = True
        except (sqlite3.Error, ValueError, TypeError, OverflowError):
            usage = None
        finally:
            try:
                conn.close()
            except sqlite3.Error:
                pass
    _drop_copy(ctx)
    if not ok:
        mem["bad"] = int(util.num(mem.get("bad")) or 0) + 1
        if mem["bad"] >= 3:
            ctx.flag("key.db.unreadable", KEY, "warning", "I cannot read Key's record of its AI spending",
                     f"For {mem['bad']} looks in a row my copy of Key's database could not be opened or read. It may only be busy. "
                     "Until it clears I cannot tell you if Key's AI bill is running away. Tell Claude if this stays.",
                     ctx.rel(src))
        return
    mem["bad"] = 0
    if usage is None:
        return                          # an older Key without the spending table: nothing to judge

    warn = _n(cfg, "day_cost_warn_usd", 0.05)
    crit = max(_n(cfg, "day_cost_critical_usd", 0.5), warn)
    day_cost, day_calls = usage["day_cost"], usage["day_calls"]
    out.update(usage)
    if day_cost > warn:
        critical = day_cost > crit
        title = ("Key is spending far more than usual on AI calls" if critical
                 else "Key is spending more than usual on AI calls")
        detail = (f"Key's AI calls have cost {util.money(day_cost)} so far today over "
                  f"{_count_words(day_calls, 'call', 'calls')}. A normal day is under 1 cent and at most about 11 calls. ")
        if critical:
            detail += ("Something may be calling the AI in a loop, and the bill is yours. "
                       "If you are not using Key right now, close the Key app to stop it, then tell Claude.")
        else:
            detail += ("That is still small money, but it is not Key's usual pattern. "
                       "If you were not chatting with Key a lot today, tell Claude.")
        ctx.flag("key.cost.day", KEY, "critical" if critical else "warning", title, detail, ctx.rel(src))

    month_warn = _n(cfg, "month_cost_warn_usd", 16.0)
    if usage["month_cost"] > month_warn:
        ctx.flag("key.cost.month", KEY, "warning", "Key's AI bill for this month is high",
                 f"Key's AI calls have cost {util.money(usage['month_cost'])} this month over "
                 f"{_count_words(usage['month_calls'], 'call', 'calls')}. A normal month is a few cents, "
                 "and Key stops its own AI calls at about $20. Tell Claude so the cause can be found.",
                 ctx.rel(src))

    fail_limit = _n(cfg, "failed_calls_per_hour", 3)
    if usage["failed_hour"] >= fail_limit:
        said = f' The newest error says: "{usage["last_error"]}".' if usage["last_error"] else ""
        ctx.flag("key.calls.failing", KEY, "warning", "Key's AI calls keep failing",
                 f"{usage['failed_hour']} of Key's AI calls failed in the last hour (normally none fail).{said} "
                 "Key may not be able to answer until this passes. No money is at risk. "
                 "Ask Key something in Discord, and tell Claude if it does not answer.",
                 ctx.rel(src))


def run_key(ctx) -> None:
    home = fleetmap.home(ctx.root, KEY)
    if not home.is_dir():
        return                          # heartbeat.py reports a missing folder
    cfg = _section(ctx, "key")
    out: dict = {}
    _part(ctx, KEY, "log", _key_log, home, cfg, out)
    _part(ctx, KEY, "spend", _key_spend, home, cfg, out)

    words = []
    if out.get("restarts_hour", 0) >= 3:
        words.append("restarting again and again")
    errors = out.get("errors_day") or 0
    if errors:
        words.append(_count_words(errors, "error", "errors") + " logged in the last day")
    if "day_calls" in out:
        words.append(_count_words(out["day_calls"], "AI call", "AI calls") + " today")
        month = out.get("month_cost") or 0.0
        words.append(("under 1 cent" if month < 0.01 else util.money(month)) + " spent this month")
    _words(ctx, KEY, words)
