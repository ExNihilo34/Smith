"""Smith 1.1.2 fix round 4 (SM-3, SM-4): Morpheus on market hours (MorpheusSchedule v1.1.0).

The v1.1.0 schedule says Morpheus is on 6:30 AM to 1:00 PM, Monday to Friday, Windows starts it every 10 minutes,
allow 20 (so 30 minutes without a heartbeat is "gone quiet"). In the replays Smith looks every 2 minutes
(engine.tick, as in test_schedule_smith.ReplayTests), Morpheus writes its heartbeat 5 seconds after each run starts
(hh:m0:05) while the PC is on, and after a sleep or a boot Windows starts ONE missed run about 10 minutes after the
PC is back (StartWhenAvailable). Fixed local times in the week of Monday 7 December 2026; every test builds its own
pretend fleet in a temporary folder and nothing under C:\\AI Agent is read.

T9 compares Key's and Smith Rooms' messages with tests/data/key_rooms_before_fix4.json. That file was made by
running record_key_and_rooms() below on the Smith 1.1.2 code from before fix round 4 (the build's
out\\before_fix4 copy, with out\\helpers\\fix4_smith_golden.py).
"""

from __future__ import annotations

import bisect
import contextlib
import hashlib
import io
import json
import re
import types
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from smith import agent_schedule, cli, engine, plans
from smith.checks import heartbeat, shared
from tests import fleet_scenarios as fs
from tests import test_schedule_smith as tss

HERE = Path(__file__).resolve().parent
GOLDEN = HERE / "data" / "key_rooms_before_fix4.json"
T = tss.T
MON, TUE, WED, FRI, MON2 = 7, 8, 9, 11, 14          # December 2026

# The [Morpheus] plan of MorpheusSchedule v1.1.0: the whole agent_schedule.toml its .ps1 writes (LF line ends).
V110_SHA256 = "58831baabe2007c665a911ea9247427b598b0c123e5674ba474f51f1e117edd2"
V110_TOML = """# When each agent is MEANT to be running.
#
# Smith and Claudia both read this file (Smith 1.1.2 and later, Claudia 3.3.1
# and later). They use it to stay quiet while an agent is off on purpose, and
# to speak up when an agent should be on but is not.
#
# Times are the PC's own clock, 24-hour style: "21:00" is 9 PM.
# An agent that is NOT listed here is expected to run all the time.
# If this file goes missing or has a mistake, the watchers simply go back to
# expecting every agent all the time (and Smith says which line it ignored).
#
# Changing this file does NOT change when Windows starts the agents. Those
# start times live in Task Scheduler. If you change one, change both.
#
# What you can write in a section:
#   on = ["09:00-09:30", "21:00-21:30"]  runs only inside these windows
#   start_minutes = 5                    minutes it may take to start (default 5;
#                                        only together with on or runs_at)
#   days = ["mon","tue","wed","thu","fri"]  only on these days (optional;
#                                        only together with on or runs_at)
#   every_minutes = 10                   Windows starts it every 10 minutes
#   allow_minutes = 20                   extra minutes before "gone quiet" (default 10;
#                                        only together with every_minutes)
#   runs_at = ["09:00", "21:00"]         a quick one-off run at these times

version = 1

# Key, the kitchen bot: Windows starts it at 9:00 AM and 9:00 PM and the task
# "Stop Key and Smith Rooms" stops it at 9:30.
[Key]
on = ["09:00-09:30", "21:00-21:30"]

# Smith's chat seat in Discord (#break_room / #meeting_room). Smith's own
# 2-minute security look is NOT listed: it runs all the time.
["Smith Rooms"]
on = ["09:00-09:30", "21:00-21:30"]

# Morpheus, the practice options bot: on weekdays Windows starts a quick look
# every 10 minutes from 6:30 AM to 12:50 PM (9:30 AM to 3:50 PM New York; the
# market is open 9:30 AM to 4:00 PM). Inside that time, 10 + 20 = 30 minutes
# without a heartbeat counts as "gone quiet". Outside it Morpheus is off on
# purpose. On Fridays it also runs at 2:15, 5:15 and 8:15 PM for its weekly
# scorecard; the watchers do not count on those extra runs.
[Morpheus]
on = ["06:30-13:00"]
days = ["mon", "tue", "wed", "thu", "fri"]
every_minutes = 10
allow_minutes = 20
"""

