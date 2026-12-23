"""Smith 2.0.0: grouped flags, accepting, reminder back-off, the score, the new checks, the page and the brief."""

import io
import json
import contextlib

from smith import advice, cli, engine, telemetry, triage
from smith.checks import deps, exposure, leaks, security
from tests.helpers import NOW, FleetCase
from tests.test_engine import Recorder, checks_from

HOUR, DAY = 3600, 86400


def zips(n, level="warning", prefix="security.zip_keys."):
    def run(ctx):
        for i in range(n):
            ctx.flag(f"{prefix}{i:04d}", "Smith", level, "A zip holds 1 key file", "easy to send", f"C:\\AI Agent\\z{i}.zip")
    return run


class EngineCase(FleetCase):
    def setUp(self):
        super().setUp()
        self.rec = Recorder()

    def tick(self, fn, now):
        return engine.tick(self.home, root=self.root, now=now, notifier=self.rec, checks=checks_from(fn), quiet=True)

    def state_now(self):
        return json.loads((self.home / "data" / "state.json").read_text(encoding="utf-8"))

    def status(self):
        return json.loads((self.home / "data" / "status.json").read_text(encoding="utf-8"))

    def accept(self, *words, now=NOW):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            args = cli.build_parser().parse_args(["accept", *words, "--home", str(self.home)])
            args.now = now
            code = cli.cmd_accept(args)
        return code, out.getvalue()


