"""Zapp: the crypto trader. Real money, so this is the check that matters most.

Everything here is read from files Zapp writes for its own desktop app and
journal. Nothing is ever written, moved or sent to Zapp.

What is watched, in the order Zapp can fail:
  1. the supervisor (the small program that keeps Zapp alive): gone silent,
     gave up, waiting for the owner, or restarting over and over;
  2. the trading loop: status.json not rewritten, or cycle errors piling up;
  3. Zapp's own brakes: the halt file, a halt reason, the owner's switches;
  4. the positions: a coin held with no stop order on the exchange;
  5. the limits: money in use above the budget, buys per day, order size;
  6. the trade journal, the log and the error files: what is new since the last look;
  7. the settings files: only whether they changed (never what is in them).

When Zapp is stopped, or its supervisor is not running, only that one fact is
reported: the "has not been written lately" family stays silent.

Whether health.json is fresh, and the version in use, is heartbeat.py's job.
The ``account`` field of status.json is never read.
"""

from __future__ import annotations

import csv
import json
import re

from smith import fleetmap, util

NAME = "Zapp"
HOUR = 3600.0
ACTIVE_STATES = ("starting", "running", "restarting", "waiting")
CLEAN_EXITS = (0, 5)                  # 0 = stopped on request, 5 = restart on request
TRADE_COLUMNS = 11                    # time_utc,mode,event,symbol,qty,price,usd,pnl_usd,pnl_pct,reason,order_id
TRADE_MAX_AGE_S = 3 * 86400.0         # a journal row older than this is history, never news
SEED_MAX_BYTES = 2_000_000
SYMBOL = re.compile(r"^[A-Z0-9]{1,12}(?:-[A-Z]{2,5})?$")

HINT = "Type !status in #zapp, or open the Zapp app."

# Phrases in new log lines. (slug, level, needles, title, why). One alert per phrase per hour.
LOG_PHRASES = (
    ("nostop", "critical", ("NOT protected by an exchange stop",),
     "Zapp says a coin was left without a stop order",
     "Zapp wrote that a coin it holds has no stop order on Robinhood, so nothing sells it if the price falls. "
     "Open the Robinhood app and check the open orders for that coin."),
    ("halted", "critical", ("AGENT HALTED",),
     "Zapp has halted itself: no new buys",
     "Zapp could not verify an order or a holding, so it stopped buying until you have looked. "
     "Check the Robinhood app, then follow what Zapp says in #zapp."),
    ("failing", "critical", ("repeatedly failing",),
     "Zapp says it is repeatedly failing",
     "Its trading checks keep failing, so it is not checking whether to sell. The stop orders already on Robinhood still stand. "
     + HINT),
    ("preflight", "critical", ("LIVE PREFLIGHT FAILED",),
     "Zapp could not start trading",
     "Its start-up safety check failed, so Zapp is not trading or watching its coins. Open the Zapp app to see what it needs."),
    ("keys", "critical", ("-> 401", "Signature is invalid", "credential is not active"),
     "Robinhood is rejecting Zapp's keys",
     "Robinhood refused Zapp's sign-in, so Zapp cannot see prices or place orders. The stop orders already on Robinhood still stand. "
     "Open the Zapp app and run its keys check."),
    ("discord", "warning", ("Discord commands turned OFF",),
     "Zapp has stopped listening to Discord commands",
     "Zapp says trading is unaffected, but !status, !pause and !stop will not reach it. Use the Zapp app instead, and tell Claude."),
    ("ratelimit", "warning", ("-> 429", "Too Many Requests"),
     "Robinhood told Zapp it is asking too often",
     "This has never happened before. If it keeps up, Zapp may miss prices. Tell Claude."),
    ("journal", "warning", ("Could not write trade journal",),
     "Zapp could not write to its trade journal",
     "A trade may be missing from Zapp's records (and from what I can see). Tell Claude."),
    ("cycle", "info", ("Cycle error (",),
     "Zapp had a failed trading check",
     "One of its checks stopped with an error. A single one is normally a network blip."),
)


# ---------------------------------------------------------------- small helpers
def _n(section, key: str, default: float) -> float:
    """A positive number from the settings, or the default if the setting is rubbish."""
    value = util.num(section.get(key)) if util.is_dict(section) else None
    return value if value is not None and value > 0 else float(default)


def _fnum(text) -> float | None:
    """A number out of a CSV cell (text), or None."""
    if isinstance(text, (int, float)):
        return util.num(text)
    if not isinstance(text, str) or not text.strip():
        return None
    try:
        return util.num(float(text.strip()))
    except ValueError:
        return None


def _state_word(value) -> str:
    return value.strip().lower() if isinstance(value, str) else ""


def _coin(value) -> str | None:
    """A coin symbol that is safe to show, or None."""
    if not isinstance(value, str):
        return None
    text = value.strip().upper()
    return text if SYMBOL.match(text) else None


def _short_coin(symbol: str) -> str:
    return symbol.split("-")[0]


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def _last_line(path, max_bytes: int = 4096) -> str:
    """The last non-empty line of a text file (read-only)."""
    size = util.size(path)
    if not size:
        return ""
    try:
        with open(path, "rb") as handle:
            handle.seek(max(0, size - max_bytes))
            chunk = handle.read(max_bytes)
    except OSError:
        return ""
    for line in reversed(chunk.decode("utf-8", errors="replace").splitlines()):
        if line.strip():
            return line.strip()
    return ""


