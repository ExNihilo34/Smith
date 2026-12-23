"""Tests for the shared schedule module agent_schedule.py (identical copy in Smith and Claudia)."""

import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from smith import agent_schedule as S  # noqa: E402

FILE = os.path.join(HERE, "agent_schedule.toml")


def at(h, m=0, day=7, s=0):
    # 2026-12-07 is a Monday
    return datetime(2026, 12, day, h, m, s)


class LoadTests(unittest.TestCase):
    def test_shipped_file(self):
        sched = S.load(FILE)
        self.assertTrue(sched.found)
        self.assertEqual(sched.problems, [])
        self.assertEqual(set(sched.plans), {"key", "smith rooms", "morpheus"})
        key = sched.plan_for("KEY")
        self.assertEqual(key.windows, [(540, 30), (1260, 30)])
        self.assertEqual(sched.plan_for("Morpheus").every_s, 600)
        self.assertEqual(sched.plan_for("Morpheus").allow_s, 1200)
        self.assertIsNone(sched.plan_for("Zapp"))

    def test_missing_file(self):
        sched = S.load(os.path.join(HERE, "nope", "agent_schedule.toml"))
        self.assertFalse(sched.found)
        self.assertEqual(sched.plans, {})
        self.assertEqual(sched.problems, [])

    def test_broken_toml(self):
        sched = S.parse_text("[Key\non = 1")
        self.assertEqual(sched.plans, {})
        self.assertEqual(len(sched.problems), 1)

    def test_bad_entries_ignored_with_problems(self):
        text = (
            '[Key]\non = ["9:00-9:00"]\n'
            '[Morpheus]\nevery_minutes = "ten"\n'
            '[NineS]\nruns_at = ["25:00"]\n'
            '[Zapp]\nsomething = 1\n'
            '[Kelevra]\non = ["09:00-09:30"]\ncolour = "red"\n'
            '[Tank]\nruns_at = ["09:00"]\nevery_minutes = 5\n'
            '[Smith]\ndays = ["mon"]\nevery_minutes = 5\n'
            '[Short]\non = ["09:00-09:03"]\n'
            '[Bool]\nevery_minutes = true\n'
            'loose = 3\n'
        )
        sched = S.parse_text(text)
        self.assertEqual(set(sched.plans), {"kelevra"})
        joined = "\n".join(sched.problems)
        for word in ("[Key]", "[Morpheus]", "[NineS]", "[Zapp]", "colour", "[Tank]",
                     "[Smith]", "[Short]", "[Bool]", "loose"):
            self.assertIn(word, joined)

    def test_utf8_bom_and_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "a.toml")
            with open(p, "wb") as fh:
                fh.write(b'\xef\xbb\xbf[Key]\non = ["09:00-09:30"]\n')
            self.assertIn("key", S.load(p).plans)
            with open(p, "wb") as fh:
                fh.write(b"\xff\xfe\x00junk")
            sched = S.load(p)
            self.assertEqual(sched.plans, {})
            self.assertTrue(sched.problems)

    def test_cross_midnight_and_24(self):
        self.assertEqual(S._parse_window("23:30-00:15"), (1410, 45))
        self.assertEqual(S._parse_window("00:00-24:00"), (0, 1440))
        self.assertEqual(S._parse_window("22:00-24:00"), (1320, 120))
        with self.assertRaises(ValueError):
            S._parse_window("24:00-01:00")

    def test_default_path(self):
        self.assertTrue(S.default_path("C:/AI Agent").replace("\\", "/").endswith(
            "_schedules/agent_schedule.toml"))


