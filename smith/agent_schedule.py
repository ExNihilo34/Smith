"""When each agent is MEANT to be running.

This file is shared by Smith and Claudia. Both carry an identical copy
(smith/agent_schedule.py and claudia/agent_schedule.py); keep them
byte-for-byte the same. They read one plain settings file that Jake can edit in Notepad:

    C:\\AI Agent\\_schedules\\agent_schedule.toml

An agent that is not listed in that file is expected to run all the time,
which is exactly how both watchers behaved before this file existed. A
missing or broken file therefore never makes a watcher quieter than it was.

What a section can say (times are the PC's own clock, 24-hour "HH:MM"):

    [Key]
    on = ["09:00-09:30", "21:00-21:30"]   # runs only inside these windows
    start_minutes = 5                     # grace after a window opens (default 5)
    days = ["mon", "tue"]                 # optional: only on these weekdays

    [Morpheus]
    every_minutes = 10                    # starts briefly every 10 minutes
    allow_minutes = 20                    # extra slack before "gone quiet" (default 10)

    [Example]
    runs_at = ["09:00", "21:00"]          # a one-shot run at these times

"on" and "every_minutes" can be combined (a periodic agent that only runs
inside its windows). "runs_at" stands alone.

The only thing a watcher needs is expect(plan, now, last_heartbeat), which
says whether a fresh heartbeat should be there right now, how old it may be,
and whether a whole run was missed. expect() never raises: on any trouble it
answers "runs all the time", which is how both watchers behaved before.
Read Expect.state for the one answer that matters: "expected", "missed",
"starting" or "off".
"""

from __future__ import annotations

import math
import os
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Dict, List, Optional, Tuple

try:  # Python 3.11+
    import tomllib as _toml
except ImportError:  # pragma: no cover - older Python
    _toml = None

SCHEDULE_MODULE_VERSION = 1
FILE_NAME = "agent_schedule.toml"
FOLDER_NAME = "_schedules"
ALWAYS_WATCHED = ("zapp", "meowth")  # real-money agents: a plan for them is refused, so no watcher goes quiet

DEFAULT_START_MIN = 5
DEFAULT_ALLOW_MIN = 10
LOOKBACK_DAYS = 8  # how far back to look for the last window (covers a days= filter)

DAY_NAMES = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_KNOWN_KEYS = {"on", "runs_at", "every_minutes", "days", "start_minutes", "allow_minutes"}


# --------------------------------------------------------------------------
# Data


@dataclass
class Plan:
    """One agent's schedule, as read from the file."""

    name: str
    windows: List[Tuple[int, int]] = field(default_factory=list)  # (start minute of day, length in minutes)
    runs_at: List[int] = field(default_factory=list)  # minute of day
    every_s: Optional[float] = None
    days: Optional[Tuple[int, ...]] = None  # weekday numbers, Monday = 0
    start_s: float = DEFAULT_START_MIN * 60.0
    allow_s: float = DEFAULT_ALLOW_MIN * 60.0

    @property
    def kind(self) -> str:
        if self.windows:
            return "window"
        if self.runs_at:
            return "runs_at"
        if self.every_s:
            return "every"
        return "always"


@dataclass
class Expect:
    """What a watcher should expect of one agent at one moment."""

    kind: str  # "always", "window", "every" or "runs_at"
    expected_now: bool  # should a fresh heartbeat be there right now?
    limit_s: Optional[float] = None  # heartbeat age limit while expected (None = watcher's own)
    starting: bool = False  # a window or run has just begun; still inside the grace time
    window: Optional[Tuple[datetime, datetime]] = None  # the window we are in (grace included)
    missed: Optional[Tuple[datetime, datetime]] = None  # last window/run that did not go right (see missed_reason)
    missed_reason: str = ""  # "never_started" or "stopped_early" (window kinds only); "" when nothing was missed
    last_heartbeat: Optional[datetime] = None  # as given, for wording
    next_start: Optional[datetime] = None
    words: str = ""  # plain-English state, e.g. "off by schedule until 9:00 PM"

    @property
    def state(self) -> str:
        """The one answer a watcher acts on, in this order of precedence:

        "expected"  a fresh heartbeat should be there now (always-on agents: always);
        "missed"    the last window/run went wrong; this wins over "starting", so a
                    problem stays open through the first minutes of the next window
                    until the agent really runs again;
        "starting"  a window/run has just begun and its start grace is not over;
        "off"       off by schedule, nothing wrong.
        """
        if self.expected_now:
            return "expected"
        if self.missed is not None:
            return "missed"
        if self.starting:
            return "starting"
        return "off"


