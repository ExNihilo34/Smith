"""Smith 1.1.2: the agent schedule (C:\\AI Agent\\_schedules\\agent_schedule.toml) in Smith's checks.

Every test builds its own pretend fleet in a temporary folder (tests/helpers.FleetCase) and uses fixed local
wall-clock times on Monday 7 December 2026 (built with datetime(...).timestamp(), so they pass in any time
zone). Nothing under C:\\AI Agent is read and the real clock is never used.
"""

from __future__ import annotations

import contextlib
import io
import json
import re
import tempfile
import types
import unittest
from datetime import datetime
from pathlib import Path

from smith import cli, config, engine, plans
from smith.checks import heartbeat, morpheus, nines_key, shared
from smith.store import HomeStore
from tests import fleet_scenarios as fs
from tests.helpers import FleetCase

HERE = Path(__file__).resolve().parent
SHIPPED_TOML = HERE / "agent_schedule.toml"          # the same file the installer places in _schedules
PS1 = HERE.parent / "tools" / "schedule_smith.ps1"
GOLDEN = HERE / "data" / "findings_111.json"
KEY_HB = "Key_v2.1.0/health.json"
KEY_LOG = "Key_v1.0.0/data/bot.err.log"


def T(h: int, m: int = 0, day: int = 7, s: int = 0) -> float:
    """A local wall-clock time on December <day>, 2026 as epoch seconds."""
    return datetime(2026, 12, day, h, m, s).timestamp()


YESTERDAY_END = T(21, 29, day=6)   # Key's last heartbeat at the end of Sunday's 9 PM window


def key_items(items) -> list:
    return [item for item in items if "Key" in item["key"]]


class ScheduleCase(FleetCase):
    """A pretend fleet with the shipped schedule file in <root>\\_schedules."""

    def setUp(self):
        super().setUp()
        self.write_schedule(SHIPPED_TOML.read_text(encoding="utf-8"))

    def write_schedule(self, text: str) -> None:
        self.put("_schedules/agent_schedule.toml", text)

    def drop_schedule(self) -> None:
        (self.root / "_schedules" / "agent_schedule.toml").unlink()

    def at(self, now: float, key_ts, key_version: str = "2.1.0", **ages) -> None:
        """Every agent fresh at `now` (or the given ages), Key's last heartbeat at key_ts (None: none at all)."""
        fs.fleet(self.root, now, ages=ages, drop=("Key",))
        fs.put(self.root, "Key_v2.1.0/README.md", "x", fs.NOW - 86400)   # Key's code folder is there
        if key_ts is None:
            old = self.root / "Key_v1.0.0" / "health.json"
            if old.exists():
                old.unlink()
        else:
            fs.put(self.root, KEY_HB, {"ts": fs.iso(key_ts), "timestamp": fs.iso(key_ts),
                                       "version": key_version, "pid": 7}, key_ts)

    def see(self, now: float, key_ts, checks=(heartbeat.run,), key_version: str = "2.1.0", **ages):
        """One look at `now`: (context, items decide() would post). State carries over between calls."""
        self.at(now, key_ts, key_version, **ages)
        ctx = self.ctx(now)
        for fn in checks:
            fn(ctx)
        return ctx, engine.decide(ctx)

    def key_findings(self, ctx) -> list:
        return [f for f in ctx.findings if f.agent == "Key" or ".Key" in f.key]


