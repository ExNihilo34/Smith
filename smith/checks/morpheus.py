"""Morpheus: the practice-money options agent. Nothing here is ever above a warning.

Morpheus is not a running program: a Windows timer runs one check at the times
in C:\\AI Agent\\_schedules\\agent_schedule.toml ([Morpheus]; every 10 minutes when it
is not listed). Whether it is alive and on the right version is heartbeat.py's job.
This module watches two things:
  - new trouble in its log (a check that failed, or Robinhood asking for a new sign-in);
  - oddities in data\\state.json (a variant paused by its own safety rule, a
    rulebook value outside the allowed range, impossible cash).
A missing state.json is normal: it only appears after the first market day.
"""

from __future__ import annotations

import math

from smith import agent_schedule, fleetmap, plans, util

NAME = "Morpheus"
DEFAULT_HOLD_S = 1500.0

FAIL_WORDS = ("check failed", "traceback")
SIGNIN_WORDS = ("sign-in needed",)

# The allowed range of each rulebook value (from Morpheus's own evolve.BOUNDS).
BOUNDS = {
    "delta": (0.15, 0.45),
    "target_dte": (21, 56),
    "take_profit": (0.30, 0.90),
    "exit_dte": (7, 28),
    "stop_multiple": (2.0, 4.0),
}
EPS = 1e-6


def _n(section, key: str, default: float) -> float:
    value = util.num(section.get(key)) if util.is_dict(section) else None
    return value if value is not None and value > 0 else float(default)


def _check_words(plan) -> str:
    """'10-minute check' in words that fit the plan (1.1.2)."""
    if plan is None:
        return "10-minute check"
    minutes = plans.every_minutes(plan)
    if minutes and not plans.windowed(plan):
        return f"{minutes}-minute check"
    return f"check ({agent_schedule.describe(plan)})"


def _hold_s(cfg, plan) -> float:
    """How long trouble seen in the log counts as still going on (default 25 minutes, or 2.5 runs)."""
    default = DEFAULT_HOLD_S
    if plan is not None and plan.every_s:
        default = max(DEFAULT_HOLD_S, 2.5 * plan.every_s)
    return _n(cfg, "trouble_hold_s", default)


SIGNIN_KEEP_DAYS = 5.0      # with no fresh word from Morpheus at all, the sign-in flag lets go after this long


def _signin(ctx, home, saw_now: bool) -> bool:
    """True while Morpheus is waiting for a new Robinhood sign-in. One flag from the first sign until it works again.

    3.28.0. Before, the flag followed Morpheus's log from run to run. Morpheus starts every market day with a
    clean slate and fails again ten minutes later, so the flag cleared at 6:32 and came back at 6:50 every weekday.
    Now only a good check (state.json's last_ok) after the need was first seen ends it; without any fresh sign for
    SIGNIN_KEEP_DAYS it lets go by itself, so it can never stay for ever on a guess.
    """
    mem = ctx.mem("morpheus")
    state = util.read_json(home / "data" / "state.json")
    state = state if util.is_dict(state) else {}
    since, seen = util.num(mem.get("signin_since")), util.num(mem.get("signin_seen"))
    if since is not None:
        last_ok = util.parse_iso(state.get("last_ok")) if isinstance(state.get("last_ok"), str) else None
        keep_s = _n(ctx.cfg.get("morpheus", {}) if util.is_dict(ctx.cfg) else {}, "signin_keep_days", SIGNIN_KEEP_DAYS) * 86400
        if (last_ok is not None and last_ok > since) or ctx.now - (seen if seen is not None else since) > keep_s:
            mem.pop("signin_since", None)
            mem.pop("signin_seen", None)
            since = None
    if saw_now or state.get("alerted_signin") is True:
        mem["signin_seen"] = ctx.now
        if since is None:
            since = mem["signin_since"] = ctx.now
    return since is not None


def _log(ctx, home, hold_s: float) -> None:
    """One flag while trouble keeps coming, not one per line.

    Nothing here calls Morpheus "stopped": trouble ends after hold_s or with a good check, so a
    Morpheus that is off by schedule is never reported by this part (1.1.2 check).
    """
    path = home / "logs" / "morpheus.log"
    mem = ctx.mem("morpheus")
    fail_line = signin_line = None
    for line in ctx.new_lines("morpheus.log", path):
        low = line.lower()
        if any(word in low for word in SIGNIN_WORDS):
            signin_line = line
        elif any(word in low for word in FAIL_WORDS):
            if fail_line is None or "check failed" in low:
                fail_line = line
    if fail_line is not None:
        mem["fail_at"] = ctx.now
        mem["fail_line"] = util.quote_line(fail_line, 160)
    mem.pop("signin_at", None)                 # the memory of 3.27.0 and older

    # A good check after the trouble was seen means it is over.
    good = fleetmap.heartbeat(ctx.root, NAME, ctx.now)
    good_ts = good.get("ts") if good.get("found") else None

    def active(tag: str) -> bool:
        seen = util.num(mem.get(tag))
        if seen is None:
            return False
        if ctx.now - seen > hold_s or (good_ts is not None and good_ts > seen):
            mem.pop(tag, None)
            return False
        return True

    if _signin(ctx, home, signin_line is not None):
        info = ctx.agents.get(NAME) if util.is_dict(getattr(ctx, "agents", None)) else None
        if util.is_dict(info):                 # the fleet line names the cause instead of only "stopped early"
            info["words"] = "waiting for you to sign in to Robinhood again, so it is not practising"
        ctx.flag("morpheus.signin", NAME, "warning", "Morpheus needs you to sign in to Robinhood again",
                 "Its Robinhood sign-in has run out, so it cannot read prices and is not practising. "
                 "Only practice money is involved. Double-click signin_morpheus.bat in the Morpheus folder. "
                 "Until then its checks fail and it stops reporting; that belongs to this flag and is not listed separately.",
                 ctx.rel(path))
    if active("fail_at"):
        quoted = mem.get("fail_line") or ""
        ctx.flag("morpheus.failing", NAME, "warning", "Morpheus's checks are failing",
                 f"Its {_check_words(plans.plan_for(ctx, NAME))} stopped with an error and has not succeeded since. The log says: \"{quoted}\". "
                 "Only practice money is involved. Tell Claude if it does not clear by itself.",
                 ctx.rel(path))
    else:
        mem.pop("fail_line", None)