@dataclass
class Schedule:
    """Everything read from the file."""

    path: str = ""
    found: bool = False
    plans: Dict[str, Plan] = field(default_factory=dict)  # keyed by lower-case name
    problems: List[str] = field(default_factory=list)

    def plan_for(self, name: str) -> Optional[Plan]:
        if not name:
            return None
        return self.plans.get(str(name).strip().lower())


# --------------------------------------------------------------------------
# Reading the file


def default_path(fleet_root) -> str:
    return os.path.join(str(fleet_root), FOLDER_NAME, FILE_NAME)


def _parse_hhmm(text, allow_24=False) -> int:
    s = str(text).strip()
    parts = s.split(":")
    if len(parts) != 2 or not parts[0].strip().isdigit() or not parts[1].strip().isdigit():
        raise ValueError(f"'{s}' is not a time like 09:00")
    h, m = int(parts[0]), int(parts[1])
    if m > 59 or h > 24 or (h == 24 and (m != 0 or not allow_24)):
        raise ValueError(f"'{s}' is not a time of day")
    return h * 60 + m


def _parse_window(text) -> Tuple[int, int]:
    s = str(text).strip()
    if "-" not in s:
        raise ValueError(f"'{s}' should look like 09:00-09:30")
    a, b = s.split("-", 1)
    start = _parse_hhmm(a)
    end = _parse_hhmm(b, allow_24=True)
    length = (end - start) % (24 * 60)
    if end == 24 * 60 and start == 0:
        length = 24 * 60
    if length == 0:
        raise ValueError(f"'{s}' starts and ends at the same time")
    return start, length


def _parse_minutes(value, what) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{what} should be a number of minutes")
    if not math.isfinite(value) or value <= 0 or value > 7 * 24 * 60:
        raise ValueError(f"{what} should be more than 0 and at most a week")
    return float(value) * 60.0


def _as_list(value, what) -> list:
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return value
    raise ValueError(f"{what} should be a list like [\"09:00-09:30\"]")


