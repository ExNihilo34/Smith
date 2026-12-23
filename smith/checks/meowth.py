"""Meowth: the stock and fund investor. It trades REAL money, so this is watched closely.

Whether Meowth is alive and on the right version is heartbeat.py's job. This
module watches everything else Meowth leaves on disk:
  - its switch files (NEEDS_ATTENTION, HALT, STOP, SHUTDOWN, LIVE_OK);
  - its settings (mode and the money limits) changing;
  - its broker check (data\\doctor_ok.json), its price file, its chat spend;
  - its books (data\\ledger_live.db): orders above the limit, too many orders,
    orders that never finish, errors it wrote down, and a change in the account
    value that the money moved in or out does not explain;
  - trades waiting for the owner's yes/no (data\\approvals_live.db);
  - new errors in its log, and anything its own watchdog wrote.

Smith only looks. The two databases are never opened where they live: the
file and its "-wal" companion are copied into the Smith home, the copy is
read, and the copy is deleted again. The "-shm" companion is deliberately NOT
copied: it is only a rebuildable index, Windows can refuse to read it while
Meowth holds it, and a copy of it taken at a slightly different moment than the
"-wal" could mislead SQLite. Without it SQLite rebuilds the index from the copy.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import tomllib

from smith import fleetmap, util

NAME = "Meowth"
log = logging.getLogger("smith")

DAY_S = 86400.0
TMP = ("data", "tmp")
MAX_COPY_BYTES = 300_000_000          # a ledger this big is not copied every two minutes
COPY_TRIES = 3

# Order states (from Meowth's own ledger.OPEN_ORDER_STATES and engine.IN_FLIGHT).
QUICK_STATES = ("sending", "sent", "uncertain", "not_found", "retry")   # should resolve in seconds
SLOW_STATES = ("submitted", "open")                                     # can honestly wait for the market
STATE_WORDS = {
    "sending": "being sent",
    "sent": "sent, no answer yet",
    "uncertain": "sent, outcome unknown",
    "not_found": "sent, but Robinhood has no record of it",
    "retry": "being tried again",
    "submitted": "with Robinhood, not filled",
    "open": "with Robinhood, not filled",
}
SENT_STATES = ("sending", "sent")     # what Meowth itself counts as "an order went out"

# Kinds of line in Meowth's activity book that mean something went wrong.
ACTIVITY_KINDS = ("error", "attention", "mode", "start")

CONFIG_KEYS = {
    "mode": "trading mode",
    "max_order_usd": "largest single order",
    "max_orders_per_day": "most orders in one day",
    "approval_threshold_usd": "order size above which it must ask you first",
}
MONEY_KEYS = ("max_order_usd", "approval_threshold_usd")

LOG_LINE = re.compile(r"^\d{4}-\d\d-\d\d[ T]\d\d:\d\d:\d\d[,.]?\d*\s+([A-Z]+)\s+([\w.]+):\s?(.*)$")
LOG_NOISE = ("pynacl is not installed", "davey is not installed", "guilds intent seems to be disabled")
LIVE_OFF_WORDS = ("live trading is not allowed right now", "config asks for live trading but it is not active")
# 3.35.0: discord.py writes this when Discord's answer to its keep-alive took over 10 seconds. It is a sign of a busy
# PC or a slow line, not of a fault in Meowth, and its trading does not go through Discord.
LAG_LINE = re.compile(r"can't keep up, .*websocket is ([0-9.]+)s behind")
LONG_HEX = re.compile(r"\b[0-9a-fA-F]{16,}\b")


# ---------------------------------------------------------------- small helpers

def _n(section, key: str, default: float) -> float:
    """A positive number from the settings, or the default if the setting is rubbish."""
    value = util.num(section.get(key)) if util.is_dict(section) else None
    return value if value is not None and value > 0 else float(default)


def _q(text, limit: int = 180) -> str:
    """Text from one of Meowth's files made safe to show (ids and secrets removed, one short line)."""
    return util.quote_line(LONG_HEX.sub("[id]", str(text)), limit)


def _loads(text):
    try:
        data = json.loads(text) if isinstance(text, (str, bytes)) else None
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _sym(value) -> str:
    """A ticker symbol, or a safe word when the field holds something else."""
    text = str(value or "").strip().upper()
    return text if re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,9}", text) else "a holding"


def _side(value) -> str:
    text = str(value or "").strip().lower()
    return text if text in ("buy", "sell") else "order"


def _part(ctx, name: str, fn, *args):
    """Run one part of the check. A fault in one part must not blind the others."""
    try:
        return fn(ctx, *args)
    except Exception as exc:  # noqa: BLE001 - deliberately broad, see docstring
        log.exception("meowth check part %s failed", name)
        ctx.flag(f"smith.check.meowth.{name}", "Smith", "warning",
                 "Part of my Meowth check is failing",
                 f"The '{name}' part stopped with {type(exc).__name__}: {util.quote_line(exc, 120)}. "
                 "The other parts still ran. Tell Claude.", confirm=3)
        return None


def _running(ctx) -> tuple[bool, str | None]:
    """(is Meowth's heartbeat fresh right now, the version it reports)."""
    info = ctx.agents.get(NAME) if isinstance(ctx.agents, dict) else None
    if util.is_dict(info) and info.get("state"):
        age = util.num(info.get("age_s"))
        return info.get("state") == "ok" and age is not None and age < 300, info.get("version")
    hb = fleetmap.heartbeat(ctx.root, NAME, ctx.now)
    if not hb.get("found"):
        return False, None
    age = hb.get("age_s")
    return age is not None and age < 300, hb.get("version")