def _parse_row(line: str):
    """One journal line -> dict, or None for the header, a blank or a damaged row."""
    try:
        rows = list(csv.reader([line]))
    except (csv.Error, TypeError):
        return None
    if not rows or len(rows[0]) != TRADE_COLUMNS:
        return None
    row = [str(cell).strip() for cell in rows[0]]
    if row[0].lower() == "time_utc":
        return None
    # row[10] is the order id: it is deliberately never kept.
    return {"ts": util.parse_iso(row[0]), "mode": row[1].lower(), "event": row[2].upper(), "symbol": _coin(row[3]),
            "usd": _fnum(row[6]), "pnl_usd": _fnum(row[7]), "pnl_pct": _fnum(row[8])}


def _is_buy(row) -> bool:
    return bool(row) and row["event"] == "BUY" and row["mode"] == "live" and row["usd"] is not None and row["usd"] > 0


def _is_close(row) -> bool:
    return bool(row) and row["event"] in ("SELL", "SELL_MANAGED") and row["mode"] == "live" and row["pnl_usd"] is not None


def _limits(coin_settings) -> dict:
    limits = coin_settings.get("limits") if util.is_dict(coin_settings) else None
    return limits if util.is_dict(limits) else {}


# ---------------------------------------------------------------- 1. supervisor
def _supervisor(ctx, home, cfg, mem) -> dict:
    """Reports on the supervisor and returns what the other parts need to know.

    ``phase`` is one of: unknown, stopped, down, failed, needs_confirmation, restarting, running.
    Only "running" (and "unknown", when the file is simply not there) lets the
    status-based checks speak.
    """
    path = home / "data" / "supervisor.json"
    where = ctx.rel(path)
    sup = util.read_json(path)
    out = {"phase": "unknown", "mode": None, "where": where}
    if sup is None:
        return out
    if not util.is_dict(sup):
        ctx.flag("zapp.supervisor.unreadable", NAME, "warning", "I cannot read Zapp's supervisor file",
                 "The small file that says whether Zapp is running will not open as it should. "
                 "If this stays I cannot tell whether Zapp is alive. " + HINT, where, confirm=3)
        return out

    state = _state_word(sup.get("state"))
    mode = _state_word(sup.get("mode"))
    out["mode"] = mode if mode in ("live", "paper") else None
    beat = util.num(sup.get("heartbeat"))
    if beat is None:
        beat = util.mtime(path)
    age = None if beat is None else max(0.0, ctx.now - beat)
    message = util.quote_line(sup.get("message") or "", 200) if isinstance(sup.get("message"), str) else ""

    if state == "stopped":
        out["phase"] = "stopped"          # heartbeat.py says "stopped on purpose"; nothing more to add
        mem.pop("restart_since", None)
        return out

    _crashes(ctx, sup, cfg, mem, where)

    if state in ACTIVE_STATES and age is not None and age > _n(cfg, "supervisor_stale_s", 180):
        out["phase"] = "down"
        info = ctx.agents.get(NAME) if util.is_dict(ctx.agents) else None
        if util.is_dict(info) and info.get("state") == "stopped":
            out["phase"] = "stopped"      # heartbeat.py found a stop request: a deliberate stop, already noted there
            return out
        money =" It trades real money and is not watching its coins while it is down." if mode != "paper" else ""
        ctx.flag("zapp.down", NAME, "critical", "Zapp is not running",
                 f"The program that keeps Zapp alive last reported {util.age_words(age)} ago (it normally reports every few seconds), "
                 f"and it did not say it was stopping.{money} The stop orders already on Robinhood still stand. "
                 "After a PC restart Zapp stays off until you start it: open the Zapp app.",
                 where, confirm=2, stale=True)
        return out

    if state == "failed":
        out["phase"] = "failed"
        said = f' Zapp says: "{message}".' if message else ""
        ctx.flag("zapp.failed", NAME, "critical", "Zapp has given up and is not trading",
                 f"Zapp could not start, or crashed too often, and its supervisor has stopped trying.{said} "
                 "It is not watching its coins. The stop orders already on Robinhood still stand. Open the Zapp app.",
                 where)
        return out
    if state == "needs_confirmation":
        out["phase"] = "needs_confirmation"
        ctx.flag("zapp.needs_confirmation", NAME, "critical", "Zapp is waiting for you before it will trade",
                 "Its limits, account or strategy changed since you last confirmed real-money trading, so it has stopped and is waiting. "
                 "It is not watching its coins. The stop orders already on Robinhood still stand. Open the Zapp app and confirm.",
                 where)
        return out

    if state in ("waiting", "restarting"):
        out["phase"] = "restarting"
        since = util.num(mem.get("restart_since"))
        if since is None or since > ctx.now:
            since = mem["restart_since"] = ctx.now
        lasted = ctx.now - since
        if lasted >= _n(cfg, "restart_stuck_s", 180):
            said = f' Zapp says: "{message}".' if message else ""
            ctx.flag("zapp.restarting", NAME, "warning", "Zapp keeps trying to restart",
                     f"Zapp has been between restarts for {util.age_words(lasted)}; a normal restart takes seconds.{said} "
                     "It is not watching its coins while this lasts. " + HINT, where, confirm=2)
        return out
    mem.pop("restart_since", None)

    if state in ("running", "starting"):
        out["phase"] = "running" if state == "running" else "restarting"
        _fallback(ctx, sup, home, where)
    return out


