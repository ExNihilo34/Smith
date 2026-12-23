"""Is every agent alive, and is it running the version that was switched on?

This check runs first and fills ``ctx.agents`` for the others. It owns:
  - "gone quiet" (heartbeat too old), with real-money agents turning critical;
  - "stopped on purpose" (never called a fault);
  - a missing or broken CURRENT file;
  - the running version differing from CURRENT for too long;
  - a note when an agent is switched to another version.

Since 1.1.2 it also knows WHEN each agent is meant to run (C:\\AI Agent\\_schedules\\agent_schedule.toml,
read by smith/agent_schedule.py). An agent listed there with on-windows (Key: 9:00 to 9:30 AM and PM)
is not called quiet while it is off by schedule; a window it missed, or left early, is one warning.
An agent that is not listed is checked exactly as before.

Fix round 4 (SM-3, SM-4): an agent whose on-windows also have every_minutes (Morpheus with MorpheusSchedule
v1.1.0: every 10 minutes from 6:30 AM to 1:00 PM on weekdays) is a short run that Windows starts, not a program
that stays on. When the PC was off or asleep past its next run, Windows starts ONE missed run about 10 minutes
after the PC is back, so after such a gap it gets every + 2 minutes from Smith's first look before it is called
quiet or stopped early. Its words say "every 10 minutes from 6:30 AM to 1:00 PM on weekdays".

It only reads small status files. It never reads Zapp's status.json.
"""

from __future__ import annotations

from smith import agent_schedule, engine, fleetmap, plans, util

DAY_S = 86400.0
START_AFTER_GAP_S = 600.0     # after Smith was away at a window's start: wait this long after its first look
AWAY_CHECK_AFTER_HB_S = 120.0  # "stopped early" is excused when Smith was away 2 minutes after the last heartbeat
DUE_SLACK_S = 60.0             # fix round 4 (SM-3): a run was missed while away if the gap ended after hb + every + 60 s
BACK_WAIT_EXTRA_S = 120.0      # fix round 4 (SM-3): after such a gap, wait every + 2 minutes for Windows' catch-up run
STARTING_AGAIN = "starting again after the PC was off or asleep"

# How often each agent normally reports in (words for the owner).
CADENCE = {
    "Zapp": "every minute",
    "Meowth": "every 30 seconds",
    "Claudia": "every minute",
    "NineS": "every minute",
    "Key": "every minute",
    "Morpheus": "every 10 minutes",
}

HINT = {
    "Zapp": "Open the Zapp app, or type !status in #zapp, to see if it answers.",
    "Meowth": "Open the Meowth app to see if it is running.",
    "Claudia": "Open the Claudia app to see if she is running.",
    "NineS": "Open the NineS app to see if it is running.",
    "Key": "Open the Key app to see if it is running.",
    "Morpheus": "If you did not stop it yourself, double-click start_morpheus.bat in the Morpheus folder to set its timer again.",
}


def _n(section, key: str, default: float) -> float:
    """A positive number from the settings, or the default if the setting is rubbish."""
    value = util.num(section.get(key)) if util.is_dict(section) else None
    return value if value is not None and value > 0 else float(default)


# ---- the agent schedule (new in 1.1.2) ---------------------------------------

def smith_was_away(ctx, t) -> bool:
    """True when Smith was not looking at time t (inside a recorded gap between two looks)."""
    return engine.was_away(ctx.state, t) is not None


def _latest_away(ctx):
    """The most recent gap between two of Smith's looks, as (start, end), or None. It is read from the same record
    as engine.was_away (state["away"], which engine.record_away updates before the checks run)."""
    spans = ctx.state.get("away") if util.is_dict(ctx.state) else None
    latest = None
    if isinstance(spans, list):
        for span in spans:
            if isinstance(span, (list, tuple)) and len(span) == 2:
                a, b = util.num(span[0]), util.num(span[1])
                if a is not None and b is not None and (latest is None or b > latest[1]):
                    latest = (a, b)
    return latest