REPLAY_CONFIG = ("[security]\nenabled = false\n[zapp]\nenabled = false\n[meowth]\nenabled = false\n"
                 "[claudia]\nenabled = false\n[nines]\nenabled = false\n")


# ---- Morpheus's heartbeats ----------------------------------------------------------------------------------------

def grid(day: int, first=(6, 30), last=(12, 50)) -> list:
    """Morpheus's heartbeats on one weekday with the PC on: hh:m0:05 for every run from 6:30 to 12:50."""
    out, t, end = [], T(first[0], first[1], day, 5), T(last[0], last[1], day, 5)
    while t <= end:
        out.append(t)
        t += 600
    return out


def skip(beats, first: float, last: float) -> list:
    """The beats without the runs Windows did not start from `first` to `last` (the PC was off or asleep)."""
    return [b for b in beats if not first <= b - 5 <= last]


def key_last_beat(now: float, off=()) -> float:
    """Key's last heartbeat at `now`: it runs 9:01-9:29 AM and PM every day, not while the PC is off or asleep."""
    when = now
    while True:
        d = datetime.fromtimestamp(when)
        found = []
        for back in (0, 1):
            day = d.date() - timedelta(days=back)
            for hour in (9, 21):
                a = datetime(day.year, day.month, day.day, hour, 1).timestamp()
                b = datetime(day.year, day.month, day.day, hour, 29).timestamp()
                if a <= when:
                    found.append(min(when, b))
        t = max(found)
        hit = next(((a, b) for a, b in off if a <= t < b), None)
        if hit is None:
            return t
        when = hit[0] - 1


def about_morpheus(log) -> list:
    return [(now, item) for now, items, _ in log for item in items if "morpheus" in item["key"].lower()]


def alarms(log) -> list:
    """Every warning or critical item (and every "cleared"), for any agent."""
    return [(now, item) for now, items, _ in log for item in items if item["level"] in ("warning", "critical")]