def _parse_plan(name: str, table) -> Tuple[Optional[Plan], List[str]]:
    problems: List[str] = []
    if not isinstance(table, dict):
        return None, [f"[{name}] is not a section; ignored (watched all the time)"]
    for key in table:
        if key not in _KNOWN_KEYS:
            problems.append(f"[{name}] has an unknown setting '{key}'; it was ignored")
    plan = Plan(name=name)
    try:
        if "on" in table:
            plan.windows = [_parse_window(w) for w in _as_list(table["on"], "on")]
            if not plan.windows:
                raise ValueError("on is empty")
        if "runs_at" in table:
            plan.runs_at = [_parse_hhmm(t) for t in _as_list(table["runs_at"], "runs_at")]
            if not plan.runs_at:
                raise ValueError("runs_at is empty")
        if "every_minutes" in table:
            plan.every_s = _parse_minutes(table["every_minutes"], "every_minutes")
        if "start_minutes" in table:
            plan.start_s = _parse_minutes(table["start_minutes"], "start_minutes")
        if "allow_minutes" in table:
            plan.allow_s = _parse_minutes(table["allow_minutes"], "allow_minutes")
        if "days" in table:
            days = []
            for d in _as_list(table["days"], "days"):
                key = str(d).strip().lower()[:3]
                if key not in DAY_NAMES:
                    raise ValueError(f"'{d}' is not a day (use mon, tue, wed, thu, fri, sat, sun)")
                days.append(DAY_NAMES.index(key))
            if not days:
                raise ValueError("days is empty")
            plan.days = tuple(sorted(set(days)))
        if plan.runs_at and (plan.windows or plan.every_s):
            raise ValueError("runs_at cannot be combined with on or every_minutes")
        if plan.days is not None and not (plan.windows or plan.runs_at):
            raise ValueError("days only works together with on or runs_at")
        if plan.kind == "always":
            raise ValueError("needs on, runs_at or every_minutes")
        if plan.windows:
            shortest = min(length for _, length in plan.windows) * 60.0
            if plan.start_s >= shortest:
                raise ValueError("start_minutes is as long as a whole window")
        if "allow_minutes" in table and not plan.every_s:
            problems.append(f"[{name}] allow_minutes only works together with every_minutes; it was ignored")
        if "start_minutes" in table and plan.kind == "every":
            problems.append(f"[{name}] start_minutes only works together with on or runs_at; it was ignored")
    except (ValueError, OverflowError) as exc:  # OverflowError: a huge whole number in the file
        problems.append(f"[{name}] {exc}; ignored (watched all the time)")
        return None, problems
    return plan, problems


def parse_text(text: str, path: str = "") -> Schedule:
    sched = Schedule(path=path, found=True)
    if _toml is None:  # pragma: no cover
        sched.problems.append("this Python cannot read .toml files; schedule ignored")
        return sched
    try:
        data = _toml.loads(text)
    except Exception as exc:  # tomllib.TOMLDecodeError and friends
        sched.problems.append(f"the schedule file could not be read ({exc}); schedule ignored")
        return sched
    for name, table in data.items():
        if name in ("version",):
            continue
        plan, problems = _parse_plan(str(name), table)
        sched.problems.extend(problems)
        if plan is not None:
            key = plan.name.strip().lower()
            if key in ALWAYS_WATCHED:
                sched.problems.append(f"[{name}] trades real money and is always watched; this plan was ignored")
                continue
            if key in sched.plans:
                sched.problems.append(f"[{name}] is listed twice; the first one is used")
                continue
            sched.plans[key] = plan
    return sched


def load(path) -> Schedule:
    """Read the schedule file. Never raises."""
    path = str(path)
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
    except FileNotFoundError:
        return Schedule(path=path, found=False)
    except OSError as exc:
        return Schedule(path=path, found=False, problems=[f"the schedule file could not be opened ({exc})"])
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return Schedule(path=path, found=True, problems=["the schedule file is not plain text; schedule ignored"])
    try:
        return parse_text(text, path)
    except Exception as exc:  # noqa: BLE001 - the promise above: a bad file must never break a watcher
        return Schedule(path=path, found=True, problems=[f"the schedule file could not be read ({exc}); schedule ignored"])


# --------------------------------------------------------------------------
# Time helpers (all schedule maths is in the PC's local time, without zone)


def local_from_epoch(ts) -> Optional[datetime]:
    if ts is None:
        return None
    try:
        return datetime.fromtimestamp(float(ts))
    except (OverflowError, OSError, ValueError, TypeError):
        return None


