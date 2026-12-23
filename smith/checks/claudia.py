"""Claudia: the fleet's builder. She can build and switch on new code for the other agents,
so her guard rails matter more than her chatter.

Whether she is alive and on the right version is heartbeat.py's job. This module watches:
  - state.json: frozen for a long time, agents she has put on hold after a failed
    rollback, a build or a deploy that looks stuck;
  - config\\locked.toml and tiers.toml (her safety rules), agents.toml and claudia.toml:
    any change, by fingerprint only. The contents are never read into a message;
  - a STOP file left in her folder;
  - logs\\claudia.log: a burst of errors, and Discord messages she gave up sending;
  - logs\\usage.jsonl: one unusually expensive model call, or an unusually expensive day.

Nothing in Claudia's folders is ever written, and nothing is ever put in her inbox.
"""

from __future__ import annotations

import json
import re

from smith import fleetmap, util

NAME = "Claudia"
SAFETY_FILES = ("locked.toml", "tiers.toml")          # her guard rails
OTHER_FILES = ("agents.toml", "claudia.toml")
FILE_WORDS = {
    "locked.toml": "the list of files no automatic job may ever touch",
    "tiers.toml": "the rules that decide how risky a change is and who must approve it",
    "agents.toml": "the list of agents she looks after",
    "claudia.toml": "her own spending limits and schedule",
}
GAVE_UP = "gave up on a discord message"
# A standing, harmless bug in Claudia 3.1.0 (she is refused a file she does not need).
KNOWN_NOISE = ("could not save card index",)
DAY_COST_FLOOR_USD = 0.50           # never speak about a day's cost below this, whatever the history says
SERIES_TAG = "claudia.usage.day"
TAIL_BYTES = 400_000
_LEVEL = re.compile(r"^\d{4}-\d\d-\d\d[ T]\d\d:\d\d:\d\d\S*\s+(ERROR|CRITICAL)\s+(.*)$")
_NAME_OK = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,19}$")
_LONG_ID = re.compile(r"\b(?=[0-9a-zA-Z_\-]*\d)[0-9a-zA-Z_\-]{16,}\b")


def _n(section, key: str, default: float) -> float:
    """A positive number from the settings, or the default if the setting is rubbish."""
    value = util.num(section.get(key)) if util.is_dict(section) else None
    return value if value is not None and value > 0 else float(default)


def _display(name) -> str | None:
    """An agent's name as the owner knows it, or None if the text is not a plain name."""
    if not isinstance(name, str) or not _NAME_OK.match(name.strip()):
        return None
    low = name.strip().lower()
    for known in fleetmap.AGENTS:
        if known.lower() == low:
            return known
    return name.strip()


def _names(value) -> list[str]:
    if not isinstance(value, list):
        return []
    out = []
    for item in value[:12]:
        shown = _display(item)
        if shown and shown not in out:
            out.append(shown)
    return sorted(out)


def _safe_line(text: str, limit: int = 160) -> str:
    """A log line fit to show: long ids removed, then the usual redaction and shortening."""
    return util.quote_line(_LONG_ID.sub("[id]", str(text)), limit)


# ---------------------------------------------------------------- state.json