class HoursCase(tss.ScheduleCase):
    """A pretend fleet with the v1.1.0 schedule file."""

    def setUp(self):
        super().setUp()
        self.write_schedule(V110_TOML)
        (self.home / "config.toml").write_text(REPLAY_CONFIG, encoding="utf-8")

    def replay(self, start, end, beats=None, off=(), key_runs=None, key_base=tss.YESTERDAY_END, changes=(),
               light=False):
        """[(time, items, {open flag key: title})] for every look (engine.tick every 2 minutes).

        beats: Morpheus's heartbeat times, its last one before `start` included (None: always 400 s old, as in
        tss.ReplayTests). off: (start, end) ranges with the PC off or asleep: no look inside, and the next look is
        at the end of the range. key_runs None: Key runs 9:01-9:29 AM and PM (key_last_beat); else as in
        tss.ReplayTests (key_base is its last heartbeat before). changes: [(time, fn)], fn() runs once before the
        first look at or after that time. light: a fleet with Morpheus only (the other agents' "cannot find the
        folder" warnings are not looked at), for the three-day replay.
        """
        notifier = tss.FakeNotifier()
        log = []
        beats = sorted(beats) if beats is not None else None
        todo = sorted(changes, key=lambda c: c[0])
        if light:
            fs.put(self.root, "Morpheus/CURRENT", "Morpheus_v1.1.0\r\n", fs.NOW - 86400)
            fs.put(self.root, "Morpheus/Morpheus_v1.1.0/README.md", "x", fs.NOW - 86400)
        else:
            self.at(start, key_base)                    # folders and CURRENT files once
            if beats is not None:
                (self.root / fs.HB["Morpheus"]).unlink()   # only the given beats count
        written = None
        now = start
        while now <= end:
            gap = next(((a, b) for a, b in off if a <= now < b), None)
            if gap is not None:
                now = gap[1]
                continue
            while todo and todo[0][0] <= now:
                todo.pop(0)[1]()
            if beats is None:
                beat = now - 400
            else:
                i = bisect.bisect_right(beats, now)
                beat = beats[i - 1] if i else None
            if beat is not None and beat != written:
                fs.put(self.root, fs.HB["Morpheus"], {"version": "1.1.0", "last_check": fs.iso(beat), "messages": 0},
                       beat)
                written = beat
            if not light:
                for name in ("Zapp", "Meowth", "Claudia", "NineS"):
                    ts = now - 20
                    fs.put(self.root, fs.HB[name], {"ts": fs.iso(ts), "version": fs.VERSIONS[name], "pid": 1}, ts)
                if key_runs is None:
                    kb = key_last_beat(now, off)
                else:
                    kb = key_base
                    for a, b in key_runs:
                        if a <= now:
                            kb = max(kb, min(now, b))
                fs.put(self.root, tss.KEY_HB, {"ts": fs.iso(kb), "version": "2.1.0", "pid": 7}, kb)
            result = engine.tick(self.home, root=self.root, now=now, notifier=notifier, quiet=True)
            state = json.loads((self.home / "data" / "state.json").read_text(encoding="utf-8"))
            log.append((now, result["items"], {k: v["title"] for k, v in state.get("open", {}).items()}))
            now += 120
        return log

    def assert_nothing(self, log) -> None:
        self.assertEqual(about_morpheus(log), [], "nothing about Morpheus")
        self.assertEqual(alarms(log), [], "no warning at all")
        self.assertFalse([k for _, _, open_flags in log for k in open_flags if "Morpheus" in k])


class ScheduleFileTests(unittest.TestCase):
    def test_the_embedded_toml_is_the_v110_file(self):
        self.assertEqual(hashlib.sha256(V110_TOML.encode("utf-8")).hexdigest(), V110_SHA256)
        sched = agent_schedule.parse_text(V110_TOML)
        self.assertEqual(sched.problems, [])
        plan = sched.plan_for("Morpheus")
        self.assertEqual((plan.kind, plan.windows, plan.days, plan.every_s, plan.allow_s),
                         ("window", [(390, 390)], (0, 1, 2, 3, 4), 600.0, 1200.0))


# ---- SM-3: no false alarm after a sleep or a boot (T1-T8) ---------------------------------------------------------

