"""3.0.0: the desktop app. smith.api is tested fully; the window is built for real (hidden) when a screen exists."""

import json
import time
import unittest

from smith import api, engine
from smith.app import ui
from tests.helpers import NOW
from tests.test_v200 import EngineCase

try:
    import tkinter as tk
    _probe = tk.Tk()
    _probe.destroy()
    HAVE_SCREEN = True
except Exception:                                   # no display (or no Tk): the window tests are skipped
    HAVE_SCREEN = False


def some_flags(c):
    c.flag("security.zip_token.a", "Smith", "critical", "A zip holds a **login token**", "detail `x`", "a.zip")
    c.flag("security.zip_keys.a", "Smith", "warning", "A zip holds 1 key file", "d", "b.zip")
    c.flag("security.zip_keys.b", "Smith", "warning", "A zip holds 1 key file", "d", "c.zip")
    c.flag("nines.log.errors", "NineS", "warning", "NineS logged **errors**", "d")
    c.flag("security.helpers", "Smith", "info", "Helpers present", "d")


class SnapshotTests(EngineCase):
    def test_an_empty_home_gives_a_calm_empty_picture(self):
        snap = api.snapshot(self.home, NOW)
        self.assertFalse(snap["ok"])
        self.assertEqual((snap["flags"], snap["agents"], snap["open_flags"]), ([], [], 0))
        self.assertEqual(api.headline(snap)[0], "Waiting for Smith")

    def test_a_broken_status_file_does_not_raise(self):
        (self.home / "data").mkdir()
        (self.home / "data" / "status.json").write_text("{ not json", encoding="utf-8")
        self.assertFalse(api.snapshot(self.home, NOW)["ok"])
        (self.home / "data" / "status.json").write_text(json.dumps({"flags": "x", "agents": [1], "checks": 3}), encoding="utf-8")
        snap = api.snapshot(self.home, NOW)
        self.assertTrue(snap["ok"])
        self.assertEqual(snap["flags"], [])

    def test_the_picture_matches_the_look(self):
        self.tick(some_flags, NOW)
        snap = api.snapshot(self.home, NOW + 30)
        self.assertTrue(snap["ok"])
        self.assertFalse(snap["stale"])
        self.assertEqual((snap["open_flags"], snap["open_critical"], snap["open_info"]), (3, 1, 1))
        self.assertEqual([f["level"] for f in snap["flags"]], ["critical", "warning", "warning", "info"])
        self.assertEqual(snap["score"], self.status()["score"])
        self.assertEqual([f["title"] for f in snap["flags"] if f["key"] == "nines.log.errors"], ["NineS logged errors"])
        self.assertNotIn("`", snap["flags"][0]["detail"])
        self.assertTrue(snap["flags"][0]["why"])
        self.assertEqual(api.headline(snap)[0], "Needs you now")
        self.assertEqual(len(api.filter_flags(snap["flags"], "open")), 3)
        self.assertEqual(len(api.filter_flags(snap["flags"], "info")), 1)

    def test_an_old_look_is_called_stale_and_a_pause_is_seen(self):
        self.tick(some_flags, NOW)
        snap = api.snapshot(self.home, NOW + api.STALE_S + 60)
        self.assertTrue(snap["stale"])
        self.assertEqual(api.headline(snap)[0], "Not looking")
        api.set_paused(self.home, True)
        self.assertEqual(api.headline(api.snapshot(self.home, NOW + 30))[0], "Paused")
        self.assertTrue(self.tick(some_flags, NOW + 120)["paused"])
        api.set_paused(self.home, False)
        self.assertFalse(api.snapshot(self.home, NOW + 130)["paused"])
        self.assertFalse(self.tick(some_flags, NOW + 240)["paused"])

    def test_all_clear_and_worth_a_look_words(self):
        self.tick(lambda c: None, NOW)
        self.assertEqual(api.headline(api.snapshot(self.home, NOW))[0], "All clear")
        self.tick(lambda c: c.flag("nines.log.errors", "NineS", "warning", "t", "d"), NOW + 120)
        verdict, sentence = api.headline(api.snapshot(self.home, NOW + 130))
        self.assertEqual(verdict, "Worth a look")
        self.assertIn("1 thing is", sentence)