def _bad_number(value) -> bool:
    return isinstance(value, float) and not math.isfinite(value)


def _state(ctx, home) -> None:
    path = home / "data" / "state.json"
    where = ctx.rel(path)
    state = util.read_json(path)
    if state is None:
        info = ctx.agents.get(NAME)
        if util.is_dict(info) and info.get("state") == "ok":
            info["words"] = plans.running_words(info, ["waiting for its first market day"])
        return
    if not util.is_dict(state):
        ctx.flag("morpheus.state.unreadable", NAME, "warning", "I cannot read Morpheus's practice book",
                 "The file where Morpheus keeps its practice trades will not open as it should. "
                 "If this stays, Morpheus may have lost track of its practice positions. Tell Claude.",
                 where, confirm=3)
        return

    if state.get("alerted_stale") is True:
        ctx.flag("morpheus.stuck", NAME, "warning", "Morpheus says it has not had a good check for over 2 hours",
                 "Morpheus has marked itself as stuck during market hours. Only practice money is involved. "
                 "Look in #morpheus for its own message, and tell Claude if it stays.",
                 where, confirm=2)

    tracks = state.get("tracks")
    if not isinstance(tracks, list):
        return
    live = paused = holding = 0
    paused_names, range_bits, cash_names = [], [], []
    for track in tracks:
        if not util.is_dict(track) or track.get("retired"):
            continue
        live += 1
        label = util.quote_line(track.get("name") or "a variant", 30)
        if track.get("paused"):
            paused += 1
            paused_names.append(label)
        if util.is_dict(track.get("position")):
            holding += 1
        params = track.get("params")
        if util.is_dict(params):
            for knob, (low, high) in BOUNDS.items():
                if knob not in params:
                    continue
                value = util.num(params.get(knob))
                if value is None or value < low - EPS or value > high + EPS:
                    shown = "not a number" if value is None else f"{value:g}"
                    range_bits.append(f"{label} {knob} is {shown} (allowed {low:g} to {high:g})")
            exit_dte, target_dte = util.num(params.get("exit_dte")), util.num(params.get("target_dte"))
            if exit_dte is not None and target_dte is not None and exit_dte >= target_dte:
                range_bits.append(f"{label} exit_dte {exit_dte:g} is not below target_dte {target_dte:g}")
        cash = track.get("cash")
        if _bad_number(cash) or (util.num(cash) is not None and util.num(cash) < -0.005):
            cash_names.append(label)

    if paused_names:
        ctx.flag("morpheus.paused", NAME, "warning",
                 f"Morpheus has paused {len(paused_names)} of its practice variants",
                 f"Paused by its own safety rule (3 stop-losses in a row, or down 15% from its best): {', '.join(paused_names[:6])}. "
                 "Only practice money is involved. They stay paused until you double-click resume_morpheus.bat in the Morpheus folder.",
                 where, confirm=2)
    if range_bits:
        ctx.flag("morpheus.rulebook", NAME, "warning", "A Morpheus practice rule is outside its allowed range",
                 f"{'; '.join(range_bits[:3])}. Morpheus is only meant to adjust its rules inside fixed ranges, "
                 "so this should not happen. Only practice money is involved. Tell Claude.",
                 where, confirm=2)
    if cash_names:
        ctx.flag("morpheus.cash", NAME, "warning", "Morpheus's practice cash does not add up",
                 f"The practice cash of {', '.join(cash_names[:6])} is below zero or not a real number, which its rules never allow. "
                 "Only practice money is involved. Tell Claude.",
                 where, confirm=2)

    info = ctx.agents.get(NAME)
    if util.is_dict(info) and info.get("state") == "ok" and live:
        bits = [f"{live} practice variants", f"{holding} holding a put"]
        if paused:
            bits.append(f"{paused} paused")
        info["words"] = plans.running_words(info, bits)


def run(ctx) -> None:
    home = fleetmap.home(ctx.root, NAME)
    if not home.is_dir():
        return          # heartbeat.py reports a missing folder
    cfg = ctx.cfg.get("morpheus", {}) if util.is_dict(ctx.cfg) else {}
    # Trouble is repeated in the log at every run (every 10 minutes today), so 2.5 runs of silence
    # (at least 25 minutes) means it stopped.
    _log(ctx, home, _hold_s(cfg, plans.plan_for(ctx, NAME)))
    _state(ctx, home)