class SleepAndBootTests(HoursCase):
    def test_t1_a_normal_weekday_posts_nothing(self):
        log = self.replay(T(6, day=TUE), T(14, day=TUE), grid(MON) + grid(TUE))
        self.assertEqual(len(log), 241)
        self.assert_nothing(log)

    def test_t2_asleep_9_05_to_10_30_with_the_catch_up_run_at_10_40_posts_nothing(self):
        beats = grid(MON) + skip(grid(TUE), T(9, 10, TUE), T(10, 30, TUE)) + [T(10, 40, TUE, 10)]
        log = self.replay(T(8, 30, TUE), T(12, day=TUE), beats, off=[(T(9, 5, TUE), T(10, 30, TUE))])
        self.assert_nothing(log)

    def test_t3_same_sleep_pessimistic_only_the_catch_up_then_10_50_posts_nothing(self):
        beats = grid(MON) + skip(grid(TUE), T(9, 10, TUE), T(10, 40, TUE)) + [T(10, 40, TUE, 10)]
        log = self.replay(T(8, 30, TUE), T(12, day=TUE), beats, off=[(T(9, 5, TUE), T(10, 30, TUE))])
        self.assert_nothing(log)

    def test_t4_asleep_12_25_to_14_00_with_the_catch_up_run_at_14_10_posts_nothing(self):
        beats = grid(MON) + skip(grid(TUE), T(12, 30, TUE), T(12, 50, TUE)) + [T(14, 10, TUE, 10)]
        log = self.replay(T(11, day=TUE), T(15, day=TUE), beats, off=[(T(12, 25, TUE), T(14, day=TUE))])
        self.assert_nothing(log)

    def test_t5_boot_at_10_07_after_a_night_off_and_the_10_10_run_skipped_posts_nothing(self):
        beats = (grid(MON) + grid(TUE) + skip(grid(WED), T(6, 30, WED), T(10, 10, WED))
                 + [T(10, 17, WED, 10)])
        log = self.replay(T(12, day=TUE), T(13, 30, WED), beats, off=[(T(18, day=TUE), T(10, 7, WED))])
        self.assertIn(T(10, 7, WED), [now for now, _, _ in log], "the first look is at the sign-in")
        self.assert_nothing(log)

    def test_t8_friday_evening_runs_and_the_weekend_post_nothing(self):
        beats = (grid(FRI) + [T(14, 15, FRI, 5), T(17, 15, FRI, 5), T(20, 15, FRI, 5)] + grid(MON2))
        log = self.replay(T(12, day=FRI), T(7, day=MON2), beats, light=True)
        self.assertEqual(len(log), 2011)
        self.assertEqual(about_morpheus(log), [])
        self.assertFalse([k for _, _, open_flags in log for k in open_flags if "Morpheus" in k])


class StillReportedTests(HoursCase):
    """SM-3 never hides a death: a dead Morpheus is still one warning (T6, T7) and a death across 1 PM too."""

    def test_t6_dead_from_10_23_with_the_pc_on_is_one_warning_at_10_54_then_cleared(self):
        beats = grid(MON) + [b for b in grid(TUE) if b <= T(10, 20, TUE, 5) or b >= T(11, 30, TUE, 5)]
        log = self.replay(T(9, day=TUE), T(12, day=TUE), beats)
        posted = [(now, i["key"], i["level"], bool(i.get("cleared"))) for now, i in about_morpheus(log)]
        self.assertEqual(posted, [(T(10, 54, TUE), "heartbeat.Morpheus.stale", "warning", False),
                                  (T(11, 34, TUE), "heartbeat.Morpheus.stale", "warning", True)])
        warning = about_morpheus(log)[0][1]["text"]
        self.assertIn("Morpheus has gone quiet", warning)
        self.assertIn("(it normally reports every 10 minutes from 6:30 AM to 1:00 PM on weekdays)", warning)
        self.assertIn("Do not run start_morpheus.bat: that sets Morpheus back to running all day, every day.", warning)
        self.assertNotIn("It should be on", warning)
        self.assertEqual([i for _, i in alarms(log) if "Morpheus" not in i["key"]], [])

    def test_t7_dead_from_9_00_and_asleep_9_05_to_10_30_is_one_warning_by_10_46(self):
        beats = grid(MON) + [b for b in grid(TUE) if b <= T(8, 50, TUE, 5)]
        log = self.replay(T(8, day=TUE), T(11, 30, TUE), beats, off=[(T(9, 5, TUE), T(10, 30, TUE))])
        posted = [(now, i["key"], bool(i.get("cleared"))) for now, i in about_morpheus(log)]
        # first look after the wake 10:30 + every 10 min + 2 min = 10:42 (first finding), confirmed at 10:44
        self.assertEqual(posted, [(T(10, 44, TUE), "heartbeat.Morpheus.stale", False)])
        self.assertLessEqual(posted[0][0], T(10, 46, TUE))
        self.assertEqual(log[-1][2]["heartbeat.Morpheus.stale"], "Morpheus has gone quiet")

    def test_dead_from_12_23_and_asleep_12_25_to_14_00_is_one_stopped_warning_at_14_14(self):
        beats = grid(MON) + [b for b in grid(TUE) if b <= T(12, 20, TUE, 5)]
        log = self.replay(T(11, day=TUE), T(15, day=TUE), beats, off=[(T(12, 25, TUE), T(14, day=TUE))])
        posted = [(now, i["key"], bool(i.get("cleared"))) for now, i in about_morpheus(log)]
        self.assertEqual(posted, [(T(14, 14, TUE), "heartbeat.Morpheus.stale", False)])
        self.assertEqual(log[-1][2]["heartbeat.Morpheus.stale"], "Morpheus stopped at 12:20 PM, before its 1:00 PM end")