# ---------------------------------------------------------------- switch files

def _markers(ctx, home, mem) -> None:
    cfg = ctx.cfg.get("meowth", {})
    now = ctx.now

    # NEEDS_ATTENTION: Meowth's books and Robinhood disagree, so it buys nothing new.
    path = home / "NEEDS_ATTENTION"
    if path.exists():
        seen = util.num(mem.get("na_since"))
        if seen is None:
            seen = now
        made = util.mtime(path)
        if made is not None and 0 < made < seen:
            seen = made                      # it was already there before I first looked
        mem["na_since"] = seen
        lasted = max(0.0, now - seen)
        limit = _n(cfg, "needs_attention_critical_s", 3600)
        text = util.read_text(path) or ""
        lines = [ln.strip() for ln in text[:4000].splitlines() if ln.strip()]
        said = f" It says: \"{_q(lines[0], 200)}\"." if lines else ""
        more = f" ({len(lines) - 1} more line(s) in the file.)" if len(lines) > 1 else ""
        if lasted > limit:
            level, title = "critical", f"Meowth has needed attention for {util.age_words(lasted)} and is not buying"
        else:
            level, title = "warning", "Meowth says it needs attention and is not buying"
        ctx.flag("meowth.needs_attention", NAME, level, title,
                 f"Meowth's own books do not match what Robinhood reports, so it has stopped buying until they agree.{said}{more} "
                 "It often clears by itself within the hour (for example after shares are moved in). "
                 "If it stays, open the Meowth app and compare with the Robinhood app.",
                 ctx.rel(path))
    else:
        mem.pop("na_since", None)

    path = home / "HALT"
    if path.exists():
        ctx.flag("meowth.halt", NAME, "critical", "Meowth is halted: nothing is sent to Robinhood",
                 "A file named HALT is in Meowth's folder. While it is there Meowth sends no orders at all, buys or sells, "
                 "so it cannot act on its plan. If you put it there yourself this is expected. "
                 "If you did not, open the Meowth app and tell Claude.",
                 ctx.rel(path))

    path = home / "STOP"
    if path.exists():
        ctx.flag("meowth.stop", NAME, "info", "Meowth's no-new-buys switch is on",
                 "A file named STOP is in Meowth's folder, so Meowth buys nothing new. This is your own switch. "
                 "Remove the file when you want Meowth to buy again.",
                 ctx.rel(path))

    # The polite-stop notes. heartbeat.py already says "stopped on purpose" once Meowth is quiet.
    info = ctx.agents.get(NAME) if isinstance(ctx.agents, dict) else None
    already_said = util.is_dict(info) and info.get("state") == "stopped"
    if not already_said:
        path = home / "data" / "stopped_on_purpose"
        if path.exists():
            ctx.flag("meowth.stopped_on_purpose", NAME, "info", "Meowth was stopped on purpose",
                     "Meowth left a note that it was asked to stop, so its watchdog will not start it again. "
                     "It is not trading until you start it.", ctx.rel(path))
        path = home / "SHUTDOWN"
        if path.exists():
            ctx.flag("meowth.shutdown", NAME, "info", "Meowth has been asked to stop",
                     "A file named SHUTDOWN is in Meowth's folder. Meowth stops politely when it sees it. "
                     "Nothing to do if you or Claude asked for this.", ctx.rel(path), confirm=2)

    # LIVE_OK: the owner's permission to trade for real. Observe only.
    here = (home / "LIVE_OK").exists()
    known = mem.get("live_ok")
    if not isinstance(known, bool):
        mem["live_ok"] = here
        mem["live_ok_wait"] = 0
    elif here == known:
        mem["live_ok_wait"] = 0
    else:
        mem["live_ok_wait"] = int(util.num(mem.get("live_ok_wait")) or 0) + 1
        if mem["live_ok_wait"] >= 2:          # seen two looks in a row, so not a blip
            mem["live_ok"] = here
            mem["live_ok_wait"] = 0
            if here:
                ctx.event(f"meowth.live_ok.on.{int(now)}", NAME, "info", "Meowth's live trading switch was turned on",
                          "A file named LIVE_OK appeared in Meowth's folder. It is your permission for Meowth to trade "
                          "with real money. If you or Claude did not do this, look into it.",
                          ctx.rel(home / "LIVE_OK"))
            else:
                ctx.event(f"meowth.live_ok.off.{int(now)}", NAME, "info", "Meowth's live trading switch was turned off",
                          "The file named LIVE_OK is gone from Meowth's folder, so Meowth places no real orders. "
                          "Nothing to do if you or Claude did this.",
                          ctx.rel(home / "LIVE_OK"))


# ---------------------------------------------------------------- settings

def _read_settings(path):
    """(values, state): the four watched settings. state is 'ok', 'missing' or 'unreadable'."""
    raw = util.read_bytes(path)
    if raw is None:
        return None, ("missing" if not os.path.exists(path) else "unreadable")
    try:
        data = tomllib.loads(raw.decode("utf-8-sig", errors="replace"))
    except Exception:  # noqa: BLE001 - any parse trouble means "cannot read it right now"
        return None, "unreadable"
    if not isinstance(data, dict):
        return None, "unreadable"
    out = {}
    mode = data.get("mode")
    out["mode"] = mode.strip().lower() if isinstance(mode, str) and mode.strip() else None
    for key in ("max_order_usd", "max_orders_per_day", "approval_threshold_usd"):
        out[key] = util.num(data.get(key))
    return out, "ok"


