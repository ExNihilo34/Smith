"""Tests for the Morpheus (practice money) check. All fleet files here are made up."""

from __future__ import annotations

import json
import unittest

from smith import util
from smith.checks import morpheus
from tests.helpers import FleetCase

LOG = "Morpheus/logs/morpheus.log"
STATE = "Morpheus/data/state.json"


def track(name="SPY-Base", **extra):
    out = {"name": name, "symbol": "SPY",
           "params": {"delta": 0.30, "target_dte": 45, "take_profit": 0.50, "exit_dte": 21, "stop_multiple": 3.0},
           "start_cash": 75000, "cash": 75000.0, "max_dd": 0, "position": None, "trades": [],
           "stops_in_row": 0, "paused": None}
    out.update(extra)
    return out


class MorpheusCase(FleetCase):
    def setUp(self):
        super().setUp()
        self.put("Morpheus/CURRENT", "Morpheus_v1.1.0\r\n")
        self.put("Morpheus/Morpheus_v1.1.0/run_morpheus.py", "")
        self.put(LOG, "2026-11-25 20:33:21,528 INFO HTTP Request: POST https://example.invalid/mcp \"HTTP/1.1 200 OK\"\n")
        self.health(300)

    def health(self, age_s: float, now: float | None = None):
        ts = (self.now if now is None else now) - age_s
        self.put("Morpheus/data/health.json", {"version": "1.1.0", "last_check": util.iso(ts), "messages": 0}, mtime=ts)

    def state_file(self, tracks, **top):
        body = {"version": "1.1.0", "created": "2026-11-27", "tracks": tracks, "alerted_stale": False, "alerted_signin": False}
        body.update(top)
        self.put(STATE, body)

    def run_m(self, now=None, first_run=False):
        return self.look(morpheus.run, now=now, first_run=first_run)


class TestQuiet(MorpheusCase):
    def test_quiet_without_state_file(self):
        self.assertEqual(self.keys(self.run_m(first_run=True)), set())
        self.assertEqual(self.keys(self.run_m(now=self.now + 120)), set())

    def test_quiet_with_healthy_state_and_improves_words(self):
        self.state_file([track("SPY-Base"), track("SPY-Safer", position={"id": 1, "strike": 600}),
                         track("SPY-Old", retired="2026-12-20", paused="old", cash=-5)])
        ctx = self.ctx()
        ctx.agents["Morpheus"] = {"state": "ok", "version": "1.1.0", "age_s": 300, "words": "running"}
        morpheus.run(ctx)
        self.assertEqual(self.keys(ctx), set())
        self.assertEqual(ctx.agents["Morpheus"]["words"], "running, 2 practice variants, 1 holding a put")

    def test_no_folder_no_noise(self):
        import shutil
        shutil.rmtree(self.root / "Morpheus")
        self.assertEqual(self.keys(self.run_m()), set())

    def test_nothing_outside_home_is_touched(self):
        self.state_file([track(paused="3 stops in a row")])
        self.run_m()
        self.append(LOG, "2026-11-27 10:01:12,000 ERROR Check failed: boom\nTraceback (most recent call last):\n")
        before = self.snapshot_outside_home()
        self.run_m(now=self.now + 120)
        self.assertEqual(before, self.snapshot_outside_home())