def _back_after_due(ctx, plan, hb_ts):
    """Fix round 4 (SM-3a). For a plan with every_minutes: Smith's latest away gap if it ended after the agent's
    next run was due (hb + every + 60 s), else None. Windows starts one missed run about 10 minutes after the PC
    is back."""
    if not plans.every_minutes(plan) or hb_ts is None:
        return None
    last = _latest_away(ctx)
    if last is None or last[1] <= hb_ts + plan.every_s + DUE_SLACK_S:
        return None
    return last


def _cadence(name: str, plan) -> str:
    """How often the agent normally reports in, in words."""
    base = CADENCE.get(name, "regularly")
    if plan is None:
        return base
    minutes = plans.every_minutes(plan)
    if plans.windowed(plan) and minutes:
        # Fix round 4 (SM-4): Windows starts it every N minutes inside its on-windows (Morpheus v1.1.0).
        return f"every {minutes} minutes {plans.span_words(plan)}"
    if plans.windowed(plan):
        return f"{base} while it is on, {plans.hours(plan)}"
    return f"every {minutes} minutes" if minutes else base


def _hint(name: str, plan) -> str:
    """What the owner can do, fitting the agent's plan."""
    hint = HINT.get(name, "")
    if not plans.windowed(plan):
        return hint
    starts = plans.start_times(plan)
    if name == "Morpheus":
        minutes = plans.every_minutes(plan)   # fix round 4 (SM-4)
        when = f"every {minutes} minutes {plans.span_words(plan)}" if minutes else f"at {starts}"
        return (f"Its Windows task 'Morpheus' should start it {when}. Do not run start_morpheus.bat: "
                "that sets Morpheus back to running all day, every day. Tell Claude if this stays.")
    if name == "Key":
        ends = plans.end_times(plan)
        stop = f" and stops it at {ends}" if ends else ""
        return f"{hint} Windows starts it at {starts} (task 'Key'){stop}."
    return f"{hint} Windows should start it at {starts} (task '{plans.task_name(name)}').".strip()


def _span_words(exp, start, end, now) -> str:
    if exp.kind == "runs_at":
        return f"at {plans.at(start, now)}"
    return f"from {agent_schedule.clock(start)} to {agent_schedule.clock(end)}{plans.day_words(start, plans.local(now))}"


def _last_words(hb_ts, now) -> str:
    if hb_ts is None:
        return "I have never seen a sign of life from it."
    return f"Its last sign of life was {util.age_words(now - hb_ts)} ago ({plans.at(hb_ts, now)})."


def _next_words(exp, now) -> str:
    if exp.next_start is None:
        return ""
    return f" It runs next at {plans.at(exp.next_start, now)}."