def _state(ctx, home, cfg) -> dict:
    """Flags from state.json. Returns a few facts for the daily summary words."""
    facts: dict = {}
    path = home / "state.json"
    where = ctx.rel(path)
    mem = ctx.mem("claudia")
    state = util.read_json(path)
    if state is None:
        return facts
    if not util.is_dict(state):
        ctx.flag("claudia.state.unreadable", NAME, "warning", "I cannot read Claudia's notebook",
                 "The file where Claudia keeps track of her builds and deploys will not open as it should. "
                 "If this stays she may have lost track of a job. Type !status in #claudia, and tell Claude.",
                 where, confirm=3)
        return facts

    # ---- frozen ------------------------------------------------------------
    if state.get("frozen") is True:
        since = util.num(mem.get("frozen_since"))
        if since is None or since > ctx.now:
            since = mem["frozen_since"] = ctx.now
        lasted = ctx.now - since
        facts["frozen"] = True
        if lasted >= _n(cfg, "frozen_warn_s", 86400):
            ctx.flag("claudia.frozen", NAME, "warning", "Claudia has been frozen for a long time",
                     f"Claudia has been frozen for at least {util.age_words(lasted)}. While frozen she still watches the fleet "
                     "but will not build, deploy or roll back anything. If you froze her and forgot, type !unfreeze in #claudia.",
                     where)
        else:
            ctx.flag("claudia.frozen", NAME, "info", "Claudia is frozen",
                     "While frozen she still watches the fleet but will not build, deploy or roll back anything. "
                     "Nothing to do if you froze her on purpose. Type !unfreeze in #claudia to let her work again.",
                     where)
    else:
        mem.pop("frozen_since", None)

    # ---- agents on hold after a failed rollback ----------------------------
    raw_blocked = state.get("blocked_agents")
    if isinstance(raw_blocked, list):
        blocked = _names(raw_blocked)
        changed, old = ctx.changed("claudia.blocked", blocked)
        if blocked:
            facts["blocked"] = blocked
        if changed or (old is None and blocked):
            key = f"claudia.blocked.{util.sha(','.join(blocked))}.{int(ctx.now)}"
            if blocked:
                ctx.event(key, NAME, "info", f"Claudia has put {', '.join(blocked)} on hold",
                          "She does this when she rolled an agent back and it did not come back up. She will not deploy to "
                          "it again until that is sorted out. Check that the agent is running (open its app), then tell Claude.",
                          where)
            else:
                ctx.event(key, NAME, "info", "Claudia no longer has any agent on hold",
                          f"Before, she had {', '.join(old) if isinstance(old, list) and old else 'an agent'} on hold after a failed rollback. That is over.",
                          where)

    # ---- a build that never finishes ---------------------------------------
    job = state.get("in_flight")
    if util.is_dict(job):
        job_id = util.sha(json.dumps(job, sort_keys=True, default=str))
        if mem.get("job_id") != job_id:
            mem["job_id"], mem["job_since"] = job_id, ctx.now
        started = util.parse_iso(job.get("started"))
        seen = util.num(mem.get("job_since")) or ctx.now
        if started is None or started > ctx.now + 120:
            started = seen
        lasted = ctx.now - min(started, seen)
        target = _display(job.get("agent")) or "an agent"
        facts["building"] = target
        if lasted > _n(cfg, "in_flight_warn_s", 5400):
            ctx.flag("claudia.build.stuck", NAME, "warning", "A Claudia build looks stuck",
                     f"Claudia started building a change for {target} {util.age_words(lasted)} ago and has not finished. "
                     "Builds normally take 10 to 40 minutes. While this one hangs she will not start another. "
                     "Type !status in #claudia to see what she says.", where, confirm=2)
    else:
        mem.pop("job_id", None)
        mem.pop("job_since", None)

    # ---- a deploy that never finishes --------------------------------------
    deploying = _names(state.get("deploys_in_progress"))
    since_map = mem.get("deploy_since")
    if not util.is_dict(since_map):
        since_map = {}
    since_map = {name: since_map[name] for name in deploying if util.num(since_map.get(name)) is not None}
    for name in deploying:
        since_map.setdefault(name, ctx.now)
    mem["deploy_since"] = since_map
    warn_s = _n(cfg, "deploy_warn_s", 1200)
    stuck = [name for name in deploying if ctx.now - since_map[name] > warn_s]
    if deploying:
        facts["deploying"] = deploying
    if stuck:
        longest = max(ctx.now - since_map[name] for name in stuck)
        money = [name for name in stuck if name in ("Zapp", "Meowth")]
        extra = f" {' and '.join(money)} handles real money, so check that it is running." if money else ""
        ctx.flag("claudia.deploy.stuck", NAME, "warning", "A deploy looks stuck",
                 f"Claudia has been switching {', '.join(stuck)} to a new version for {util.age_words(longest)}. "
                 f"A deploy normally takes under 15 minutes, and she rolls back by herself if the agent does not come up.{extra} "
                 "Type !status in #claudia to see what she says.", where, confirm=2)
    return facts


# ---------------------------------------------------------------- guard-rail files

def _config(ctx, home) -> None:
    folder = home / "config"
    if not folder.is_dir():
        return
    for name in SAFETY_FILES + OTHER_FILES:
        path = folder / name
        raw = util.read_bytes(path)
        if raw is None:
            if util.exists(path):
                continue                # there but busy for a moment: look again next time
            mark = "missing"
        else:
            mark = util.sha(raw)        # a fingerprint only; the contents are never kept or shown
        changed, old = ctx.changed(f"claudia.config.{name}", mark)
        if not changed:
            continue
        what = FILE_WORDS[name]
        if mark == "missing":
            how = "was removed"
        elif old == "missing":
            how = "appeared"
        else:
            how = "was changed"
        stamp = int(util.mtime(path) or ctx.now)
        key = f"claudia.config.{name}.{util.sha(f'{old}>{mark}')}.{stamp}"
        if name in SAFETY_FILES:
            ctx.event(key, NAME, "warning", "Claudia's safety rules file was changed",
                      f"The file {name} ({what}) {how}. Claudia can switch on new code for the other agents, and this file is one of "
                      "her guard rails. Only you or Claude should ever edit it. If neither of you did, type !freeze in #claudia and tell Claude.",
                      ctx.rel(path))
        else:
            ctx.event(key, NAME, "info", "One of Claudia's settings files was changed",
                      f"The file {name} ({what}) {how}. Nothing to do if you or Claude did it.", ctx.rel(path))