def _show(key: str, value) -> str:
    if value is None:
        return "not set (Meowth's built-in value applies)"
    if key == "mode":
        return _q(value, 20)
    if key in MONEY_KEYS:
        return util.money(value)
    return f"{value:g}"


def _settings(ctx, home, mem) -> dict:
    """Notice changes to the settings that guard the money. Returns the last settings that could be read."""
    path = home / "config.toml"
    values, state = _read_settings(path)
    if state == "unreadable":
        ctx.flag("meowth.config_unreadable", NAME, "warning", "Meowth's settings file cannot be read",
                 "The file is there but does not make sense as a settings file. A running Meowth keeps its old settings, "
                 "but it may not start after its next restart. Tell Claude.",
                 ctx.rel(path), confirm=3)
    old = mem.get("config") if util.is_dict(mem.get("config")) else None
    if values is None:
        return old or {}
    if old is None:
        mem["config"] = values
        return values
    changes, loosened = [], False
    for key, label in CONFIG_KEYS.items():
        before, after = old.get(key), values.get(key)
        if before == after:
            continue
        changes.append(f"{label} ({key}): {_show(key, before)} to {_show(key, after)}")
        if key == "mode":
            loosened = loosened or after == "live"
        elif after is None or before is None:
            loosened = True               # cannot compare, so say it loudly
        else:
            loosened = loosened or after > before
    if changes:
        mem["config"] = values
        stamp = int(util.mtime(path) or ctx.now)
        key = f"meowth.config.{util.sha(json.dumps([old, values], sort_keys=True, default=str))}.{stamp}"
        if loosened:
            title = "Meowth's money limits were loosened" if values.get("mode") == old.get("mode") else "Meowth's trading mode was changed"
            tail = ("Meowth never changes this file itself, so a person or an installer did. "
                    "If it was not you or Claude, put the old numbers back and tell Claude.")
        else:
            title = "Meowth's settings were changed"
            tail = "The change makes Meowth more careful, not less. Nothing to do if you or Claude did it."
        ctx.event(key, NAME, "warning" if loosened else "info", title,
                  "Changed: " + "; ".join(changes) + ". " + tail + " A new setting counts from Meowth's next start.",
                  ctx.rel(path))
    return values


# ---------------------------------------------------------------- broker check, prices, chat

def _doctor(ctx, home, settings, running: bool, version) -> bool:
    """True when the broker check looks fine (or does not apply)."""
    if settings.get("mode") != "live":
        return True
    path = home / "data" / "doctor_ok.json"
    data = util.read_json(path)
    where = ctx.rel(path)
    tail = (" Until it passes, Meowth runs in practice mode and places no real orders, even though it is set to live. "
            "Ask Claude to run the broker check again.")
    if data is None:
        if running:
            ctx.flag("meowth.doctor", NAME, "warning", "Meowth's broker check has not been done",
                     "Meowth is set to trade for real, but the note that says its Robinhood check passed is missing." + tail,
                     where, confirm=3)
            return False
        return True
    if not util.is_dict(data):
        ctx.flag("meowth.doctor", NAME, "warning", "Meowth's broker check note cannot be read",
                 "The note that says Meowth's Robinhood check passed is damaged." + tail, where, confirm=3)
        return False
    if data.get("passed") is not True:
        ctx.flag("meowth.doctor", NAME, "warning", "Meowth's broker check did not pass",
                 "The last Robinhood check for Meowth is not marked as passed." + tail, where, confirm=3)
        return False
    checked = data.get("version")
    a, b = util.version_tuple(checked), util.version_tuple(version)
    if running and a and b and a != b:
        ctx.flag("meowth.doctor", NAME, "warning", "Meowth's broker check is for a different version",
                 f"Meowth {_q(version, 20)} is running, but the Robinhood check was passed by version {_q(checked, 20)}." + tail,
                 where, confirm=3)
        return False
    return True


def _quotes(ctx, home, mem, settings, running: bool, doctor_ok: bool) -> None:
    """Meowth rewrites its price file about once a minute while it is connected to Robinhood, holidays included."""
    path = home / "data" / "quotes.json"
    if not (running and doctor_ok and settings.get("mode") == "live" and (home / "LIVE_OK").exists()):
        return
    limit = _n(ctx.cfg.get("meowth", {}), "quotes_stale_s", 900)
    data = util.read_json(path)
    ts = None
    if util.is_dict(data):
        ts = util.parse_iso(data.get("ts"))
    if data is not None:
        made = util.mtime(path)
        ts = max(t for t in (ts, made) if t is not None) if (ts is not None or made is not None) else None
        if ts is not None:
            mem["quotes_seen"] = max(ts, util.num(mem.get("quotes_seen")) or 0.0)
    elif util.num(mem.get("quotes_seen")) is not None:
        ts = util.num(mem.get("quotes_seen"))      # the file has gone; count from when it was last fresh
    if ts is None:
        return                                     # never seen: nothing to compare with
    age = ctx.now - ts
    if age > limit:
        ctx.flag("meowth.quotes_stale", NAME, "warning", "Meowth has had no fresh prices from Robinhood for a while",
                 f"Its price file was last renewed {util.age_words(age)} ago. It is normally renewed about every minute, "
                 "day and night. Meowth is running, so this usually means it lost its connection to Robinhood and cannot "
                 "see prices or trade. Open the Meowth app; if it does not recover, tell Claude.",
                 ctx.rel(path), confirm=2, stale=True)