def _scheduled(ctx, name: str, plan, exp, hb: dict, found: bool, age, version, cur_version,
               last_ts=None) -> bool:
    """Steps (2) to (5) for an agent with a plan whose heartbeat is not fresh.

    Returns False when the agent should be on now and today's "gone quiet" check applies
    unchanged (the caller does it). Returns True when this function decided.
    last_ts is the heartbeat time given to agent_schedule.expect (the newest Smith has seen, fix S5);
    step (3) uses it wherever it is newer than the visible heartbeat (gone, or an old leftover, after a version
    switch while the agent was off; fix round 2, SM-1).
    """
    now = ctx.now
    key = f"heartbeat.{name}"
    hb_ts = hb.get("ts") if found else None
    shown_version = version or cur_version
    where = ctx.rel(hb["path"]) if found and hb.get("path") else ctx.rel(fleetmap.home(ctx.root, name))
    # Fix round 1 (S1): the flag this agent would get, and whether it is already open. An open flag means the
    # agent was already in trouble before Smith went away, so the away rules below (which only excuse a NEW
    # problem) do not apply: today's finding keeps the same key and the flag stays one open flag.
    flag_key = f"{key}.stale" if found else f"{key}.missing"
    open_now = flag_key in (ctx.state.get("open") or {})
    # Fix round 4 (SM-4): N for on-windows with every_minutes (Morpheus v1.1.0), else None: its own words below.
    every_in = plans.every_minutes(plan) if plans.windowed(plan) else None

    if exp.expected_now:
        # (2) Away rule: Smith was not looking when the window began (PC off or asleep) and the agent has
        # not started since. Windows starts it late, so give it 10 minutes after Smith's first look.
        if not open_now:
            start = exp.window[0] if exp.window else None
            start_ts = plans.epoch(start)
            gap = engine.was_away(ctx.state, start_ts) if start_ts is not None else None
            if gap is not None and (hb_ts is None or hb_ts < start_ts) and now < gap[1] + START_AFTER_GAP_S:
                ctx.agents[name] = {"state": "starting", "version": shown_version, "age_s": age,
                                    "words": f"starting late (the PC was off or asleep at {agent_schedule.clock(start)})"}
                return True
            # Fix round 4 (SM-3b): an every-N-minutes agent whose next run fell in Smith's latest away gap. Windows
            # starts one missed run about 10 minutes after the PC is back: wait every + 2 minutes after the wake.
            # Judged on the newest heartbeat Smith has seen, as expect() was (S5).
            beat = last_ts if last_ts is not None and (hb_ts is None or last_ts > hb_ts) else hb_ts
            g = _back_after_due(ctx, plan, beat)
            if g is not None and now < g[1] + plan.every_s + BACK_WAIT_EXTRA_S:
                ctx.agents[name] = {"state": "starting", "version": shown_version, "age_s": age,
                                    "words": STARTING_AGAIN}
                return True
        return False

    if exp.missed is not None:
        # (3) The last window or run went wrong. Same key as "gone quiet", so one flag stays one flag.
        m_start, m_end = exp.missed
        m_start_ts = plans.epoch(m_start)
        if last_ts is not None and (hb_ts is None or last_ts > hb_ts):
            # S5 and fix round 2 (SM-1): judge the excuse and the words on the same heartbeat expect() used, the
            # newest Smith has seen. After a version switch the visible one may be gone, or be an old leftover
            # (Key_v1.0.0\health.json is from November), so it is not used when a newer one was seen.
            hb_ts = last_ts
        if not open_now:
            if exp.missed_reason == "never_started" and m_start_ts is not None and smith_was_away(ctx, m_start_ts):
                after = (f" It runs again at {plans.at(exp.next_start, now)}." if exp.next_start is not None else "")
                if every_in:   # fix round 4 (SM-4)
                    title = (f"{name} did not run {_span_words(exp, m_start, m_end, now)} because the PC was off "
                             f"or asleep.{after}")
                else:
                    title = (f"{name}'s {agent_schedule.clock(m_start)} run did not happen while the PC was off or "
                             f"asleep.{after}")
                ctx.event(f"{key}.away.{int(m_start_ts)}", name, "info", title,
                          "Smith was not looking then either, so this is not called a fault.", where)
                ctx.agents[name] = {"state": "off", "version": shown_version, "age_s": age,
                                    "words": f"off by schedule; its {agent_schedule.clock(m_start)} run did not happen "
                                             "while the PC was off or asleep"}
                return True
            # Fix round 4 (SM-3c): the same wait after a wake when the window ended while the PC was off or asleep.
            g = _back_after_due(ctx, plan, hb_ts)
            if exp.missed_reason == "stopped_early" and g is not None and now < g[1] + plan.every_s + BACK_WAIT_EXTRA_S:
                ctx.agents[name] = {"state": "starting", "version": shown_version, "age_s": age,
                                    "words": STARTING_AGAIN}
                return True
            # Not for every-N-minutes agents (fix round 4): Windows starts their missed run after the wake, so a
            # sleep soon after the last heartbeat no longer excuses them once that run should have come (SM-3c).
            if (exp.missed_reason == "stopped_early" and hb_ts is not None and m_start_ts is not None
                    and not plans.every_minutes(plan)
                    and smith_was_away(ctx, hb_ts + AWAY_CHECK_AFTER_HB_S)):
                ctx.event(f"{key}.away.{int(m_start_ts)}", name, "info",
                          f"{name}'s {agent_schedule.clock(m_start)} run ended at {agent_schedule.clock(plans.local(hb_ts))} "
                          "when the PC went off or to sleep.",
                          "Smith was not looking then either, so this is not called a fault.", where)
                ctx.agents[name] = {"state": "off", "version": shown_version, "age_s": age,
                                    "words": f"off by schedule; its {agent_schedule.clock(m_start)} run ended early "
                                             "when the PC went off or to sleep"}
                return True
        span = _span_words(exp, m_start, m_end, now)
        task = plans.task_name(name)
        if exp.missed_reason == "stopped_early" and every_in:
            # Fix round 4 (SM-4): short runs every N minutes, so "stopped at <last run>, before its <end> end".
            last = plans.at(hb_ts, now)
            title = f"{name} stopped at {last}, before its {agent_schedule.clock(m_end)} end"
            detail = (f"Its last sign of life was at {last}, {util.age_words(now - hb_ts)} ago.{_next_words(exp, now)} "
                      f"If the PC was off or asleep soon after {agent_schedule.clock(plans.local(hb_ts))}, Windows "
                      "should have started it once about 10 minutes after the PC came back, and that has not "
                      f"happened. If this stays, tell Claude. {_hint(name, plan)}")
        elif exp.missed_reason == "stopped_early":
            title = f"{name} stopped early in its {agent_schedule.clock(m_start)} run"
            last = plans.at(hb_ts, now)
            detail = (f"{name} is meant to run {span} (Windows task '{task}'). It started, but its last sign of life "
                      f"was at {last}, {util.age_words(now - hb_ts)} ago, well before the end.{_next_words(exp, now)} "
                      f"If the PC was off or asleep at {agent_schedule.clock(plans.local(hb_ts))}, nothing is wrong. "
                      f"{_hint(name, plan)}")
        elif every_in:
            # Fix round 4 (SM-4): "did not run from 6:30 AM to 1:00 PM" for a whole window without a run.
            title = f"{name} did not run {span}"
            detail = (f"{name} is meant to run {span} (Windows task '{task}'), but I saw no sign of life from it "
                      f"then. {_last_words(hb_ts, now)}{_next_words(exp, now)} "
                      f"If the PC was off or asleep the whole time, nothing is wrong. {_hint(name, plan)}")
        else:
            title = f"{name} missed its {agent_schedule.clock(m_start)} run"
            detail = (f"{name} is meant to run {span} (Windows task '{task}'), but I saw no sign of life from it "
                      f"then. {_last_words(hb_ts, now)}{_next_words(exp, now)} "
                      f"If the PC was off or asleep at {agent_schedule.clock(m_start)}, nothing is wrong. "
                      f"{_hint(name, plan)}")
        ctx.flag(flag_key, name, "warning", title, detail.strip(), where, confirm=2, stale=True)
        ctx.agents[name] = {"state": "missed", "version": shown_version, "age_s": age, "words": exp.words}
        return True

    if exp.starting:
        # (4) A window or run has just begun.
        ctx.agents[name] = {"state": "starting", "version": shown_version, "age_s": age, "words": exp.words}
        return True

    # (5) Off by schedule. Nothing wrong.
    ctx.agents[name] = {"state": "off", "version": shown_version, "age_s": age, "words": exp.words}
    return True