class KeyWindowTests(ScheduleCase):
    def test_fresh_inside_its_window_is_fine(self):
        ctx, items = self.see(T(9, 20), T(9, 19, s=30))
        self.assertEqual(self.key_findings(ctx), [])
        self.assertEqual(ctx.agents["Key"]["state"], "ok")
        self.assertEqual(ctx.agents["Key"]["words"], "running")

    def test_off_after_its_window_is_not_quiet(self):
        ctx, items = self.see(T(14), T(9, 29))
        self.assertEqual(self.key_findings(ctx), [])
        self.assertEqual(ctx.agents["Key"]["state"], "off")
        self.assertIn("off by schedule until 9:00 PM", ctx.agents["Key"]["words"])

    def test_running_late_is_ok_and_says_so(self):
        ctx, _ = self.see(T(14), T(14) - 30)
        self.assertEqual(self.key_findings(ctx), [])
        self.assertEqual(ctx.agents["Key"]["state"], "ok")
        self.assertEqual(ctx.agents["Key"]["words"], plans.OUTSIDE_HOURS)

    def test_just_starting_is_not_a_problem(self):
        ctx, _ = self.see(T(9, 2), YESTERDAY_END)
        self.assertEqual(self.key_findings(ctx), [])
        self.assertEqual(ctx.agents["Key"]["state"], "starting")

    def test_never_started_is_flagged_after_two_looks(self):
        _, first = self.see(T(9, 10), YESTERDAY_END)
        self.assertEqual(key_items(first), [])               # one look is not enough
        ctx, second = self.see(T(9, 12), YESTERDAY_END)
        posted = key_items(second)
        self.assertEqual([(i["key"], i["level"]) for i in posted], [("heartbeat.Key.stale", "warning")])

    def test_missed_window_stays_one_open_flag_until_the_next_window(self):
        posted = []
        for now in (T(9, 10), T(9, 12), T(9, 40), T(14), T(21, 2)):
            ctx, items = self.see(now, YESTERDAY_END)
            posted += key_items(items)
            self.assertFalse(any(i.get("cleared") for i in items))
        self.assertEqual(len(posted), 1)
        flag = self.find(ctx, "heartbeat.Key.stale")
        self.assertIsNotNone(flag, "at 21:02 (inside the next window's start grace) the flag is still raised")
        self.assertIn("missed its 9:00 AM run", flag.title)
        self.assertIn("heartbeat.Key.stale", self.state["open"])
        self.assertIn("missed its 9:00 AM run", self.state["open"]["heartbeat.Key.stale"]["title"])

    def test_no_heartbeat_file_at_all_keeps_one_flag(self):
        posted = []
        for now in (T(9, 10), T(9, 12), T(9, 40), T(14)):
            ctx, items = self.see(now, None)
            posted += key_items(items)
        self.assertEqual([i["key"] for i in posted], ["heartbeat.Key.missing"])
        self.assertIn("missed its 9:00 AM run", self.find(ctx, "heartbeat.Key.missing").title)
        self.assertIn("I have never seen a sign of life", self.find(ctx, "heartbeat.Key.missing").detail)

    def test_stopped_early_in_its_window(self):
        self.see(T(10), T(9, 10))
        ctx, items = self.see(T(10, 2), T(9, 10))
        flag = self.find(ctx, "heartbeat.Key.stale")
        self.assertEqual(flag.title, "Key stopped early in its 9:00 AM run")
        self.assertEqual([i["key"] for i in key_items(items)], ["heartbeat.Key.stale"])
        self.assertEqual(ctx.agents["Key"]["state"], "missed")
        self.assertIn("stopped early", ctx.agents["Key"]["words"])

    def test_flag_clears_when_the_next_window_is_fine(self):
        for now in (T(10), T(10, 2), T(21, 2)):
            self.see(now, T(9, 10))
        self.assertIn("heartbeat.Key.stale", self.state["open"])
        _, items = self.see(T(21, 6), T(21, 5, s=40))
        self.assertEqual(key_items(items), [])
        _, items = self.see(T(21, 8), T(21, 7, s=40))
        cleared = [i for i in key_items(items) if i.get("cleared")]
        self.assertEqual([i["key"] for i in cleared], ["heartbeat.Key.stale"])
        self.assertNotIn("heartbeat.Key.stale", self.state["open"])

    def test_window_missed_while_smith_was_away_is_one_info_note(self):
        engine.record_away(self.state, T(8, 50), T(9, 40))        # the PC slept from 8:50 to 9:40
        ctx, items = self.see(T(9, 40), YESTERDAY_END)
        self.assertEqual([f for f in self.key_findings(ctx) if f.kind == "flag"], [])
        events = [f for f in self.key_findings(ctx) if f.kind == "event"]
        self.assertEqual([(f.key, f.level) for f in events], [(f"heartbeat.Key.away.{int(T(9))}", "info")])
        self.assertIn("did not happen while the PC was off or asleep", events[0].title)
        self.assertEqual(ctx.agents["Key"]["state"], "off")
        _, again = self.see(T(9, 42), YESTERDAY_END)
        self.assertEqual([i["level"] for i in key_items(items)], ["info"])
        self.assertEqual(key_items(again), [])                      # told once

    def test_pc_woken_inside_the_window_and_key_starting_late(self):
        engine.record_away(self.state, T(8, 50), T(9, 12))        # the PC woke at 9:12, Key starts at 9:17
        posted = []
        for now in (T(9, 12), T(9, 14), T(9, 16)):
            ctx, items = self.see(now, YESTERDAY_END)
            posted += key_items(items)
            self.assertEqual(self.key_findings(ctx), [])
            self.assertEqual(ctx.agents["Key"]["state"], "starting")
            self.assertIn("starting late", ctx.agents["Key"]["words"])
        for now in (T(9, 18), T(9, 20), T(9, 22)):
            ctx, items = self.see(now, now - 40)
            posted += key_items(items)
            self.assertEqual(ctx.agents["Key"]["state"], "ok")
        self.assertEqual(posted, [])

    def test_version_mismatch_is_not_judged_while_key_is_off(self):
        for minute in range(0, 32, 2):
            ctx, _ = self.see(T(14, minute), T(14, minute) - 30, key_version="2.0.1")
            self.assertIsNone(self.find(ctx, "heartbeat.Key.version"))
        self.assertNotIn("Key", ctx.mem("heartbeat").get("mismatch", {}))
        raised = []
        for minute in range(0, 26, 2):
            ctx, _ = self.see(T(21, minute), T(21, minute) - 30, key_version="2.0.1")
            if self.find(ctx, "heartbeat.Key.version"):
                raised.append(minute)
        self.assertEqual(raised[0], 22, "on from 21:06, so 15 minutes later at the 21:22 look")

    def test_key_restart_at_its_scheduled_start_is_no_news(self):
        checks = (heartbeat.run, nines_key.run_key)
        self.put(KEY_LOG, "x" * 500)
        self.see(T(8, 58), YESTERDAY_END, checks=checks)
        self.put(KEY_LOG, "x" * 40)                                 # Windows started Key at 9:00
        ctx, _ = self.see(T(9, 1), T(9, 0, s=50), checks=checks)
        self.assertEqual([f.key for f in ctx.findings if f.key.startswith("key.restarted")], [])
        self.put(KEY_LOG, "x" * 600)
        self.see(T(13, 58), T(13, 57), checks=checks)
        self.put(KEY_LOG, "x" * 20)                                 # started again at 14:00: worth a note
        ctx, _ = self.see(T(14), T(13, 59, s=50), checks=checks)
        self.assertEqual([f.key for f in ctx.findings if f.key.startswith("key.restarted")],
                         [f"key.restarted.{int(T(14))}"])