def _crashes(ctx, sup: dict, cfg, mem, where: str) -> None:
    """Restart count rising after a crash (not after a stop or a restart that was asked for)."""
    restarts = sup.get("restarts")
    since = util.num(sup.get("since"))
    add = 0
    if isinstance(restarts, int) and not isinstance(restarts, bool) and restarts >= 0:
        last = mem.get("restarts")
        same_run = since is not None and mem.get("since") == since
        if same_run and isinstance(last, int) and restarts > last:
            exit_code = sup.get("last_exit")
            if exit_code is not None and exit_code not in CLEAN_EXITS:
                add = min(restarts - last, 50)
        mem["restarts"] = restarts
        mem["since"] = since
    seen = ctx.rate("zapp.crashes", add, HOUR)
    if seen <= 0:
        return
    level = "critical" if seen >= _n(cfg, "crash_restarts_critical", 3) else "warning"
    ctx.flag("zapp.crashes", NAME, level, f"Zapp crashed and was restarted {_plural(seen, 'time')} in the last hour",
             "Normally this number is 0. Each crash leaves a short gap in which Zapp is not watching its coins, "
             "and after too many it gives up. " + HINT + " Tell Claude.", where)


def _fallback(ctx, sup: dict, home, where: str) -> None:
    code_root = sup.get("code_root")
    current = fleetmap.read_current(ctx.root, NAME)
    if not isinstance(code_root, str) or not code_root.strip() or not current:
        return

    def norm(text: str) -> str:
        return text.strip().strip('"').replace("/", "\\").rstrip("\\").lower()

    if norm(code_root) != norm(current) and (":" in current or current.startswith(("\\", "/"))):
        ctx.flag("zapp.fallback", NAME, "warning", "Zapp is running older code than the version switched on",
                 f"Zapp is switched to {util.quote_line(current.replace(chr(92), '/').rstrip('/').split('/')[-1], 60)} but is running from "
                 f"{util.quote_line(code_root.replace(chr(92), '/').rstrip('/').split('/')[-1], 60)}. "
                 "Zapp does this by itself when a new version fails at start. Tell Claude.",
                 where, confirm=3)


# ---------------------------------------------------------------- 2-5. status.json
def _status(ctx, home, cfg, mem, sup: dict, limits: dict) -> dict | None:
    """The loop, the brakes, the positions and the budget. Returns status when it is fresh enough to trust."""
    path = home / "data" / "status.json"
    where = ctx.rel(path)
    status = util.read_json(path)
    running = sup["phase"] == "running"
    stale_after = _n(cfg, "loop_stale_s", 420)

    if status is not None and not util.is_dict(status):
        if running:
            ctx.flag("zapp.status.unreadable", NAME, "warning", "I cannot read Zapp's status file",
                     "The file Zapp rewrites after every check will not open as it should. "
                     "If this stays I cannot see its positions or limits. " + HINT, where, confirm=3)
        return None
    if status is None:
        if running:
            ctx.flag("zapp.loop", NAME, "critical", "Zapp is running but has stopped checking the market",
                     "Its supervisor says it is running, but the file Zapp rewrites after every check (about every 45 seconds) is not there. "
                     "It may not be watching its coins. The stop orders already on Robinhood still stand. " + HINT,
                     where, confirm=3, stale=True)
        return None

    written = util.num(status.get("time"))
    if written is None:
        written = util.mtime(path)
    age = None if written is None else max(0.0, ctx.now - written)
    fresh = age is not None and age <= stale_after

    if sup["phase"] == "unknown":
        # No supervisor file to lean on: trust status.json only while it is being rewritten.
        if not fresh or status.get("running") is not True:
            return None
    elif not running:
        return None

    last_cycle = util.num(status.get("last_cycle"))
    cycle_age = None if last_cycle is None else max(0.0, ctx.now - last_cycle)
    if running and not fresh:
        ctx.flag("zapp.loop", NAME, "critical", "Zapp is running but has stopped checking the market",
                 f"Zapp last finished a check {util.age_words(age)} ago; it normally does one about every 45 seconds. "
                 "The program is alive but looks stuck, so it is not deciding when to sell. "
                 "The stop orders already on Robinhood still stand. " + HINT,
                 where, confirm=2, stale=True)
        return None
    if cycle_age is not None and cycle_age > stale_after:
        ctx.flag("zapp.loop", NAME, "critical", "Zapp's market checks keep failing",
                 f"Zapp is running, but its last check that worked was {util.age_words(cycle_age)} ago (normally under a minute). "
                 "It is not deciding when to sell. The stop orders already on Robinhood still stand. " + HINT,
                 where, confirm=2, stale=True)

    if status.get("running") is False and running:
        ctx.flag("zapp.shutdown", NAME, "warning", "Zapp says it has shut down, but its supervisor says it is running",
                 "The two files disagree, which normally lasts only a few seconds during a restart. " + HINT,
                 where, confirm=3)

    errors = status.get("errors")
    errors = errors if isinstance(errors, int) and not isinstance(errors, bool) else 0
    err_critical = _n(cfg, "errors_critical", 5)
    if errors >= err_critical:
        mem["errors_critical"] = True
        ctx.flag("zapp.errors", NAME, "critical", f"Zapp's last {errors} market checks all failed",
                 "Normally this number is 0. While its checks fail Zapp is not deciding when to sell, and it now waits up to 5 minutes between tries. "
                 "The stop orders already on Robinhood still stand. " + HINT, where)
    elif errors >= _n(cfg, "errors_warn", 3):
        ctx.flag("zapp.errors", NAME, "warning", f"Zapp's last {errors} market checks all failed",
                 f"Normally this number is 0. It is often a short network or Robinhood problem. At {int(err_critical)} in a row Zapp itself raises the alarm. "
                 + HINT, where)

    live = _state_word(status.get("mode")) == "live"
    _brakes(ctx, home, status, mem, where)
    _positions(ctx, cfg, mem, status, written, live, where)
    _budget(ctx, cfg, status, where)
    _day_buys(ctx, cfg, status, limits, where)
    return status