def _warn_after(cfg, name: str) -> float:
    base = _n(cfg, "warn_after_s", 900)
    if name == "Claudia":
        return _n(cfg, "claudia_warn_after_s", 300)
    if name == "Morpheus":
        return _n(cfg, "morpheus_warn_after_s", 1800)
    return base


SEEN_FUTURE_S = 120.0  # a heartbeat further ahead of Smith's clock than this is not remembered


def _remember_beat(ctx, name: str, hb_ts):
    """The newest heartbeat time Smith has seen for a planned agent (fix round 1, S5), or None.

    Remembered across looks, so a version switch made while the agent is off by schedule (the new folder has
    no health.json yet) does not turn into "missed its window". A time more than 2 minutes in the future is
    not remembered, so one bogus heartbeat cannot silence the warnings for days.
    """
    mem = ctx.mem("heartbeat")
    seen = mem.get("seen")
    if not util.is_dict(seen):
        seen = mem["seen"] = {}
    ts = util.num(hb_ts)
    old = util.num(seen.get(name))
    if old is not None and old > ctx.now + SEEN_FUTURE_S:
        old = None                                  # a clock change left it in the future: forget it
        seen.pop(name, None)
    if ts is not None and ts <= ctx.now + SEEN_FUTURE_S:
        if old is None or ts > old:
            seen[name] = old = ts
    if ts is None:
        return old
    return ts if old is None else max(ts, old)