class OtherAgentsTests(ScheduleCase):
    def test_morpheus_every_minutes_sets_a_1800_second_limit(self):
        self.cfg["heartbeat"]["morpheus_warn_after_s"] = 600     # the plan wins over this setting
        ctx, _ = self.see(T(14), T(9, 29), Morpheus=1700)
        self.assertIsNone(self.find(ctx, "heartbeat.Morpheus.stale"))
        self.assertEqual(plans.expect(ctx, "Morpheus", None).limit_s, 1800)
        ctx, _ = self.see(T(14, 2), T(9, 29), Morpheus=1900)
        self.assertIsNotNone(self.find(ctx, "heartbeat.Morpheus.stale"))
        self.assertIn("every 10 minutes", self.find(ctx, "heartbeat.Morpheus.stale").detail)
        self.drop_schedule()                                       # no plan: the setting applies, as in 1.1.1
        ctx, _ = self.see(T(14, 4), T(9, 29), Morpheus=1700)
        self.assertIsNotNone(self.find(ctx, "heartbeat.Morpheus.stale"))

    def test_a_bad_section_is_an_info_flag_and_that_agent_is_watched_all_the_time(self):
        self.write_schedule('[Key]\non = ["09:00-25:00"]\n\n[Morpheus]\nevery_minutes = 10\nallow_minutes = 20\n')
        self.at(T(14), T(14) - 1000)
        ctx = self.ctx(T(14))
        engine.run_checks(ctx, [("heartbeats", None, heartbeat.run)])
        problem = self.find(ctx, "schedule.problems")
        self.assertEqual((problem.level, problem.agent), ("info", "Smith"))
        self.assertIn("25:00", problem.detail)
        quiet = self.find(ctx, "heartbeat.Key.stale")
        self.assertIsNotNone(quiet, "Key's section was ignored, so Key is watched all the time again")
        self.assertEqual(quiet.title, "Key has gone quiet")

    def test_a_broken_file_watches_every_agent_all_the_time(self):
        self.write_schedule('[Key\non = "nonsense"\n')
        self.at(T(14), T(14) - 1000)
        ctx = self.ctx(T(14))
        engine.run_checks(ctx, [("heartbeats", None, heartbeat.run)])
        self.assertEqual(self.find(ctx, "schedule.problems").level, "info")
        self.assertIsNotNone(self.find(ctx, "heartbeat.Key.stale"))

    def test_no_schedule_file_finds_exactly_what_111_found(self):
        golden = json.loads(GOLDEN.read_text(encoding="utf-8"))
        agents = {name for looks in golden.values() for look in looks for name in look["agents"]}
        self.assertEqual(agents, {"Zapp", "Meowth", "Claudia", "NineS", "Key", "Morpheus"})
        checks = [heartbeat.run, nines_key.run_nines, nines_key.run_key, morpheus.run, shared.run]
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            got = fs.run_all(engine, HomeStore, checks, config.DEFAULTS, tmp,
                             extra_cfg={"shared": {"desk_warmup_s": 0}})
            self.assertFalse(list(Path(tmp).glob("*/AI Agent/_schedules")))
        for name in golden:
            self.assertEqual(self.as_111_said_it(got[name]), golden[name], f"scenario {name} differs from Smith 1.1.1")
        self.assertEqual(set(got), set(golden))

    # What Smith says differently from 1.1.1 on purpose. Each entry is exact: the words of today on the left, the
    # words of 1.1.1 on the right, so nothing else can hide behind it. The golden file itself is never edited.
    SIGNIN_NOW = ("Its Robinhood sign-in has run out, so it cannot read prices and is not practising. Only practice money "
                  "is involved. Double-click signin_morpheus.bat in the Morpheus folder. Until then its checks fail and it "
                  "stops reporting; that belongs to this flag and is not listed separately.")          # 3.28.0
    SIGNIN_111 = ("Its log says the Robinhood sign-in has run out, so it cannot read prices and is not practising. Only "
                  "practice money is involved. Double-click signin_morpheus.bat in the Morpheus folder.")
    WAITING_NOW = "waiting for you to sign in to Robinhood again, so it is not practising"                # 3.32.0

    def as_111_said_it(self, looks: list) -> list:
        out = json.loads(json.dumps(looks))
        for look in out:
            signin = [f for f in look["findings"] if f[0] == "morpheus.signin"]
            for f in signin:
                self.assertEqual(f[4], self.SIGNIN_NOW)
                f[4] = self.SIGNIN_111
            words = look["agents"].get("Morpheus", {}).get("words")
            if signin:
                self.assertEqual(words, self.WAITING_NOW)
                age = look["agents"]["Morpheus"]["age_s"]
                look["agents"]["Morpheus"]["words"] = f"no sign of life for {int(age // 60)} minutes"
            else:
                self.assertNotEqual(words, self.WAITING_NOW)
        return out