class GroupingTests(EngineCase):
    def test_twenty_zip_flags_become_one_message_and_one_flag(self):
        self.tick(lambda c: None, NOW)
        self.tick(zips(20), NOW + 120)
        posts = [m for m in self.rec.messages if "zips hold key files" in m]
        self.assertEqual(len(posts), 1)
        self.assertIn("20 zips hold key files", posts[0])
        self.assertIn("and 12 more", posts[0])
        st = self.status()
        self.assertEqual(st["open_flags"], 1)
        self.assertEqual(st["flags"][0]["count"], 20)
        self.assertEqual(st["flags"][0]["key"], "security.zip_keys")

    def test_one_member_keeps_its_place_and_a_plain_title(self):
        self.tick(lambda c: None, NOW)
        self.tick(zips(1), NOW + 120)
        post = [m for m in self.rec.messages if "A zip holds key files" in m][0]
        self.assertIn("z0.zip", post)

    def test_a_group_that_grows_is_told_once_and_a_shrinking_one_is_not(self):
        self.tick(lambda c: None, NOW)
        self.tick(zips(3), NOW + 120)
        self.tick(zips(4), NOW + 240)
        self.assertEqual(sum("4 zips hold key files (was 3)" in m for m in self.rec.messages), 1)
        before = len(self.rec.messages)
        self.tick(zips(2), NOW + 360)
        self.assertEqual(len(self.rec.messages), before)

    def test_the_worst_member_sets_the_level(self):
        def run(ctx):
            ctx.flag("security.zip_token.a", "Smith", "critical", "t", "d", "a.zip")
            ctx.flag("security.zip_token.b", "Smith", "critical", "t", "d", "b.zip")
        self.tick(lambda c: None, NOW)
        self.tick(run, NOW + 120)
        st = self.status()
        self.assertEqual(st["open_critical"], 1)
        self.assertIn("2 zips hold a copy of the Robinhood login token", st["flags"][0]["title"])

    def test_events_and_other_flags_are_left_alone(self):
        found = triage.group_findings([engine.Finding("zapp.down", "Zapp", "critical", "x"),
                                       engine.Finding("security.zip_keys.1", "Smith", "info", "x", kind="event")],
                                      engine.Finding)
        self.assertEqual([f.key for f in found], ["zapp.down", "security.zip_keys.1"])

    def test_3210_unpinned_addons_are_one_line_and_the_takeover_is_silent(self):
        def per_agent(c):
            for name, n in (("Claudia", 6), ("Key", 6), ("Zapp", 7)):
                c.flag(f"security.unpinned.{name}", "Smith", "info", f"{name} installs {n} add-ons without a fixed version",
                       "d", f"C:\\AI Agent\\{name}\\requirements.txt")

        self.tick(lambda c: None, NOW)
        state = self.state_now()
        state["schema"] = 2                                  # the memory of 3.20.0: one open flag per agent
        for name in ("Claudia", "Key", "Zapp"):
            state.setdefault("open", {})[f"security.unpinned.{name}"] = {
                "first_seen": NOW - 9 * DAY, "last_seen": NOW, "posted": NOW - 9 * DAY, "missing": 0, "level": "info",
                "title": f"{name} installs add-ons without a fixed version", "detail": "", "where": "", "agent": "Smith",
                "stale": False}
        (self.home / "data" / "state.json").write_text(json.dumps(state), encoding="utf-8")
        before = len(self.rec.messages)
        self.tick(per_agent, NOW + 120)
        self.tick(per_agent, NOW + 240)
        self.tick(per_agent, NOW + 360)
        self.assertEqual(len(self.rec.messages), before, "nothing is posted because of the regrouping")
        state = self.state_now()
        self.assertEqual(state["schema"], 3)
        mine = {k: v for k, v in state["open"].items() if k.startswith("security.unpinned")}
        self.assertEqual(list(mine), ["security.unpinned"])
        self.assertEqual(mine["security.unpinned"]["count"], 3)
        self.assertEqual(mine["security.unpinned"]["first_seen"], NOW - 9 * DAY, "it keeps its age")
        flag = next(f for f in self.status()["flags"] if f["key"] == "security.unpinned")
        self.assertEqual(flag["title"], "3 agents install add-ons without a fixed version")
        self.assertIn("Zapp\\requirements.txt", flag["detail"])

    def test_3240_a_big_group_remembers_every_place_and_a_small_one_needs_no_list(self):
        self.tick(zips(12), NOW)
        flag = next(f for f in self.status()["flags"] if f["key"] == "security.zip_keys")
        self.assertEqual(len(flag["items"]), 12)
        self.assertIn("and 4 more", flag["detail"])
        self.tick(zips(3), NOW + 120)
        flag = next(f for f in self.status()["flags"] if f["key"] == "security.zip_keys")
        self.assertNotIn("items", flag, "three fit in the short list already")
        self.assertNotIn("items", self.state_now()["open"]["security.zip_keys"])

    def test_3280_one_cause_one_flag_for_morpheus_and_the_folding_is_silent(self):
        def effects(c):
            c.flag("morpheus.failing", "Morpheus", "warning", "Morpheus's checks are failing", "d")
            c.flag("heartbeat.Morpheus.stale", "Morpheus", "warning", "Morpheus has gone quiet", "d")
            c.flag("heartbeat.Key.stale", "Key", "warning", "Key has gone quiet", "d")

        def cause_too(c):
            effects(c)
            c.flag("morpheus.signin", "Morpheus", "warning", "Morpheus needs you to sign in to Robinhood again", "d")

        self.tick(effects, NOW)
        self.assertEqual({f["key"] for f in self.status()["flags"]},
                         {"morpheus.failing", "heartbeat.Morpheus.stale", "heartbeat.Key.stale"})
        before = len(self.rec.messages)
        for i in range(1, 6):
            self.tick(cause_too, NOW + 120 * i)
        self.assertEqual({f["key"] for f in self.status()["flags"]}, {"morpheus.signin", "heartbeat.Key.stale"})
        new = "\n".join(str(m) for m in self.rec.messages[before:])
        self.assertIn("sign in to Robinhood", new)
        self.assertNotIn("cleared", new.lower(), "nothing was fixed, so nothing is called cleared")
        self.assertNotIn("gone quiet", new)
        before = len(self.rec.messages)
        for i in range(6, 12):
            self.tick(effects, NOW + 120 * i)          # the sign-in works again but Morpheus is still silent: that is news
        self.assertIn("heartbeat.Morpheus.stale", {f["key"] for f in self.status()["flags"]})
        self.assertIn("gone quiet", "\n".join(str(m) for m in self.rec.messages[before:]))

    def test_taking_over_from_1x_is_silent(self):
        self.tick(lambda c: None, NOW)
        state = self.state_now()
        state.pop("schema")
        for i in range(20):
            state.setdefault("open", {})[f"security.zip_keys.{i:04d}"] = {
                "first_seen": NOW - 20 * DAY + i, "last_seen": NOW, "posted": NOW - 20 * DAY, "missing": 0,
                "level": "warning", "title": "A zip holds 1 key file", "detail": "", "where": f"z{i}.zip",
                "agent": "Smith", "stale": False}
        (self.home / "data" / "state.json").write_text(json.dumps(state), encoding="utf-8")
        before = len(self.rec.messages)
        self.tick(zips(20), NOW + 120)
        self.tick(zips(20), NOW + 240)
        self.assertEqual(len(self.rec.messages), before, self.rec.messages[before:])
        rec = self.state_now()["open"]["security.zip_keys"]
        self.assertEqual(rec["count"], 20)
        self.assertEqual(rec["first_seen"], NOW - 20 * DAY)


