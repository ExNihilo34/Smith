"""3.0.0: the desktop app. smith.api is tested fully; the window is built for real (hidden) when a screen exists."""

import json
from pathlib import Path
import os
import time
import unittest

from smith import api, engine, util
from smith.store import HomeStore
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

    def test_an_acceptance_made_while_a_look_runs_is_not_lost(self):
        def both(c):
            c.flag("leak.one", "Smith", "warning", "Leak one", "d")
            c.flag("leak.two", "Smith", "warning", "Leak two", "d")

        def only_two(c):
            c.flag("leak.two", "Smith", "warning", "Leak two", "d")

        def only_two_and_the_owner_clicks(c):                # the click lands in the middle of this look
            only_two(c)
            self.assertTrue(api.accept(self.home, "leak.two", now=NOW + 250)[0])

        self.tick(both, NOW)
        self.assertTrue(api.accept(self.home, "leak.one", now=NOW + 10)[0])
        self.tick(only_two, NOW + 120)                        # leak.one is gone once ...
        self.tick(only_two_and_the_owner_clicks, NOW + 240)   # ... and twice: the look drops its acceptance and saves
        accepted = json.loads((self.home / "data" / "triage.json").read_text(encoding="utf-8"))["accepted"]
        self.assertNotIn("leak.one", accepted, "the look's own change is kept")
        self.assertIn("leak.two", accepted, "and so is the owner's click during the look")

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

    def write_log(self, lines):
        (self.home / "logs").mkdir(exist_ok=True)
        (self.home / "logs" / "smith.log").write_text("\n".join(lines) + "\n", encoding="utf-8")

    def test_the_timeline_reads_like_news_and_counts_the_routine(self):
        hook = "https://discord.com/api/webhooks/123456789012345678/" + "A" * 60
        stamp = lambda ago: time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(NOW - ago)) + ",123"
        self.write_log([
            f"{stamp(400000)} INFO smith: CRITICAL \U0001F534 **Smith**: A zip holds a copy of the token | It is in `x.zip`",
            f"{stamp(7300)} INFO smith: Look 14118 done in 0.1 s: 20 finding(s), 1 new item(s), delivery: nothing to send",
            f"{stamp(7200)} INFO smith: WARNING \U0001F7E0 **Morpheus**: Morpheus has gone quiet | Its last sign of life was {hook}",
            f"{stamp(3600)} INFO smith: Look 14119 done: 20 finding(s)",
            f"{stamp(1800)} WARNING smith.notify: Discord post failed: URLError",
            f"{stamp(900)} INFO smith: CLEARED \u2705 **Morpheus**: cleared after 1.5 hours: Morpheus has gone quiet",
            f"{stamp(60)} INFO smith: Owner paused Smith in the app",
            "this line is no log line at all",
        ])
        story = api.timeline(self.home, 40, NOW)
        self.assertEqual(story["looks"], 2)
        self.assertEqual([i["level"] for i in story["items"]], ["note", "cleared", "warning", "warning", "critical"])
        newest, cleared, failed, quiet, zipped = story["items"]
        self.assertEqual((newest["who"], newest["title"]), ("Smith", "Owner paused Smith in the app"))
        self.assertIn("no log line at all", newest["detail"], "a line that ran over joins the one before it")
        self.assertEqual((cleared["who"], cleared["title"]), ("Morpheus", "cleared after 1.5 hours: Morpheus has gone quiet"))
        self.assertEqual(failed["title"], "Discord post failed: URLError")
        self.assertEqual(quiet["title"], "Morpheus has gone quiet")
        self.assertNotIn("A" * 60, quiet["detail"])
        self.assertEqual((zipped["title"], zipped["detail"]), ("A zip holds a copy of the token", "It is in x.zip"))
        self.assertEqual(len(api.timeline(self.home, 2, NOW)["items"]), 2)
        self.assertEqual(api.timeline(self.home / "nowhere"), {"items": [], "looks": 0})

    def test_when_words_are_short_for_today_and_dated_for_older(self):
        noon = time.mktime(time.strptime("2026-11-26 12:00:00", "%Y-%m-%d %H:%M:%S"))
        self.assertEqual(api.when_words(noon - 3 * 3600, noon), "9:00 AM")
        self.assertEqual(api.when_words(noon - 17 * 3600, noon), "Yesterday 7:00 PM")
        self.assertEqual(api.when_words(noon - 4 * 86400 + 1800, noon), "Nov 22, 12:30 PM")

    def test_week_words_never_fail_on_missing_numbers(self):
        self.assertEqual(api.week_words({})[0], ("Looks this week", "0"))
        self.assertEqual(api.week_words({"week": {"looks": 1793}})[0][1], "1,793")