def _chat(ctx, home) -> None:
    path = home / "data" / "chat_usage.json"
    data = util.read_json(path)
    if not util.is_dict(data):
        return
    damaged = data.get("damaged_month")
    if damaged not in (None, "", False):
        ctx.flag("meowth.chat_damaged", NAME, "warning", "Meowth's chat is switched off for this month",
                 "Meowth's record of what its chat costs was damaged, so to be safe it has turned its chat off until "
                 "next month. Trading is not affected. Tell Claude if you want the chat back sooner.",
                 ctx.rel(path), confirm=2)
    limit = _n(ctx.cfg.get("meowth", {}), "chat_month_warn_usd", 4.0)
    spent = util.num(data.get("spent_usd"))
    month = data.get("month")
    this_month = util.utc_day(ctx.now)[:7]
    if spent is not None and spent > limit and (not isinstance(month, str) or month == this_month):
        ctx.flag("meowth.chat_spend", NAME, "warning", "Meowth's chat has cost more than usual this month",
                 f"Chatting with Meowth has cost {util.money(spent)} so far this month; I speak up above {util.money(limit)}. "
                 "Meowth turns its own chat off at its monthly cap (normally $5.00) until next month. Trading is not affected.",
                 ctx.rel(path), confirm=2)


# ---------------------------------------------------------------- reading a database from a copy

def _sig(path):
    try:
        st = os.stat(path)
        return (st.st_size, st.st_mtime_ns)
    except OSError:
        return None


def _drop_copy(ctx, name: str) -> None:
    for suffix in ("", "-wal", "-shm", "-journal"):
        ctx.store.remove(*TMP, name + suffix)


def _copy_and_open(ctx, src, name: str):
    """A connection to a private copy of ``src``, the word 'missing', or None when it could not be done this look."""
    src = str(src)
    if not os.path.exists(src):
        return "missing"
    for _ in range(COPY_TRIES):
        before = (_sig(src), _sig(src + "-wal"))
        if before[0] is None:
            return "missing" if not os.path.exists(src) else None
        if before[0][0] + (before[1][0] if before[1] else 0) > MAX_COPY_BYTES:
            return None
        _drop_copy(ctx, name)
        try:
            copied = ctx.store.copy_in(src, *TMP, name)
            if copied is None:
                return "missing"
            ctx.store.copy_in(src + "-wal", *TMP, name + "-wal")     # a missing -wal is fine
        except OSError:
            _drop_copy(ctx, name)
            return None                                               # locked or busy right now
        if (_sig(src), _sig(src + "-wal")) != before:
            continue                                                  # it was written while I copied: take it again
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
            _drop_copy(ctx, name)
            return None
    _drop_copy(ctx, name)
    return None


def _with_copy(ctx, mem, src, name: str, tag: str, what: str, reader):
    """Copy, read with ``reader(conn)``, close, delete the copy. Quiet unless it fails three looks in a row."""
    conn = _copy_and_open(ctx, src, name)
    if conn == "missing":
        mem[tag] = 0
        return None
    result = None
    ok = False
    if conn is not None:
        try:
            result = reader(conn)
            ok = True
        except (sqlite3.Error, ValueError, TypeError, OverflowError):
            result = None
        finally:
            try:
                conn.close()
            except sqlite3.Error:
                pass
    _drop_copy(ctx, name)
    if ok:
        mem[tag] = 0
        return result
    mem[tag] = int(util.num(mem.get(tag)) or 0) + 1
    if mem[tag] >= 3:
        ctx.flag(f"meowth.unreadable.{tag}", NAME, "warning", f"I cannot read {what}",
                 f"For {mem[tag]} looks in a row my copy of {what} could not be opened or read. It may only be busy, "
                 "but it can also mean the file is damaged. Until this clears I cannot check Meowth's orders. "
                 "Open the Meowth app to see if it looks normal, and tell Claude if this stays.",
                 ctx.rel(src))
    return None


# ---------------------------------------------------------------- the books