class DeskTests(ScheduleCase):
    def partners(self, now: float, **desks) -> None:
        fs.partners(self.root, now, {})
        for agent, when in desks.items():
            self.put(f"fleet/partners/desk_{agent}.json",
                     {"agent": agent, "time": when, "desk": {"what": "made up"}}, mtime=when)

    def rooms_report(self, when: float) -> None:
        path = self.home / "data" / "rooms_status.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"time": fs.iso(when), "break_room": "on", "meeting_room": "on"}), encoding="utf-8")

    def test_no_desk_flag_in_the_first_ten_minutes_after_an_agent_comes_alive(self):
        flagged = []
        for minute in range(2, 18, 2):                             # Key alive from 9:01, its notes are old
            now = T(9, minute)
            self.partners(now, Key=YESTERDAY_END)
            ctx, _ = self.see(now, now - 30, checks=(heartbeat.run, shared.run))
            if self.find(ctx, "shared.desk.stale.Key"):
                flagged.append(minute)
        self.assertEqual(flagged[0], 12, "first seen alive at 9:02, so warm from 9:12")
        self.assertEqual(flagged, list(range(12, 18, 2)))

    def test_smiths_own_desk_is_never_flagged_while_smith_rooms_is_off(self):
        checks = (heartbeat.run, shared.run)
        flagged = []
        for minute in range(0, 18, 2):                             # control: in the window, a stuck seat is flagged
            now = T(9, minute)
            self.partners(now, Smith=YESTERDAY_END)
            self.rooms_report(now - 20)
            ctx, _ = self.see(now, now - 30, checks=checks)
            if self.find(ctx, "shared.desk.stale.Smith"):
                flagged.append(minute)
        self.assertTrue(flagged and flagged[0] >= 10, flagged)
        self.assertIn("Smith Rooms", self.find(ctx, "shared.desk.stale.Smith").detail)
        for minute in range(0, 32, 2):                             # 14:00: off by schedule, even if it reports
            now = T(14, minute)
            self.partners(now, Smith=YESTERDAY_END)
            self.rooms_report(now - 20)
            ctx, _ = self.see(now, T(9, 29), checks=checks)
            self.assertIsNone(self.find(ctx, "shared.desk.stale.Smith"), f"14:{minute:02d}")
            (self.home / "data" / "rooms_status.json").unlink()   # and not running at all: still nothing
            ctx, _ = self.see(now, T(9, 29), checks=checks)
            self.assertIsNone(self.find(ctx, "shared.desk.stale.Smith"))

    def desk_look(self, now: float, **ages):
        """One look with heartbeat.run and shared.run; Zapp's notes are stuck at yesterday's 9:29 PM."""
        self.partners(now, Zapp=YESTERDAY_END)
        _, items = self.see(now, T(9, 29), checks=(heartbeat.run, shared.run), **ages)
        return [i for i in items if i["key"] == "shared.desk.stale.Zapp"]

    def test_s2_an_open_desk_flag_survives_skipped_looks_and_one_old_heartbeat(self):
        now, posted = T(14), []
        while "shared.desk.stale.Zapp" not in self.state.get("open", {}):    # Zapp alive, its notes stuck
            posted += self.desk_look(now)
            now += 120
            self.assertLess(now, T(14, 30), "the flag should open after the warm-up")
        self.assertEqual([(i["level"], bool(i.get("cleared"))) for i in posted], [("warning", False)])
        now += 4 * 120                                             # (a) three looks skipped: the run of looks is broken
        for _ in range(3):
            self.assertEqual(self.desk_look(now), [])
            self.assertIn("shared.desk.stale.Zapp", self.state["open"])
            now += 120
        self.assertEqual(self.desk_look(now, Zapp=400), [])       # (b) one look with Zapp's heartbeat 400 s old
        self.assertIn("shared.desk.stale.Zapp", self.state["open"])
        for _ in range(3):
            now += 120
            self.assertEqual(self.desk_look(now), [])
            self.assertIn("shared.desk.stale.Zapp", self.state["open"])
        cleared = []
        for _ in range(2):                                         # two looks in a row with Zapp not alive: cleared
            now += 120
            cleared += [i for i in self.desk_look(now, Zapp=400) if i.get("cleared")]
        self.assertEqual(len(cleared), 1)
        self.assertNotIn("shared.desk.stale.Zapp", self.state["open"])