class AcceptTests(EngineCase):
    def crit(self, ctx):
        ctx.flag("zapp.down", "Zapp", "critical", "Zapp is not running", "It is off.")

    def test_an_accepted_flag_is_never_repeated_and_leaves_the_counts(self):
        self.tick(lambda c: None, NOW)
        self.tick(self.crit, NOW + 120)
        code, words = self.accept("1", now=NOW + 130)
        self.assertEqual(code, 0)
        self.assertIn("Accepted", words)
        self.assertIn("critical", words)
        for i in range(2, 400):
            self.tick(self.crit, NOW + 120 + i * HOUR)
        self.assertEqual(sum("STILL OPEN" in m for m in self.rec.messages), 0)
        st = self.status()
        self.assertEqual((st["open_flags"], st["open_critical"], st["accepted_flags"]), (0, 0, 1))
        self.assertTrue(st["flags"][0]["accepted"])

    def test_days_run_out_and_it_comes_back_once(self):
        self.tick(lambda c: None, NOW)
        self.tick(self.crit, NOW + 120)
        self.accept("1", "2", now=NOW + 130)
        self.tick(self.crit, NOW + DAY)
        self.assertFalse(any("back on my list" in m for m in self.rec.messages))
        self.tick(self.crit, NOW + 2 * DAY + 200)
        self.tick(self.crit, NOW + 2 * DAY + 320)
        back = [m for m in self.rec.messages if "back on my list" in m]
        self.assertEqual(len(back), 1)
        self.assertIn("run out", back[0])

    def test_a_group_that_outgrows_the_acceptance_comes_back(self):
        self.tick(lambda c: None, NOW)
        self.tick(zips(3), NOW + 120)
        self.accept("1", now=NOW + 130)
        self.tick(zips(3), NOW + 240)
        self.tick(zips(5), NOW + 360)
        back = [m for m in self.rec.messages if "back on my list" in m]
        self.assertEqual(len(back), 1)
        self.assertIn("was 3, now 5", back[0])

    def test_clearing_is_silent_and_forgets_the_acceptance(self):
        self.tick(lambda c: None, NOW)
        self.tick(self.crit, NOW + 120)
        self.accept("1", now=NOW + 130)
        self.tick(lambda c: None, NOW + 240)
        self.tick(lambda c: None, NOW + 360)
        self.assertFalse(any("cleared" in m for m in self.rec.messages))
        self.assertEqual(engine.load_accepted(engine.HomeStore(self.home)), {})
        self.tick(self.crit, NOW + 480)
        self.assertEqual(sum("Zapp is not running" in m for m in self.rec.messages), 2)

    def test_undo_and_bad_input(self):
        self.tick(lambda c: None, NOW)
        self.tick(self.crit, NOW + 120)
        self.accept("1", now=NOW + 130)
        code, words = self.accept("undo", "1", now=NOW + 140)
        self.assertIn("Taken back", words)
        self.tick(self.crit, NOW + 240)
        self.assertEqual(self.status()["open_critical"], 1)
        self.assertEqual(self.accept("9")[0], 1)
        self.assertEqual(self.accept("x")[0], 1)


class BackoffTests(EngineCase):
    def test_reminders_come_after_6h_1d_3d_then_weekly(self):
        self.assertEqual([triage.repeat_after_s(6 * HOUR, n) / HOUR for n in range(6)], [6, 24, 72, 168, 168, 168])
        self.tick(lambda c: None, NOW)
        crit = lambda ctx: ctx.flag("t.c", "Zapp", "critical", "Halted")
        t = NOW + 120
        while t <= NOW + 15 * DAY:
            self.tick(crit, t)
            t += HOUR
        # 1.x would have reminded 59 times in 15 days; 2.0.0: at 6 h, +1 d, +3 d, +7 d
        self.assertEqual(sum("STILL OPEN" in m for m in self.rec.messages), 4)


class ScoreTests(FleetCase):
    def test_score_counts_only_unaccepted_security_flags(self):
        flags = {"security.zip_token": {"level": "critical", "count": 2},
                 "security.zip_keys": {"level": "warning", "count": 20},
                 "zapp.down": {"level": "critical"},
                 "security.funnel_on": {"level": "info"}}
        sc = triage.score(flags)
        self.assertEqual(sc["value"], 100 - (25 + 5) - (6 + 4))
        self.assertEqual(sc["grade"], "needs attention")
        flags["security.zip_token"]["accepted"] = True
        self.assertEqual(triage.score(flags)["value"], 90)
        self.assertEqual(triage.score({})["grade"], "strong")

    def test_do_next_puts_the_serious_security_things_first_with_advice(self):
        flags = {"zapp.down": {"level": "critical", "first_seen": NOW - 9 * DAY, "title": "Zapp is not running", "agent": "Zapp"},
                 "security.zip_token": {"level": "critical", "first_seen": NOW - DAY, "title": "T", "agent": "Smith"},
                 "security.zip_keys": {"level": "warning", "first_seen": NOW - 30 * DAY, "title": "K", "agent": "Smith"},
                 "x.info": {"level": "info", "first_seen": NOW, "title": "i", "agent": "Smith"}}
        steps = triage.do_next(flags, NOW)
        self.assertEqual([s["key"] for s in steps], ["security.zip_token", "zapp.down", "security.zip_keys"])
        self.assertTrue(all(s["do"] for s in steps))

    def test_every_advice_has_the_three_parts(self):
        for prefix, tip in advice.ADVICE.items():
            self.assertTrue(tip["why"] and tip["do"] and tip["minutes"], prefix)
        self.assertEqual(advice.for_key("nothing.known"), advice.DEFAULT)
        self.assertIn("Robinhood", advice.for_key("security.zip_token")["do"])