class BackAfterDueTests(HoursCase):
    def test_only_a_gap_that_ended_after_the_next_run_was_due(self):
        sched = agent_schedule.parse_text(V110_TOML)
        plan = sched.plan_for("Morpheus")
        ctx = self.ctx(T(10, 30, TUE))
        hb = T(9, 0, TUE, 5)
        self.assertIsNone(heartbeat._back_after_due(ctx, plan, hb), "no gap recorded")
        self.state["away"] = [[T(9, 4, TUE), T(9, 11, TUE, 5)]]                  # ended at 9:10:05 + 60 s
        self.assertIsNone(heartbeat._back_after_due(ctx, plan, hb))
        self.state["away"] = [[T(9, 4, TUE), T(9, 11, TUE, 6)]]
        self.assertEqual(heartbeat._back_after_due(ctx, plan, hb), (T(9, 4, TUE), T(9, 11, TUE, 6)))
        self.state["away"] = [[T(9, 4, TUE), T(10, 30, TUE)], [T(1, day=TUE), T(6, day=TUE)], ["x", None]]
        self.assertEqual(heartbeat._back_after_due(ctx, plan, hb), (T(9, 4, TUE), T(10, 30, TUE)), "the latest")
        self.assertIsNone(heartbeat._back_after_due(ctx, plan, None))
        self.assertIsNone(heartbeat._back_after_due(ctx, sched.plan_for("Key"), hb), "Key has no every_minutes")
        shipped = agent_schedule.parse_text(tss.SHIPPED_TOML.read_text(encoding="utf-8")).plan_for("Morpheus")
        self.assertIsNotNone(heartbeat._back_after_due(ctx, shipped, hb), "the every-only plan gets the wait too")


# ---- SM-4: words --------------------------------------------------------------------------------------------------