def _same_version(a, b) -> bool:
    ta, tb = util.version_tuple(a), util.version_tuple(b)
    if not ta or not tb:
        return True          # cannot compare, so do not claim a difference
    return ta == tb


def _stopped_on_purpose(root, name: str, hb_ts, slack_s: float):
    """(marker path, marker time) if the agent's own files say it was stopped deliberately.

    Only markers that mean "the program was told to exit" count. Kill switches
    that merely block buying (Meowth STOP/HALT, Zapp KILL_SWITCH/AGENT_PAUSED,
    Claudia STOP) leave the program running, so they do not excuse a dead heartbeat.
    A marker much older than the last heartbeat is a leftover and is ignored.
    """
    home = fleetmap.home(root, name)
    found = []
    if name == "Zapp":
        sup_path = home / "data" / "supervisor.json"
        sup = util.read_json(sup_path)
        if util.is_dict(sup) and str(sup.get("state", "")).strip().lower() == "stopped":
            found.append((sup_path, util.num(sup.get("heartbeat")) or util.mtime(sup_path)))
        req = home / "data" / "control" / "stop.request"
        if util.exists(req):
            found.append((req, util.mtime(req)))
    elif name == "Meowth":
        for path in (home / "data" / "stopped_on_purpose", home / "SHUTDOWN"):
            if util.exists(path):
                found.append((path, util.mtime(path)))
    for path, when in found:
        if when is None:
            continue
        if hb_ts is not None and when < hb_ts - slack_s:
            continue
        return path, when
    return None