class ExposureCase(FleetCase):
    def setUp(self):
        super().setUp()
        self._keep = (security.IS_WINDOWS, exposure.ASK, exposure.host_allowed)
        security.IS_WINDOWS = True
        exposure.host_allowed = lambda: True
        self.answer = {"ok": True, "listeners": [], "procs": [], "tasks": [], "runkeys": []}
        self.posture = {"ok": True, "uac": 1, "rdp_deny": 1, "update_age_days": 5, "tamper": True, "guest": False}
        self.asked = []

        def ask(script, timeout=90):
            self.asked.append(script)
            return self.posture if "EnableLUA" in script else self.answer
        exposure.ASK = ask

    def tearDown(self):
        security.IS_WINDOWS, exposure.ASK, exposure.host_allowed = self._keep
        super().tearDown()

    def look(self, now=None):
        ctx = self.ctx(now)
        exposure.run(ctx)
        return ctx


class ListenerTests(ExposureCase):
    def test_only_fleet_programs_open_to_the_network_are_flagged(self):
        fleet = str(self.root)
        self.answer["listeners"] = [
            {"LocalAddress": "0.0.0.0", "LocalPort": 8444, "OwningProcess": 10},
            {"LocalAddress": "127.0.0.1", "LocalPort": 8791, "OwningProcess": 11},
            {"LocalAddress": "100.101.5.5", "LocalPort": 8443, "OwningProcess": 12},
            {"LocalAddress": "0.0.0.0", "LocalPort": 445, "OwningProcess": 4},
            {"LocalAddress": "::", "LocalPort": 50123, "OwningProcess": 4}]
        self.answer["procs"] = [
            {"ProcessId": 10, "Name": "python.exe", "ExecutablePath": fleet + "\\Apps\\Pocket\\.venv\\python.exe", "CommandLine": "python serve.py --token sk-ant-abcdefghijklmnopqrstuvwxyz123456"},
            {"ProcessId": 11, "Name": "python.exe", "ExecutablePath": fleet + "\\Meowth\\x\\python.exe", "CommandLine": ""},
            {"ProcessId": 12, "Name": "python.exe", "ExecutablePath": "C:\\Python\\python.exe", "CommandLine": f'python "{fleet}\\NineS\\tracker.py"'},
            {"ProcessId": 4, "Name": "System", "ExecutablePath": None, "CommandLine": None}]
        ctx = self.look()
        f = self.find(ctx, "exposure.fleet_listeners")
        self.assertEqual((f.level, f.count), ("warning", 1))
        self.assertIn("Apps: port 8444", f.detail)
        self.assertIn("NineS port 8443", f.detail)            # tailnet only: mentioned, not counted
        self.assertNotIn("Meowth", f.detail)
        self.assertNotIn("sk-ant", f.detail)
        self.assertEqual(self.state["x2"]["exposure"]["other_listeners"], ["system:445"])

    def test_a_new_outside_listener_is_one_info_event_and_results_repeat_between_rounds(self):
        self.answer["listeners"] = [{"LocalAddress": "0.0.0.0", "LocalPort": 445, "OwningProcess": 4}]
        self.answer["procs"] = [{"ProcessId": 4, "Name": "System"}]
        self.look()
        self.answer["listeners"].append({"LocalAddress": "0.0.0.0", "LocalPort": 3389, "OwningProcess": 9})
        self.answer["procs"].append({"ProcessId": 9, "Name": "svchost.exe"})
        ctx = self.look(NOW + 120)
        self.assertEqual(ctx.findings, [], "asked only every 30 minutes")
        ctx = self.look(NOW + 1900)
        events = [f for f in ctx.findings if f.kind == "event"]
        self.assertEqual(len(events), 1)
        self.assertIn("svchost.exe on port 3389", events[0].title)
        self.assertEqual(len([s for s in self.asked if "Get-NetTCPConnection" in s]), 2)

    def test_check_now_and_the_self_tests_never_ask_windows(self):
        ctx = self.ctx()
        ctx.can_act = False
        exposure.run(ctx)
        exposure.host_allowed = lambda: False
        self.look()
        self.assertEqual(self.asked, [])

    def test_no_answer_keeps_the_last_answers(self):
        fleet = str(self.root)
        self.answer["listeners"] = [{"LocalAddress": "0.0.0.0", "LocalPort": 8444, "OwningProcess": 10}]
        self.answer["procs"] = [{"ProcessId": 10, "Name": "python.exe", "ExecutablePath": fleet + "\\Apps\\p.exe"}]
        self.look()
        exposure.ASK = lambda script, timeout=90: None
        ctx = self.look(NOW + 4000)
        self.assertIsNotNone(self.find(ctx, "exposure.fleet_listeners"))