def _stop_file(ctx, home) -> bool:
    path = home / "STOP"
    if not util.exists(path):
        return False
    when = util.mtime(path)
    age = f" It has been there for {util.age_words(ctx.now - when)}." if when is not None and when <= ctx.now else ""
    ctx.flag("claudia.stop", NAME, "info", "Claudia's STOP file is in place",
             f"A file named STOP is in Claudia's folder.{age} While it is there she watches the fleet but refuses to build, "
             "deploy or roll back. Nothing to do if you put it there on purpose. Delete the file yourself to let her work again.",
             ctx.rel(path))
    return True


# ---------------------------------------------------------------- claudia.log

def _log(ctx, home, cfg) -> None:
    path = home / "logs" / "claudia.log"
    where = ctx.rel(path)
    mem = ctx.mem("claudia")
    errors, gave_up, last_gave_up = 0, 0, ""
    for line in ctx.new_lines("claudia.log", path):
        match = _LEVEL.match(line)
        if not match:
            continue
        low = line.lower()
        if any(noise in low for noise in KNOWN_NOISE):
            continue
        errors += 1
        mem["last_error"] = _safe_line(f"{match.group(1)} {match.group(2)}")
        if GAVE_UP in low:
            gave_up += 1
            last_gave_up = line

    if gave_up:
        times = "a message" if gave_up == 1 else f"{gave_up} messages"
        ctx.event(f"claudia.log.gaveup.{util.sha(last_gave_up)}", NAME, "warning",
                  "Claudia could not deliver a message to Discord",
                  f"Her log says she gave up on {times} after several tries. Something she meant to tell you in Discord "
                  "(an alert, a card or an answer) never arrived. Type !status and !fleet in #claudia to see what you missed.",
                  where)

    limit = _n(cfg, "log_errors_per_hour", 5)
    in_hour = ctx.rate("claudia.log.errors", errors, 3600)
    if in_hour > limit:
        quoted = mem.get("last_error") or ""
        last = f" The latest: \"{quoted}\"." if quoted else ""
        ctx.flag("claudia.log.errors", NAME, "warning", "Claudia is logging a lot of errors",
                 f"Her log shows {in_hour} errors in the last hour; on most days there are none.{last} "
                 "She may have lost her Discord connection or a job may be failing. Type !status in #claudia to see if she answers.",
                 where)


# ---------------------------------------------------------------- usage.jsonl

def _rows(lines) -> list[tuple[float | None, float]]:
    """[(time or None, cost)] from usage lines. Lines that are not this ledger's shape are skipped."""
    out = []
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not util.is_dict(row):
            continue
        cost = util.num(row.get("cost"))
        if cost is None or cost < 0:
            continue
        out.append((util.parse_iso(row.get("ts")), cost))
    return out


def _read_tail(path) -> list[str]:
    size = util.size(path)
    if not size:
        return []
    try:
        with open(path, "rb") as handle:
            if size > TAIL_BYTES:
                handle.seek(size - TAIL_BYTES)
                handle.readline()
            chunk = handle.read()
    except OSError:
        return []
    return [ln for ln in chunk.decode("utf-8", errors="replace").splitlines() if ln.strip()]


def _day_of(ctx, when) -> str:
    today = util.utc_day(ctx.now)
    try:
        day = util.utc_day(when) if when is not None else today
    except (OverflowError, OSError, ValueError):
        return today
    return min(day, today)              # a row dated in the future is counted as today


def _add_days(ctx, book: dict, rows) -> None:
    """Add rows to the day book. A finished day goes into the history without being judged."""
    per_day: dict = {}
    for when, cost in rows:
        day = _day_of(ctx, when)
        per_day[day] = per_day.get(day, 0.0) + cost
    for day in sorted(per_day):
        if book.get("day") is None or day == book.get("day"):
            book["day"] = day
            book["total"] = (util.num(book.get("total")) or 0.0) + per_day[day]
        elif day > book["day"]:
            _close_day(ctx, book, day)
            book["total"] = per_day[day]
        # a row dated before the day being counted is a late straggler: left out


def _close_day(ctx, book: dict, new_day: str) -> None:
    total = util.num(book.get("total")) or 0.0
    if total > 0:
        ctx.series(SERIES_TAG, [total], seed=True)
    book["day"], book["total"] = new_day, 0.0