def _brakes(ctx, home, status: dict, mem, where: str) -> None:
    """Zapp's halt reason and the marker files. Each fact gets one finding."""
    halt = status.get("halt") if isinstance(status.get("halt"), str) else ""
    low = halt.lower()
    halt_file = home / "AGENT_HALTED.txt"
    file_there = util.exists(halt_file)
    if file_there or "halt file" in low or "manual review" in low:
        mem["halted"] = True
        said = mem.get("halt_line") or ""
        said = f' Zapp says: "{said}".' if said else ""
        if "manual review" in low and not file_there:
            said = f' Zapp says: "{util.quote_line(halt, 160)}".'
        ctx.flag("zapp.halted", NAME, "critical", "Zapp has halted itself: no new buys",
                 f"Zapp could not verify an order or a holding, so it stopped buying until you have looked.{said} "
                 "Check the Robinhood app, then follow what Zapp says in #zapp. Zapp stays halted until you clear it yourself.",
                 ctx.rel(halt_file) if file_there else where)
    elif halt and "kill switch" not in low and "paused" not in low:
        ctx.flag("zapp.halt", NAME, "warning", "Zapp has stopped buying for now",
                 f'Its own safety rule stepped in. Zapp says: "{util.quote_line(halt, 160)}". '
                 "It still watches and sells what it holds. Nothing to do unless this surprises you: type !status in #zapp.",
                 where, confirm=2)


def _switches(ctx, home) -> list[str]:
    """Jake's own switches: only noted, never a fault."""
    notes = []
    kill = home / "KILL_SWITCH"
    if util.exists(kill):
        notes.append("kill switch on")
        ctx.flag("zapp.killswitch", NAME, "info", "Zapp's kill switch is on",
                 f"A file named KILL_SWITCH has been in Zapp's folder for {util.age_words(_age(ctx, kill))}. Zapp makes no new buys while it is there. "
                 "This is your own switch, so I only note it.", ctx.rel(kill))
    paused = home / "AGENT_PAUSED.txt"
    if util.exists(paused):
        notes.append("paused by you")
        ctx.flag("zapp.paused", NAME, "info", "Zapp is paused",
                 f"Zapp was paused {util.age_words(_age(ctx, paused))} ago (the !pause command). It makes no new buys until you send !resume in #zapp. "
                 "This is your own switch, so I only note it.", ctx.rel(paused))
    return notes


def _age(ctx, path) -> float | None:
    when = util.mtime(path)
    return None if when is None else max(0.0, ctx.now - when)


def _positions(ctx, cfg, mem, status: dict, written, live: bool, where: str) -> None:
    """A coin that is held ("open", not being sold) with no stop order on the exchange, look after look."""
    counts = mem.get("no_stop")
    if not util.is_dict(counts):
        counts = {}
    positions = status.get("positions")
    new_write = written is not None and mem.get("no_stop_time") != written
    bare: dict = {}
    if isinstance(positions, list) and live:
        for pos in positions:
            if not util.is_dict(pos):
                continue
            coin = _coin(pos.get("coin"))
            qty = util.num(pos.get("qty"))
            if coin is None or _state_word(pos.get("status")) != "open" or pos.get("on_rh") is not False:
                continue
            if pos.get("selling") is True or (qty is not None and qty <= 0):
                continue
            seen = counts.get(coin)
            seen = seen if isinstance(seen, int) and not isinstance(seen, bool) else 0
            bare[coin] = seen + 1 if new_write else max(seen, 1)
    mem["no_stop"] = bare
    if written is not None:
        mem["no_stop_time"] = written
    need = int(_n(cfg, "no_stop_ticks", 3))
    coins = sorted(c for c, n in bare.items() if n >= need)
    if coins:
        ctx.flag("zapp.nostop", NAME, "critical",
                 f"Zapp holds {', '.join(coins[:6])} with no stop order on Robinhood",
                 f"For {need} looks in a row Zapp's own status shows {_plural(len(coins), 'coin')} it holds without a stop order on the exchange. "
                 "Normally every coin has one. If the price falls and Zapp is not running, nothing sells it. "
                 "Open the Robinhood app and check the open orders, and type !positions in #zapp.", where)