def to_local_naive(dt) -> Optional[datetime]:
    """Aware datetime -> PC local time without zone. Naive input is taken as already local."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt
    return dt.astimezone().replace(tzinfo=None)


def clock(dt: datetime) -> str:
    """9:00 AM style."""
    hour = dt.hour % 12 or 12
    return f"{hour}:{dt.minute:02d} {'AM' if dt.hour < 12 else 'PM'}"


def _clock_minute(minute_of_day: int) -> str:
    base = datetime(2000, 1, 1) + timedelta(minutes=minute_of_day % (24 * 60))
    return clock(base)


def _day_word(when: datetime, now: datetime) -> str:
    if when.date() == now.date():
        return ""
    if when.date() == now.date() + timedelta(days=1):
        return " tomorrow"
    if when.date() == now.date() - timedelta(days=1):
        return " yesterday"
    return " on " + when.strftime("%A")


def describe(plan: Optional[Plan]) -> str:
    """'runs 9:00-9:30 AM and 9:00-9:30 PM' style summary."""
    if plan is None or plan.kind == "always":
        return "runs all the time"
    days = ""
    if plan.days is not None and len(plan.days) < 7:
        days = " on " + ", ".join(DAY_NAMES[d].capitalize() for d in plan.days)
    if plan.kind == "window":
        parts = [f"{_clock_minute(s)} to {_clock_minute(s + n)}" for s, n in sorted(plan.windows)]
        text = "runs " + " and ".join(parts) + days
        if plan.every_s:
            text += f" (starts every {int(plan.every_s // 60)} minutes inside that)"
        return text
    if plan.kind == "runs_at":
        return "runs once at " + " and ".join(_clock_minute(m) for m in sorted(plan.runs_at)) + days
    return f"starts every {int(plan.every_s // 60)} minutes"


# --------------------------------------------------------------------------
# The question every watcher asks


def _windows_around(plan: Plan, now: datetime) -> List[Tuple[datetime, datetime]]:
    out = []
    today = now.date()
    for back in range(-LOOKBACK_DAYS, LOOKBACK_DAYS + 1):
        day: date = today - timedelta(days=back)
        if plan.days is not None and day.weekday() not in plan.days:
            continue
        midnight = datetime(day.year, day.month, day.day)
        for start_min, length in plan.windows:
            start = midnight + timedelta(minutes=start_min)
            out.append((start, start + timedelta(minutes=length)))
        for run_min in plan.runs_at:
            start = midnight + timedelta(minutes=run_min)
            out.append((start, start + timedelta(seconds=plan.start_s)))
    out.sort()
    return out


DEFAULT_WATCHER_LIMIT_S = 300.0


def _as_local(value) -> Optional[datetime]:
    """Naive local datetime from a naive local datetime, an aware datetime or epoch seconds."""
    if isinstance(value, datetime):
        try:
            return to_local_naive(value)
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return local_from_epoch(value)
    return None


def expect(plan: Optional[Plan], now, last_heartbeat, watcher_limit_s: Optional[float] = None) -> Expect:
    """What to expect of an agent right now. Never raises.

    now and last_heartbeat may be naive PC-local datetimes, aware datetimes or
    epoch seconds; last_heartbeat is None when the agent never wrote one. If
    anything goes wrong the answer is "runs all the time" (the old behaviour).
    """
    try:
        now_l = _as_local(now)
        if now_l is None:
            raise ValueError("no usable current time")
        limit = watcher_limit_s
        if limit is not None and (isinstance(limit, bool) or not isinstance(limit, (int, float))
                                  or not math.isfinite(limit) or limit <= 0):
            limit = None
        return _expect(plan, now_l, _as_local(last_heartbeat), limit)
    except Exception:  # a schedule problem must never silence a watcher
        return Expect(kind="always", expected_now=True, words="runs all the time",
                      last_heartbeat=_as_local(last_heartbeat))


def _expect(plan: Optional[Plan], now: datetime, last_heartbeat: Optional[datetime],
            watcher_limit_s: Optional[float] = None) -> Expect:
    """expect() without the safety net. now and last_heartbeat are naive local times.
    watcher_limit_s is the watcher's own "gone quiet" limit for this agent (Smith:
    900 s for Key, Claudia: 300 s). It is only used to tell "stopped early in its
    window" from "stopped at the end of its window"; plans with every_minutes use
    their own limit instead.
    """
    if plan is None or plan.kind == "always":
        return Expect(kind="always", expected_now=True, words="runs all the time",
                      last_heartbeat=last_heartbeat)

    if plan.kind == "every":
        limit = plan.every_s + plan.allow_s
        return Expect(kind="every", expected_now=True, limit_s=limit, words=describe(plan),
                      last_heartbeat=last_heartbeat)

    limit = (plan.every_s + plan.allow_s) if plan.every_s else None
    quiet_after = timedelta(seconds=limit or watcher_limit_s or DEFAULT_WATCHER_LIMIT_S)
    spans = _windows_around(plan, now)
    grace = timedelta(seconds=plan.start_s)

    current = None
    for start, end in spans:
        if start <= now < end:
            current = (start, end) if current is None else (min(current[0], start), max(current[1], end))
    upcoming = [s for s, _ in spans if s > now]
    next_start = min(upcoming) if upcoming else None

    def last_missed(before: datetime) -> Tuple[Optional[Tuple[datetime, datetime]], str]:
        # The most recent window/run that began before `before` and is past its grace:
        # did the agent never start in it, or (windows only) stop well before its end?
        done = [(s, e) for s, e in spans if s + grace <= before and s < before]
        if not done:
            return None, ""
        start, end = max(done)
        if last_heartbeat is None or last_heartbeat < start:
            return (start, end), "never_started"
        if plan.kind == "window" and end <= now and last_heartbeat < end - quiet_after:
            return (start, end), "stopped_early"
        return None, ""

    def missed_words(missed, reason) -> str:
        start, end = missed
        if plan.kind == "runs_at":
            return f"missed its {clock(start)}{_day_word(start, now)} run"
        span = f"{clock(start)} to {clock(end)}{_day_word(start, now)} window"
        if reason == "stopped_early":
            return f"stopped early in its {span} (last sign of life {clock(last_heartbeat)})"
        return f"missed its {span}"

    if plan.kind == "runs_at":
        due = [(s, e) for s, e in spans if s <= now]
        latest = max(due) if due else None
        starting = latest is not None and now < latest[0] + grace
        missed, reason = last_missed(latest[0] if starting else now + timedelta(microseconds=1))
        if starting:
            words = f"starting its {clock(latest[0])} run"
        elif missed:
            words = missed_words(missed, reason)
        else:
            words = "off until its next run" + (f" at {clock(next_start)}{_day_word(next_start, now)}" if next_start else "")
        return Expect(kind="runs_at", expected_now=False, starting=starting,
                      window=latest if starting else None, missed=missed, missed_reason=reason,
                      next_start=next_start, words=words, last_heartbeat=last_heartbeat)

    # kind == "window"
    if current is not None:
        start, end = current
        if now < start + grace:
            missed, reason = last_missed(start)
            return Expect(kind="window", expected_now=False, starting=True, window=current,
                          missed=missed, missed_reason=reason, next_start=next_start, limit_s=limit,
                          words=f"starting its {clock(start)} to {clock(end)} window",
                          last_heartbeat=last_heartbeat)
        return Expect(kind="window", expected_now=True, window=current, limit_s=limit,
                      next_start=next_start, last_heartbeat=last_heartbeat,
                      words=f"should be on now ({clock(start)} to {clock(end)})")

    missed, reason = last_missed(now + timedelta(microseconds=1))
    if missed:
        words = missed_words(missed, reason)
    else:
        words = "off by schedule" + (f" until {clock(next_start)}{_day_word(next_start, now)}" if next_start else "")
    return Expect(kind="window", expected_now=False, missed=missed, missed_reason=reason,
                  next_start=next_start, limit_s=limit, words=words, last_heartbeat=last_heartbeat)


def expect_for(schedule: Optional[Schedule], name: str, now: datetime,
               last_heartbeat: Optional[datetime], watcher_limit_s: Optional[float] = None) -> Expect:
    plan = schedule.plan_for(name) if schedule is not None else None
    return expect(plan, now, last_heartbeat, watcher_limit_s)