def _read_ledger(conn, oe_after, act_after, today: str) -> dict:
    out: dict = {}
    cur = conn.cursor()
    out["oe_max"] = cur.execute("SELECT MAX(id) FROM order_events").fetchone()[0] or 0
    out["act_max"] = cur.execute("SELECT MAX(id) FROM activity").fetchone()[0] or 0
    out["new_orders"] = []
    if oe_after is not None and out["oe_max"] > oe_after:
        out["new_orders"] = cur.execute(
            "SELECT id, ts, ref_id, status, data FROM order_events WHERE id > ? ORDER BY id LIMIT 5000", (oe_after,)).fetchall()
    out["new_activity"] = []
    if act_after is not None and out["act_max"] > act_after:
        marks = ", ".join("?" for _ in ACTIVITY_KINDS)
        out["new_activity"] = cur.execute(
            f"SELECT id, ts, kind, message, data FROM activity WHERE id > ? AND kind IN ({marks}) ORDER BY id LIMIT 2000",
            (act_after, *ACTIVITY_KINDS)).fetchall()
    states = QUICK_STATES + SLOW_STATES
    marks = ", ".join("?" for _ in states)
    out["open"] = cur.execute(
        "SELECT e.ts, e.status, e.data FROM order_events e JOIN "
        "(SELECT MAX(id) AS last_id FROM order_events GROUP BY ref_id) f ON e.id = f.last_id "
        f"WHERE e.status IN ({marks}) ORDER BY e.id LIMIT 200", states).fetchall()
    marks = ", ".join("?" for _ in SENT_STATES)
    out["today"] = cur.execute(
        f"SELECT COUNT(DISTINCT ref_id) FROM order_events WHERE status IN ({marks}) AND substr(ts, 1, 10) = ?",
        (*SENT_STATES, today)).fetchone()[0] or 0
    snaps = cur.execute("SELECT day, ts, equity_micro FROM snapshots ORDER BY day DESC LIMIT 2").fetchall()
    out["snaps"] = snaps
    out["flows"] = []
    if len(snaps) == 2 and isinstance(snaps[1][0], str):
        # Cash that moved since a little before the older of the two daily counts.
        floor = util.parse_iso(snaps[1][1])
        floor_day = util.utc_day(floor - 2 * DAY_S) if floor is not None else str(snaps[1][0])[:10]
        out["flows"] = cur.execute(
            "SELECT ts, kind, amount_micro FROM entries WHERE dry_run = 0 AND kind IN ('deposit', 'withdrawal') "
            "AND substr(ts, 1, 10) >= ? ORDER BY id LIMIT 20000", (floor_day,)).fetchall()
    return out


def _unexplained(snaps, flows):
    """(change, money moved, what is left over) between the two newest daily counts, in dollars. None if not judgeable."""
    new, old = snaps[0], snaps[1]
    eq_new, eq_old = util.num(new[2]), util.num(old[2])
    t_new, t_old = util.parse_iso(new[1]), util.parse_iso(old[1])
    if None in (eq_new, eq_old, t_new, t_old) or t_new <= t_old:
        return None
    change = (eq_new - eq_old) / 1e6
    moved = []
    for ts, kind, amount in flows:
        when, value = util.parse_iso(ts), util.num(amount)
        if when is None or value is None:
            continue
        moved.append((when, value / 1e6 if kind == "deposit" else -value / 1e6))
    best = None
    # Money written down right at the moment of a daily count can belong to either side of it,
    # so the edges get ten minutes of give and the kindest answer is used.
    for lo in (t_old - 600, t_old, t_old + 600):
        for hi in (t_new - 600, t_new, t_new + 600):
            net = sum(v for when, v in moved if lo < when <= hi)
            left = change - net
            if best is None or abs(left) < abs(best[2]):
                best = (change, net, left)
    return best