def _budget(ctx, cfg, status: dict, where: str) -> None:
    budget = util.num(status.get("budget"))
    if budget is None or budget <= 0:
        return
    slack = max(budget * _n(cfg, "budget_tolerance_pct", 2.0) / 100.0, _n(cfg, "budget_tolerance_usd", 5.0))
    exposure = util.num(status.get("exposure"))
    if exposure is not None and exposure > budget + slack:
        ctx.flag("zapp.exposure", NAME, "warning", "Zapp has more money in coins than its budget allows",
                 f"Zapp's coins are worth {util.money(exposure)}; the budget you set is {util.money(budget)}. "
                 "A price rise can cause this on its own, but Zapp should not be buying above it. Type !status in #zapp.",
                 where, confirm=2)
    budget_now = util.num(status.get("budget_now"))
    if budget_now is not None and budget_now > budget + slack:
        ctx.flag("zapp.budget", NAME, "warning", "Zapp is working with a bigger budget than the one you set",
                 f"Zapp's working budget is {util.money(budget_now)}; the ceiling you set is {util.money(budget)}. "
                 "The working budget should never be above the ceiling. Tell Claude.", where, confirm=2)


def _day_buys(ctx, cfg, status: dict, limits: dict, where: str) -> None:
    buys = status.get("day_buys")
    if not isinstance(buys, int) or isinstance(buys, bool):
        return
    cap = util.num(status.get("max_buys"))
    if cap is None or cap <= 0:
        cap = util.num(limits.get("max_buys_per_day"))
    warn_at = _n(cfg, "buys_per_day_warn", 20)
    if cap is not None and cap > 0:
        warn_at = min(warn_at, cap)
        if buys > cap:
            ctx.flag("zapp.buys", NAME, "critical", f"Zapp has made {buys} buys today, above its limit of {int(cap)}",
                     "Zapp should never go past the daily number of buys you set. Type !pause in #zapp if you want it to stop buying, and tell Claude.",
                     where, confirm=2)
            return
    if buys >= warn_at:
        of = f" (your limit is {int(cap)})" if cap else ""
        ctx.flag("zapp.buys", NAME, "warning", f"Zapp has made {buys} buys today",
                 f"That is a busy day{of}; most days it makes none or a few. Zapp stops by itself at the limit. "
                 "Type !positions in #zapp to see what it bought.", where, confirm=2)


# ---------------------------------------------------------------- mode, last fatal
def _mode(ctx, status, sup: dict, where: str) -> None:
    mode = _state_word(status.get("mode")) if util.is_dict(status) else ""
    if mode not in ("live", "paper"):
        mode = sup.get("mode") or ""
    if mode not in ("live", "paper"):
        return
    changed, old = ctx.changed("zapp.mode", mode)
    if not changed:
        return
    if mode == "live":
        ctx.event(f"zapp.mode.live.{int(ctx.now)}", NAME, "warning", "Zapp was switched to real-money trading",
                  "Until now it was in practice mode. Nothing to do if you switched it yourself. If you did not, open the Zapp app.",
                  where)
    else:
        ctx.event(f"zapp.mode.paper.{int(ctx.now)}", NAME, "info", "Zapp was switched from real money to practice mode",
                  "Nothing to do if you switched it yourself.", where)


def _last_fatal(ctx, home, mem) -> bool:
    """A new start-up failure record. Returns True if one was reported this look."""
    path = home / "data" / "last_fatal.json"
    data = util.read_json(path)
    when = util.num(data.get("time")) if util.is_dict(data) else None
    if when is None:
        when = util.mtime(path)
    first = "fatal_known" not in mem
    known = util.num(mem.get("fatal_time"))
    mem["fatal_known"] = True
    if when is None:
        return False
    if known is not None and when <= known:
        return False
    mem["fatal_time"] = when
    if first or ctx.first_run:
        return False                       # an old record: history, not news
    said = ""
    if util.is_dict(data) and isinstance(data.get("message"), str):
        said = f' Zapp says: "{util.quote_line(data["message"], 200)}".'
    ctx.event(f"zapp.fatal.{int(when)}", NAME, "critical", "Zapp could not start trading",
              f"Zapp wrote a new start-up failure {util.age_words(max(0.0, ctx.now - when))} ago.{said} "
              "It is not trading or watching its coins until this is fixed. Open the Zapp app.", ctx.rel(path))
    return True


# ---------------------------------------------------------------- 6. the trade journal
def _seed_trades(ctx, path, cfg) -> None:
    """Learn what normal order sizes and losses look like from the journal as it is today. Judges nothing."""
    size = util.size(path)
    if size is None:
        return
    try:
        with open(path, "rb") as handle:
            handle.seek(max(0, size - SEED_MAX_BYTES))
            text = handle.read(SEED_MAX_BYTES).decode("utf-8", errors="replace")
    except OSError:
        return
    buys, closes = [], []
    for line in text.splitlines():
        row = _parse_row(line)
        if _is_buy(row):
            buys.append(row["usd"])
        elif _is_close(row):
            closes.append(row["pnl_usd"])
    ctx.series("zapp.buy_usd", buys[-60:], seed=True)
    ctx.series("zapp.close_pnl", closes[-60:], seed=True)