class WindowTests(unittest.TestCase):
    def setUp(self):
        self.key = S.load(FILE).plan_for("Key")

    def test_off_between_windows_after_a_good_run(self):
        e = S.expect(self.key, at(14), at(9, 29))
        self.assertFalse(e.expected_now)
        self.assertIsNone(e.missed)
        self.assertEqual(e.next_start, at(21))
        self.assertIn("off by schedule until 9:00 PM", e.words)

    def test_starting_grace(self):
        e = S.expect(self.key, at(9, 3), at(21, 29, day=6))
        self.assertFalse(e.expected_now)
        self.assertTrue(e.starting)
        self.assertIsNone(e.missed)  # last night's run was fine

    def test_expected_inside_window(self):
        e = S.expect(self.key, at(9, 6), at(9, 5))
        self.assertTrue(e.expected_now)
        self.assertIsNone(e.limit_s)
        self.assertEqual(e.window, (at(9), at(9, 30)))

    def test_missed_window(self):
        e = S.expect(self.key, at(10), at(21, 29, day=6))
        self.assertFalse(e.expected_now)
        self.assertEqual(e.missed, (at(9), at(9, 30)))
        self.assertIn("missed its 9:00 AM to 9:30 AM window", e.words)

    def test_missed_carries_through_next_grace(self):
        e = S.expect(self.key, at(21, 2), at(21, 29, day=6))
        self.assertTrue(e.starting)
        self.assertEqual(e.missed, (at(9), at(9, 30)))

    def test_missed_clears_once_it_runs(self):
        e = S.expect(self.key, at(21, 7), at(21, 6))
        self.assertTrue(e.expected_now)
        self.assertIsNone(e.missed)

    def test_late_start_counts_as_run(self):
        # Jake signs in at 11:19; Key starts late and is stopped at once.
        e = S.expect(self.key, at(12), at(11, 19))
        self.assertIsNone(e.missed)

    def test_never_heartbeat(self):
        e = S.expect(self.key, at(12), None)
        self.assertEqual(e.missed, (at(9), at(9, 30)))
        e = S.expect(self.key, at(9, 10), None)
        self.assertTrue(e.expected_now)

    def test_just_after_midnight_looks_at_last_night(self):
        e = S.expect(self.key, at(0, 30), at(21, 29, day=6))
        self.assertIsNone(e.missed)
        self.assertEqual(e.next_start, at(9))
        e = S.expect(self.key, at(0, 30), at(9, 20, day=6))
        self.assertEqual(e.missed, (at(21, day=6), at(21, 30, day=6)))
        self.assertIn("yesterday", e.words)

    def test_stopped_early_in_window(self):
        # Key crashed at 9:10 and never came back: after the window it counts as a problem.
        e = S.expect(self.key, at(10), at(9, 10), watcher_limit_s=300)
        self.assertEqual(e.missed, (at(9), at(9, 30)))
        self.assertEqual(e.missed_reason, "stopped_early")
        self.assertIn("stopped early in its 9:00 AM to 9:30 AM window (last sign of life 9:10 AM)", e.words)
        # With Smith's longer limit (15 min) a 9:20 stop is not "early".
        e = S.expect(self.key, at(10), at(9, 20), watcher_limit_s=900)
        self.assertIsNone(e.missed)
        self.assertEqual(e.missed_reason, "")
        # Stopped by the 9:30 stop task: fine.
        e = S.expect(self.key, at(10), at(9, 29, s=40), watcher_limit_s=300)
        self.assertIsNone(e.missed)
        # Default watcher limit is 300 s.
        e = S.expect(self.key, at(10), at(9, 20))
        self.assertEqual(e.missed_reason, "stopped_early")

    def test_stopped_early_carries_through_next_grace_and_clears(self):
        e = S.expect(self.key, at(21, 2), at(9, 10), watcher_limit_s=300)
        self.assertTrue(e.starting)
        self.assertEqual(e.missed_reason, "stopped_early")
        e = S.expect(self.key, at(21, 8), at(21, 7), watcher_limit_s=300)
        self.assertTrue(e.expected_now)
        self.assertIsNone(e.missed)

    def test_missed_reason_never_started(self):
        e = S.expect(self.key, at(10), at(21, 29, day=6))
        self.assertEqual(e.missed_reason, "never_started")
        self.assertEqual(e.last_heartbeat, at(21, 29, day=6))

    def test_window_end_is_exclusive(self):
        e = S.expect(self.key, at(9, 30), at(9, 29))
        self.assertFalse(e.expected_now)
        self.assertIsNone(e.missed)

    def test_cross_midnight_window(self):
        plan = S.parse_text('[N]\non = ["23:30-00:30"]\n').plan_for("n")
        e = S.expect(plan, at(0, 10), at(0, 9))
        self.assertTrue(e.expected_now)
        self.assertEqual(e.window, (at(23, 30, day=6), at(0, 30)))

    def test_days_filter(self):
        plan = S.parse_text('[N]\non = ["09:00-10:00"]\ndays = ["mon", "fri"]\n').plan_for("n")
        # Sunday 2026-12-06 noon: last window Friday 12-04, which ran.
        e = S.expect(plan, at(12, day=6), at(9, 59, day=4))
        self.assertFalse(e.expected_now)
        self.assertIsNone(e.missed)
        self.assertEqual(e.next_start, at(9, day=7))
        self.assertIn("tomorrow", e.words)
        # Saturday-ish heartbeat missing for Friday's window
        e = S.expect(plan, at(12, day=6), at(9, 30, day=3))
        self.assertEqual(e.missed, (at(9, day=4), at(10, day=4)))

    def test_window_with_every(self):
        plan = S.parse_text('[M]\non = ["06:30-13:00"]\nevery_minutes = 10\n').plan_for("m")
        e = S.expect(plan, at(10), at(9, 55))
        self.assertTrue(e.expected_now)
        self.assertEqual(e.limit_s, 600 + 600)
        # After the window, "stopped early" uses the plan's own limit (20 min), not the watcher's.
        e = S.expect(plan, at(14), at(12, 45), watcher_limit_s=60)
        self.assertIsNone(e.missed)
        e = S.expect(plan, at(14), at(12, 30), watcher_limit_s=99999)
        self.assertEqual(e.missed_reason, "stopped_early")
        self.assertIn("starts every 10 minutes", S.describe(plan))