class WordsTests(HoursCase):
    def plan(self, name: str = "Morpheus", text: str | None = None):
        return agent_schedule.parse_text(V110_TOML if text is None else text).plan_for(name)

    def test_span_words(self):
        self.assertEqual(plans.span_words(self.plan()), "from 6:30 AM to 1:00 PM on weekdays")
        self.assertEqual(plans.span_words(self.plan("Key")), "from 9:00 AM to 9:30 AM and from 9:00 PM to 9:30 PM")
        other = '[X]\non = ["08:00-09:00"]\ndays = ["sat", "mon"]\n'
        self.assertEqual(plans.span_words(self.plan("X", other)), "from 8:00 AM to 9:00 AM on Mon, Sat")
        shipped = tss.SHIPPED_TOML.read_text(encoding="utf-8")
        self.assertEqual(plans.span_words(self.plan(text=shipped)), "")
        self.assertEqual(plans.span_words(None), "")

    def test_cadence_and_hint(self):
        plan = self.plan()
        self.assertEqual(heartbeat._cadence("Morpheus", plan), "every 10 minutes from 6:30 AM to 1:00 PM on weekdays")
        self.assertEqual(heartbeat._hint("Morpheus", plan),
                         "Its Windows task 'Morpheus' should start it every 10 minutes from 6:30 AM to 1:00 PM on "
                         "weekdays. Do not run start_morpheus.bat: that sets Morpheus back to running all day, every "
                         "day. Tell Claude if this stays.")
        shipped = self.plan(text=tss.SHIPPED_TOML.read_text(encoding="utf-8"))
        self.assertEqual(heartbeat._cadence("Morpheus", shipped), "every 10 minutes")
        self.assertEqual(heartbeat._hint("Morpheus", shipped), heartbeat.HINT["Morpheus"])
        self.assertEqual(heartbeat._cadence("Key", self.plan("Key")), "every minute while it is on, 9:00 to 9:30 AM and PM")
        self.assertEqual(heartbeat._hint("Key", self.plan("Key")),
                         "Open the Key app to see if it is running. Windows starts it at 9:00 AM and 9:00 PM "
                         "(task 'Key') and stops it at 9:30 AM and 9:30 PM.")

    def look_twice(self, first: float, last_beat: float):
        for now in (first, first + 120):
            ctx, items = self.see(now, T(9, 29, day=datetime.fromtimestamp(now).day), Morpheus=now - last_beat)
        return ctx, items

    def test_a_weekday_without_any_run_is_did_not_run(self):
        ctx, items = self.look_twice(T(14, day=TUE), T(12, 50, MON, 5))
        flag = self.find(ctx, "heartbeat.Morpheus.stale")
        self.assertEqual(flag.title, "Morpheus did not run from 6:30 AM to 1:00 PM")
        self.assertTrue(flag.detail.startswith(
            "Morpheus is meant to run from 6:30 AM to 1:00 PM (Windows task 'Morpheus'), but I saw no sign of life "
            "from it then. Its last sign of life was 25.2 hours ago (12:50 PM yesterday). It runs next at 6:30 AM "
            "tomorrow."), flag.detail)
        self.assertIn("If the PC was off or asleep the whole time, nothing is wrong. Its Windows task 'Morpheus' "
                      "should start it every 10 minutes from 6:30 AM to 1:00 PM on weekdays.", flag.detail)
        self.assertEqual([i["key"] for i in items if "Morpheus" in i["key"]], ["heartbeat.Morpheus.stale"])

    def test_the_day_after_says_yesterday(self):
        ctx, _ = self.look_twice(T(5, day=WED), T(12, 50, MON, 5))
        self.assertEqual(self.find(ctx, "heartbeat.Morpheus.stale").title,
                         "Morpheus did not run from 6:30 AM to 1:00 PM yesterday")

    def test_a_weekday_with_the_pc_off_is_one_info_note(self):
        engine.record_away(self.state, T(5, day=TUE), T(14, day=TUE))
        ctx, items = self.see(T(14, day=TUE), T(9, 29, TUE), Morpheus=T(14, day=TUE) - T(12, 50, MON, 5))
        events = [f for f in ctx.findings if f.kind == "event" and f.agent == "Morpheus"]
        self.assertEqual([(f.key, f.level) for f in events], [(f"heartbeat.Morpheus.away.{int(T(6, 30, TUE))}", "info")])
        self.assertEqual(events[0].title, "Morpheus did not run from 6:30 AM to 1:00 PM because the PC was off or "
                                          "asleep. It runs again at 6:30 AM tomorrow.")
        self.assertIsNone(self.find(ctx, "heartbeat.Morpheus.stale"))

    def test_stopped_before_the_end_names_the_last_run_and_the_catch_up(self):
        ctx, _ = self.look_twice(T(14, day=TUE), T(12, 20, TUE, 5))
        flag = self.find(ctx, "heartbeat.Morpheus.stale")
        self.assertEqual(flag.title, "Morpheus stopped at 12:20 PM, before its 1:00 PM end")
        self.assertEqual(flag.detail,
                         "Its last sign of life was at 12:20 PM, 1.7 hours ago. It runs next at 6:30 AM tomorrow. "
                         "If the PC was off or asleep soon after 12:20 PM, Windows should have started it once about "
                         "10 minutes after the PC came back, and that has not happened. If this stays, tell Claude. "
                         + heartbeat._hint("Morpheus", self.plan()))