class AutostartTests(ExposureCase):
    def test_first_round_remembers_then_new_outside_entries_wait_for_approval(self):
        self.answer["tasks"] = [{"Name": "Smith", "Path": "\\", "Run": f"{self.root}\\Smith\\Smith_v1.1.3\\pythonw.exe tick"},
                                {"Name": "GoogleUpdater{11111111-2222-3333-4444-555555555555}", "Path": "\\", "Run": "C:\\g\\130.0.1\\updater.exe"}]
        self.assertEqual(self.look().findings, [])
        # an update moves version numbers and ids: no news
        self.answer["tasks"][1] = {"Name": "GoogleUpdater{99999999-2222-3333-4444-555555555555}", "Path": "\\", "Run": "C:\\g\\131.2.0\\updater.exe"}
        # the fleet's own task moves to a new version folder: no flag
        self.answer["tasks"][0]["Run"] = f"{self.root}\\Smith\\Smith_v2.0.0\\pythonw.exe tick"
        self.assertEqual([f for f in self.look(NOW + 2000).findings if f.kind == "flag"], [])
        self.answer["runkeys"] = [{"Key": "HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Run", "Name": "Updater", "Run": "C:\\Users\\x\\AppData\\evil.exe --key=supersecretvalue123"}]
        ctx = self.look(NOW + 4000)
        f = self.find(ctx, "autostart.new")
        self.assertIn("Something new is set to start by itself", f.title)
        self.assertIn("Updater (new)", f.detail)
        self.assertNotIn("supersecretvalue123", f.detail)
        self.assertEqual(exposure.approve_autostarts(self.state), 1)
        self.assertIsNone(self.find(self.look(NOW + 4100), "autostart.new"))
        self.assertIsNone(self.find(self.look(NOW + 6100), "autostart.new"))

    def test_a_new_fleet_task_is_an_info_event_only(self):
        self.look()
        self.answer["tasks"] = [{"Name": "Kelevra", "Path": "\\", "Run": f'pythonw "{self.root}\\Kelevra\\run.py"'}]
        ctx = self.look(NOW + 2000)
        self.assertEqual([(f.kind, f.level) for f in ctx.findings], [("event", "info")])
        self.assertIn("Kelevra", ctx.findings[0].title)

    def test_370_a_task_started_inside_the_fleet_folder_is_a_fleet_task(self):
        self.look()
        self.answer["tasks"] = [{"Name": "Lookout", "Path": "\\", "Run": "C:\\Python\\pythonw.exe -B lookout.py watch",
                                 "Dir": f"{self.root}\\Lookout\\Lookout_v1.0.0"},
                                {"Name": "Stranger", "Path": "\\", "Run": "C:\\Python\\pythonw.exe -B thing.py",
                                 "Dir": "C:\\Users\\x\\Downloads"}]
        ctx = self.look(NOW + 2000)
        self.assertEqual(sorted((f.kind, f.level) for f in ctx.findings), [("event", "info"), ("flag", "warning")])
        flag = self.find(ctx, "autostart.new")
        self.assertIn("Stranger (new)", flag.detail)
        self.assertIn("started in C:\\Users\\x\\Downloads", flag.detail)
        self.assertNotIn("Lookout", flag.detail)

    def test_370_tasks_that_waited_under_200_are_recognised_after_the_update(self):
        self.look()
        self.answer["tasks"] = [{"Name": "Vault", "Path": "\\", "Run": "C:\\Python\\pythonw.exe -B vault.py run"}]   # 2.0.0 saw no folder
        self.assertIsNotNone(self.find(self.look(NOW + 2000), "autostart.new"))
        self.answer["tasks"][0]["Dir"] = f"{self.root}\\Vault\\Vault_v1.0.0"
        ctx = self.look(NOW + 4000)
        self.assertIsNone(self.find(ctx, "autostart.new"))
        self.assertEqual([(f.kind, f.level) for f in ctx.findings], [("event", "info")])
        self.assertEqual([f for f in self.look(NOW + 6000).findings], [], "told once, then quiet")

    def test_3190_a_placeholder_task_is_news_once_and_flagged_when_it_gets_a_real_command(self):
        from smith.checks import exposure
        for cmd in ("cmd.exe /c rem", "CMD /C REM", '"C:\\Windows\\System32\\cmd.exe" /c rem', "cmd.exe  /c   rem "):
            self.assertTrue(exposure.does_nothing(cmd), cmd)
        for cmd in ("cmd.exe /c rem & calc.exe", "cmd.exe /c rem x", "cmd.exe /c remove.bat", "cmd.exe /k rem", "",
                    "C:\\Temp\\cmd.exe /c rem", "powershell -c rem", "cmd.exe /c rem\ncalc"):
            self.assertFalse(exposure.does_nothing(cmd), cmd)
        self.look()
        self.answer["tasks"] = [{"Name": "Night", "Path": "\\", "Run": "cmd.exe /c rem"}]
        ctx = self.look(NOW + 2000)
        self.assertIsNone(self.find(ctx, "autostart.new"))
        self.assertEqual([(f.kind, f.level) for f in ctx.findings], [("event", "info")])
        self.assertIn("does nothing", ctx.findings[0].title)
        self.assertEqual(self.look(NOW + 4000).findings, [], "told once, then quiet")
        self.answer["tasks"][0]["Run"] = "cmd.exe /c C:\\Users\\x\\Downloads\\thing.exe"
        flag = self.find(self.look(NOW + 6000), "autostart.new")
        self.assertIsNotNone(flag, "the day it starts something real it is a warning")
        self.assertIn("Night (changed)", flag.detail)

    def test_an_entry_that_goes_away_stops_being_flagged(self):
        self.look()
        self.answer["runkeys"] = [{"Key": "HKLM:\\x", "Name": "Thing", "Run": "C:\\t.exe"}]
        self.assertIsNotNone(self.find(self.look(NOW + 2000), "autostart.new"))
        self.answer["runkeys"] = []
        self.assertIsNone(self.find(self.look(NOW + 4000), "autostart.new"))