def _trades(ctx, home, cfg, mem, limits: dict) -> None:
    path = home / "trades_live.csv"
    where = ctx.rel(path)
    tag = "zapp.trades"
    size = util.size(path)
    if size is None:
        return
    offsets = ctx.state.get("offsets") if util.is_dict(ctx.state.get("offsets")) else {}
    before = offsets.get(tag)
    if not mem.get("trades_seeded"):
        mem["trades_seeded"] = True
        if before is None:
            _seed_trades(ctx, path, cfg)
    lines = ctx.new_lines(tag, path)
    if isinstance(before, (int, float)) and size < before:
        # The journal only ever grows. Smaller means it was replaced: say so once, and do not replay it as news.
        ctx.event(f"zapp.trades.shrunk.{size}.{int(before)}", NAME, "warning", "Zapp's trade journal got smaller",
                  "The journal of real trades only ever grows, so a smaller file means it was replaced or cut. "
                  "If you or Claude did not do that, tell Claude.", where)
        lines = []

    max_order = util.num(limits.get("max_order_usd"))
    order_slack = 1.0 + _n(cfg, "order_tolerance_pct", 2.0) / 100.0
    buy_floor = _n(cfg, "buy_floor_usd", 10.0)
    loss_floor = _n(cfg, "loss_floor_usd", 3.0)
    recent = mem.get("recent_buys")
    if not util.is_dict(recent):
        recent = {}

    for line in lines:
        row = _parse_row(line)
        if row is None or row["mode"] != "live":
            continue
        ts = row["ts"]
        fresh = ts is not None and ctx.now - ts <= TRADE_MAX_AGE_S
        symbol = row["symbol"]
        coin = _short_coin(symbol) if symbol else "a coin"
        mark = util.sha(f"{ts}|{row['event']}|{symbol}|{row['usd']}|{row['pnl_usd']}")
        if _is_buy(row):
            usd = row["usd"]
            hits = ctx.series("zapp.buy_usd", [usd], floor_abs=buy_floor, floor_rel=0.5, side="high")
            if not fresh:
                continue
            if symbol:
                ctx.rate(f"zapp.buys.{symbol}", 1, HOUR)
                recent[symbol] = ctx.now
            if max_order is not None and max_order > 0 and usd > max_order * order_slack:
                ctx.event(f"zapp.buy.over.{mark}", NAME, "critical",
                          f"Zapp bought {util.money(usd)} of {coin} in one order, above your limit",
                          f"Your limit for one order is {util.money(max_order)}. Zapp should never go above it. "
                          "Check the order in the Robinhood app. Type !pause in #zapp if you want it to stop buying, and tell Claude.",
                          where)
            elif hits:
                usual = hits[0]["median"]
                ctx.event(f"zapp.buy.big.{mark}", NAME, "warning",
                          f"Zapp made an unusually large buy: {util.money(usd)} of {coin}",
                          f"Its recent buys were around {util.money(usual)} each. "
                          + (f"This is still inside your limit of {util.money(max_order)} for one order. " if max_order else "")
                          + "Type !positions in #zapp to see it.", where)
        elif _is_close(row):
            pnl = row["pnl_usd"]
            hits = ctx.series("zapp.close_pnl", [pnl], floor_abs=loss_floor, side="low")
            if fresh and hits and pnl < 0:
                usual = hits[0]["median"]
                ctx.event(f"zapp.loss.{mark}", NAME, "warning",
                          f"Zapp closed {coin} with an unusually large loss: {util.money(pnl)}",
                          f"Its recent closes were around {util.money(usual)} each. The trade is finished; nothing to undo. "
                          "Type !report in #zapp to see how the day stands.", where)
        elif fresh and row["event"] in ("DRAWDOWN_HALT", "STREAK_PAUSE"):
            what = "a run of losses" if row["event"] == "STREAK_PAUSE" else "falling too far from its best result"
            ctx.event(f"zapp.brake.{mark}", NAME, "info", "Zapp paused its own buying",
                      f"Zapp's own safety rule stopped new buys after {what}. It still watches and sells what it holds.", where)

    limit = _n(cfg, "same_coin_buys_per_hour", 4)
    for symbol in list(recent):
        seen = util.num(recent.get(symbol))
        if _coin(symbol) is None or seen is None or ctx.now - seen > HOUR:
            del recent[symbol]
            continue
        count = ctx.rate(f"zapp.buys.{symbol}", 0, HOUR)
        if count > limit:
            ctx.flag(f"zapp.samecoin.{symbol}", NAME, "warning",
                     f"Zapp bought {_short_coin(symbol)} {count} times in the last hour",
                     f"More than {int(limit)} buys of one coin in an hour is unusual; outside two burst days the most seen was 2. "
                     "Repeat buys are a Zapp feature, but this many can pile money into one coin. Type !positions in #zapp.", where)
    mem["recent_buys"] = recent


# ---------------------------------------------------------------- 6. the log and the error files
def _is_benign_cancel(line: str) -> bool:
    """The 400-then-404 pair Robinhood answers when Zapp replaces a stop order: noisy, harmless."""
    return "/cancel/" in line and ("-> 400" in line or "-> 404" in line)