def _unusual_day(ctx, total: float) -> dict | None:
    """Ask the rolling detector about today's running total without adding it to the history."""
    hits = ctx.series(SERIES_TAG, [total], floor_abs=0.01, side="high")
    history = ctx.state.get("series", {}).get(SERIES_TAG) if util.is_dict(ctx.state) else None
    if isinstance(history, list) and history:
        history.pop()
    return hits[0] if hits else None


def _usage(ctx, home, cfg) -> None:
    path = home / "logs" / "usage.jsonl"
    where = ctx.rel(path)
    mem = ctx.mem("claudia.usage")
    today = util.utc_day(ctx.now)
    new = _rows(ctx.new_lines("claudia.usage", path))

    if not mem.get("seeded"):
        if util.size(path) is None:
            return
        # First sight: learn what a normal day costs from the ledger so far. Nothing here is judged.
        mem["seeded"] = True
        mem["day"], mem["total"] = None, 0.0
        _add_days(ctx, mem, _rows(_read_tail(path)))
        new = []
    else:
        _add_days(ctx, mem, new)
    if mem.get("day") is None or mem["day"] < today:
        _close_day(ctx, mem, today)

    # ---- one expensive call -------------------------------------------------
    call_warn = _n(cfg, "call_cost_warn_usd", 0.25)
    big = [(when, cost) for when, cost in new if cost > call_warn]
    if big:
        when, cost = max(big, key=lambda pair: pair[1])
        more = f" ({len(big)} such calls since my last look.)" if len(big) > 1 else ""
        ctx.event(f"claudia.usage.call.{util.sha(f'{when}|{cost:.6f}|{len(big)}')}", NAME, "warning",
                  "One of Claudia's model calls was unusually expensive",
                  f"A single call cost {util.money(cost)}; her calls normally cost about a cent or less.{more} "
                  "Her own cap stops her at $10.00 a month, so the loss is limited. Type !usage in #claudia to see her spending.",
                  where)

    # ---- an expensive day ---------------------------------------------------
    total = util.num(mem.get("total")) or 0.0
    floor = max(DAY_COST_FLOOR_USD, _n(cfg, "day_cost_floor_usd", DAY_COST_FLOOR_USD))
    if mem.get("day") == today and total >= floor:
        hit = _unusual_day(ctx, total)
        if hit:
            ctx.flag("claudia.usage.day", NAME, "warning", "Claudia is spending much more than usual on her model today",
                     f"Her model calls add up to {util.money(total)} so far today; a usual day is about {util.money(hit['median'])}. "
                     "Her own cap stops her at $10.00 a month. Type !usage in #claudia to see what she spent it on.",
                     where)


# ---------------------------------------------------------------- run

def _words(ctx, facts: dict, stopped: bool) -> None:
    info = ctx.agents.get(NAME) if util.is_dict(ctx.agents) else None
    if not util.is_dict(info) or info.get("state") != "ok":
        return
    bits = []
    if stopped:
        bits.append("STOP file in place")
    if facts.get("frozen"):
        bits.append("frozen")
    if facts.get("deploying"):
        bits.append(f"deploying {', '.join(facts['deploying'])}")
    elif facts.get("building"):
        bits.append(f"building for {facts['building']}")
    if facts.get("blocked"):
        bits.append(f"{', '.join(facts['blocked'])} on hold")
    if bits:
        info["words"] = "running, " + ", ".join(bits)


def run(ctx) -> None:
    home = fleetmap.home(ctx.root, NAME)
    if not home.is_dir():
        return                          # heartbeat.py reports a missing folder
    cfg = ctx.cfg.get("claudia", {}) if util.is_dict(ctx.cfg) else {}
    if not util.is_dict(cfg):
        cfg = {}
    box: dict = {"facts": {}, "stopped": False}

    def state_step():
        box["facts"] = _state(ctx, home, cfg)

    def stop_step():
        box["stopped"] = _stop_file(ctx, home)

    failed = []
    for name, step in (("state", state_step), ("config", lambda: _config(ctx, home)), ("stop", stop_step),
                       ("log", lambda: _log(ctx, home, cfg)), ("usage", lambda: _usage(ctx, home, cfg)),
                       ("words", lambda: _words(ctx, box["facts"], box["stopped"]))):
        try:
            step()
        except Exception as exc:        # one odd file must not hide the other Claudia checks
            failed.append(f"{name} ({type(exc).__name__})")
    if failed:
        ctx.flag("claudia.check", "Smith", "warning", "I could not check part of Claudia's files",
                 f"Something in her files confused me: {', '.join(failed)}. The other checks still ran. Tell Claude.",
                 ctx.rel(home), confirm=3)