# ---- T9: Key and Smith Rooms say exactly what they said before fix round 4 -----------------------------------------

DEAD_SINCE = T(9, 29, day=6)

# (name, start, end, key_runs, off, key_base, switch_at)
KEY_SCENARIOS = [
    ("missed_then_cleared", T(8, 56), T(21, 12), [(T(21, 1), T(21, 29))], [(T(9, 40) + 1, T(20, 58))],
     tss.YESTERDAY_END, None),
    ("stopped_early", T(8, 50), T(10), [(T(9), T(9, 16))], [], tss.YESTERDAY_END, None),
    ("gone_quiet_in_window", T(8, 58), T(9, 40), [(T(9, 1), T(9, 5))], [], tss.YESTERDAY_END, None),
    ("away_never_started", T(8, 40), T(9, 50), [], [(T(8, 50) + 1, T(9, 40))], tss.YESTERDAY_END, None),
    ("away_stopped_early", T(8, 58), T(10), [(T(9, 1), T(9, 10))], [(T(9, 10) + 1, T(9, 50))],
     tss.YESTERDAY_END, None),
    ("starting_late", T(8, 44), T(9, 40), [(T(9, 17), T(9, 29))], [(T(8, 50) + 1, T(9, 12))],
     tss.YESTERDAY_END, None),
    ("open_flag_overnight", T(20, 58, day=6), T(9, 30), [], [(T(21, 20, day=6), T(9, 3, s=10))], DEAD_SINCE, None),
    ("switch_after_sleep", T(8, 58), T(21, 10), [(T(9), T(9, 11))], [(T(9, 12), T(12)), (T(13, 10) + 1, T(20, 56))],
     tss.YESTERDAY_END, T(13)),
]
STATUS_CASES = [("14:00", T(14), T(9, 29)), ("9:20", T(9, 20), T(9)), ("9:02 fresh", T(9, 2), T(9, 1, s=40)),
                ("9:02 none", T(9, 2), tss.YESTERDAY_END)]
EPOCH = re.compile(r"\b1[0-9]{9}\b")


def _stamp(text: str) -> str:
    """Epoch numbers in flag keys as local clock words, so the record does not depend on the PC's time zone."""
    return EPOCH.sub(lambda m: datetime.fromtimestamp(int(m.group())).strftime("%m-%d %H:%M:%S"), text)