def _one(ctx, name: str, cfg: dict, money: set, beats: dict | None = None) -> None:
    """beats, when given, gets {name: the heartbeat time the plan was judged on} for an agent with a plan."""
    root, now = ctx.root, ctx.now
    home = fleetmap.home(root, name)
    key = f"heartbeat.{name}"

    if not home.is_dir():
        ctx.agents[name] = {"state": "unknown", "version": None, "age_s": None, "words": "folder not found"}
        ctx.flag(f"{key}.folder", name, "warning", f"I cannot find {name}'s folder",
                 f"The folder for {name} is not where it has always been, so I cannot watch it. "
                 "If you did not move or remove it yourself, tell Claude.",
                 ctx.rel(home), confirm=2)
        return

    current = fleetmap.read_current(root, name)
    code = fleetmap.code_dir(root, name) if current else None
    cur_version = util.version_from_name(current or "")
    current_path = home / "CURRENT"

    hb = fleetmap.heartbeat(root, name, now)
    found = bool(hb.get("found"))
    age = max(0.0, hb["age_s"]) if found and hb.get("age_s") is not None else None
    version = hb.get("version") if found else None
    warn_after = _warn_after(cfg, name)
    down_after = max(_n(cfg, "critical_after_s", 2700), warn_after)
    slack = _n(cfg, "stopped_marker_slack_s", 300)

    # ---- the CURRENT file -------------------------------------------------
    if current is None:
        ctx.flag(f"{key}.current", name, "warning", f"{name}'s version switch file is missing or empty",
                 f"Every agent has a small file named CURRENT that says which version to run. {name}'s is missing or empty, "
                 f"so {name} may not start after the next restart. Tell Claude.",
                 ctx.rel(current_path), confirm=2)
    elif code is None:
        ctx.flag(f"{key}.current", name, "warning", f"{name} is switched to a version that is not on the PC",
                 f"The switch file names {util.quote_line(current, 80)}, but that folder does not exist. "
                 f"{name} may not start after the next restart. Tell Claude.",
                 ctx.rel(current_path), confirm=2)

    if current is not None:
        changed, old = ctx.changed(f"heartbeat.current.{name}", current)
        if changed:
            old_v, new_v = util.version_from_name(old or ""), cur_version
            if old_v and new_v:
                title = f"{name} was switched from {old_v} to {new_v}"
            else:
                title = f"{name} was switched to a different version"
            stamp = int(util.mtime(current_path) or now)
            ctx.event(f"{key}.switched.{util.sha(f'{old}>{current}')}.{stamp}", name, "info", title,
                      "This is what an install or a rollback looks like. Nothing to do if you or Claude did it.",
                      ctx.rel(current_path))

    # ---- when is it meant to run? (1.1.2; no plan = all the time, as before) --
    plan = plans.plan_for(ctx, name)
    exp = None
    last_ts = None
    if plan is not None:
        # Fix round 1: S5 judges the plan on the newest heartbeat Smith has seen (a version switch while the
        # agent is off leaves the new folder without one), S3 gives "stopped early" a 5-minute limit.
        last_ts = _remember_beat(ctx, name, hb.get("ts") if found else None)
        if beats is not None:
            beats[name] = last_ts
        exp = agent_schedule.expect(plan, now, last_ts,
                                    watcher_limit_s=plans.stopped_early_limit_s(plan, warn_after))
        if exp.limit_s:
            warn_after = exp.limit_s
            down_after = max(_n(cfg, "critical_after_s", 2700), warn_after)

    # ---- alive? -----------------------------------------------------------
    quiet = found and age is not None and age > warn_after
    stopped = None
    if quiet or not found:
        stopped = _stopped_on_purpose(root, name, hb.get("ts") if found else None, slack)

    if stopped is not None:
        marker, when = stopped
        off_for = max(0.0, now - when)
        detail = (f"{name}'s own files say it was stopped on purpose about {util.age_words(off_for)} ago, "
                  "so I am not calling this a fault.")
        if name in money:
            detail += " It is not trading or watching its positions until it is started again."
            if off_for > DAY_S:
                detail += f" That is more than a day now. If you did not mean to leave it off, start {name} again."
        ctx.flag(f"{key}.stopped", name, "info", f"{name} is stopped on purpose", detail, ctx.rel(marker))
        ctx.agents[name] = {"state": "stopped", "version": version or cur_version, "age_s": age,
                            "words": f"stopped on purpose {util.age_words(off_for)} ago"}
        return

    if exp is not None and (quiet or not found) and not (not found and current is None):
        if _scheduled(ctx, name, plan, exp, hb, found, age, version, cur_version, last_ts):
            return
    # Here an agent with a plan is meant to be on now: today's check, with the plan's words.
    window = ""
    # Fix round 4 (SM-4): not for every-N-minutes runs inside on-windows (Morpheus v1.1.0): it is never "on", and
    # _cadence already says "every 10 minutes from 6:30 AM to 1:00 PM on weekdays".
    if exp is not None and exp.window and exp.kind == "window" and not plans.every_minutes(plan):
        window = (f" It should be on from {agent_schedule.clock(exp.window[0])} "
                  f"to {agent_schedule.clock(exp.window[1])}.")

    if not found:
        if current is None:
            # No switch file and no heartbeat: already flagged above, nothing more is known.
            ctx.agents[name] = {"state": "unknown", "version": None, "age_s": None, "words": "no sign of life found"}
            return
        detail = (f"{name} normally writes a small 'I am alive' file {_cadence(name, plan)}. "
                  f"I cannot find one that I can read, so {name} is probably not running.{window}")
        if name == "Claudia":
            detail += " Claudia is the fleet's first watchdog. She is down, so I am the only one watching."
        ctx.flag(f"{key}.missing", name, "warning", f"I cannot find any sign of life from {name}",
                 f"{detail} {_hint(name, plan)}".strip(), ctx.rel(home), confirm=2, stale=True)
        ctx.agents[name] = {"state": "down", "version": cur_version, "age_s": None, "words": "no sign of life found"}
        return

    if quiet:
        is_money = name in money
        critical = is_money and age > down_after
        ago = util.age_words(age)
        usual = _cadence(name, plan)
        if critical:
            title = f"{name} looks like it has stopped running"
            why = f"{name} handles real money and is not watching its positions while it is down."
        else:
            title = f"{name} has gone quiet"
            why = (f"{name} handles real money, so this matters if it lasts." if is_money
                   else f"{name} may have crashed or been closed.")
        detail = f"Its last sign of life was {ago} ago (it normally reports {usual}). {why}{window}"
        if name == "Claudia":
            detail += " Claudia is the fleet's first watchdog. She is down, so I am the only one watching."
        detail += " " + _hint(name, plan)
        ctx.flag(f"{key}.stale", name, "critical" if critical else "warning", title, detail.strip(),
                 ctx.rel(hb["path"]) if hb.get("path") else ctx.rel(home), confirm=2, stale=True)
        down = age > down_after
        ctx.agents[name] = {"state": "down" if down else "quiet", "version": version or cur_version, "age_s": age,
                            "words": (f"no sign of life for {ago}" if down else f"quiet for {ago}")}
        return

    off_hours = exp is not None and not exp.expected_now
    outside = off_hours and not exp.starting
    ctx.agents[name] = {"state": "ok", "version": version or cur_version, "age_s": age,
                        "words": plans.OUTSIDE_HOURS if outside else "running"}

    # ---- running the version that was switched on? -------------------------
    waiting = ctx.mem("heartbeat").setdefault("mismatch", {})
    if not util.is_dict(waiting):
        waiting = ctx.mem("heartbeat")["mismatch"] = {}
    if off_hours:
        # Off by schedule or just starting: its last heartbeat may be from before a version switch
        # made while it was off. Judge the version only while it is meant to be on.
        waiting.pop(name, None)
    elif version and cur_version and not _same_version(version, cur_version):
        since = util.num(waiting.get(name))
        if since is None or since > now:
            since = waiting[name] = now
        lasted = now - since
        if lasted >= _n(cfg, "version_mismatch_after_s", 900):
            ctx.flag(f"{key}.version", name, "warning", f"{name} is not running the version that was switched on",
                     f"{name} is switched to version {cur_version} but the running program says it is "
                     f"{util.quote_line(version, 30)}, and has for {util.age_words(lasted)}. "
                     "An install may not have finished, or the agent was not restarted after it. Tell Claude.",
                     ctx.rel(current_path))
    else:
        waiting.pop(name, None)