class ConvenienceTests(EngineCase):
    """3.1.0: history charts, search, copy, remembered window, the icon and the smaller memory file."""

    def test_history_evens_out_the_numbers_and_fills_gaps(self):
        (self.home / "logs").mkdir()
        rows = []
        for hours_ago, value, score in ((150, 20, None), (100, 18, 60), (50, 18, 62), (1, 7, 80)):
            row = {"ts": engine.util.iso(NOW - hours_ago * 3600), "metric": "open_flags", "value": value, "look_s": 2.0}
            if score is not None:
                row["score"] = score
            rows.append(json.dumps(row))
        rows.insert(1, "not json at all")
        rows.append(json.dumps({"ts": engine.util.iso(NOW - 400 * 3600), "value": 99}))       # older than 7 days
        (self.home / "logs" / "metrics.jsonl").write_text("\n".join(rows) + "\n", encoding="utf-8")
        hist = api.history(self.home, now=NOW, buckets=28)
        self.assertEqual(hist["points"], 4)
        self.assertEqual((hist["open"][0], hist["open"][-1]), (20, 7))
        self.assertEqual(hist["score"][-1], 80)
        self.assertLess(len(hist["score"]), len(hist["open"]), "old lines carry no score")
        self.assertNotIn(99, hist["open"])
        self.assertEqual(api.history(self.home / "nowhere", now=NOW)["points"], 0)

    def test_every_look_that_writes_numbers_writes_the_score_too(self):
        self.tick(some_flags, NOW)
        row = json.loads((self.home / "logs" / "metrics.jsonl").read_text(encoding="utf-8").splitlines()[-1])
        self.assertEqual(row["score"], self.status()["score"]["value"])
        self.assertEqual(row["need"], 3)

    def test_the_pc_list_reaches_the_app_and_survives_nonsense(self):
        self.tick(some_flags, NOW)
        self.assertEqual(api.snapshot(self.home, NOW)["pc"], {"facts": [], "bad": 0, "age": ""})
        status = self.status()
        status["pc"] = {"at": NOW - 3600, "facts": [{"name": "Firewall", "state": "ok", "words": "on"},
                                                    {"name": "Guest account", "state": "bad", "words": "on"},
                                                    {"name": "Odd", "state": "purple"}, "junk", {"state": "ok"}]}
        (self.home / "data" / "status.json").write_text(json.dumps(status), encoding="utf-8")
        pc = api.snapshot(self.home, NOW)["pc"]
        self.assertEqual([f["name"] for f in pc["facts"]], ["Firewall", "Guest account", "Odd"])
        self.assertEqual((pc["bad"], pc["age"], pc["facts"][2]["state"]), (1, "60 minutes", "unknown"))
        status["pc"] = ["not a table"]
        (self.home / "data" / "status.json").write_text(json.dumps(status), encoding="utf-8")
        self.assertEqual(api.snapshot(self.home, NOW)["pc"]["facts"], [])

    def test_paths_are_found_in_what_smith_saw(self):
        flag = {"detail": "Each one is a spare copy.\n\u2022 C:\\AI Agent\\_to_delete\\Key_v1.1.0\\.env\n"
                          "\u2022 C:\\AI Agent\\backups\\old.zip (2 key files)\n\u2022 and 3 more\nWatch-only is on.",
                "where": "`C:\\AI Agent\\Zapp\\logs\\zapp.log`, `C:\\AI Agent\\_to_delete\\Key_v1.1.0\\.env`"}
        self.assertEqual(api.flag_paths(flag), ["C:\\AI Agent\\_to_delete\\Key_v1.1.0\\.env", "C:\\AI Agent\\backups\\old.zip",
                                                "C:\\AI Agent\\Zapp\\logs\\zapp.log"])
        self.assertEqual(api.flag_paths({"detail": "no path here", "where": ""}), [])

    def test_show_in_folder_only_ever_opens_explorer(self):
        ran = []
        file = self.home / "data" / "note.txt"
        file.parent.mkdir(exist_ok=True)
        file.write_text("x", encoding="utf-8")
        self.assertEqual(api.reveal(str(file), ran.append), (True, "Opened in File Explorer."))
        self.assertEqual(ran[-1], ["explorer.exe", "/select," + str(file)])
        ok, words = api.reveal(str(self.home / "data" / "gone" / "x.env"), ran.append)
        self.assertTrue(ok)
        self.assertIn("gone", words)
        self.assertEqual(ran[-1], ["explorer.exe", str(self.home / "data")])
        self.assertEqual(api.reveal(str(self.home), ran.append)[0], True)
        self.assertEqual(ran[-1], ["explorer.exe", str(self.home)])
        self.assertTrue(all(args[0] == "explorer.exe" for args in ran))

        def broken(_args):
            raise OSError("no explorer")
        self.assertFalse(api.reveal(str(file), broken)[0])

    def test_the_view_key_ignores_the_clock_but_not_the_news(self):
        self.tick(some_flags, NOW)
        first = api.snapshot(self.home, NOW)
        self.tick(some_flags, NOW + 120)                                # the next look: same findings, a new file
        second = api.snapshot(self.home, NOW + 120)
        for screen in ("overview", "flags", "fleet", "activity", "controls", "about"):
            self.assertEqual(api.view_key(first, screen), api.view_key(second, screen), screen)

        def more(c):
            some_flags(c)
            c.flag("zapp.down", "Zapp", "critical", "Zapp is not running", "d")
        self.tick(more, NOW + 240)
        third = api.snapshot(self.home, NOW + 240)
        self.assertNotEqual(api.view_key(second, "flags"), api.view_key(third, "flags"))
        self.assertNotEqual(api.view_key(second, "overview"), api.view_key(third, "overview"))
        api.accept(self.home, "zapp.down", now=NOW + 250)
        self.assertNotEqual(api.view_key(third, "flags"), api.view_key(api.snapshot(self.home, NOW + 250), "flags"))
        make_fix(self)
        self.assertNotEqual(api.view_key(third, "controls"), api.view_key(api.snapshot(self.home, NOW + 250), "controls"))

    def test_whats_new_reads_the_changelog_newest_first(self):
        code = self.home / "code"
        code.mkdir()
        (code / "CHANGELOG.md").write_text(
            "# Smith\n\n- v1.9.0 | 2026-11-02 | someone | Smith 1.9.0: older thing. More words here.\n"
            "- v1.10.0 | 2026-12-23 | claude-x | Smith 1.10.0: the **newest** thing. It does this. And that.\n"
            "not an entry\n- v1.2.0 | 2026-10-01 | someone | no version prefix and no full stop\n", encoding="utf-8")
        news = api.whats_new(self.home, 5, code)
        self.assertEqual([e["version"] for e in news], ["1.10.0", "1.9.0", "1.2.0"])
        self.assertEqual(news[0], {"version": "1.10.0", "date": "Dec 23", "headline": "The newest thing.",
                                   "text": "It does this. And that."})
        self.assertEqual((news[2]["headline"], news[2]["text"]), ("No version prefix and no full stop", ""))
        self.assertEqual(len(api.whats_new(self.home, 1, code)), 1)
        (self.home / "CHANGELOG.md").write_text("- v0.1.0 | 2026-01-05 | x | Smith 0.1.0: from the home.\n", encoding="utf-8")
        self.assertEqual(api.whats_new(self.home, 5, self.home / "nowhere")[0]["headline"], "From the home.")
        (self.home / "CHANGELOG.md").unlink()
        self.assertEqual(api.whats_new(self.home, 5, self.home / "nowhere"), [])

    def test_this_version_ships_its_own_changelog_entry(self):
        from smith import __version__
        self.assertEqual(api.whats_new(self.home, 1)[0]["version"], __version__)

    def test_the_points_add_up_to_the_score(self):
        def flags(c):
            c.flag("leak.zip", "Smith", "warning", "3 zips hold key files", "d", count=3)
            c.flag("posture.firewall_off", "Smith", "critical", "The firewall is off", "d")
            c.flag("leak.log", "Smith", "warning", "A log holds a key", "d")
            c.flag("zapp.down", "Zapp", "critical", "Zapp is not running", "d")        # not a security flag: no points
            c.flag("pc.note", "Smith", "info", "A note", "d")
        self.tick(flags, NOW)
        snap = api.snapshot(self.home, NOW)
        parts = snap["score_parts"]
        self.assertEqual(snap["score"]["value"], 100 - sum(p["points"] for p in parts))
        self.assertEqual(snap["score"]["counted"], len(parts))
        self.assertEqual(parts[0]["key"], "posture.firewall_off", "the most costly comes first")
        self.assertEqual([p["points"] for p in parts], sorted((p["points"] for p in parts), reverse=True))
        self.assertTrue(all(p["gain"] == p["points"] and p["title"] for p in parts))
        self.assertNotIn("zapp.down", [p["key"] for p in parts])
        api.accept(self.home, "posture.firewall_off", now=NOW)
        after = api.snapshot(self.home, NOW)
        self.assertEqual(after["score"]["value"], snap["score"]["value"] + parts[0]["gain"], "the promised gain is what you get")
        self.assertNotEqual(api.view_key(snap, "overview"), api.view_key(after, "overview"))

    def test_gain_is_honest_when_the_score_is_at_the_floor(self):
        def flags(c):
            for i in range(6):
                c.flag(f"posture.thing{i}", "Smith", "critical", f"Critical {i}", "d")
        self.tick(flags, NOW)
        snap = api.snapshot(self.home, NOW)
        self.assertEqual(snap["score"]["value"], 0)
        lost = sum(p["points"] for p in snap["score_parts"])
        self.assertGreater(lost, 100)
        for part in snap["score_parts"]:
            self.assertEqual(part["gain"], max(0, 100 - (lost - part["points"])))
            self.assertLess(part["gain"], part["points"])

    def test_checks_have_names_a_person_would_use(self):
        self.assertEqual(api.check_words("leaks"), "Keys leaked into files")
        self.assertEqual(api.check_words("zapp"), "Zapp's own records")
        self.assertEqual(api.check_words("nines"), "NineS's own records")
        self.assertEqual(api.check_words("brand_new"), "Brand new's own records")
        self.tick(some_flags, NOW)
        for check in api.snapshot(self.home, NOW)["checks"]:
            self.assertTrue(check["label"])

    def test_each_agent_knows_how_many_flags_it_has(self):
        def flags(c):
            c.agents["NineS"] = {"state": "ok", "version": "2.11.0", "words": "running"}
            c.agents["Zapp"] = {"state": "ok", "version": "6.2.2", "words": "running", "heartbeat_age_s": 7000}
            c.flag("nines.log.errors", "NineS", "warning", "NineS logged errors", "d")
            c.flag("nines.other", "NineS", "critical", "NineS other", "d")
            c.flag("nines.note", "NineS", "info", "NineS note", "d")
        self.tick(flags, NOW)
        agents = {a["name"]: a for a in api.snapshot(self.home, NOW)["agents"]}
        self.assertEqual((agents["NineS"]["flags"], agents["Zapp"]["flags"]), (2, 0))
        self.assertIn("age_short", agents["Zapp"])
        api.accept(self.home, "nines.other", now=NOW)
        self.assertEqual({a["name"]: a for a in api.snapshot(self.home, NOW)["agents"]}["NineS"]["flags"], 1)

    def test_a_chart_column_knows_its_moment(self):
        until = time.mktime((2026, 12, 23, 15, 30, 0, 0, 0, -1))           # a Wednesday, 3:30 PM here
        hist = {"until": until, "span_s": 3 * 3600}
        self.assertEqual(api.history_when(hist, 56, 55), "now")
        self.assertEqual(api.history_when(hist, 56, 54), "today 12 PM")
        self.assertEqual(api.history_when(hist, 56, 47), "Tue 3 PM")
        self.assertEqual(api.history_when(hist, 10, 9), "now", "a shorter line still ends now")
        self.assertEqual(api.history_when(hist, 10, 8), "today 12 PM")
        self.assertEqual(api.history_when({}, 5, 2), "now", "no times known: never a wrong one")
        self.tick(some_flags, NOW)
        real = api.history(self.home, now=NOW + 60)
        self.assertEqual((real["until"], real["span_s"]), (NOW + 60, 7 * 86400 / 56))

    def test_a_flag_smith_could_fix_itself_says_so(self):
        from smith.checks import security
        self.assertIn(api.FIXABLE_WORDS[0], security.WATCH_ONLY_NOTE)
        self.assertIn(" (fix_mode_smith.bat)", security.WATCH_ONLY_NOTE)

        def flags(c):
            c.flag("security.stray", "Smith", "warning", "Stray key copies", "Two copies.\n" + security.WATCH_ONLY_NOTE)
            c.flag("leak.log", "Smith", "warning", "A log holds a key", "Nothing I can fix.")
            for i in range(2):                                # a group: the engine writes its own sentence for it
                c.flag(f"security.zip_keys.{i}", "Smith", "warning", "A zip holds 1 key file",
                       security.WATCH_ONLY_NOTE, f"z{i}.zip")
        self.tick(flags, NOW)
        by_key = {f["key"]: f for f in api.snapshot(self.home, NOW)["flags"]}
        self.assertTrue(by_key["security.zip_keys"]["fixable"], "the group's wording is recognised too")
        self.assertNotIn(".bat", by_key["security.zip_keys"]["detail"])
        self.assertTrue(by_key["security.stray"]["fixable"])
        self.assertFalse(by_key["leak.log"]["fixable"])
        self.assertNotIn(".bat", by_key["security.stray"]["detail"], "in the app the switch is a button")
        self.assertIn("If you switch watch-only off, I fix", by_key["security.stray"]["detail"])

    def test_a_flag_answered_by_approving_gets_a_button_instead_of_a_bat_file(self):
        import glob
        from smith import advice
        said = advice.for_key("autostart.new")["do"] + advice.for_key("security.startup_changed")["do"]
        self.assertIn(api.APPROVE_BAT[0], said, "the app looks for the words the advice really uses")
        code = "".join(open(p, encoding="utf-8").read() for p in glob.glob("smith/**/*.py", recursive=True)
                       if not p.replace("\\", "/").endswith(("smith/api.py", "smith/cli.py")))
        for part in code.split("approve_smith.bat")[:-1]:
            self.assertTrue(part.endswith(("double-click ", "run ", "(")), "a new wording the app would not turn into a button: "
                            + part[-60:])

        def flags(c):
            c.flag("autostart.new", "Smith", "warning", "2 new things are set to start by themselves",
                   "These are not fleet programs. If you installed them, double-click approve_smith.bat and I will not "
                   "mention them again.")
            c.flag("leak.log", "Smith", "warning", "A log holds a key", "Nothing to approve.")
        self.tick(flags, NOW)
        by_key = {f["key"]: f for f in api.snapshot(self.home, NOW)["flags"]}
        self.assertTrue(by_key["autostart.new"]["approvable"])
        self.assertFalse(by_key["leak.log"]["approvable"])
        self.assertNotIn(".bat", by_key["autostart.new"]["detail"] + by_key["autostart.new"]["do"])
        self.assertIn("press 'These are fine' below", by_key["autostart.new"]["detail"])


    def test_the_score_says_which_way_it_is_heading(self):
        from smith import util

        def metrics(*rows):
            (self.home / "logs").mkdir(exist_ok=True)
            (self.home / "logs" / "metrics.jsonl").write_text(
                "".join(json.dumps({"ts": util.iso(NOW - back), "metric": "open_flags", "value": 3, **extra}) + "\n"
                        for back, extra in rows), encoding="utf-8")
        hour = 3600
        self.assertIsNone(api.score_change(self.home, 64, NOW), "no file")
        metrics((30 * hour, {"score": 61}), (26 * hour, {"score": 58}), (2 * hour, {"score": 70}))
        self.assertEqual(api.score_change(self.home, 64, NOW), {"delta": 6, "words": "up 6 since yesterday"})
        self.assertEqual(api.score_change(self.home, 50, NOW), {"delta": -8, "words": "down 8 since yesterday"})
        self.assertIsNone(api.score_change(self.home, 58, NOW), "no change is not news")
        metrics((14 * hour, {"score": 61}), (1 * hour, {"score": 64}))
        self.assertEqual(api.score_change(self.home, 64, NOW), {"delta": 3, "words": "up 3 in the last 14 hours"})
        metrics((2 * hour, {"score": 61}))
        self.assertIsNone(api.score_change(self.home, 64, NOW), "two hours is not a trend")
        metrics((30 * hour, {}), (2 * hour, {"score": 61}))
        self.assertIsNone(api.score_change(self.home, 64, NOW), "older versions wrote no score")
        metrics((200 * hour, {"score": 10}))
        self.assertIsNone(api.score_change(self.home, 64, NOW), "a week-old number is not 'yesterday'")
        (self.home / "logs" / "metrics.jsonl").write_text("not json\n{}\n", encoding="utf-8")
        self.assertIsNone(api.score_change(self.home, 64, NOW))

    def test_ages_are_whole_everyday_units(self):
        day = 86400
        for seconds, words in ((0, "just now"), (89, "just now"), (90, "2 minutes"), (60 * 60, "60 minutes"),
                               (5400, "2 hours"), (19.2 * 3600, "19 hours"), (36 * 3600, "2 days"), (25.1 * day, "25 days"),
                               (59 * day, "59 days"), (61 * day, "2 months"), (400 * day, "13 months"), (-5, "just now")):
            self.assertEqual(api.age_short(seconds), words, seconds)
        self.assertEqual(api.age_short(None), "")
        self.tick(some_flags, NOW)
        self.assertTrue(all(f["age_short"] for f in api.snapshot(self.home, NOW + 7200)["flags"]))

    def test_arrived_needs_a_first_look_and_skips_quiet_kinds(self):
        self.assertEqual(api.arrived({"ok": False, "flags": []}, {"ok": True, "flags": [{"key": "a", "accepted": False, "level": "critical"}]}), [])
        before = {"ok": True, "flags": [{"key": "a", "accepted": False, "level": "warning"}]}
        after = {"ok": True, "flags": [{"key": "a", "accepted": False, "level": "warning"},
                                       {"key": "w", "accepted": False, "level": "warning"},
                                       {"key": "c", "accepted": False, "level": "critical"},
                                       {"key": "i", "accepted": False, "level": "info"},
                                       {"key": "x", "accepted": True, "level": "critical"}]}
        self.assertEqual([f["key"] for f in api.arrived(before, after)], ["c", "w"])

    def test_new_means_opened_after_the_last_visit(self):
        flags = [{"key": "a", "since_ts": NOW - 50, "accepted": False}, {"key": "b", "since_ts": NOW - 500, "accepted": False},
                 {"key": "c", "since_ts": NOW - 10, "accepted": True}]
        self.assertEqual(api.new_since(flags, NOW - 100), {"a"})
        self.assertEqual(api.new_since(flags, None), set(), "nothing is 'new' the very first time")
        self.assertEqual(api.new_since(flags, "junk"), set())

    def test_search_needs_every_word_and_ignores_case(self):
        self.tick(some_flags, NOW)
        flags = api.snapshot(self.home, NOW)["flags"]
        self.assertEqual(len(api.search_flags(flags, "")), len(flags))
        self.assertEqual([f["key"] for f in api.search_flags(flags, "NINES errors")], ["nines.log.errors"])
        self.assertEqual(api.search_flags(flags, "nines zebra"), [])
        self.assertEqual(len(api.search_flags(flags, "zip")), 2)

    def test_the_copied_text_is_plain_and_redacted(self):
        text = api.flag_text({"agent": "Zapp", "title": "T", "level": "critical", "age": "2 days", "why": "W", "do": "D",
                              "detail": "posted to https://discord.com/api/webhooks/123456789012345678/" + "B" * 60, "where": "`x`"})
        self.assertIn("Zapp: T", text)
        self.assertIn("Look now (open 2 days)", text)
        self.assertIn("What to do: D", text)
        self.assertNotIn("B" * 60, text)
        self.assertNotIn("`", text)

    def test_the_window_place_is_remembered_and_a_broken_file_is_ignored(self):
        self.assertEqual(api.load_prefs(self.home), {})
        api.save_prefs(self.home, {"screen": "fleet", "window": {"w": 900, "h": 600, "x": 10, "y": 10}})
        self.assertEqual(api.load_prefs(self.home)["screen"], "fleet")
        (self.home / "data" / "app.json").write_text("[1, 2", encoding="utf-8")
        self.assertEqual(api.load_prefs(self.home), {})

    def test_the_icon_is_a_real_ico_with_png_pictures(self):
        data = ui.ico_bytes((16, 32))
        self.assertEqual(data[:6], bytes([0, 0, 1, 0, 2, 0]))
        self.assertIn(b"\x89PNG", data)
        rows, alpha = ui.icon_rows(32)
        self.assertEqual(alpha[0][0], 0, "the tile's corners are see-through")
        self.assertEqual(alpha[16][16], 255)
        path = api.write_icon(self.home)
        self.assertTrue(path.exists())
        self.assertEqual(path.parent, self.home.resolve())

    def test_a_shortcut_needs_the_launcher(self):
        ok, words = api.desktop_shortcut(self.home)
        self.assertFalse(ok)
        self.assertIn("open_smith.bat", words)

    def test_the_leak_cache_left_the_memory_file(self):
        from smith.checks import leaks
        from tests.test_v200 import SECRET_KEY
        for i in range(30):
            (self.root / "Zapp").mkdir(exist_ok=True)
            (self.root / "Zapp" / f"s{i}.py").write_text("print(1)\n", encoding="utf-8")
        (self.root / "Zapp" / "bad.py").write_text(f'KEY = "{SECRET_KEY}"\n', encoding="utf-8")
        ctx = engine.Context(self.root, engine.HomeStore(self.home), self.cfg, self.state, NOW, False, False)
        ctx.can_act = True
        leaks.run(ctx)
        mem = self.state["x2"]["leaks"]
        self.assertNotIn("scripts", mem)
        self.assertEqual(list(mem["found_scripts"]), [str(self.root / "Zapp" / "bad.py")])
        self.assertEqual([f.key for f in ctx.findings], ["leak.scripts"])
        cache = json.loads((self.home / "data" / "leaks_cache.json").read_text(encoding="utf-8"))
        self.assertGreaterEqual(len(cache["scripts"]), 31)
        ctx2 = engine.Context(self.root, engine.HomeStore(self.home), self.cfg, self.state, NOW + 60, False, False)
        ctx2.can_act = True
        leaks.run(ctx2)                                   # not due again: answers from the small summary
        self.assertEqual([f.key for f in ctx2.findings], ["leak.scripts"])

    def test_the_memory_of_200_is_moved_out_at_the_first_look(self):
        from smith.checks import leaks
        name = str(self.root / "Zapp" / "old.py")
        self.state["x2"] = {"leaks": {"at": NOW, "finished": True, "logs": {},
                                      "scripts": {name: {"sig": "1:1", "hits": {"an Anthropic key": 1}},
                                                  "clean.py": {"sig": "2:2", "hits": {}}}}}
        ctx = engine.Context(self.root, engine.HomeStore(self.home), self.cfg, self.state, NOW + 60, False, False)
        ctx.can_act = True
        leaks.run(ctx)
        mem = self.state["x2"]["leaks"]
        self.assertNotIn("scripts", mem)
        self.assertEqual(list(mem["found_scripts"]), [name])
        self.assertEqual([f.key for f in ctx.findings], ["leak.scripts"], "nothing is forgotten by the move")
        self.assertEqual(len(json.loads((self.home / "data" / "leaks_cache.json").read_text(encoding="utf-8"))["scripts"]), 2)