def _log(ctx, home, cfg, mem) -> dict:
    """Scans new log lines. Returns {slug: (count, last line)} so the caller can drop what a flag already says."""
    path = home / "agent_log.txt"
    found: dict = {}
    errors = 0
    for line in ctx.new_lines("zapp.log", path):
        if "[ERROR]" in line and not _is_benign_cancel(line):
            errors += 1
        for slug, _level, needles, _title, _why in LOG_PHRASES:
            if any(needle in line for needle in needles):
                count = found[slug][0] + 1 if slug in found else 1
                found[slug] = (count, line)
                break
    per_hour = ctx.rate("zapp.log_errors", errors, HOUR)
    limit = _n(cfg, "log_errors_per_hour", 10)
    if per_hour > limit:
        ctx.flag("zapp.log.errors", NAME, "warning", f"Zapp logged {per_hour} errors in the last hour",
                 f"Most days it logs none, and more than {int(limit)} in an hour is unusual. "
                 "Something it depends on (Robinhood, the network, Discord) may be in trouble. " + HINT, ctx.rel(path))
    if "halted" in found:
        # "... AGENT HALTED: no new buys: <reason> | Check the Robinhood app ..." -> keep the reason for the halt flag
        text = found["halted"][1].split("AGENT HALTED", 1)[-1].split("|", 1)[0].strip(" :")
        mem["halt_line"] = util.quote_line(text, 180)
    return found