def run(ctx) -> None:
    cfg = ctx.cfg.get("heartbeat", {}) if util.is_dict(ctx.cfg) else {}
    if not util.is_dict(cfg):
        cfg = {}
    money_cfg = cfg.get("money_agents", ["Zapp", "Meowth"])
    money = {str(x) for x in money_cfg} if isinstance(money_cfg, (list, tuple, set)) else {"Zapp", "Meowth"}
    for name in fleetmap.AGENTS:
        beats: dict = {}
        try:
            _one(ctx, name, cfg, money, beats)
            # Fix round 2 (SM-2): the heartbeat the plan was judged on (the newest Smith has seen) goes into
            # status.json too, so the status screen's Schedule lines judge the plan the same way the look did.
            info, ts = ctx.agents.get(name), util.num(beats.get(name))
            if util.is_dict(info) and ts is not None:
                info["plan_heartbeat_age_s"] = max(0.0, ctx.now - ts)
        except Exception:  # one odd agent folder must not hide the others
            ctx.agents.setdefault(name, {"state": "unknown", "version": None, "age_s": None, "words": "could not be checked"})
            ctx.flag(f"heartbeat.{name}.check", "Smith", "warning", f"I could not check whether {name} is alive",
                     f"Something in {name}'s files confused me. The other agents were still checked. Tell Claude.",
                     confirm=3)