class TestLog(MorpheusCase):
    def test_history_is_not_replayed_on_first_look(self):
        self.append(LOG, "2026-11-25 20:40:00,000 ERROR Check failed: old trouble\nTraceback (most recent call last):\n")
        self.assertEqual(self.keys(self.run_m(first_run=True)), set())
        self.assertEqual(self.keys(self.run_m(now=self.now + 120)), set())

    def test_check_failed_is_one_flag_while_it_lasts(self):
        self.run_m()
        self.append(LOG, "2026-11-27 10:01:12,000 ERROR Check failed: KeyError 'bid' for id 123456789012345678\n"
                         "Traceback (most recent call last):\n  File \"app.py\", line 1\nKeyError: 'bid'\n")
        ctx = self.run_m(now=self.now + 120)
        self.assertEqual(self.keys(ctx), {"morpheus.failing"})
        f = self.find(ctx, "morpheus.failing")
        self.assertEqual(f.level, "warning")
        self.assertIn("Check failed", f.detail)
        self.assertNotIn("123456789012345678", f.detail)
        self.assertEqual(len(ctx.findings), 1)
        # No new lines: the same single flag stays up until its next 10-minute check.
        self.assertEqual(self.keys(self.run_m(now=self.now + 240)), {"morpheus.failing"})
        self.append(LOG, "2026-11-27 10:11:12,000 ERROR Check failed: again\n")
        ctx = self.run_m(now=self.now + 720)
        self.assertEqual([f.key for f in ctx.findings], ["morpheus.failing"])

    def test_failure_clears_after_a_good_check(self):
        self.run_m()
        self.append(LOG, "2026-11-27 10:01:12,000 ERROR Check failed: boom\n")
        self.assertEqual(self.keys(self.run_m(now=self.now + 120)), {"morpheus.failing"})
        self.health(20, now=self.now + 720)
        self.assertEqual(self.keys(self.run_m(now=self.now + 720)), set())

    def test_failure_fades_if_the_log_goes_silent(self):
        self.run_m()
        self.append(LOG, "Traceback (most recent call last):\n")
        self.assertEqual(self.keys(self.run_m(now=self.now + 120)), {"morpheus.failing"})
        self.assertEqual(self.keys(self.run_m(now=self.now + 120 + 1400)), {"morpheus.failing"})
        self.assertEqual(self.keys(self.run_m(now=self.now + 120 + 1600)), set())

    def test_sign_in_needed(self):
        self.run_m()
        self.append(LOG, "2026-11-27 10:01:12,000 WARNING Robinhood sign-in needed: token=abcdefgh12345678\n")
        ctx = self.run_m(now=self.now + 120)
        self.assertEqual(self.keys(ctx), {"morpheus.signin"})
        f = self.find(ctx, "morpheus.signin")
        self.assertEqual(f.level, "warning")
        self.assertNotIn("abcdefgh12345678", f.title + f.detail)

    def test_3280_the_sign_in_flag_stays_until_a_good_check_not_until_the_next_morning(self):
        day = 86400
        self.state_file([track()], last_ok=util.iso(self.now - 7 * day))
        self.run_m()
        self.append(LOG, "2026-11-27 10:01:12,000 WARNING Robinhood sign-in needed: double-click signin_morpheus.bat\n")
        self.assertEqual(self.keys(self.run_m(now=self.now + 120)), {"morpheus.signin"})
        # the afternoon: the log is silent and the hold time is long over
        self.assertEqual(self.keys(self.run_m(now=self.now + 6 * 3600)), {"morpheus.signin"})
        # next morning Morpheus starts again and writes its health file before it fails: that is not a good check
        self.health(60, now=self.now + day)
        ctx = self.run_m(now=self.now + day)
        self.assertEqual(self.keys(ctx), {"morpheus.signin"})
        self.assertIn("not listed separately", self.find(ctx, "morpheus.signin").detail)
        # the owner signs in: Morpheus has a good check
        self.state_file([track()], last_ok=util.iso(self.now + day + 600))
        self.assertEqual(self.keys(self.run_m(now=self.now + day + 720)), set())
        self.assertEqual(self.keys(self.run_m(now=self.now + day + 840)), set(), "and it stays away")

    def test_3280_morpheus_own_mark_keeps_the_flag_and_silence_lets_go_after_five_days(self):
        day = 86400
        self.state_file([track()], alerted_signin=True)
        self.assertEqual(self.keys(self.run_m()), {"morpheus.signin"})
        self.state_file([track()], alerted_signin=False)            # Morpheus wipes its mark every morning
        self.assertEqual(self.keys(self.run_m(now=self.now + day)), {"morpheus.signin"})
        self.assertEqual(self.keys(self.run_m(now=self.now + 4.9 * day)), {"morpheus.signin"})
        self.assertEqual(self.keys(self.run_m(now=self.now + 5.1 * day)), set(), "no fresh sign for five days: let go")
        self.state_file([track()], alerted_signin=True)
        self.assertEqual(self.keys(self.run_m(now=self.now + 5.2 * day)), {"morpheus.signin"}, "a new sign opens it again")

    def test_ordinary_lines_are_ignored(self):
        self.run_m()
        self.append(LOG, "2026-11-27 10:01:12,000 INFO No fresh prices (market holiday or data delay); nothing to do\n"
                         "2026-11-27 10:01:13,000 INFO HTTP Request: POST x \"HTTP/1.1 401 Unauthorized\"\n")
        self.assertEqual(self.keys(self.run_m(now=self.now + 120)), set())