class _Recorder(HoursCase):
    """Runs one T9 scenario in its own pretend fleet (not a test by itself)."""

    def record(self):  # the method name unittest needs to build the object; never collected as a test
        return None

    def key(self, toml: str, scenario) -> list:
        name, start, end, key_runs, off, base, switch_at = scenario
        self.write_schedule(toml)
        changes = []
        if switch_at is not None:
            def switch():
                fs.put(self.root, "Key_v2.3.0/README.md", "x", switch_at)
                fs.put(self.root, "Key_v1.0.0/CURRENT", "Key_v2.3.0\n", switch_at)
            changes = [(switch_at, switch)]
        log = self.replay(start, end, key_runs=key_runs, off=off, key_base=base, changes=changes)
        posted = [[int(now - start), _stamp(i["key"]), i["level"], bool(i.get("cleared")), i["text"]]
                  for now, items, _ in log for i in items]
        titles, last = [], None                    # the open flags' titles whenever they change
        for now, _, open_flags in log:
            shown = {_stamp(k): v for k, v in sorted(open_flags.items())}
            if shown != last:
                titles.append([int(now - start), shown])
                last = shown
        return [posted, titles]

    def desk(self, toml: str) -> list:
        self.write_schedule(toml)
        out = []
        for when in [T(9, m) for m in range(0, 18, 2)] + [T(14, m) for m in range(0, 32, 4)]:
            fs.partners(self.root, when, {})
            self.put("fleet/partners/desk_Smith.json", {"agent": "Smith", "time": tss.YESTERDAY_END,
                                                         "desk": {"what": "made up"}}, mtime=tss.YESTERDAY_END)
            path = self.home / "data" / "rooms_status.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"time": fs.iso(when - 20), "break_room": "on", "meeting_room": "on"}),
                            encoding="utf-8")
            ctx, items = self.see(when, when - 30 if when < T(10) else T(9, 29), checks=(heartbeat.run, shared.run))
            found = self.find(ctx, "shared.desk.stale.Smith")
            out.append([datetime.fromtimestamp(when).strftime("%H:%M"),
                        None if found is None else [found.level, found.title, found.detail],
                        [[_stamp(i["key"]), i["level"], i["text"]] for i in items if "Smith" in i["key"]]])
        return out

    def status(self, toml: str, now: float, rooms_time: float) -> list:
        self.write_schedule(toml)
        (self.home / "config.toml").write_text("[rooms]\nenabled = true\n", encoding="utf-8")
        data = self.home / "data"
        data.mkdir(parents=True, exist_ok=True)
        (data / "status.json").write_text(json.dumps({
            "version": "1.1.2", "time": fs.iso(now - 60), "discord": "test", "messages_today": 0,
            "messages_waiting": 0, "open_flags": 0, "open_critical": 0, "flags": [],
            "agents": {"Key": {"state": "off", "version": "2.1.0", "heartbeat_age_s": now - T(9, 29),
                               "words": "off by schedule until 9:00 PM"}}}), encoding="utf-8")
        (data / "rooms_status.json").write_text(json.dumps({
            "time": fs.iso(rooms_time), "break_room": "on", "meeting_room": "on", "voice": "on",
            "model": "m", "spent_today_usd": 0.01, "daily_cap_usd": 0.3}), encoding="utf-8")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cli.cmd_status(types.SimpleNamespace(home=str(self.home), root=str(self.root), now=now))
        return [line for line in out.getvalue().splitlines() if "Key" in line or "Rooms" in line or "rooms" in line]


def record_key_and_rooms() -> dict:
    """Every Key and Smith Rooms message of the T9 scenarios, with the shipped schedule and with v1.1.0."""
    tomls = {"shipped": tss.SHIPPED_TOML.read_text(encoding="utf-8"), "v1.1.0": V110_TOML}
    out = {}

    def run(fn, *args):
        case = _Recorder("record")
        case.setUp()
        try:
            return fn(case, *args)
        finally:
            case.tearDown()

    for label, toml in tomls.items():
        for scenario in KEY_SCENARIOS:
            out[f"{label} key {scenario[0]}"] = run(_Recorder.key, toml, scenario)
        out[f"{label} rooms desk"] = run(_Recorder.desk, toml)
        for name, now, rooms_time in STATUS_CASES:
            out[f"{label} rooms status {name}"] = run(_Recorder.status, toml, now, rooms_time)
    return out


class KeyAndRoomsTests(unittest.TestCase):
    def test_t9_key_and_smith_rooms_messages_are_byte_identical_to_before_fix_round_4(self):
        golden = json.loads(GOLDEN.read_text(encoding="utf-8"))
        got = record_key_and_rooms()
        self.assertEqual(sorted(got), sorted(golden))
        for name in golden:
            self.assertEqual(got[name], golden[name], f"{name} differs from before fix round 4")
        # The scenarios really cover Key's warnings, notes and clears, and the rooms' lines.
        texts = json.dumps(golden, ensure_ascii=False)
        for words in ("Key missed its 9:00 AM run", "stopped early in its 9:00 AM run", "Key has gone quiet",
                      "did not happen while the PC was off or asleep", "ended at 9:10 AM when the PC went off",
                      "cleared after", "was switched from 2.1.0 to 2.3.0", "Smith Rooms",
                      "off by schedule until 9:00 PM", "The rooms program has not reported"):
            self.assertIn(words, texts)


if __name__ == "__main__":
    unittest.main()