def _books(ctx, home, mem, settings) -> dict | None:
    cfg = ctx.cfg.get("meowth", {})
    now = ctx.now
    src = home / "data" / "ledger_live.db"
    where = ctx.rel(src)
    today = util.utc_day(now)
    oe_after = mem.get("oe_max") if isinstance(mem.get("oe_max"), int) else None
    act_after = mem.get("act_max") if isinstance(mem.get("act_max"), int) else None
    data = _with_copy(ctx, mem, src, "meowth_ledger_live.db", "ledger_fail", "Meowth's books",
                      lambda conn: _read_ledger(conn, oe_after, act_after, today))
    if data is None:
        return None

    # A table that got shorter means the books were swapped (a restore): start over quietly.
    if oe_after is not None and data["oe_max"] < oe_after:
        data["new_orders"] = []
    if act_after is not None and data["act_max"] < act_after:
        data["new_activity"] = []
    mem["oe_max"] = int(data["oe_max"])
    mem["act_max"] = int(data["act_max"])

    # ---- an order above the owner's per-order limit (the limit is for buys) ----
    cap = util.num(settings.get("max_order_usd"))
    if cap is not None and cap > 0:
        worst: dict = {}
        for _id, _ts, ref, status, raw in data["new_orders"]:
            d = _loads(raw)
            if status == "dry_run" or d.get("live") is False or _side(d.get("side")) != "buy":
                continue
            asked, got = util.num(d.get("notional_usd")), util.num(d.get("filled_usd"))
            size = None
            if asked is not None and asked > cap + 0.01:
                size = asked
            if got is not None and got > cap * 1.02 + 0.01 and (size is None or got > size):
                size = got
            if size is not None and (ref not in worst or size > worst[ref][0]):
                worst[ref] = (size, _sym(d.get("symbol")))
        for ref, (size, symbol) in worst.items():
            ctx.event(f"meowth.order_over.{util.sha(ref)}", NAME, "critical",
                      "Meowth placed an order above your per-order limit",
                      f"Its books show a buy of {symbol} for {util.money(size)}. Your limit for one order is {util.money(cap)}, "
                      "and Meowth is built to refuse anything larger. Open the Robinhood app and look at today's orders. "
                      "To stop new buys yourself, put a file named STOP in Meowth's folder. Tell Claude.",
                      where)

    # ---- how many orders went out today (UTC day, the way Meowth counts) ----
    count = int(util.num(data["today"]) or 0)
    warn_at = _n(cfg, "orders_per_day_warn", 20)
    hard = util.num(settings.get("max_orders_per_day"))
    if hard is not None and hard > 0 and count > hard:
        ctx.event(f"meowth.orders_over_limit.{today}", NAME, "critical",
                  "Meowth sent more orders today than your daily limit allows",
                  f"Its books show {count} orders sent today. Your limit is {hard:g} a day and Meowth is built to stop there. "
                  "Open the Robinhood app and look at today's orders. To stop new buys yourself, put a file named STOP "
                  "in Meowth's folder. Tell Claude.", where)
    elif count > warn_at:
        usual = "Most days it sends none, and about 7 on the day it rebalances."
        limit_words = f" Your own limit is {hard:g} a day." if hard is not None and hard > 0 else ""
        ctx.event(f"meowth.orders_many.{today}", NAME, "warning", "Meowth has sent a lot of orders today",
                  f"Its books show {count} orders sent today. {usual}{limit_words} "
                  "Open the Meowth app to see what it is doing.", where)

    # ---- orders that never finish ----
    quick_s = _n(cfg, "stuck_order_s", 1800)
    slow_s = max(quick_s, _n(cfg, "stuck_submitted_s", 14400))
    stuck = []
    for ts, status, raw in data["open"]:
        when = util.parse_iso(ts)
        if when is None:
            continue
        d = _loads(raw)
        if d.get("live") is False:
            continue
        waiting_in_app = bool(d.get("waiting_in_app"))
        limit = quick_s if (status in QUICK_STATES or waiting_in_app) else slow_s
        age = now - when
        if age > limit:
            stuck.append((age, status, d, waiting_in_app))
    if stuck:
        stuck.sort(key=lambda item: -item[0])
        age, status, d, waiting_in_app = stuck[0]
        size = util.num(d.get("notional_usd"))
        size_words = f" for about {util.money(size)}" if size is not None else ""
        state = "waiting for your OK in the Robinhood app" if waiting_in_app else STATE_WORDS.get(status, "not finished")
        many = "An order is" if len(stuck) == 1 else f"{len(stuck)} orders are"
        oldest = "It is" if len(stuck) == 1 else "The oldest is"
        ctx.flag("meowth.order_stuck", NAME, "warning",
                 "Meowth has an order that is not finishing" if len(stuck) == 1 else "Meowth has orders that are not finishing",
                 f"{many} still open in Meowth's books. {oldest} a {_side(d.get('side'))} of {_sym(d.get('symbol'))}{size_words}, "
                 f"{state} for {util.age_words(age)}. Orders normally finish within 15 seconds. "
                 "Open the Robinhood app to see whether it is really there, then open the Meowth app.",
                 where, confirm=2)

    # ---- trouble Meowth wrote into its own activity book ----
    by_kind: dict = {}
    for row_id, _ts, kind, message, raw in data["new_activity"]:
        by_kind.setdefault(kind, []).append((row_id, message, _loads(raw)))
    rows = by_kind.get("error") or []
    if rows:
        last_id, message, _d = rows[-1]
        ctx.event(f"meowth.activity.error.{last_id}", NAME, "warning",
                  "Meowth wrote down an error" if len(rows) == 1 else f"Meowth wrote down {len(rows)} errors",
                  f"The latest says: \"{_q(message)}\". Meowth usually tries again by itself. "
                  "If you see this more than once, open the Meowth app and tell Claude.", where)
    rows = by_kind.get("attention") or []
    if rows:
        last_id, message, d = rows[-1]
        if d.get("stalled"):
            title = "Meowth's main loop stopped making progress"
            body = ("Meowth noticed that it was stuck and wrote it down. While stuck it does not watch its orders. "
                    "If its heartbeat does not come back, restart Meowth from its app and tell Claude.")
        else:
            title = "Meowth wrote down something that needs your attention"
            body = f"It says: \"{_q(message)}\". Open the Meowth app and compare with the Robinhood app."
        ctx.event(f"meowth.activity.attention.{last_id}", NAME, "warning", title, body, where)
    rows = [r for r in (by_kind.get("mode") or []) if "not trading" in str(r[1]).lower()]
    if rows:
        last_id, message, _d = rows[-1]
        ctx.event(f"meowth.activity.mode.{last_id}", NAME, "warning", "Meowth says it is not trading",
                  f"It wrote: \"{_q(message)}\". Meowth is running but places no real orders until this is fixed. Tell Claude.",
                  where)
    starts = len(by_kind.get("start") or [])
    per_hour = ctx.rate("meowth.starts", starts, 3600)
    limit = _n(cfg, "starts_per_hour_warn", 5)
    if starts and per_hour >= limit:
        ctx.event(f"meowth.restarting.{int(now // 3600)}", NAME, "warning", "Meowth keeps restarting",
                  f"Meowth has started {per_hour} times in the last hour. One or two starts happen when Claude installs a "
                  "new version; this many usually means it is crashing and being started again. "
                  "Open the Meowth app and tell Claude.", where)

    # ---- the daily account value against the money that moved in or out ----
    snaps = data["snaps"]
    if snaps and isinstance(snaps[0][0], str):
        day = snaps[0][0]
        seen_day = mem.get("eq_day")
        if seen_day != day:
            mem["eq_day"] = day
            if isinstance(seen_day, str) and len(snaps) == 2:
                result = _unexplained(snaps, data["flows"])
                if result is not None:
                    change, moved, left = result
                    before = (util.num(snaps[1][2]) or 0.0) / 1e6
                    after = (util.num(snaps[0][2]) or 0.0) / 1e6
                    usd = _n(cfg, "equity_unexplained_usd", 25.0)
                    pct = _n(cfg, "equity_unexplained_pct", 8.0)
                    # Measured against what the account should have been worth after the money moved.
                    share = abs(left) / max(before, before + moved, 1.0) * 100
                    if abs(left) > usd and share > pct:
                        way = "more" if left > 0 else "less"
                        ctx.event(f"meowth.equity.{day}", NAME, "warning",
                                  "Meowth's account value changed and I cannot see why",
                                  f"Between its last two daily counts the account went from {util.money(before)} to {util.money(after)}. "
                                  f"Money that Meowth wrote down as moved in or out explains {util.money(moved)} of that, "
                                  f"which leaves {util.money(abs(left))} {way} than expected ({share:.0f}% of the account). A normal day is under {pct:g}%. "
                                  "It can be a very big market day, or money or shares that moved without being written down. "
                                  "Open the Meowth app and compare with the Robinhood app.", where)
    return {"orders_today": count, "stuck": len(stuck)}