class TestState(MorpheusCase):
    def test_paused_variant(self):
        self.state_file([track("SPY-Base"), track("SPY-Bolder", paused="3 stops in a row")])
        ctx = self.run_m()
        f = self.find(ctx, "morpheus.paused")
        self.assertEqual((f.level, f.confirm), ("warning", 2))
        self.assertIn("SPY-Bolder", f.detail)
        self.assertEqual(self.keys(ctx), {"morpheus.paused"})

    def test_rulebook_out_of_range(self):
        bad = track("SPY-v9")
        bad["params"].update(delta=0.60, exit_dte=49, target_dte=42)
        self.state_file([track(), bad])
        ctx = self.run_m()
        f = self.find(ctx, "morpheus.rulebook")
        self.assertEqual(f.level, "warning")
        self.assertIn("delta is 0.6", f.detail)
        self.assertEqual(self.keys(ctx), {"morpheus.rulebook"})

    def test_edge_of_range_is_fine(self):
        ok = track()
        ok["params"].update(delta=0.45, target_dte=56, take_profit=0.9, exit_dte=28, stop_multiple=2.0)
        self.state_file([ok])
        self.assertEqual(self.keys(self.run_m()), set())

    def test_impossible_cash(self):
        self.put(STATE, '{"tracks": [{"name": "XLF-Base", "cash": -12.5}, {"name": "XLF-Safer", "cash": NaN}]}')
        ctx = self.run_m()
        f = self.find(ctx, "morpheus.cash")
        self.assertEqual(f.level, "warning")
        self.assertIn("XLF-Base", f.detail)
        self.assertIn("XLF-Safer", f.detail)

    def test_own_alarm_marks(self):
        self.state_file([track()], alerted_signin=True, alerted_stale=True)
        ctx = self.run_m()
        self.assertEqual(self.keys(ctx), {"morpheus.signin", "morpheus.stuck"})

    def test_3320_the_fleet_line_names_the_cause_while_the_sign_in_is_missing(self):
        self.state_file([track()], alerted_signin=True)
        ctx = self.ctx()
        ctx.agents["Morpheus"] = {"state": "warning", "version": "1.2.1", "words": "stopped early in its window"}
        morpheus.run(ctx)
        self.assertIn("sign in to Robinhood", ctx.agents["Morpheus"]["words"])
        self.assertEqual(ctx.agents["Morpheus"]["state"], "warning", "the colour is still heartbeat's call")
        self.state_file([track()])
        self.state["mem"]["morpheus"].clear()
        ctx = self.ctx()
        ctx.agents["Morpheus"] = {"state": "ok", "version": "1.2.1", "words": "running"}
        morpheus.run(ctx)
        self.assertNotIn("sign in", ctx.agents["Morpheus"]["words"])

    def test_unreadable_state_needs_three_looks(self):
        self.put(STATE, '{"tracks": [')
        ctx = self.run_m()
        f = self.find(ctx, "morpheus.state.unreadable")
        self.assertEqual((f.level, f.confirm), ("warning", 3))

    def test_garbage_never_raises_and_never_exceeds_warning(self):
        shapes = [[], "text", 7, {"tracks": "no"}, {"tracks": [None, 3, "x", [], {}]},
                  {"tracks": [{"name": {"a": 1}, "params": [], "cash": "lots", "position": 5, "paused": 0}]},
                  {"tracks": [{"name": "A" * 500 + " 123456789012345678", "paused": True,
                               "params": {"delta": "big", "target_dte": None, "exit_dte": True}}]},
                  {"alerted_signin": "yes", "alerted_stale": 1, "tracks": {}}]
        for i, shape in enumerate(shapes):
            self.put(STATE, json.dumps(shape))
            self.put(LOG, b"\xff\xfe garbage \x00\n" * (i + 1))
            self.put("Morpheus/data/health.json", "{" if i % 2 else [])
            self.state["mem"] = {"morpheus": {"fail_at": "soon", "signin_at": None, "fail_line": 5}}
            ctx = self.run_m(now=self.now + i * 120)
            for f in ctx.findings:
                self.assertEqual(f.level, "warning")
                self.assertNotIn("123456789012345678", f.title + f.detail)
                self.assertLess(len(f.detail), 900)
        self.cfg["morpheus"] = "nonsense"
        self.run_m()


if __name__ == "__main__":
    unittest.main()