class PostureTests(ExposureCase):
    def test_good_settings_are_quiet_and_bad_ones_flag(self):
        self.assertEqual(self.look().findings, [])
        self.posture.update(uac=0, rdp_deny=0, update_age_days=90, tamper=False, guest=True)
        ctx = self.look(NOW + 7 * HOUR)
        self.assertEqual(self.keys(ctx), {"posture.uac_off", "posture.rdp_on", "posture.updates_old",
                                          "posture.tamper_off", "posture.guest_on"})
        self.assertEqual(self.keys(ctx, "critical"), {"posture.uac_off"})

    def test_unknown_answers_flag_nothing(self):
        self.posture = {"ok": True, "uac": None, "rdp_deny": None, "update_age_days": None, "tamper": None, "guest": None}
        self.assertEqual(self.look().findings, [])
        facts = self.state["x2"]["exposure"]["pc"]["facts"]
        self.assertEqual({f["state"] for f in facts if f["name"] != "Antivirus (Defender)"}, {"unknown"})

    def test_330_firewall_antivirus_and_virus_list(self):
        self.posture.update(fw_off="", realtime=True, av_mode="Normal", defs_age_days=0)
        ctx = self.look()
        self.assertEqual(ctx.findings, [])
        pc = self.state["x2"]["exposure"]["pc"]
        self.assertEqual(len(pc["facts"]), 8)
        self.assertEqual({f["state"] for f in pc["facts"]}, {"ok"})
        self.posture.update(fw_off="Public", realtime=False, defs_age_days=12)
        ctx = self.look(NOW + 7 * HOUR)
        self.assertEqual(self.keys(ctx), {"posture.firewall_off", "posture.realtime_off", "posture.defs_old"})
        self.assertEqual(self.keys(ctx, "critical"), {"posture.realtime_off"})
        titles = " | ".join(f.title for f in ctx.findings)
        self.assertIn("off for public networks", titles)
        self.assertIn("12 days old", titles)
        bad = {f["name"]: f["words"] for f in self.state["x2"]["exposure"]["pc"]["facts"] if f["state"] == "bad"}
        self.assertEqual(set(bad), {"Firewall", "Antivirus (Defender)", "Virus list"})
        self.posture.update(fw_off="Domain,Private,Public")
        ctx = self.look(NOW + 14 * HOUR)
        self.assertIn("posture.firewall_off", self.keys(ctx, "critical"))
        for key in ("posture.firewall_off", "posture.realtime_off", "posture.defs_old"):
            self.assertIn(key, advice.TABLE if hasattr(advice, "TABLE") else advice.ADVICE)

    def test_330_another_antivirus_in_charge_is_not_a_flag(self):
        self.posture.update(fw_off="", realtime=False, av_mode="Passive Mode", defs_age_days=40)
        self.assertEqual(self.look().findings, [])
        row = [f for f in self.state["x2"]["exposure"]["pc"]["facts"] if f["name"] == "Antivirus (Defender)"][0]
        self.assertEqual((row["state"], row["words"]), ("ok", "another antivirus is in charge"))

    def test_330_the_list_for_the_app_is_filled_soon_after_the_update(self):
        mem = self.state.setdefault("x2", {}).setdefault("exposure", {})
        mem["posture_at"] = NOW - HOUR                    # 2.0.0 asked an hour ago; the next turn would be 5 hours off
        self.look()
        self.assertIn("pc", mem)
        asked = len(self.asked)
        self.look(NOW + HOUR)                             # and then it is back to every 6 hours
        self.assertEqual(len([s for s in self.asked[asked:] if "EnableLUA" in s]), 0)


SECRET_HOOK = "https://discord.com/api/webhooks/123456789012345678/" + "A" * 60
SECRET_KEY = "sk-ant-" + "b" * 40