class StatusTests(ScheduleCase):
    def status_text(self, now: float, rooms_time: float) -> str:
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
            code = cli.cmd_status(types.SimpleNamespace(home=str(self.home), root=str(self.root), now=now))
        self.assertEqual(code, 0)
        return out.getvalue()

    def test_status_is_calm_while_smith_rooms_is_off(self):
        text = self.status_text(T(14), T(9, 29))
        self.assertIn("Rooms: Smith's chat seat is off by schedule until 9:00 PM", text)
        self.assertIn("it sits in #break_room and #meeting_room 9:00 to 9:30 AM and PM", text)
        self.assertNotIn("!!", text)
        self.assertIn("Key: off by schedule until 9:00 PM", text)
        self.assertIn("Key 2.1.0: off by schedule until 9:00 PM", text)

    def test_status_still_warns_when_the_rooms_are_meant_to_be_on(self):
        text = self.status_text(T(9, 20), T(9, 0))
        self.assertIn("!! The rooms program has not reported for a while", text)

    def test_s4_a_fresh_rooms_report_at_9_02_gets_the_normal_rooms_line(self):
        text = self.status_text(T(9, 2), T(9, 1, s=40))
        self.assertIn("Rooms (20 seconds ago): #break_room on, #meeting_room on", text)
        self.assertNotIn("off by schedule until", "\n".join(l for l in text.splitlines() if "Rooms" in l))
        self.assertNotIn("!!", text)

    def test_s4_no_rooms_report_yet_at_9_02_says_it_is_starting(self):
        text = self.status_text(T(9, 2), YESTERDAY_END)
        self.assertIn("Rooms: Smith's chat seat is starting its 9:00 AM to 9:30 AM window; "
                      "it sits in #break_room and #meeting_room 9:00 to 9:30 AM and PM.", text)
        self.assertNotIn("Rooms: Smith's chat seat is off by schedule", text)
        self.assertNotIn("!!", text)

    # ---- fix round 2 (SM-2) -------------------------------------------------------------------------------------

    def status_after_switch(self, leftover: bool) -> tuple[str, dict]:
        """Real looks (engine.tick): Key beats until 9:29, CURRENT is switched at 13:00 to a folder without
        health.json, looks at 13:58 and 14:00, then the status screen at 14:01. (status text, Key in status.json)"""
        (self.home / "config.toml").write_text(
            "[security]\nenabled = false\n[zapp]\nenabled = false\n[meowth]\nenabled = false\n"
            "[claudia]\nenabled = false\n[nines]\nenabled = false\n", encoding="utf-8")
        self.at(T(9, 20), T(9, 19, s=40))                       # folders, CURRENT files, the November leftover
        if not leftover:
            (self.root / "Key_v1.0.0" / "health.json").unlink()
        notifier = FakeNotifier()
        for now, key_ts in ((T(9, 20), T(9, 19, s=40)), (T(9, 22), T(9, 21, s=40)), (T(9, 29, s=50), T(9, 29)),
                            (T(13, 58), None), (T(14), None)):
            if now == T(13, 58):
                fs.put(self.root, "Key_v2.3.0/README.md", "x", T(13))
                fs.put(self.root, "Key_v1.0.0/CURRENT", "Key_v2.3.0\n", T(13))
            for name in ("Zapp", "Meowth", "Claudia", "NineS", "Morpheus"):
                ts = now - (400 if name == "Morpheus" else 20)
                body = ({"version": fs.VERSIONS[name], "last_check": fs.iso(ts)} if name == "Morpheus"
                        else {"ts": fs.iso(ts), "version": fs.VERSIONS[name], "pid": 1})
                fs.put(self.root, fs.HB[name], body, ts)
            if key_ts is not None:
                fs.put(self.root, KEY_HB, {"ts": fs.iso(key_ts), "version": "2.1.0", "pid": 7}, key_ts)
            engine.tick(self.home, root=self.root, now=now, notifier=notifier, quiet=True)
        status = json.loads((self.home / "data" / "status.json").read_text(encoding="utf-8"))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cli.cmd_status(types.SimpleNamespace(home=str(self.home), root=str(self.root), now=T(14, 1)))
        self.assertEqual(code, 0)
        return out.getvalue(), status["agents"]["Key"]

    def assert_off_in_both_places(self, text: str, key: dict) -> None:
        agent_line = next(l for l in text.splitlines() if l.startswith("    Key "))
        schedule_line = next(l for l in text.splitlines() if l.startswith("    Key: "))
        self.assertIn("off by schedule until 9:00 PM", agent_line)
        self.assertIn("off by schedule until 9:00 PM", schedule_line)
        self.assertNotIn("missed", "\n".join(l for l in text.splitlines() if "Key" in l))
        self.assertEqual(key["state"], "off")
        self.assertAlmostEqual(key["plan_heartbeat_age_s"], T(14) - T(9, 29), delta=1)

    def test_sm2_after_a_switch_with_the_november_leftover_both_places_say_off_by_schedule(self):
        text, key = self.status_after_switch(leftover=True)
        self.assertGreater(key["heartbeat_age_s"], 7 * 86400, "the visible heartbeat is the leftover")
        self.assert_off_in_both_places(text, key)

    def test_sm2_after_a_switch_without_any_old_heartbeat_both_places_say_off_by_schedule(self):
        text, key = self.status_after_switch(leftover=False)
        self.assertIsNone(key["heartbeat_age_s"])
        self.assert_off_in_both_places(text, key)

    def test_sm2_an_older_status_json_without_the_new_field_keeps_todays_lines(self):
        text = self.status_text(T(14), T(9, 29))                 # written by hand, as 1.1.2 before fix round 2
        self.assertIn("Key: off by schedule until 9:00 PM", text)


class FakeNotifier:
    """Takes every message and remembers it; never touches the network."""
    dry = False

    def __init__(self):
        self.sent = []
        self.last_problem = ""

    def describe(self) -> str:
        return "test notifier"

    def send(self, text: str) -> str:
        self.sent.append(text)
        return "sent"