class OtherKindTests(unittest.TestCase):
    def test_always(self):
        e = S.expect(None, at(3), None)
        self.assertEqual(e.kind, "always")
        self.assertTrue(e.expected_now)
        self.assertIsNone(e.limit_s)
        self.assertEqual(S.expect_for(S.Schedule(), "Zapp", at(3), None).kind, "always")
        self.assertEqual(S.expect_for(None, "Zapp", at(3), None).kind, "always")

    def test_every(self):
        plan = S.load(FILE).plan_for("morpheus")
        e = S.expect(plan, at(3), at(2, 55))
        self.assertTrue(e.expected_now)
        self.assertEqual(e.limit_s, 1800)

    def test_runs_at(self):
        plan = S.parse_text('[R]\nruns_at = ["09:00", "21:00"]\n').plan_for("r")
        e = S.expect(plan, at(12), at(9, 1))
        self.assertFalse(e.expected_now)
        self.assertIsNone(e.missed)
        self.assertEqual(e.next_start, at(21))
        e = S.expect(plan, at(12), at(21, 1, day=6))
        self.assertEqual(e.missed[0], at(9))
        self.assertIn("missed its 9:00 AM run", e.words)
        e = S.expect(plan, at(9, 2), at(21, 1, day=6))
        self.assertTrue(e.starting)
        self.assertIsNone(e.missed)
        e = S.expect(plan, at(9, 2), at(9, 1, day=6))
        self.assertTrue(e.starting)
        self.assertEqual(e.missed[0], at(21, day=6))
        self.assertEqual(e.missed_reason, "never_started")
        # A one-off run never counts as "stopped early".
        e = S.expect(plan, at(12), at(9, 0, s=5), watcher_limit_s=1)
        self.assertIsNone(e.missed)


class HelperTests(unittest.TestCase):
    def test_clock(self):
        self.assertEqual(S.clock(at(0, 5)), "12:05 AM")
        self.assertEqual(S.clock(at(12)), "12:00 PM")
        self.assertEqual(S.clock(at(21, 30)), "9:30 PM")

    def test_describe(self):
        sched = S.load(FILE)
        self.assertEqual(S.describe(sched.plan_for("key")),
                         "runs 9:00 AM to 9:30 AM and 9:00 PM to 9:30 PM")
        self.assertEqual(S.describe(sched.plan_for("morpheus")), "starts every 10 minutes")
        self.assertEqual(S.describe(None), "runs all the time")

    def test_time_conversion(self):
        self.assertIsNone(S.local_from_epoch(None))
        self.assertIsNone(S.local_from_epoch("x"))
        ts = 1_765_000_000.0
        self.assertEqual(S.local_from_epoch(ts), datetime.fromtimestamp(ts))
        aware = datetime(2026, 12, 7, 17, 0, tzinfo=timezone.utc)
        self.assertEqual(S.to_local_naive(aware), aware.astimezone().replace(tzinfo=None))
        self.assertEqual(S.to_local_naive(at(9)), at(9))
        self.assertIsNone(S.to_local_naive(None))