class LeakTests(FleetCase):
    def look(self, now=None):
        ctx = self.ctx(now)
        leaks.run(ctx)
        return ctx

    def test_a_key_in_a_log_is_critical_and_never_shown_or_kept(self):
        self.put("Zapp/logs/zapp.log", "started\n")
        self.assertEqual(self.look().findings, [])
        self.append("Zapp/logs/zapp.log", f"posting to {SECRET_HOOK}\nkey {SECRET_KEY}\n")
        ctx = self.look(NOW + 2 * HOUR)
        f = self.find(ctx, "leak.logs")
        self.assertEqual(f.level, "critical")
        self.assertIn("zapp.log", f.detail)
        self.assertIn("a Discord web hook address", f.detail)
        self.assertIn("an Anthropic key", f.detail)
        blob = f.detail + json.dumps(self.state)
        self.assertNotIn("A" * 20, blob)
        self.assertNotIn("b" * 20, blob)

    def test_old_lines_are_not_read_twice_and_a_rotated_log_clears(self):
        self.put("Zapp/logs/zapp.log", f"x {SECRET_KEY}\n")
        self.assertIsNotNone(self.find(self.look(), "leak.logs"))
        self.assertEqual(self.state["x2"]["leaks"]["found_logs"][str(self.root / "Zapp/logs/zapp.log")]["hits"], {"an Anthropic key": 1})
        self.look(NOW + 2 * HOUR)
        self.assertEqual(self.state["x2"]["leaks"]["found_logs"][str(self.root / "Zapp/logs/zapp.log")]["hits"], {"an Anthropic key": 1})
        self.put("Zapp/logs/zapp.log", "new\n")
        self.assertIsNone(self.find(self.look(NOW + 4 * HOUR), "leak.logs"))

    def test_a_key_in_a_script_is_a_warning_until_the_script_changes(self):
        script = self.put("Key_v1.0.0/tools/send.py", f'HOOK = "{SECRET_HOOK}"\n')
        self.put("Key_v1.0.0/tests/test_send.py", f'HOOK = "{SECRET_HOOK}"\n')        # tests are full of pretend keys
        self.put("Key_v1.0.0/.venv/Lib/site-packages/x.py", f'K = "{SECRET_KEY}"\n')
        self.put("Zapp/_to_delete/old.py", f'K = "{SECRET_KEY}"\n')
        self.put("Smith/tool.py", f'K = "{SECRET_KEY}"\n')                            # Smith's own home is skipped
        ctx = self.look()
        f = self.find(ctx, "leak.scripts")
        self.assertEqual((f.level, f.count), ("warning", 1))
        self.assertIn("send.py", f.detail)
        script.write_text("HOOK = os.environ['HOOK']\n", encoding="utf-8")
        self.assertIsNone(self.find(self.look(NOW + 2 * HOUR), "leak.scripts"))

    def test_ordinary_text_is_not_a_secret(self):
        self.put("Zapp/logs/zapp.log", "token=abc order 123456789012345678 sk-short eyJ.x.y https://discord.com/channels/1/2\n")
        self.put("Zapp/run.py", "API_KEY = os.environ.get('API_KEY')\n")
        self.assertEqual(self.look().findings, [])

    def test_check_now_reads_nothing(self):
        self.put("Zapp/logs/zapp.log", f"x {SECRET_KEY}\n")
        ctx = self.ctx()
        ctx.can_act = False
        leaks.run(ctx)
        self.assertEqual(ctx.findings, [])

    def test_the_time_budget_stops_a_round_and_the_next_one_goes_on(self):
        for i in range(5):
            self.put(f"A{i}/logs/a.log", f"x {SECRET_KEY}\n")
        ticks = iter(range(0, 1000, 10))
        ctx = self.ctx()
        self.cfg["leaks"]["budget_s"] = 15
        mem = self.state.setdefault("x2", {}).setdefault("leaks", {})
        leaks.scan(ctx, mem, clock=lambda: next(ticks))
        self.assertFalse(mem["finished"])
        self.assertLess(len(mem["logs"]), 5)


class DepsTests(FleetCase):
    def setUp(self):
        super().setUp()
        self._keep = (deps.FETCH, deps.host_allowed)
        deps.host_allowed = lambda: True
        self.sent = []
        self.put("Meowth/CURRENT", "Meowth_v1.10.0\n")
        for name in ("requests-2.31.0.dist-info", "urllib3-2.0.0.dist-info", "pip-26.2.1.dist-info", "requests"):
            self.put(f"Meowth/Meowth_v1.10.0/.venv/Lib/site-packages/{name}/x", "")

    def tearDown(self):
        deps.FETCH, deps.host_allowed = self._keep
        super().tearDown()

    def look(self, now=None):
        ctx = self.ctx(now)
        deps.run(ctx)
        return ctx

    def test_only_names_and_versions_are_sent_and_holes_are_flagged_per_agent(self):
        def fetch(queries, timeout=20):
            self.sent.append(queries)
            return [{"vulns": [{"id": "GHSA-aaaa"}]} if q["package"]["name"] == "requests" else {} for q in queries]
        deps.FETCH = fetch
        ctx = self.look()
        self.assertEqual(self.sent, [[{"package": {"name": "requests", "ecosystem": "PyPI"}, "version": "2.31.0"},
                                      {"package": {"name": "urllib3", "ecosystem": "PyPI"}, "version": "2.0.0"}]])
        f = self.find(ctx, "deps.Meowth")
        self.assertEqual((f.agent, f.level), ("Meowth", "warning"))
        self.assertIn("requests 2.31.0 (GHSA-aaaa)", f.detail)
        self.look(NOW + HOUR)
        self.assertEqual(len(self.sent), 1, "asked once a day")
        self.assertIsNotNone(self.find(self.look(NOW + 2 * HOUR), "deps.Meowth"))

    def test_no_internet_flags_nothing_and_tries_again_in_an_hour(self):
        calls = []
        deps.FETCH = lambda queries, timeout=20: calls.append(1)
        self.assertEqual(self.look().findings, [])
        self.look(NOW + 600)
        self.look(NOW + HOUR + 10)
        self.assertEqual(len(calls), 2)

    def test_self_tests_never_use_the_internet(self):
        deps.host_allowed = lambda: False
        deps.FETCH = lambda queries, timeout=20: self.fail("asked")
        self.look()