def make_fix(case, fix_id="F0001", rel="Zapp/_to_delete/old/.env", content=b"OLD=1", status="done"):
    """A fix as fixer.apply leaves it: the file gone, a before-copy in quarantine, one line in the fix log."""
    import zipfile
    (case.home / "quarantine").mkdir(exist_ok=True)
    (case.home / "data").mkdir(exist_ok=True)
    with zipfile.ZipFile(case.home / "quarantine" / f"{fix_id}.zip", "w") as zf:
        zf.writestr(rel, content)
    row = {"id": fix_id, "ts": engine.util.iso(NOW - 7200), "day": "2026-11-26", "kind": "stray_keys",
           "title": "Moved 1 stray **key file** out", "paths": [rel], "changed": [rel], "status": status}
    with open(case.home / "data" / "fixes.jsonl", "a", encoding="utf-8") as handle:
        handle.write(json.dumps(row) + "\n")


class FixesInTheAppTests(EngineCase):
    def test_no_fixes_is_an_empty_list(self):
        self.assertEqual(api.fixes(self.home, NOW), [])

    def test_fixes_are_listed_newest_first_in_plain_words(self):
        make_fix(self, "F0001")
        make_fix(self, "F0002", status="failed")
        rows = api.fixes(self.home, NOW)
        self.assertEqual([r["id"] for r in rows], ["F0002", "F0001"])
        self.assertEqual(rows[1]["title"], "Moved 1 stray key file out")
        self.assertEqual((rows[1]["status_words"], rows[1]["age"], rows[1]["can_undo"]), ("Fixed", "2.0 hours", True))
        self.assertEqual((rows[0]["status_words"], rows[0]["can_undo"]), ("Did not work", False))

    def test_undo_puts_the_file_back_once(self):
        make_fix(self)
        target = self.root / "Zapp" / "_to_delete" / "old" / ".env"
        self.assertFalse(target.exists())
        ok, words = api.undo_fix(self.home, "F0001", self.root)
        self.assertTrue(ok, words)
        self.assertEqual(target.read_bytes(), b"OLD=1")
        row = api.fixes(self.home, NOW)[0]
        self.assertEqual((row["status_words"], row["can_undo"]), ("Undone", False))
        ok, words = api.undo_fix(self.home, "F0001", self.root)
        self.assertFalse(ok)
        self.assertIn("already undone", words)
        self.assertFalse(api.undo_fix(self.home, "F9999", self.root)[0])

    def test_a_fix_without_its_before_copy_offers_no_undo(self):
        make_fix(self)
        (self.home / "quarantine" / "F0001.zip").unlink()
        self.assertFalse(api.fixes(self.home, NOW)[0]["can_undo"])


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

    def test_the_glow_lights_only_the_lit_part_and_fades(self):
        plain = ui.ring_rows(64, 6, 0.5, "#00ff00", "#222222", "#000000")
        glow = ui.ring_rows(64, 6, 0.5, "#00ff00", "#222222", "#000000", glow=0.3)
        self.assertEqual((len(glow), len(glow[0])), (64, 64))
        tinted = [c for row in glow for c in row if c not in ("#000000", "#00ff00", "#222222")]
        self.assertGreater(len(tinted), sum(1 for row in plain for c in row if c not in ("#000000", "#00ff00", "#222222")))
        self.assertEqual(glow[32][2][1:3], "00", "no light on the unlit half")
        self.assertNotEqual(glow[32][61], "#000000", "light next to the lit half")
        self.assertEqual(ui.ring_rows(64, 6, 0, "#00ff00", "#222222", "#000000", glow=0.3)[32][61], "#000000")

    def test_the_split_bar_fills_its_width_and_keeps_thin_pieces_visible(self):
        import tkinter as tk
        root = tk.Tk()
        root.withdraw()
        try:
            ui.init(root)
            bar = ui.Stack(root, [(1, "#ff0000"), (0, "#00ff00"), (200, "#0000ff"), (3, "#888888")], height=6)
            h = int(bar.cget("height"))
            widths = bar.widths(400)
            self.assertEqual(len(widths), 3, "a part of zero is left out")
            self.assertEqual(sum(widths) + 2 * ui.px(3), 400)
            self.assertGreaterEqual(min(widths), h)
            self.assertEqual(bar.widths(h), [], "too narrow to draw")
            bar.paint(400)
            ui.Stack(root, []).paint(200)
        finally:
            root.destroy()

    def test_a_flow_wraps_when_the_strip_is_too_narrow(self):
        sizes = [(60, 20), (60, 30), (60, 20)]
        spots, height = ui.Flow.layout(sizes, 400, 8, 6)
        self.assertEqual(spots, [(0, 5), (68, 0), (136, 5)], "one row, each centred on the tallest")
        self.assertEqual(height, 30)
        spots, height = ui.Flow.layout(sizes, 130, 8, 6)
        self.assertEqual(spots, [(0, 5), (68, 0), (0, 36)])
        self.assertEqual(height, 56)
        spots, height = ui.Flow.layout(sizes, 10, 8, 6)
        self.assertEqual([x for x, _y in spots], [0, 0, 0], "something wider than the strip still gets its own row")
        self.assertEqual(ui.Flow.layout([], 100, 8, 6), ([], 1))

    def test_easing_starts_fast_and_ends_at_rest(self):
        self.assertEqual((ui.ease_out(0), ui.ease_out(1), ui.ease_out(5)), (0, 1, 1))
        self.assertGreater(ui.ease_out(0.5), 0.5)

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
        self.addCleanup(app.destroy)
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

    def test_search_narrows_the_list_and_copy_fills_the_clipboard(self):
        self.tick(some_flags, time.time())
        app, _window = self.build()
        app.refresh(force=True)
        app.show("flags")
        self.assertEqual(len(app._flag_list.winfo_children()), 3)
        app.set_search("nines")
        self.assertEqual(len(app._flag_list.winfo_children()), 1)
        app.set_search("zebra")
        self.assertEqual(len(app._flag_list.winfo_children()), 1, "one card that says nothing matches")
        put = []                                         # the owner's real clipboard is left alone by the tests
        app.root.clipboard_clear = lambda: put.clear()
        app.root.clipboard_append = put.append
        app.copy("hello from smith")
        self.assertEqual(put, ["hello from smith"])
        app.copy_listed()                                # nothing matches "zebra"
        self.assertEqual(put, ["hello from smith"], "an empty list is not copied over what you had")
        app.set_search("")
        app.copy_listed()
        text = put[0]
        self.assertIn("3 flags listed", text)
        self.assertIn("--- 3 of 3 ---", text)
        self.assertIn("security score", text)
        for f in api.filter_flags(app.snap["flags"], "open"):
            self.assertIn(f["title"], text)
        self.assertLess(text.index("--- 1 of 3"), text.index(api.filter_flags(app.snap["flags"], "open")[0]["title"]))

    def test_arrow_keys_walk_the_flags_and_enter_opens_one(self):
        self.tick(some_flags, time.time())
        app, _window = self.build()
        app.refresh(force=True)
        app.show("flags")
        keys = list(app._cards)
        self.assertEqual(len(keys), 3)
        app.move_cursor(1)
        self.assertEqual(app.cursor, keys[0])
        app.move_cursor(1)
        app.move_cursor(1)
        app.move_cursor(1)                               # stops at the last one
        self.assertEqual(app.cursor, keys[2])
        self.assertEqual(app._cards[keys[2]].border, ui.ACCENT)
        self.assertEqual(app._cards[keys[1]].border, ui.LINE)
        app.move_cursor(-1)
        app.key_enter()
        self.assertIn(keys[1], app.expanded)
        app.show("fleet")
        app.move_cursor(1)                               # does nothing away from the Flags screen
        self.assertEqual(app.cursor, keys[1])

    def test_a_click_is_answered_in_words_and_the_clock_never_fails(self):
        app, _window = self.build()
        app.toast("Done.", "ok")
        self.assertEqual(app.said, "Done.")
        self.assertIsNotNone(app._toast_pill)
        app._clear_toast()
        self.assertIsNone(app._toast_pill)
        app._clock()                                     # no finished look yet
        self.tick(some_flags, time.time())
        app.refresh(force=True)
        app._clock()

    def test_the_score_ring_sweeps_from_the_old_score_to_the_new(self):
        self.tick(some_flags, time.time())
        app, _window = self.build()
        app.refresh(force=True)
        before = app.snap["score"]["value"]
        api.accept(self.home, "security.zip_keys")
        app.show("fleet")
        app.refresh()
        self.assertEqual(app._ring_from, before)
        self.assertGreater(app.snap["score"]["value"], before)
        app.show("overview")
        self.assertIsNone(app._ring_from, "used up by drawing the overview")

    def test_the_fleet_screen_shows_this_pc(self):
        self.tick(some_flags, time.time())
        status = json.loads((self.home / "data" / "status.json").read_text(encoding="utf-8"))
        status["pc"] = {"at": time.time() - 60, "facts": [{"name": "Firewall", "state": "ok", "words": "on"},
                                                          {"name": "Guest account", "state": "bad", "words": "on"}]}
        (self.home / "data" / "status.json").write_text(json.dumps(status), encoding="utf-8")
        app, _window = self.build()
        app.refresh(force=True)
        app.show("fleet")
        words = []

        def walk(widget):
            for child in widget.winfo_children():
                if child.winfo_class() == "Label":
                    words.append(child.cget("text"))
                walk(child)
        walk(app.scroll.body)
        self.assertIn("Windows protection", words)
        self.assertIn("1 setting to look at", words)
        self.assertIn("Guest account", words)

    def test_new_flags_are_marked_after_a_visit(self):
        api.save_prefs(self.home, {"seen_ts": time.time() - 3600})
        self.tick(some_flags, time.time())
        app, _window = self.build()
        app.refresh(force=True)
        self.assertEqual(len(app.fresh), 3)
        app.show("flags")                                # draws the New chips
        app.show("overview")
        api.save_prefs(self.home, {"seen_ts": time.time() + 60})
        app.prefs = api.load_prefs(self.home)
        app.refresh(force=True)
        self.assertEqual(app.fresh, set())

    def test_controls_lists_the_fixes_with_an_undo(self):
        self.tick(some_flags, time.time())
        app, _window = self.build()
        app.show("controls")
        make_fix(self)
        app.show("controls")
        buttons = []

        def walk(widget):
            for child in widget.winfo_children():
                if isinstance(child, ui.Button):
                    buttons.append(child)
                walk(child)
        walk(app.scroll.body)
        self.assertIn("Undo", [b.text for b in buttons])
        app.undo_fix({"id": "F0001", "title": "x"})        # the hidden test window answers "no" to the question
        self.assertFalse((self.root / "Zapp" / "_to_delete" / "old" / ".env").exists())

    def test_a_flag_that_opens_while_the_app_is_open_is_announced(self):
        self.tick(some_flags, time.time())
        app, _window = self.build()
        app.refresh(force=True)
        self.assertEqual(app.said, "", "nothing is announced for what was already there")

        def more(c):
            some_flags(c)
            c.flag("zapp.down", "Zapp", "critical", "Zapp is **not running**", "d")
            c.flag("meowth.log.errors", "Meowth", "warning", "Meowth logged errors", "d")
            c.flag("security.note", "Smith", "info", "A note", "d")
        self.tick(more, time.time())
        app.refresh()
        self.assertEqual(app.said, "New: Zapp is not running (and 1 more)")
        app.said = ""
        app.refresh()
        self.assertEqual(app.said, "", "only once")

    def test_the_split_bar_leads_to_the_right_filter(self):
        self.tick(some_flags, time.time())
        app, _window = self.build()
        app.refresh(force=True)
        app.show("overview")
        app.open_filter("info")
        self.assertEqual((app.screen, app.flag_filter), ("flags", "info"))

    def test_activity_shows_the_timeline_or_says_nothing_happened(self):
        self.tick(some_flags, time.time())
        app, _window = self.build()
        app.refresh(force=True)
        (self.home / "logs").mkdir(exist_ok=True)
        stamp = time.strftime("%Y-%m-%d %H:%M:%S") + ",001"
        (self.home / "logs" / "smith.log").write_text(
            f"{stamp} INFO smith: WARNING \U0001F7E0 **NineS**: NineS logged **errors** | 3 lines\n", encoding="utf-8")
        app.show("activity")
        words = []

        def walk(widget):
            for child in widget.winfo_children():
                if child.winfo_class() == "Label":
                    words.append(child.cget("text"))
                walk(child)
        walk(app.scroll.body)
        self.assertIn("NineS logged errors", words)
        self.assertIn("Worth a look", words)
        (self.home / "logs" / "smith.log").write_text("", encoding="utf-8")
        app.show("activity")
        words.clear()
        walk(app.scroll.body)
        self.assertIn("Nothing has happened yet", words)

    def test_the_first_minutes_do_not_claim_there_is_nothing_to_do(self):
        app, _window = self.build()                      # no finished look yet
        words = []

        def walk(widget):
            for child in widget.winfo_children():
                if child.winfo_class() == "Label":
                    words.append(child.cget("text"))
                walk(child)
        walk(app.scroll.body)
        self.assertIn("Nothing to show yet", words)
        self.assertNotIn("Nothing to do", words)

    def test_a_routine_look_does_not_rebuild_the_screen(self):
        self.tick(some_flags, time.time() - 5)
        app, _window = self.build()
        app.refresh(force=True)
        app.show("flags")
        box = app._search_box
        os.utime(self.home / "data" / "status.json", (time.time() + 5, time.time() + 5))    # Smith looked again: nothing new
        app.refresh()
        self.assertIs(app._search_box, box, "the search box was left alone")
        self.assertTrue(box.winfo_exists())

        def more(c):
            some_flags(c)
            c.flag("zapp.down", "Zapp", "critical", "Zapp is not running", "d")
        self.tick(more, time.time())
        app.refresh()
        self.assertIsNot(app._search_box, box, "real news redraws")
        app._drawn_at -= 700                                                               # ten minutes later the ages catch up
        box = app._search_box
        app.refresh()
        self.assertIsNot(app._search_box, box)

    def test_about_tells_what_is_new_and_can_show_more(self):
        app, _window = self.build()
        app.show("about")
        words = []

        def walk(widget):
            for child in widget.winfo_children():
                if child.winfo_class() == "Label":
                    words.append(child.cget("text"))
                walk(child)
        walk(app.scroll.body)
        self.assertIn("WHAT'S NEW", words)
        few = len(words)
        app.toggle_news()
        words.clear()
        walk(app.scroll.body)
        self.assertGreater(len(words), few)

    def test_overview_shows_where_the_points_went_and_opens_the_flag(self):
        def flags(c):
            for i in range(7):
                c.flag(f"leak.kind{i}", "Smith", "warning", f"Leak number {i}", "d")
        self.tick(flags, time.time() - 5)
        app, _window = self.build()
        app.refresh(force=True)
        app.show("overview")
        self.assertEqual(len(app.snap["score_parts"]), 7)
        self.assertFalse(app.all_points)
        app.toggle_points()
        self.assertTrue(app.all_points)
        app.open_flag(app.snap["score_parts"][0]["key"])
        self.assertEqual(app.screen, "flags")
        self.assertIn(app.snap["score_parts"][0]["key"], app.expanded)

    def test_an_agent_s_flag_button_opens_its_flags(self):
        app, _window = self.build()
        app.flags_of("NineS")
        self.assertEqual((app.screen, app.search, app.flag_filter), ("flags", "NineS", "open"))
        self.assertEqual(app._search_box.value(), "NineS")

    def test_a_failing_click_is_written_down_and_said_not_swallowed(self):
        app, _window = self.build()

        def broken():
            raise RuntimeError("boom token=abcdef1234567890")
        click = app.root.register(broken)                   # what a button's command is to Tk
        app.root.tk.call(click)                             # Tk runs it and hands the error to the app
        log = (self.home / "logs" / "app_error.log").read_text(encoding="utf-8")
        self.assertIn("RuntimeError", log)
        self.assertIn("broken", log)
        self.assertNotIn("abcdef1234567890", log, "anything that looks like a key is hidden")
        self.assertIn("did not work", app.said)
        app.root.tk.call(click)                             # the same failure again is not written twice
        self.assertEqual((self.home / "logs" / "app_error.log").read_text(encoding="utf-8").count("RuntimeError"),
                         log.count("RuntimeError"))
        app.refresh()                                       # and the app goes on working
        self.assertTrue(app.root.winfo_exists())

    def test_a_job_that_blows_up_still_frees_the_app(self):
        app, _window = self.build()
        original = api.run_job

        def explode(*_a, **_k):
            raise MemoryError("no")
        api.run_job = explode
        try:
            app.run_job("doctor")
            deadline = time.time() + 5
            while app.jobs.empty() and time.time() < deadline:
                time.sleep(0.02)
            app._drain_jobs()
        finally:
            api.run_job = original
        self.assertEqual(app.busy, "")
        self.assertIn("could not be run", app.output[1])

    def test_3360_text_size_is_remembered_and_every_screen_builds_in_it(self):
        from smith.app import window
        self.assertEqual(api.text_size({}), 1.0)
        self.assertEqual(api.text_size({"zoom": 1.3}), 1.3)
        for bad in (7, "1.3", None, True, 1.01):
            self.assertEqual(api.text_size({"zoom": bad}), 1.0, bad)
        self.tick(some_flags, time.time())
        app = window.App(self.home, visible=False)
        normal_s, normal_body = ui.S, ui.F["body"][1]
        app.show("controls")

        def walk(widget):
            yield widget
            for child in widget.winfo_children():
                yield from walk(child)
        names = [w.text for w in walk(app.root) if isinstance(w, ui.Button) and w.text in ("Normal", "Large", "Larger")]
        self.assertEqual(names, ["Larger", "Large", "Normal"], "placed from the right edge, so Normal ends up on the left")
        app.set_text_size(1.0)
        self.assertFalse(app.again, "the size it already has: nothing happens")
        app.set_text_size(1.3)
        self.assertTrue(app.again)
        self.assertEqual(api.load_prefs(self.home)["zoom"], 1.3)
        self.assertEqual(api.load_prefs(self.home)["screen"], "controls", "it comes back on the screen it left")

        step, _w = self.build()
        step.step_text_size(1)
        self.assertFalse(step.again, "Larger is the top: Ctrl and + does nothing there")
        step.step_text_size(-1)
        self.assertEqual(api.load_prefs(self.home)["zoom"], 1.15)
        step, _w = self.build()
        step.step_text_size(0)
        self.assertEqual(api.load_prefs(self.home)["zoom"], 1.0, "Ctrl and 0 goes back to normal")
        step, _w = self.build()
        step.step_text_size(-1)
        self.assertFalse(step.again, "and Normal is the bottom")
        self.assertTrue(step.root.bind("<Control-minus>") and step.root.bind("<Control-plus>") and step.root.bind("<Control-Key-0>"))
        step.set_text_size(1.3)

        big, _w = self.build()
        self.assertAlmostEqual(ui.S, normal_s * 1.3)
        self.assertEqual(ui.F["body"][1], round(normal_body * 1.3))
        self.assertTrue(ui.F["has_icons"] in (True, False))
        for name, _title, _glyph in window.SCREENS:
            big.show(name)
            big.root.update_idletasks()
        big.set_text_size(1.0)
        self.assertEqual(api.load_prefs(self.home)["zoom"], 1.0)
        back, _w = self.build()
        self.assertAlmostEqual(ui.S, normal_s)

    def test_3340_the_open_flags_tile_draws_its_week_as_a_small_line(self):
        self.assertIsNone(api.trend([], "open flags"))
        self.assertIsNone(api.trend([4, 4, 4], "open flags"), "a flat line says nothing the number does not")
        values, words = api.trend([24, 24, 9, 7], "open flags")
        self.assertEqual(words, "The last 7 days: down from 24 to 7 open flags. The dot is now.")
        self.assertIn("up from 3 to 5 open flags, with 9 at the most", api.trend([3, 9, 5], "open flags")[1])
        self.assertIn("back at 5 open flags, with 8 at the most", api.trend([5, 8, 5], "open flags")[1])
        pts = ui.spark_points([0, 10, 5], 100, 40, 4)
        self.assertEqual(pts, [4.0, 36.0, 50.0, 4.0, 96.0, 20.0], "oldest left, newest right, highest on top")
        self.assertEqual(ui.spark_points([7], 100, 40, 4), [])

        app, window = self.build()

        def sparks(widget):
            found = [widget] if isinstance(widget, ui.Spark) else []
            for child in widget.winfo_children():
                found += sparks(child)
            return found
        self.assertEqual(sparks(app.root), [], "no history yet: the tile keeps its plain mark")
        store = HomeStore(self.home)
        now = time.time()
        for hours, n in ((30, 9), (20, 9), (10, 4), (1, 2)):
            store.append_jsonl({"ts": util.iso(now - hours * 3600), "metric": "open_flags", "value": n, "look_s": 1.0},
                               "logs", "metrics.jsonl")
        app._hist = (0.0, None)
        app.show("activity")
        app.show("overview")
        self.assertEqual(sparks(app.root), [], "'value' counts every kind of flag; the tile does not, so no line from it")
        os.remove(store.path("logs", "metrics.jsonl"))
        for hours, n in ((30, 6), (20, 6), (10, 3), (0.5, 1)):
            store.append_jsonl({"ts": util.iso(now - hours * 3600), "metric": "open_flags", "value": n + 5, "need": n,
                                "look_s": 1.0}, "logs", "metrics.jsonl")
        app._hist = (0.0, None)
        app.show("activity")
        app.show("overview")
        found = sparks(app.root)
        self.assertEqual(len(found), 1)
        self.assertGreaterEqual(len(found[0].points), 4)
        self.assertEqual(len(found[0].find_all()), 2, "one line and one dot")
        first = app.history()
        self.assertIs(app.history(), first, "the log is not read again on every redraw")

    def test_a_chart_lights_the_column_under_the_mouse_and_reports_it(self):
        app, _window = self.build()
        seen = []
        chart = ui.Columns(app.root, [1, 5, 3, 2], "#336699", on_hover=seen.append)
        chart.paint(200)
        self.assertEqual(len(chart._bars), 4)
        chart.light(1)
        item, colour = chart._bars[1]
        self.assertNotEqual(chart.itemcget(item, "fill"), colour, "the column under the mouse is brighter")
        chart.light(1)                                       # the same column again: no second report
        chart.light(3)
        self.assertEqual(chart.itemcget(item, "fill"), colour, "and goes back when the mouse moves on")
        chart.light(None)
        self.assertEqual(seen, [1, 3, None])
        self.assertEqual({chart.itemcget(i, "fill") for i, _c in chart._bars}, {"#336699"})
        chart.paint(200)                                     # a repaint forgets the lit column without an error
        chart.light(2)
        self.assertEqual(seen[-1], 2)

    def test_hints_show_one_at_a_time_and_go_away(self):
        app, window = self.build()
        first = ui.show_tip(app._foot_state, "A hint")
        self.assertEqual(first.winfo_children()[0].cget("text"), "A hint")
        second = ui.show_tip(app._foot_dot, "Another")
        self.assertFalse(first.winfo_exists(), "the earlier hint is gone")
        self.assertTrue(second.winfo_exists())
        ui.hide_tip(app._foot_dot)
        self.assertFalse(second.winfo_exists())
        self.assertIsNone(ui.show_tip(app._foot_state, ""), "no words, no hint")
        ui.hide_tip(app._foot_state)                         # hiding when nothing is shown is fine
        for word in ("Watching", "Paused", "Not looking", "Waiting"):
            self.assertTrue(window.STATE_HINT[word])
        app._chrome()
        self.assertIn(app._foot_state.cget("text"), window.STATE_HINT, "every state the footer can show has a hint")

    def test_the_drive_through_every_feature_passes_and_puts_everything_back(self):
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
        import app_drive

        def flags(c):
            some_flags(c)
            c.agents["NineS"] = {"state": "ok", "version": "2.11.0", "words": "running"}
        self.tick(flags, time.time() - 5)
        api.accept(self.home, "nines.log.errors")
        before = (self.home / "data" / "triage.json").read_text(encoding="utf-8")
        said = []
        rows = app_drive.drive(self.home, jobs=(), say=said.append)
        self.assertEqual([name for name, ok, _w in rows if not ok], [], "\n".join(said))
        self.assertGreaterEqual(len(rows), 15)
        self.assertEqual(json.loads((self.home / "data" / "triage.json").read_text(encoding="utf-8")), json.loads(before))
        self.assertFalse((self.home / "PAUSED").exists())
        self.assertFalse((self.home / "config.toml").exists(), "the switches were only flipped on the throwaway copy")

    def test_a_long_list_can_be_shown_whole_and_copied_whole(self):
        def flags(c):
            for i in range(11):
                c.flag(f"security.zip_keys.{i:02d}", "Smith", "warning", "A zip holds 1 key file", "d", f"C:\\Old\\z{i:02d}.zip")
            c.flag("leak.log", "Smith", "warning", "A log holds a key", "Nothing listed.")
        self.tick(flags, NOW)
        by_key = {f["key"]: f for f in api.snapshot(self.home, NOW)["flags"]}
        group, single = by_key["security.zip_keys"], by_key["leak.log"]
        self.assertEqual(len(group["items"]), 11)
        self.assertEqual(single["items"], [])
        self.assertIn("and 3 more", group["detail"], "what Discord got stays short")
        whole = api.full_detail(group)
        self.assertNotIn("more", whole.split("z00.zip", 1)[1])
        self.assertEqual(whole.count("\u2022"), 11)
        self.assertIn("C:\\Old\\z10.zip", whole)
        self.assertNotIn("`", whole)
        self.assertEqual(api.full_detail(single), single["detail"])
        self.assertIn("z10.zip", api.flag_text(group), "copy gives the whole list")
        self.assertIn("C:\\Old\\z10.zip", api.flag_paths(group, limit=50))

        app, window = self.build()
        app.expanded = {"security.zip_keys"}
        app.show("flags")
        import tkinter as tk

        def words(widget=None):
            out = []
            for child in (widget or app.scroll.body).winfo_children():
                if isinstance(child, tk.Label):
                    out.append(str(child.cget("text")))
                out += words(child)
            return out
        self.assertFalse(any("z10.zip" in t for t in words()))
        app.toggle_full("security.zip_keys")
        self.assertTrue(any("z10.zip" in t for t in words()))
        app.toggle_full("security.zip_keys")
        self.assertFalse(any("z10.zip" in t for t in words()))

    def test_these_are_fine_sits_on_the_flag_that_needs_it(self):
        def flags(c):
            c.flag("autostart.new", "Smith", "warning", "2 new things are set to start by themselves",
                   "If you installed them, double-click approve_smith.bat and I will not mention them again.")
            c.flag("leak.log", "Smith", "warning", "A log holds a key", "Nothing to approve.")
        self.tick(flags, NOW)
        app, window = self.build()
        asked = []
        app.approve = lambda: asked.append(1)
        app.expanded = {"autostart.new", "leak.log"}
        app.show("flags")
        def every(widget):
            for child in widget.winfo_children():
                yield child
                yield from every(child)
        buttons = [w for w in every(app.scroll.body) if isinstance(w, ui.Button) and w.text == "These are fine"]
        self.assertEqual(len(buttons), 1)
        buttons[0].command()
        self.assertEqual(asked, [1])

    def test_the_window_fades_in_and_always_ends_solid(self):
        from smith.app import window
        self.tick(some_flags, time.time())
        app = window.App(self.home, visible=True, fade=True)
        self.addCleanup(app.destroy)
        self.assertEqual(float(app.root.attributes("-alpha")), 0.0)
        app.fade_in()
        deadline = time.time() + 3
        while app._fading and time.time() < deadline:
            app.root.update()
            time.sleep(0.01)
        self.assertEqual(float(app.root.attributes("-alpha")), 1.0)
        self.assertFalse(app._fading)
        app.root.attributes("-alpha", 0.3)
        app.fade_in(10**6)                                   # the safety net: one call makes it solid
        self.assertEqual(float(app.root.attributes("-alpha")), 1.0)
        plain, _w = self.build()
        self.assertFalse(plain._fading, "only the real start fades; tools and tests get a solid window at once")

        app.toast("Saved.")
        deadline = time.time() + 2
        while time.time() < deadline and int(app._toast.place_info()["y"]) != -ui.px(26):
            app.root.update()
            time.sleep(0.01)
        self.assertEqual(int(app._toast.place_info()["y"]), -ui.px(26), "the toast comes to rest where it always sat")

    def test_closing_a_hidden_window_saves_nothing(self):
        from smith.app import window
        app = window.App(self.home, visible=False)
        app.close()
        self.assertFalse((self.home / "data" / "app.json").exists())


if __name__ == "__main__":
    unittest.main()
