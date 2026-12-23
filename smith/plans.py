"""Smith's side of the shared agent schedule (new in Smith 1.1.2).

The file C:\\AI Agent\\_schedules\\agent_schedule.toml says when each agent is MEANT to run.
smith/agent_schedule.py reads it and does all the timing (an identical copy lives in Claudia).
This module only turns its answers into Smith's plain words.

An agent that is not listed in the file is expected all the time, exactly as before 1.1.2,
so a missing or broken file never makes Smith quieter than it was.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from smith import agent_schedule as S

ROOMS = "Smith Rooms"                 # Smith's own chat seat (#break_room / #meeting_room)
CALM_STATES = ("off", "starting")     # meant to be off, or just starting: never a problem
OUTSIDE_HOURS = "running, outside its usual hours"
TASKS = {"Key": "Key", "Morpheus": "Morpheus", ROOMS: ROOMS}


def schedule(ctx):
    """The schedule read for this look, or None."""
    sched = getattr(ctx, "schedule", None)
    return sched if isinstance(sched, S.Schedule) else None


def plan_for(ctx, name: str):
    sched = schedule(ctx)
    return sched.plan_for(name) if sched is not None else None


def windowed(plan) -> bool:
    """True for a plan with on-windows or one-off runs (the agent is meant to be OFF in between)."""
    return plan is not None and plan.kind in ("window", "runs_at")


def expect(ctx, name: str, last_ts, limit_s=None):
    """agent_schedule.expect for this agent at this look, or None when the agent has no plan."""
    plan = plan_for(ctx, name)
    if plan is None:
        return None
    return S.expect(plan, ctx.now, last_ts, watcher_limit_s=limit_s)


def stopped_early_limit_s(plan, warn_after) -> float:
    """The watcher limit given to agent_schedule.expect (fix round 1, S3). For an on-window or one-off plan it is
    at most 5 minutes, as in Claudia, so a crash in the last 15 minutes of a window is "stopped early" and not
    silently "off". It only feeds that test: the in-window "gone quiet" limit (warn_after) is unchanged."""
    return min(float(warn_after), 300.0) if windowed(plan) else float(warn_after)


def epoch(dt) -> float | None:
    """A naive PC-local datetime from agent_schedule -> epoch seconds."""
    if dt is None:
        return None
    try:
        return dt.timestamp()
    except (OverflowError, OSError, ValueError):
        return None


def local(ts) -> datetime | None:
    return S.local_from_epoch(ts)


def day_words(when: datetime, now: datetime) -> str:
    if when.date() == now.date():
        return ""
    if when.date() == now.date() + timedelta(days=1):
        return " tomorrow"
    if when.date() == now.date() - timedelta(days=1):
        return " yesterday"
    return " on " + when.strftime("%A")


def at(when, now_ts) -> str:
    """'9:00 PM', '9:00 PM yesterday', '9:00 AM tomorrow'."""
    if when is None:
        return "an unknown time"
    if not isinstance(when, datetime):
        when = local(when)
        if when is None:
            return "an unknown time"
    now = local(now_ts) or when
    return S.clock(when) + day_words(when, now)


def _clock_minute(minute: int) -> str:
    return S.clock(datetime(2000, 1, 1) + timedelta(minutes=minute % (24 * 60)))


def _join(parts: list) -> str:
    return " and ".join(parts)


def start_times(plan) -> str:
    """'9:00 AM and 9:00 PM': when Windows starts the agent."""
    if plan is None:
        return ""
    minutes = sorted([s for s, _ in plan.windows] + list(plan.runs_at))
    return _join([_clock_minute(m) for m in minutes])


def end_times(plan) -> str:
    """'9:30 AM and 9:30 PM': when its windows end (empty for one-off runs)."""
    if plan is None or not plan.windows:
        return ""
    return _join([_clock_minute(s + n) for s, n in sorted(plan.windows)])


def hours(plan) -> str:
    """'9:00 to 9:30 AM and PM' when the morning and evening windows match, else describe() without 'runs '."""
    if plan is not None and plan.windows and not plan.every_s and plan.days is None:
        wins = sorted(plan.windows)
        morning = [(s, n) for s, n in wins if s + n < 12 * 60]
        if morning and sorted(morning + [(s + 12 * 60, n) for s, n in morning]) == wins:
            return ", ".join(f"{_clock_minute(s)[:-3]} to {_clock_minute(s + n)[:-3]}" for s, n in morning) + " AM and PM"
    text = S.describe(plan)
    return text[len("runs "):] if text.startswith("runs ") else text


def span_words(plan) -> str:
    """'from 6:30 AM to 1:00 PM on weekdays': a plan's on-windows and days in words (fix round 4, SM-4).
    Empty for a plan without on-windows."""
    if plan is None or not plan.windows:
        return ""
    parts = [f"from {_clock_minute(s)} to {_clock_minute(s + n)}" for s, n in sorted(plan.windows)]
    days = ""
    if plan.days is not None and len(plan.days) < 7:
        days = (" on weekdays" if tuple(sorted(plan.days)) == (0, 1, 2, 3, 4)
                else " on " + ", ".join(S.DAY_NAMES[d].capitalize() for d in sorted(plan.days)))
    return " and ".join(parts) + days


def every_minutes(plan) -> int | None:
    if plan is None or not plan.every_s:
        return None
    return int(plan.every_s // 60)


def recent_start(plan, now_ts: float, within_s: float):
    """The scheduled start (naive local) that began less than within_s ago, or None."""
    if plan is None:
        return None
    now = local(now_ts)
    if now is None:
        return None
    starts = [s for s, _ in plan.windows] + list(plan.runs_at)
    for back in (0, 1):
        day = now.date() - timedelta(days=back)
        if plan.days is not None and day.weekday() not in plan.days:
            continue
        midnight = datetime(day.year, day.month, day.day)
        for minute in starts:
            start = midnight + timedelta(minutes=minute)
            if start <= now < start + timedelta(seconds=within_s):
                return start
    return None


def task_name(name: str) -> str:
    return TASKS.get(name, name)


def calm_words(info: dict) -> str:
    """How a status reader shows an agent's state: planned off/starting states say so calmly."""
    state = str(info.get("state") or "")
    words = str(info.get("words") or "")
    if state in CALM_STATES or state == "missed" or words.startswith(OUTSIDE_HOURS):
        return words or state
    return state


def running_words(info: dict, extra: list) -> str:
    """'running, <extra>' that keeps 'outside its usual hours' when Smith said so."""
    base = "running"
    words = str(info.get("words") or "")
    if words.startswith(OUTSIDE_HOURS):
        base = OUTSIDE_HOURS
    return base + ", " + ", ".join(extra)