class ReplayTests(ScheduleCase):
    """The real look (engine.tick) every 2 minutes, with a fixed clock and a fake notifier."""

    def setUp(self):
        super().setUp()
        (self.home / "config.toml").write_text(
            "[security]\nenabled = false\n[zapp]\nenabled = false\n[meowth]\nenabled = false\n"
            "[claudia]\nenabled = false\n[nines]\nenabled = false\n", encoding="utf-8")

    def replay(self, start: float, end: float, key_runs=(), off=(), base: float = YESTERDAY_END, changes=()):
        """[(time, items, {open flag key: title})] for every look; Key writes a heartbeat while it runs.

        base is Key's last heartbeat before the replay. In an off range (PC off or asleep) there is no look, and the
        next look is at the end of the range (fix round 1: so a wake at 09:03:10 is a look at 09:03:10).
        changes is [(time, fn)]: fn() runs once, before the first look at or after that time.
        """
        notifier = FakeNotifier()
        log = []
        todo = sorted(changes, key=lambda c: c[0])
        self.at(start, base)                                       # folders and CURRENT files once
        now = start
        while now <= end:
            gap = next(((a, b) for a, b in off if a <= now < b), None)
            if gap is not None:
                now = gap[1]
                continue
            while todo and todo[0][0] <= now:
                todo.pop(0)[1]()
            hb = base
            for a, b in key_runs:
                if a <= now:
                    hb = max(hb, min(now, b))
            self.beat(now, hb)
            result = engine.tick(self.home, root=self.root, now=now, notifier=notifier, quiet=True)
            state = json.loads((self.home / "data" / "state.json").read_text(encoding="utf-8"))
            log.append((now, result["items"], {k: v["title"] for k, v in state.get("open", {}).items()}))
            now += 120
        return log

    def beat(self, now: float, key_ts: float) -> None:
        """Only the heartbeats change between looks: the other agents fresh, Key's last one at key_ts."""
        for name in ("Zapp", "Meowth", "Claudia", "NineS", "Morpheus"):
            ts = now - (400 if name == "Morpheus" else 20)
            body = ({"version": fs.VERSIONS[name], "last_check": fs.iso(ts)} if name == "Morpheus"
                    else {"ts": fs.iso(ts), "version": fs.VERSIONS[name], "pid": 1})
            fs.put(self.root, fs.HB[name], body, ts)
        fs.put(self.root, KEY_HB, {"ts": fs.iso(key_ts), "version": "2.1.0", "pid": 7}, key_ts)

    @staticmethod
    def about_key(log) -> list:
        return [item for _, items, _ in log for item in key_items(items)]

    @staticmethod
    def open_at(log, when: float) -> dict:
        return next(open_flags for now, _, open_flags in log if now == when)

    def test_a_normal_day_says_nothing_about_key(self):
        log = self.replay(T(0), T(23, 58), key_runs=[(T(9, 1), T(9, 29)), (T(21, 1), T(21, 29))])
        self.assertEqual(len(log), 720)
        self.assertEqual(self.about_key(log), [])
        self.assertEqual([i for _, items, _ in log for i in items if i["level"] in ("warning", "critical")], [])

    def test_key_dead_all_day_is_one_warning_that_stays_open(self):
        log = self.replay(T(0), T(23, 58))
        posted = self.about_key(log)
        self.assertEqual([(i["key"], i["level"], bool(i.get("cleared"))) for i in posted],
                         [("heartbeat.Key.stale", "warning", False)])
        ten = next(items for now, items, _ in log if now == T(10))
        self.assertEqual(key_items(ten), [])
        self.assertIn("missed", self.open_at(log, T(10))["heartbeat.Key.stale"])
        self.assertIn("heartbeat.Key.stale", self.open_at(log, T(21, 20)))
        self.assertIn("heartbeat.Key.stale", log[-1][2])

    def test_key_dead_and_the_pc_off_in_the_evening_is_still_one_warning(self):
        log = self.replay(T(0), T(23, 58), off=[(T(20, 30), T(23))])
        posted = self.about_key(log)
        self.assertEqual([(i["key"], i["level"]) for i in posted], [("heartbeat.Key.stale", "warning")])
        self.assertFalse(any(i.get("cleared") for i in posted))
        self.assertIn("heartbeat.Key.stale", log[-1][2])

    def test_pc_off_in_the_middle_of_a_window_is_one_info_note(self):
        runs = [(T(9, 1), T(9, 29)), (T(21, 1), T(21, 10)), (T(9, 1, day=8), T(9, 29, day=8))]
        log = self.replay(T(0), T(10, day=8), key_runs=runs, off=[(T(21, 10) + 1, T(8, 30, day=8))])
        posted = self.about_key(log)
        self.assertEqual([i["level"] for i in posted], ["info"])
        self.assertTrue(posted[0]["key"].startswith("heartbeat.Key.away."))
        self.assertIn("ended at 9:10 PM when the PC went off or to sleep", posted[0]["text"])
        self.assertNotIn("heartbeat.Key.stale", log[-1][2])

    # ---- fix round 1 --------------------------------------------------------------------------------------------

    DEAD_SINCE = T(9, 29, day=6)        # Key's last heartbeat: the end of Sunday's 9 AM window

    def dead_key_overnight(self, off=(), key_runs=()):
        """Key dead since 12-06 09:29 (so its 9 PM window raises the flag), looks every 2 minutes until 10:00."""
        log = self.replay(T(20, 50, day=6), T(10), key_runs=key_runs, off=off, base=self.DEAD_SINCE)
        self.assertIn("heartbeat.Key.stale", self.open_at(log, T(21, 10, day=6)), "the flag is open before the night")
        return log

    def assert_one_open_warning(self, log) -> None:
        posted = self.about_key(log)
        self.assertEqual([(i["key"], i["level"], bool(i.get("cleared"))) for i in posted],
                         [("heartbeat.Key.stale", "warning", False)], "one WARNING, no CLEARED, no away note")
        self.assertFalse([i for i in posted if i["key"].startswith("heartbeat.Key.away")])
        self.assertLessEqual(log[-1][0], T(10))
        self.assertIn("heartbeat.Key.stale", log[-1][2], "still open at 10:00")

    def test_s1_open_flag_and_pc_off_until_after_the_window_start_stays_one_flag(self):
        self.assert_one_open_warning(self.dead_key_overnight(off=[(T(0), T(9, 3, s=10))]))

    def test_s1_open_flag_and_a_wake_at_9_18_stays_one_flag(self):
        self.assert_one_open_warning(self.dead_key_overnight(off=[(T(0), T(9, 18, s=10))]))

    def test_s1_open_flag_and_one_six_minute_gap_over_the_window_start_stays_one_flag(self):
        self.assert_one_open_warning(self.dead_key_overnight(off=[(T(8, 58) + 1, T(9, 4))]))

    def test_s1_a_real_late_start_after_the_wake_still_clears_once(self):
        log = self.dead_key_overnight(off=[(T(0), T(9, 3, s=10))], key_runs=[(T(9, 12), T(9, 29))])
        posted = self.about_key(log)
        self.assertEqual([(i["key"], i["level"], bool(i.get("cleared"))) for i in posted if not i.get("cleared")],
                         [("heartbeat.Key.stale", "warning", False)])
        self.assertEqual([i["key"] for i in posted if i.get("cleared")], ["heartbeat.Key.stale"], "cleared once")
        self.assertNotIn("heartbeat.Key.stale", log[-1][2])

    def test_s3_a_crash_in_the_last_15_minutes_of_a_window_is_one_stopped_early_warning(self):
        log = self.replay(T(8, 50), T(10), key_runs=[(T(9), T(9, 16))])
        posted = self.about_key(log)
        self.assertEqual([(i["key"], i["level"]) for i in posted], [("heartbeat.Key.stale", "warning")])
        self.assertIn("stopped early in its 9:00 AM run", log[-1][2]["heartbeat.Key.stale"])

    def test_s5_a_version_switch_while_key_is_off_is_not_a_missed_window(self):
        def switch():
            fs.put(self.root, "Key_v2.3.0/README.md", "x", T(13))         # the new version has no health.json yet
            fs.put(self.root, "Key_v1.0.0/CURRENT", "Key_v2.3.0\n", T(13))
        log = self.replay(T(8, 50), T(21, 10), key_runs=[(T(9, 1), T(9, 29))], changes=[(T(13), switch)])
        for when in (T(13, 2), T(13, 4), T(20, 58)):
            self.assertFalse([k for k in self.open_at(log, when) if k.startswith("heartbeat.Key")], when)
        warned = [(now, i["key"]) for now, items, _ in log for i in key_items(items) if i["level"] == "warning"]
        self.assertEqual(warned, [(T(21, 8), "heartbeat.Key.stale")], "the new folder never beats: one flag at 21:08")
        self.assertEqual(self.open_at(log, T(21, 8))["heartbeat.Key.stale"], "Key has gone quiet")

    # ---- fix round 2 --------------------------------------------------------------------------------------------

    def test_sm1_a_switch_after_a_run_cut_short_by_sleep_is_no_warning(self):
        """Key beats 9:00-9:11, the PC sleeps 9:12-12:00, CURRENT is switched at 13:00 to a folder without
        health.json while the old Key_v1.0.0\\health.json leftover (November) is there."""
        leftover = self.root / "Key_v1.0.0" / "health.json"

        def switch():
            self.assertTrue(leftover.is_file(), "the November leftover is there, as on the PC")
            fs.put(self.root, "Key_v2.3.0/README.md", "x", T(13))         # the new version has no health.json yet
            fs.put(self.root, "Key_v1.0.0/CURRENT", "Key_v2.3.0\n", T(13))
        log = self.replay(T(8, 50), T(21, 10), key_runs=[(T(9), T(9, 11))], off=[(T(9, 12), T(12))],
                          changes=[(T(13), switch)])
        posted = self.about_key(log)
        info = [(now, i["key"]) for now, items, _ in log for i in key_items(items) if i["level"] == "info"]
        self.assertEqual([k for _, k in info if not k.startswith("heartbeat.Key.away.")],
                         [k for _, k in info if k.startswith("heartbeat.Key.switched.")], "and the switch note")
        away = [(now, k) for now, k in info if k.startswith("heartbeat.Key.away.")]
        self.assertEqual(away, [(T(12), f"heartbeat.Key.away.{int(T(9))}")], "one away note, at the first look")
        note = next(i for i in posted if i["key"].startswith("heartbeat.Key.away."))
        self.assertIn("ended at 9:11 AM when the PC went off or to sleep", note["text"])
        for when in (T(13), T(13, 2), T(13, 4), T(20, 58)):
            self.assertFalse([k for k in self.open_at(log, when) if k.startswith("heartbeat.Key")], when)
        warned = [(now, i["key"]) for now, items, _ in log for i in key_items(items) if i["level"] == "warning"]
        self.assertEqual(warned, [(T(21, 8), "heartbeat.Key.stale")], "the new folder never beats: one flag at 21:08")
        self.assertEqual(self.open_at(log, T(21, 8))["heartbeat.Key.stale"], "Key has gone quiet")