# ---------------------------------------------------------------- trades waiting for a yes/no

def _read_approvals(conn):
    return conn.execute(
        "SELECT created_at, order_json FROM approvals WHERE status = 'pending' AND consumed = 0 "
        "ORDER BY created_at LIMIT 200").fetchall()


def _approvals(ctx, home, mem, settings) -> int:
    if settings.get("mode") != "live":
        return 0
    cfg = ctx.cfg.get("meowth", {})
    src = home / "data" / "approvals_live.db"
    rows = _with_copy(ctx, mem, src, "meowth_approvals_live.db", "approvals_fail", "Meowth's list of trades waiting for your OK",
                      _read_approvals)
    if not rows:
        return 0
    ttl = _n(cfg, "approval_ttl_s", 86400)          # after this Meowth itself treats the request as run out
    info_at = _n(cfg, "approval_wait_info_s", 1800)
    warn_at = _n(cfg, "approval_wait_warn_s", 64800)
    waiting = []
    for created, raw in rows:
        when = util.parse_iso(created)
        if when is None:
            continue
        age = ctx.now - when
        if info_at < age <= ttl:
            waiting.append((age, _loads(raw)))
    if not waiting:
        return 0
    waiting.sort(key=lambda item: -item[0])
    age, order = waiting[0]
    names = []
    for _age, o in waiting:
        word = f"{_side(o.get('side'))} {_sym(o.get('symbol'))}"
        if word not in names:
            names.append(word)
    listed = ", ".join(names[:4]) + (" and more" if len(names) > 4 else "")
    n = len(waiting)
    left = max(0.0, ttl - age)
    late = age > warn_at
    ctx.flag("meowth.approval_waiting", NAME, "warning" if late else "info",
             "Meowth is waiting for your yes/no on a trade" if n == 1 else f"Meowth is waiting for your yes/no on {n} trades",
             f"Waiting: {listed}. The oldest request is {util.age_words(age)} old"
             + (f" and runs out in about {util.age_words(left)}; after that Meowth drops it and asks again later. "
                if late else ". ")
             + "Answer in #meowth or in the Meowth app. I never answer for you.",
             ctx.rel(src), confirm=2)
    return n


# ---------------------------------------------------------------- logs