class AcceptInTheAppTests(EngineCase):
    def test_accepting_answers_at_once_and_the_engine_agrees_at_its_next_look(self):
        self.tick(some_flags, NOW)
        before = api.snapshot(self.home, NOW + 10)
        ok, words = api.accept(self.home, "security.zip_token", now=NOW + 10)
        self.assertTrue(ok)
        self.assertIn("critical", words)
        after = api.snapshot(self.home, NOW + 11)
        self.assertEqual(after["open_critical"], 0)
        self.assertEqual(after["accepted_flags"], 1)
        self.assertGreater(after["score"]["value"], before["score"]["value"])
        self.assertNotIn("security.zip_token", [s["key"] for s in after["do_next"]])
        self.assertTrue(after["flags"][-1]["accepted"])
        self.rec.messages.clear()
        self.tick(some_flags, NOW + 120)
        self.assertEqual(self.status()["score"], after["score"])
        self.assertEqual(self.status()["accepted_flags"], 1)

    def test_days_take_back_and_wrong_keys(self):
        self.tick(some_flags, NOW)
        self.assertFalse(api.accept(self.home, "no.such.flag", now=NOW)[0])
        self.assertFalse(api.accept(self.home, "security.zip_keys", days=0, now=NOW)[0])
        self.assertTrue(api.accept(self.home, "security.zip_keys", days=7, now=NOW)[0])
        flag = [f for f in api.snapshot(self.home, NOW + 5)["flags"] if f["key"] == "security.zip_keys"][0]
        self.assertTrue(flag["accepted"])
        self.assertIn("accepted until", flag["accepted_words"])
        late = [f for f in api.snapshot(self.home, NOW + 8 * 86400)["flags"] if f["key"] == "security.zip_keys"][0]
        self.assertFalse(late["accepted"], "the days ran out")
        self.assertTrue(api.take_back(self.home, "security.zip_keys")[0])
        self.assertFalse(api.take_back(self.home, "security.zip_keys")[0])
        self.assertEqual(engine.load_accepted(engine.HomeStore(self.home)), {})

    def test_a_flag_that_grew_comes_back_in_the_app_too(self):
        self.tick(some_flags, NOW)
        api.accept(self.home, "security.zip_keys", now=NOW)

        def more(c):
            some_flags(c)
            c.flag("security.zip_keys.c", "Smith", "warning", "A zip holds 1 key file", "d", "d.zip")

        self.tick(more, NOW + 120)
        flag = [f for f in api.snapshot(self.home, NOW + 130)["flags"] if f["key"] == "security.zip_keys"][0]
        self.assertEqual(flag["count"], 3)
        self.assertFalse(flag["accepted"])


class OtherActionsTests(EngineCase):
    def test_the_watch_only_switch_keeps_the_settings_file_whole(self):
        (self.home / "config.toml").write_text('fleet_folder = "X"\n\n[fixing]\nwatch_only = true\n', encoding="utf-8")
        words = api.set_watch_only(self.home, False)
        text = (self.home / "config.toml").read_text(encoding="utf-8")
        self.assertIn("watch_only = false", text)
        self.assertIn('fleet_folder = "X"', text)
        self.assertTrue(words)
        api.set_watch_only(self.home, True)
        self.assertIn("watch_only = true", (self.home / "config.toml").read_text(encoding="utf-8"))

    def test_only_known_jobs_can_be_started(self):
        with self.assertRaises(ValueError):
            api.job_command(self.home, "rm -rf")
        cmd = api.job_command(self.home, "check")
        self.assertEqual(cmd[3:], ["check", "--home", str(self.home.resolve())])
        self.assertTrue(cmd[2].endswith("run_smith.py"))

    def test_the_log_tail_is_redacted_and_short(self):
        (self.home / "logs").mkdir()
        hook = "https://discord.com/api/webhooks/123456789012345678/" + "A" * 60
        rows = [f"line {i}" for i in range(500)] + [f"posted to {hook} **ok**"]
        (self.home / "logs" / "smith.log").write_text("\n".join(rows) + "\n", encoding="utf-8")
        tail = api.log_tail(self.home, 50)
        self.assertEqual(len(tail), 50)
        self.assertNotIn("A" * 60, tail[-1])
        self.assertNotIn("**", tail[-1])
        self.assertEqual(api.log_tail(self.home / "nowhere"), [])

    def test_week_words_never_fail_on_missing_numbers(self):
        self.assertEqual(api.week_words({})[0], ("Looks this week", "0"))
        self.assertEqual(api.week_words({"week": {"looks": 1793}})[0][1], "1,793")