def _log_events(ctx, home, found: dict, skip: set) -> None:
    where = ctx.rel(home / "agent_log.txt")
    hour = int(ctx.now // HOUR)
    for slug, level, _needles, title, why in LOG_PHRASES:
        if slug not in found or slug in skip:
            continue
        count, line = found[slug]
        # Drop the log's own clock and level so the quote reads as a sentence.
        text = re.sub(r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d(?:,\d+)?\s*(?:\[[A-Z]+\]\s*)?(?:\[ALERT\]\s*)?", "", line)
        more = f" (and {count - 1} more like it)" if count > 1 else ""
        ctx.event(f"zapp.log.{slug}.{hour}", NAME, level, title,
                  f'{why} The log says: "{util.quote_line(text, 180)}"{more}.', where)


def _error_files(ctx, home, mem) -> None:
    """Two files that are normally empty. Anything new in them is a crash trace."""
    sizes = mem.get("sizes")
    first = not util.is_dict(sizes)
    if first:
        sizes = {}
    hour = int(ctx.now // HOUR)
    for name, who in (("agent_errors.txt", "Zapp"), ("supervisor_console.txt", "Zapp's supervisor")):
        path = home / "data" / name
        size = util.size(path) or 0
        known = sizes.get(name)
        known = known if isinstance(known, int) and not isinstance(known, bool) else (size if first else 0)
        sizes[name] = size
        if first or ctx.first_run or size <= known:
            continue
        last = util.quote_line(_last_line(path), 180)
        said = f' The last line is: "{last}".' if last else ""
        ctx.event(f"zapp.errfile.{name}.{hour}", NAME, "warning", f"{who} wrote to its crash file",
                  f"This file is normally empty and it grew from {known:,} to {size:,} bytes, which means {who} hit an error it did not expect.{said} "
                  + HINT + " Tell Claude.", ctx.rel(path))
    mem["sizes"] = sizes


# ---------------------------------------------------------------- quotes, settings
def _quotes(ctx, home, cfg, settings) -> None:
    if util.is_dict(settings) and settings.get("record_quotes") is False:
        return                              # the owner switched price recording off
    folder = home / "data" / "quotes"
    newest = None
    for day in (util.utc_day(ctx.now), util.utc_day(ctx.now - 86400)):
        when = util.mtime(folder / f"{day}.csv.gz")
        if when is not None and (newest is None or when > newest[0]):
            newest = (when, folder / f"{day}.csv.gz")
    if newest is None:
        return                              # never recorded here: nothing to compare with
    age = max(0.0, ctx.now - newest[0])
    if age > _n(cfg, "quotes_stale_s", 900):
        ctx.flag("zapp.quotes", NAME, "warning", "Zapp is running but has stopped recording prices",
                 f"Zapp saves the prices it sees after every check (about every 45 seconds). The last were saved {util.age_words(age)} ago. "
                 "It may not be getting prices from Robinhood. " + HINT,
                 ctx.rel(folder / f"{util.utc_day(ctx.now)}.csv.gz"), confirm=2, stale=True)


def _settings(ctx, home, mem):
    """Notices that a settings file changed. Only a fingerprint is kept: no value is ever shown.

    Returns (zapp_settings, coin_settings) as parsed for the other checks (or None).
    """
    parsed = []
    for fname, tag, title in (("zapp_settings.json", "zapp.settings", "Zapp's settings file was changed"),
                              ("coin_settings.json", "zapp.coinsettings", "Zapp's coins and limits file was changed")):
        path = home / fname
        raw = util.read_bytes(path)
        data = None
        if raw:
            try:
                data = json.loads(raw.decode("utf-8-sig", errors="replace"))
            except ValueError:
                data = None
        parsed.append(data if util.is_dict(data) else None)
        if not util.is_dict(data):
            continue                        # missing or half-written: look again next time
        mark = util.sha(raw)
        changed, _old = ctx.changed(tag, mark)
        if changed:
            ctx.event(f"{tag}.{mark}", NAME, "info", title,
                      "The app, an installer or you changed it. Nothing to do if that was expected.", ctx.rel(path))
    settings, coins = parsed

    # A safety limit going UP is worth a look. These three numbers are Jake's own limits, not secrets.
    limits = _limits(coins)
    if limits:
        known = mem.get("limits")
        first = not util.is_dict(known)
        known = {} if first else known
        for key, label, as_money in (("max_order_usd", "the most Zapp may spend on one order", True),
                                     ("max_agent_exposure_usd", "Zapp's total budget", True),
                                     ("max_buys_per_day", "the number of buys Zapp may make in a day", False)):
            value = util.num(limits.get(key))
            if value is None:
                continue
            old = util.num(known.get(key))
            known[key] = value
            if first or old is None or value <= old:
                continue
            was, now_ = (util.money(old), util.money(value)) if as_money else (f"{old:g}", f"{value:g}")
            ctx.event(f"zapp.limit.{key}.{util.sha(f'{old}>{value}')}.{int(ctx.now // HOUR)}", NAME, "warning",
                      "One of Zapp's safety limits was raised",
                      f"The limit for {label} went from {was} to {now_}. Nothing to do if you raised it yourself in the Zapp app. "
                      "If you did not, open the Zapp app and check your limits.", ctx.rel(home / "coin_settings.json"))
        mem["limits"] = known
    return settings, coins


# ---------------------------------------------------------------- words for the daily summary
def _words(ctx, sup: dict, status, switches: list[str], mem) -> None:
    info = ctx.agents.get(NAME) if util.is_dict(ctx.agents) else None
    if not util.is_dict(info):
        return
    phase = sup["phase"]
    if phase == "stopped" or info.get("state") == "stopped":
        return                              # heartbeat.py already says "stopped on purpose ..."
    if phase == "down":
        info["words"] = "not running"
        return
    if phase == "failed":
        info["words"] = "gave up starting, not trading"
        return
    if phase == "needs_confirmation":
        info["words"] = "waiting for you to confirm, not trading"
        return
    if phase == "restarting":
        info["words"] = "restarting"
        return
    if not util.is_dict(status) or info.get("state") != "ok":
        return
    mode = _state_word(status.get("mode"))
    words = "running with real money" if mode == "live" else ("running in practice mode" if mode == "paper" else "running")
    positions = status.get("positions")
    if isinstance(positions, list):
        held = len([p for p in positions if util.is_dict(p) and _state_word(p.get("status")) == "open"])
        words += f", {_plural(held, 'coin')} held" if held else ", no coins held"
    buys = status.get("day_buys")
    if isinstance(buys, int) and not isinstance(buys, bool) and buys > 0:
        words += f", {_plural(buys, 'buy')} today"
    if mem.get("halted"):
        words += ", HALTED (no new buys)"
    elif isinstance(status.get("halt"), str) and status.get("halt") and not switches:
        words += ", not buying (its own safety rule)"
    for note in switches:
        words += f", {note}"
    info["words"] = words


# ---------------------------------------------------------------- the check
def run(ctx) -> None:
    home = fleetmap.home(ctx.root, NAME)
    if not home.is_dir():
        return          # heartbeat.py reports a missing folder
    cfg = ctx.cfg.get("zapp", {}) if util.is_dict(ctx.cfg) else {}
    if not util.is_dict(cfg):
        cfg = {}
    mem = ctx.mem("zapp")
    mem.pop("halted", None)
    mem.pop("errors_critical", None)

    settings, coins = _settings(ctx, home, mem)
    limits = _limits(coins)

    found = _log(ctx, home, cfg, mem)                 # first, so a halt reason is known to the halt flag
    sup = _supervisor(ctx, home, cfg, mem)
    status = _status(ctx, home, cfg, mem, sup, limits)
    switches = _switches(ctx, home)

    if status is None and util.exists(home / "AGENT_HALTED.txt"):
        # Zapp is not running (or cannot be read), but the halt file is a present-tense fact worth one line.
        if sup["phase"] in ("unknown", "restarting"):
            mem["halted"] = True
            ctx.flag("zapp.halted", NAME, "critical", "Zapp has halted itself: no new buys",
                     "Zapp could not verify an order or a holding, so it stopped buying until you have looked. "
                     "Check the Robinhood app, then follow what Zapp says in #zapp. Zapp stays halted until you clear it yourself.",
                     ctx.rel(home / "AGENT_HALTED.txt"))
    if not mem.get("halted"):
        mem.pop("halt_line", None)

    _mode(ctx, status, sup, ctx.rel(home / "data" / "status.json"))
    fatal_now = _last_fatal(ctx, home, mem)
    _trades(ctx, home, cfg, mem, limits)
    _error_files(ctx, home, mem)
    if status is not None and sup["phase"] == "running":
        _quotes(ctx, home, cfg, settings)

    # One clear finding beats five: drop a log alert when a flag raised this look already says it.
    skip = set()
    if mem.get("halted"):
        skip.add("halted")
    if mem.get("errors_critical"):
        skip.add("failing")
    if fatal_now or sup["phase"] == "failed":
        skip.add("preflight")
    _log_events(ctx, home, found, skip)

    _words(ctx, sup, status, switches, mem)