class ScheduleScriptTests(unittest.TestCase):
    """tools/schedule_smith.ps1, read as text (the same file goes to the Smith home folder)."""

    @classmethod
    def setUpClass(cls):
        cls.raw = PS1.read_bytes()
        cls.text = cls.raw.decode("ascii").replace("\r\n", "\n")

    def block(self, opener: str) -> tuple[int, int]:
        """(start, end) of the { } block that follows the first `opener` in the script."""
        start = self.text.index(opener)
        i = self.text.index("{", start)
        depth = 0
        for j in range(i, len(self.text)):
            if self.text[j] == "{":
                depth += 1
            elif self.text[j] == "}":
                depth -= 1
                if depth == 0:
                    return start, j + 1
        raise AssertionError(f"no end for {opener}")

    def test_plain_ascii_with_windows_line_ends(self):
        self.assertEqual(self.raw.count(b"\n"), self.raw.count(b"\r\n"))

    def test_rooms_task_runs_twice_a_day_only(self):
        s, e = self.block("function Get-RoomsParts")
        body = self.text[s:e]
        self.assertIn("New-ScheduledTaskTrigger -Daily -At $t", body)
        self.assertIn("-ExecutionTimeLimit (New-TimeSpan -Minutes $Minutes)", body)
        self.assertIn("-MultipleInstances IgnoreNew", body)
        self.assertIn("-AllowStartIfOnBatteries -DontStopIfGoingOnBatteries", body)
        for word in ("-RepetitionInterval", "-AtLogOn", "-StartWhenAvailable", "-RestartCount", "-RestartInterval"):
            self.assertNotIn(word, body)
        self.assertIn('[int]$RoomsMinutes = 35', self.text)
        self.assertIn('[string]$RoomsAt = "09:00,21:00"', self.text)
        s, e = self.block("if ($Rooms) {")
        rooms = self.text[s:e]
        self.assertIn('Stop-ScheduledTask -TaskName "Smith Rooms" -ErrorAction SilentlyContinue', rooms)
        self.assertLess(rooms.index("Stop-ScheduledTask"), rooms.index("Register-ScheduledTask"))
        self.assertIn("-Trigger $room.Triggers", rooms)
        self.assertIn("if (Test-InRoomsWindow $times $RoomsMinutes (Get-Date))", rooms)
        self.assertLess(rooms.index("Test-InRoomsWindow"), rooms.index("Start-ScheduledTask"))
        for word in ("-RepetitionInterval", "-AtLogOn", "-StartWhenAvailable", "$logon"):
            self.assertNotIn(word, rooms)

    def test_the_look_task_is_unchanged(self):
        lines = {line.strip() for line in self.text.split("\n")}
        for old in (
            '$logon = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\\$env:USERNAME"',
            '$action = New-ScheduledTaskAction -Execute $pyw -Argument "`"$script`" tick --home `"$HomeDir`"" -WorkingDirectory $CodeDir',
            '$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 2) -RepetitionDuration (New-TimeSpan -Days 3650)',
            '$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 10)',
            'Register-ScheduledTask -TaskName "Smith" -Description "Smith: the fleet\'s security agent (watch-only unless you switch fixing on)" -Action $action -Trigger @($trigger, $logon) -Settings $settings -Force | Out-Null',
            'Write-Host "Scheduled task \'Smith\' is set: every 2 minutes, and at sign-in."',
        ):
            self.assertIn(old, lines)
        self.assertIn("-Remove", self.text)
        self.assertIn("-RemoveRooms", self.text)
        self.assertIn('Get-ScheduledTask -TaskName "Cerberus"', self.text)

    def test_check_mode_exits_before_anything_is_changed(self):
        functions = [self.block(m.group(0)) for m in re.finditer(r"function [A-Za-z-]+", self.text)]
        check_start, check_end = self.block('if ($Mode -eq "check") {')
        check = self.text[check_start:check_end]
        self.assertTrue(check.rstrip("}").rstrip().endswith("exit 0"))
        changing = r"\b(Register|Unregister|Stop|Start)-ScheduledTask\b"
        self.assertIsNone(re.search(changing, check))
        for m in re.finditer(changing, self.text):
            if any(a <= m.start() < b for a, b in functions):
                continue                                           # only runs when called
            self.assertGreater(m.start(), check_end, f"{m.group(0)} before the check-mode exit")
        self.assertGreater(self.text.index('Get-ScheduledTask -TaskName "Cerberus"'), check_end)
        self.assertGreater(self.text.index('if ($Remove) { Remove-SmithTask'), check_end)
        self.assertIn("Get-LookParts $pyw", check)                 # built exactly as for setting it up
        self.assertIn("Get-RoomsParts $pyw", check)


if __name__ == "__main__":
    unittest.main()