class ShapeTests(unittest.TestCase):
    def test_colours_mix(self):
        self.assertEqual(ui.mix("#000000", "#ffffff", 0), "#000000")
        self.assertEqual(ui.mix("#000000", "#ffffff", 1), "#ffffff")
        self.assertEqual(ui.mix("#000000", "#ffffff", 0.5), "#808080")
        self.assertEqual(ui.mix("#102030", "#102030", 0.3), "#102030")

    def test_the_ring_is_square_soft_edged_and_fills_by_share(self):
        def lit(frac):
            rows = ui.ring_rows(48, 6, frac, "#00ff00", "#222222", "#000000")
            self.assertEqual((len(rows), {len(r) for r in rows}), (48, {48}))
            return sum(1 for row in rows for c in row if c == "#00ff00")

        self.assertEqual(lit(0), 0)
        self.assertLess(lit(0.25), lit(0.5))
        self.assertLess(lit(0.5), lit(1.0))
        rows = ui.ring_rows(48, 6, 0.5, "#00ff00", "#222222", "#000000")
        self.assertEqual(rows[0][0], "#000000", "corners stay background")
        self.assertEqual(rows[24][24], "#000000", "the middle stays background")
        self.assertGreater(len({c for row in rows for c in row}), 3, "edges are blended, not jagged")

    def test_corners_mirror(self):
        nw = ui.corner_rows(8, "#111111", "#333333", "#000000", "nw")
        se = ui.corner_rows(8, "#111111", "#333333", "#000000", "se")
        self.assertEqual(nw[0][0], "#000000")
        self.assertEqual(nw[7][7], "#111111")
        self.assertEqual(se[7][7], "#000000")
        self.assertEqual(se[0][0], "#111111")

    def test_score_colours_follow_the_grades(self):
        self.assertEqual(ui.score_color(95), ui.ACCENT)
        self.assertEqual(ui.score_color(55), ui.LEVEL["warning"])
        self.assertEqual(ui.score_color(10), ui.LEVEL["critical"])


@unittest.skipUnless(HAVE_SCREEN, "no screen to build a window on")
class WindowTests(EngineCase):
    def build(self):
        from smith.app import window
        app = window.App(self.home, visible=False)
        self.addCleanup(app.root.destroy)
        return app, window

    def test_every_screen_builds_with_and_without_data(self):
        app, window = self.build()
        for name, _title, _glyph in window.SCREENS:
            app.show(name)
            app.root.update_idletasks()
            self.assertTrue(app.scroll.body.winfo_children(), name)
        self.tick(some_flags, NOW)
        app.snap = api.snapshot(self.home, NOW + 10)
        app.expanded.add("security.zip_token")
        for name, _title, _glyph in window.SCREENS:
            for which, _words in window.FILTERS:
                app.flag_filter = which
                app.show(name)
                app.root.update_idletasks()
                self.assertTrue(app.scroll.body.winfo_children(), name)

    def test_clicking_accept_and_take_back_changes_the_picture(self):
        self.tick(some_flags, time.time())
        app, _window = self.build()
        app.refresh(force=True)
        self.assertEqual(app.snap["open_flags"], 3)
        app.accept("security.zip_keys")
        self.assertEqual(app.snap["open_flags"], 2)
        self.assertEqual(app.snap["accepted_flags"], 1)
        app.accept("security.zip_token")                 # critical: needs a yes, and a hidden window cannot give one
        self.assertEqual(app.snap["open_critical"], 1)
        app.take_back("security.zip_keys")
        self.assertEqual(app.snap["accepted_flags"], 0)
        app.open_flag("security.zip_keys")
        self.assertEqual((app.screen, app.flag_filter), ("flags", "open"))
        self.assertIn("security.zip_keys", app.expanded)

    def test_pause_needs_a_yes_and_resume_does_not(self):
        app, _window = self.build()
        app.set_paused(True)                             # hidden window: no yes, so nothing happens
        self.assertFalse((self.home / "PAUSED").exists())
        api.set_paused(self.home, True)
        app.set_paused(False)
        self.assertFalse((self.home / "PAUSED").exists())

    def test_a_finished_job_shows_its_words(self):
        app, _window = self.build()
        app.busy = "check"
        app.jobs.put(("check", 0, "All quiet."))
        app._drain()
        self.assertEqual(app.busy, "")
        self.assertEqual(app.output[1], "All quiet.")
        self.assertTrue(app.output[0].startswith("Look now"))


if __name__ == "__main__":
    unittest.main()