class PageAndBriefTests(EngineCase):
    def test_the_browser_page_of_200_is_gone_and_a_leftover_is_removed(self):
        (self.home / "dashboard.html").write_text("old page", encoding="utf-8")
        self.tick(lambda c: None, NOW)
        self.assertFalse((self.home / "dashboard.html").exists())

    def test_the_summary_carries_the_score_and_the_next_steps(self):
        self.tick(lambda c: c.flag("security.zip_token.a", "Smith", "critical", "T", "d", "a.zip"), NOW)
        hello = [m for m in self.rec.messages if "On watch" in m][0]
        self.assertIn("Security score: 75/100", hello)
        self.assertIn("Do next:", hello)

    def test_3330_the_sunday_summary_looks_back_a_week_and_the_others_do_not(self):
        crit = lambda c: c.flag("security.zip_token.a", "Smith", "critical", "T", "d", "a.zip")   # noqa: E731
        self.tick(crit, NOW)
        for i in range(1, 9 * 24):                           # nine days, one look an hour; the flag goes after two days
            self.tick(crit if i < 48 else (lambda c: None), NOW + i * HOUR)
        daily = [m for m in self.rec.messages if "daily summary" in m.lower() or "daily report" in m.lower()]
        self.assertGreaterEqual(len(daily), 8)
        sundays = [m for m in daily if "(Sun " in m.split("\n")[0]]
        self.assertTrue(sundays, daily[0][:120])
        for m in daily:
            self.assertEqual("This week:" in m, m in sundays, m[:200])
        self.assertIn("the security score went up from 75 to 100", sundays[-1])
        self.assertIn("1 flag opened, 1 cleared", sundays[-1])
        state = {"telemetry": {}}
        self.assertIsNone(telemetry.week_story(state, NOW), "nothing to compare yet")
        telemetry.day_set(state, NOW, "score", 80)
        self.assertIsNone(telemetry.week_story(state, NOW), "one day is not a trend")
        telemetry.day_set(state, NOW + 86400, "score", 80)
        self.assertIn("stayed at 80", telemetry.week_story(state, NOW + 86400))
        telemetry.day_set(state, NOW + 2 * 86400, "score", 64)
        self.assertIn("went down from 80 to 64", telemetry.week_story(state, NOW + 2 * 86400))

    def test_the_brief_names_slow_checks_noise_and_flags_never_acted_on(self):
        self.tick(lambda c: None, NOW)
        crit = lambda ctx: ctx.flag("t.c", "Zapp", "critical", "Halted")
        for i in range(1, 9 * 24):
            self.tick(crit, NOW + i * HOUR)
        brief = json.loads((self.home / "data" / "iteration_brief.json").read_text(encoding="utf-8"))
        self.assertEqual(brief["version"], engine.__version__)
        self.assertEqual(brief["never_acted_on"][0]["key"], "t.c")
        self.assertEqual(brief["kinds"]["t.c"]["opened"], 1)
        self.assertGreaterEqual(brief["kinds"]["t.c"]["repeats"], 3)
        self.assertIn("test", brief["checks"])
        self.assertEqual(telemetry.kind_of("security.zip_keys.ab"), "security.zip_keys")

    def test_quiet_looks_write_no_log_line(self):
        engine.tick(self.home, root=self.root, now=NOW, notifier=self.rec, checks=checks_from(lambda c: None))
        for i in range(1, 20):
            engine.tick(self.home, root=self.root, now=NOW + i * 120, notifier=self.rec, checks=checks_from(lambda c: None))
        text = (self.home / "logs" / "smith.log").read_text(encoding="utf-8")
        self.assertEqual(text.count("Look "), 1)

    def test_advice_command(self):
        self.tick(lambda c: c.flag("security.zip_token.a", "Smith", "critical", "T", "d", "a.zip"), NOW)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cli.main(["advice", "--home", str(self.home)])
        self.assertEqual(code, 0)
        self.assertIn("security score 75/100", out.getvalue())
        self.assertIn("What to do:", out.getvalue())