class SafetyTests(unittest.TestCase):
    """A schedule problem must never make a watcher raise or go quiet."""

    def test_nan_and_inf_rejected(self):
        for setting in ("start_minutes", "every_minutes", "allow_minutes"):
            for bad in ("nan", "+nan", "-nan", "inf"):
                base = '[M]\nevery_minutes = 10\n' if setting != "every_minutes" else '[M]\n'
                if setting == "start_minutes":
                    base = '[M]\non = ["09:00-09:30"]\n'
                sched = S.parse_text(base + f"{setting} = {bad}\n")
                self.assertEqual(sched.plans, {}, (setting, bad))
                self.assertTrue(sched.problems, (setting, bad))

    def test_expect_never_raises(self):
        key = S.load(FILE).plan_for("key")
        # epoch seconds for both times
        e = S.expect(key, at(14).timestamp(), at(9, 29).timestamp())
        self.assertEqual(e.state, "off")
        # aware now, naive heartbeat
        aware = at(14).astimezone()
        e = S.expect(key, aware, at(9, 29))
        self.assertEqual(e.state, "off")
        # nonsense inputs fall back to always-on
        for now in (None, "14:00", object()):
            e = S.expect(key, now, at(9, 29))
            self.assertEqual(e.kind, "always")
            self.assertTrue(e.expected_now)
        broken = S.Plan(name="x", windows=[(540, 30)], start_s=float("nan"))
        e = S.expect(broken, at(14), at(9, 29))
        self.assertEqual(e.kind, "always")
        e = S.expect(key, at(14), at(9, 29), watcher_limit_s=float("nan"))
        self.assertEqual(e.state, "off")
        e = S.expect(key, at(14), "garbage")
        self.assertIsNotNone(e)

    def test_always_on_is_never_quieter(self):
        for now in (at(3), at(9, 10), at(21, 40)):
            for hb in (None, at(1), now):
                e = S.expect(None, now, hb, watcher_limit_s=300)
                self.assertEqual(e.state, "expected")
                self.assertIsNone(e.limit_s)


class StateTests(unittest.TestCase):
    def setUp(self):
        self.key = S.load(FILE).plan_for("Key")

    def test_missed_wins_over_starting(self):
        e = S.expect(self.key, at(21, 2), at(21, 29, day=6))
        self.assertTrue(e.starting)
        self.assertEqual(e.state, "missed")
        e = S.expect(self.key, at(21, 2), at(21, 1))
        self.assertEqual(e.state, "starting")
        e = S.expect(self.key, at(21, 6), at(21, 5))
        self.assertEqual(e.state, "expected")
        e = S.expect(self.key, at(14), at(9, 29))
        self.assertEqual(e.state, "off")
        e = S.expect(self.key, at(14), at(21, 29, day=6))
        self.assertEqual(e.state, "missed")

    def test_next_start_far_ahead(self):
        plan = S.parse_text('[N]\non = ["09:00-10:00"]\ndays = ["mon"]\n').plan_for("n")
        # Tuesday 2026-12-08 noon, ran fine on Monday
        e = S.expect(plan, at(12, day=8), at(9, 59, day=7))
        self.assertEqual(e.next_start, at(9, day=14))
        self.assertIn("on Monday", e.words)

    def test_ignored_settings_reported(self):
        sched = S.parse_text('[Key]\non = ["09:00-09:30"]\nallow_minutes = 20\n'
                             '[Morpheus]\nevery_minutes = 10\nstart_minutes = 20\n')
        self.assertIn("key", sched.plans)
        self.assertIn("morpheus", sched.plans)
        joined = "\n".join(sched.problems)
        self.assertIn("[Key] allow_minutes only works together with every_minutes", joined)
        self.assertIn("[Morpheus] start_minutes only works together with on or runs_at", joined)

    def test_money_agents_cannot_be_given_a_plan(self):
        sched = S.parse_text('[Zapp]\non = ["06:30-13:00"]\n[meowth]\nevery_minutes = 10\n[Key]\non = ["09:00-09:30"]\n')
        self.assertIsNone(sched.plan_for("Zapp"))
        self.assertIsNone(sched.plan_for("Meowth"))
        self.assertIsNotNone(sched.plan_for("Key"))
        joined = "\n".join(sched.problems)
        self.assertIn("[Zapp] trades real money and is always watched", joined)
        self.assertIn("[meowth] trades real money and is always watched", joined)
        now = datetime(2026, 12, 7, 14, 0)
        self.assertTrue(S.expect_for(sched, "Zapp", now, now - timedelta(hours=3)).expected_now)

    def test_a_huge_number_is_a_problem_line_not_a_crash(self):
        # tomllib keeps whole numbers of any size; math.isfinite() on one with 309+ digits raises OverflowError
        for text in ('[Morpheus]\nevery_minutes = 1' + '0' * 400 + '\n',
                     '[Key]\non = ["09:00-09:30"]\nstart_minutes = 1' + '0' * 320 + '\n'):
            sched = S.parse_text(text)
            self.assertEqual(sched.plans, {})
            self.assertEqual(len(sched.problems), 1)
            self.assertIn("ignored (watched all the time)", sched.problems[0])
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "agent_schedule.toml")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write('[Morpheus]\nevery_minutes = 1' + '0' * 400 + '\n[Key]\non = ["09:00-09:30"]\n')
            sched = S.load(path)
            self.assertTrue(sched.found)
            self.assertIn("key", sched.plans)
            self.assertNotIn("morpheus", sched.plans)


if __name__ == "__main__":
    unittest.main()