def _log(ctx, home, mem) -> None:
    cfg = ctx.cfg.get("meowth", {})
    path = home / "logs" / "meowth.log"
    errors, example, warnings, warn_example, live_off = 0, None, 0, None, None
    lags, lag_worst = 0, 0.0
    in_error = False
    for line in ctx.new_lines("meowth.log", path):
        match = LOG_LINE.match(line)
        if not match:
            if not in_error and line.lower().startswith("traceback"):
                errors += 1                     # a crash report with no ERROR line before it
                example = example or line
            continue
        level, _logger, message = match.groups()
        low = message.lower()
        in_error = level in ("ERROR", "CRITICAL")
        if in_error:
            errors += 1
            example = message or line
        elif level == "WARNING":
            if any(word in low for word in LOG_NOISE):
                continue
            if any(word in low for word in LIVE_OFF_WORDS):
                live_off = message
                continue
            lag = LAG_LINE.search(low)
            if lag:
                lags += 1
                try:
                    lag_worst = max(lag_worst, float(lag.group(1).rstrip(".")))
                except ValueError:
                    pass
                continue
            warnings += 1
            warn_example = message

    # Errors: one message per look at most, and at most one an hour while they keep coming.
    if errors:
        mem["err_count"] = int(util.num(mem.get("err_count")) or 0) + errors
        mem["err_example"] = _q(example, 200)
    waiting = int(util.num(mem.get("err_count")) or 0)
    gap = _n(cfg, "log_error_repeat_s", 3600)
    last = util.num(mem.get("err_posted"))
    if waiting and (last is None or ctx.now - last >= gap or ctx.now < last):
        said = mem.get("err_example") or ""
        ctx.event(f"meowth.log_errors.{int(ctx.now)}", NAME, "warning",
                  "Meowth logged an error" if waiting == 1 else f"Meowth logged {waiting} errors",
                  f"Its log normally has none. The latest says: \"{said}\". Meowth keeps running after most errors, "
                  "but a step of its work failed. Open the Meowth app, and tell Claude if it happens again.",
                  ctx.rel(path))
        mem["err_posted"] = ctx.now
        mem["err_count"] = 0
        mem.pop("err_example", None)

    if live_off is not None:
        ctx.event(f"meowth.log_live_off.{int(ctx.now)}", NAME, "info", "Meowth logged that live trading is not active",
                  f"Its log says: \"{_q(live_off, 200)}\". It places no real orders while this is so.", ctx.rel(path))

    lag_hour = ctx.rate("meowth.log_lag", lags, 3600)
    if lag_hour >= _n(cfg, "log_warnings_per_hour", 5):
        worst = mem["lag_worst"] = max(lag_worst, util.num(mem.get("lag_worst")) or 0.0)
        ctx.flag("meowth.lagging", NAME, "info", "Meowth's link to Discord has been slow",
                 f"{lag_hour} times in the last hour Discord's answer took more than 10 seconds to arrive (the worst: "
                 f"{worst:.0f} seconds). That happens when the PC is very busy or the internet is slow; it is not a "
                 "fault in Meowth, and its trading does not go through Discord. Its messages and buttons in Discord "
                 "may have been slow to react. If nothing heavy was running on the PC, tell Claude.",
                 ctx.rel(path))
    elif lags:
        mem["lag_worst"] = max(lag_worst, util.num(mem.get("lag_worst")) or 0.0)    # kept for when the limit is reached
    elif not lag_hour:
        mem.pop("lag_worst", None)

    if warnings:
        mem["warn_example"] = _q(warn_example, 200)
    per_hour = ctx.rate("meowth.log_warnings", warnings, 3600)
    limit = _n(cfg, "log_warnings_per_hour", 5)
    if per_hour >= limit:
        ctx.flag("meowth.log_warnings", NAME, "warning", "Meowth is logging a lot of warnings",
                 f"{per_hour} warnings in the last hour; it normally logs one every few days. "
                 f"The latest says: \"{mem.get('warn_example') or ''}\". Open the Meowth app to see if it is working normally.",
                 ctx.rel(path))


def _watchdog(ctx, home, mem) -> None:
    """Meowth's own watchdog writes a line only when it found Meowth stuck or had to start it."""
    path = home / "logs" / "watchdog.log"
    size = util.size(path)
    size = -1 if size is None else int(size)
    old = mem.get("wd_size")
    mem["wd_size"] = size
    if not isinstance(old, int) or isinstance(old, bool):
        return                                   # first look: remember only
    if size <= old or size <= 0:
        return                                   # unchanged, gone, or trimmed
    start = max(0, old)
    try:
        with open(path, "rb") as handle:
            handle.seek(max(start, size - 20000))
            chunk = handle.read(20000)
    except OSError:
        chunk = b""
    lines = [ln.strip() for ln in chunk.decode("utf-8", errors="replace").splitlines() if ln.strip()]
    said = f" The latest line says: \"{_q(lines[-1], 200)}\"." if lines else ""
    ctx.event(f"meowth.watchdog.{size}.{int(ctx.now)}", NAME, "warning",
              "Meowth's watchdog found a problem" if old >= 0 else "Meowth's watchdog found a problem for the first time",
              "Meowth has its own small watchdog that only writes when Meowth looked stuck or was not running and had to be "
              f"started again.{said} Open the Meowth app to check it is running now.",
              ctx.rel(path))


# ---------------------------------------------------------------- the check

def run(ctx) -> None:
    home = fleetmap.home(ctx.root, NAME)
    if not home.is_dir():
        return                                   # heartbeat.py says so when the folder is gone
    mem = ctx.mem("meowth")
    running, version = _running(ctx)

    _part(ctx, "markers", _markers, home, mem)
    settings = _part(ctx, "settings", _settings, home, mem)
    if not util.is_dict(settings):
        settings = {}
    doctor_ok = _part(ctx, "doctor", _doctor, home, settings, running, version)
    _part(ctx, "quotes", _quotes, home, mem, settings, running, doctor_ok is not False)
    _part(ctx, "chat", _chat, home)
    books = _part(ctx, "books", _books, home, mem, settings)
    waiting = _part(ctx, "approvals", _approvals, home, mem, settings)
    _part(ctx, "log", _log, home, mem)
    _part(ctx, "watchdog", _watchdog, home, mem)

    # A short phrase for the daily summary.
    info = ctx.agents.get(NAME) if isinstance(ctx.agents, dict) else None
    if util.is_dict(info) and info.get("state") == "ok":
        mode = settings.get("mode")
        live = mode == "live" and (home / "LIVE_OK").exists() and doctor_ok is not False
        words = ["running", "real-money trading on" if live else
                 ("practice mode" if mode and mode != "live" else "real-money trading off")]
        if (home / "HALT").exists():
            words.append("halted")
        elif (home / "NEEDS_ATTENTION").exists():
            words.append("needs attention, not buying")
        elif (home / "STOP").exists():
            words.append("no new buys (your switch)")
        if util.is_dict(books):
            n = books.get("orders_today", 0)
            words.append("no orders today" if not n else (f"{n} order today" if n == 1 else f"{n} orders today"))
            if books.get("stuck"):
                words.append("an order not finishing")
        if waiting:
            words.append("waiting for your yes/no")
        info["words"] = ", ".join(words)
