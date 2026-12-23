"""Tests for the "is everyone alive" check. All fleet files here are made up."""

from __future__ import annotations

import unittest

from smith import util
from smith.checks import heartbeat
from tests.helpers import FleetCase

VERSIONS = {"Zapp": "6.0.0", "Meowth": "1.9.2", "Claudia": "3.1.0", "NineS": "1.4.0", "Key": "2.1.0", "Morpheus": "1.1.0"}
# Where each agent's live heartbeat is written (relative to the fleet folder).
HB = {
    "Zapp": "Zapp/releases/Zapp_v6.0.0/health.json",
    "Meowth": "Meowth/health.json",
    "Claudia": "Claudia/health.json",
    "NineS": "NineS_v1.4.0/health.json",
    "Key": "Key_v2.1.0/health.json",
    "Morpheus": "Morpheus/data/health.json",
}


class HeartbeatCase(FleetCase):
    def beat(self, name: str, age_s: float = 20.0, version: str | None = None):
        ts = self.now - age_s
        version = version or VERSIONS[name]
        if name == "Morpheus":
            body = {"version": version, "last_check": util.iso(ts), "messages": 0}
        else:
            body = {"ts": util.iso(ts), "timestamp": util.iso(ts), "version": version, "pid": 4321}
        return self.put(HB[name], body, mtime=ts)

    def healthy(self):
        self.put("Zapp/CURRENT", "C:\\AI Agent\\Zapp\\releases\\Zapp_v6.0.0\n")
        self.put("Meowth/CURRENT", "Meowth_v1.9.2\r\n")
        self.put("Meowth/Meowth_v1.9.2/README.md", "x")
        self.put("Claudia/CURRENT", "Claudia_v3.1.0\r\n")
        self.put("Claudia_v3.1.0/README.md", "x")
        self.put("NineS/CURRENT", "NineS_v1.4.0\n")
        self.put("Key_v1.0.0/CURRENT", "Key_v2.1.0\n")
        self.put("Morpheus/CURRENT", "Morpheus_v1.1.0\r\n")
        self.put("Morpheus/Morpheus_v1.1.0/README.md", "x")
        for name in VERSIONS:
            self.beat(name, 400.0 if name == "Morpheus" else 20.0)
        # Dead decoys left in old home folders must not matter.
        old = self.now - 18 * 86400
        self.put("NineS/health.json", {"ts": util.iso(old), "version": "1.0.0", "pid": 1}, mtime=old)
        self.put("Key_v1.0.0/health.json", {"ts": util.iso(old), "version": "1.0.0", "pid": 1}, mtime=old)
        self.put("Zapp/data/supervisor.json", {"state": "running", "heartbeat": self.now - 5, "mode": "live"})

    def run_hb(self, now=None, first_run=False):
        return self.look(heartbeat.run, now=now, first_run=first_run)


class TestHealthy(HeartbeatCase):
    def test_quiet_when_all_is_well(self):
        self.healthy()
        for first in (True, False):
            ctx = self.run_hb(first_run=first)
            self.assertEqual(self.keys(ctx), set())
            self.assertEqual(set(ctx.agents), set(VERSIONS))
            for name, info in ctx.agents.items():
                self.assertEqual(info["state"], "ok", name)
                self.assertEqual(info["version"], VERSIONS[name], name)
                self.assertEqual(set(info), {"state", "version", "age_s", "words"})
                self.assertIsInstance(info["words"], str)

    def test_nothing_outside_home_is_touched(self):
        self.healthy()
        self.beat("Zapp", 5000)
        self.put("Meowth/data/stopped_on_purpose", "", mtime=self.now - 60)
        self.beat("Meowth", 2000)
        before = self.snapshot_outside_home()
        self.run_hb()
        self.run_hb(now=self.now + 120)
        self.assertEqual(before, self.snapshot_outside_home())

    def test_empty_fleet_and_garbage_do_not_raise(self):
        ctx = self.run_hb()          # no agent folders at all
        self.assertEqual(set(ctx.agents), set(VERSIONS))
        self.assertTrue(all(i["state"] == "unknown" for i in ctx.agents.values()))
        self.assertTrue(all(f.level == "warning" and f.confirm >= 2 for f in ctx.findings))
        self.healthy()
        self.put("Zapp/releases/Zapp_v6.0.0/health.json", "[1, 2")
        self.put("Zapp/data/supervisor.json", "[]")
        self.put("Meowth/health.json", [1, 2, 3])
        self.put("Claudia/health.json", {"ts": 12345, "version": ["x"], "pid": "no"})
        self.put("NineS_v1.4.0/health.json", b"\x00\xff\x00")
        self.put("Key_v1.0.0/CURRENT", b"\xff\xfe\x00\x00")
        self.put("Morpheus/data/health.json", "")
        self.cfg["heartbeat"] = {"warn_after_s": "soon", "money_agents": "Zapp"}
        ctx = self.run_hb()
        self.assertEqual(set(ctx.agents), set(VERSIONS))
        for f in ctx.findings:
            self.assertIn(f.level, ("warning", "info"))
        self.cfg["heartbeat"] = "nonsense"
        self.run_hb()


class TestQuiet(HeartbeatCase):
    def test_ordinary_agent_gone_quiet(self):
        self.healthy()
        self.beat("NineS", 899)
        self.assertEqual(self.keys(self.run_hb()), set())
        self.beat("NineS", 1000)
        ctx = self.run_hb()
        f = self.find(ctx, "heartbeat.NineS.stale")
        self.assertEqual((f.level, f.confirm, f.stale), ("warning", 2, True))
        self.assertEqual(ctx.agents["NineS"]["state"], "quiet")
        self.beat("NineS", 90000)    # never critical: no money involved
        self.assertEqual(self.find(self.run_hb(), "heartbeat.NineS.stale").level, "warning")

    def test_money_agent_turns_critical(self):
        self.healthy()
        for name in ("Zapp", "Meowth"):
            self.beat(name, 1000)
            if name == "Zapp":
                self.put("Zapp/health.json", {"ts": util.iso(self.now - 9000), "version": "6.0.0", "pid": 1})
            ctx = self.run_hb()
            f = self.find(ctx, f"heartbeat.{name}.stale")
            self.assertEqual((f.level, f.confirm, f.stale), ("warning", 2, True))
            self.assertEqual(ctx.agents[name]["state"], "quiet")
            self.beat(name, 2701)
            ctx = self.run_hb()
            f = self.find(ctx, f"heartbeat.{name}.stale")
            self.assertEqual((f.level, f.confirm, f.stale), ("critical", 2, True))
            self.assertEqual(ctx.agents[name]["state"], "down")
            self.assertNotIn("\u2014", f.title + f.detail)

    def test_freshest_copy_wins_for_zapp(self):
        self.healthy()
        self.beat("Zapp", 5000)
        self.put("Zapp/health.json", {"ts": util.iso(self.now - 30), "version": "6.0.0", "pid": 1})
        ctx = self.run_hb()
        self.assertEqual(self.keys(ctx), set())
        self.assertEqual(ctx.agents["Zapp"]["state"], "ok")

    def test_claudia_and_morpheus_thresholds(self):
        self.healthy()
        self.beat("Claudia", 290)
        self.beat("Morpheus", 1700)
        self.assertEqual(self.keys(self.run_hb()), set())
        self.beat("Claudia", 400)
        self.beat("Morpheus", 1900)
        ctx = self.run_hb()
        self.assertEqual(self.keys(ctx), {"heartbeat.Claudia.stale", "heartbeat.Morpheus.stale"})
        claudia = self.find(ctx, "heartbeat.Claudia.stale")
        self.assertEqual(claudia.level, "warning")
        self.assertIn("first watchdog", claudia.detail)
        self.assertIn("I am the only one watching", claudia.detail)
        self.beat("Morpheus", 900000)
        self.assertEqual(self.find(self.run_hb(), "heartbeat.Morpheus.stale").level, "warning")

    def test_settings_are_obeyed(self):
        self.healthy()
        self.cfg["heartbeat"]["warn_after_s"] = 100
        self.cfg["heartbeat"]["critical_after_s"] = 200
        self.cfg["heartbeat"]["money_agents"] = ["Meowth"]
        self.beat("Zapp", 5000)
        self.beat("Meowth", 250)
        ctx = self.run_hb()
        self.assertEqual(self.find(ctx, "heartbeat.Zapp.stale").level, "warning")
        self.assertEqual(self.find(ctx, "heartbeat.Meowth.stale").level, "critical")

    def test_never_found(self):
        self.healthy()
        (self.root / HB["Key"]).unlink()
        (self.root / "Key_v1.0.0/health.json").unlink()
        (self.root / HB["Claudia"]).unlink()
        ctx = self.run_hb()
        f = self.find(ctx, "heartbeat.Key.missing")
        self.assertEqual((f.level, f.confirm), ("warning", 2))
        self.assertEqual(ctx.agents["Key"]["state"], "down")
        self.assertIn("only one watching", self.find(ctx, "heartbeat.Claudia.missing").detail)


class TestStoppedOnPurpose(HeartbeatCase):
    def test_meowth_polite_stop(self):
        self.healthy()
        self.beat("Meowth", 3600)
        self.put("Meowth/data/stopped_on_purpose", "", mtime=self.now - 3590)
        ctx = self.run_hb()
        self.assertEqual(self.keys(ctx), {"heartbeat.Meowth.stopped"})
        self.assertEqual(self.find(ctx, "heartbeat.Meowth.stopped").level, "info")
        self.assertEqual(ctx.agents["Meowth"]["state"], "stopped")

    def test_money_agent_stopped_over_a_day_is_still_only_info(self):
        self.healthy()
        self.beat("Meowth", 3 * 86400)
        self.put("Meowth/data/stopped_on_purpose", "", mtime=self.now - 3 * 86400 + 5)
        ctx = self.run_hb()
        f = self.find(ctx, "heartbeat.Meowth.stopped")
        self.assertEqual(f.level, "info")
        self.assertIn("more than a day", f.detail)
        self.assertEqual(self.keys(ctx, "warning") | self.keys(ctx, "critical"), set())

    def test_zapp_supervisor_stopped(self):
        self.healthy()
        self.beat("Zapp", 4000)
        self.put("Zapp/data/supervisor.json", {"state": "stopped", "heartbeat": self.now - 3990, "account": "SECRET99"})
        ctx = self.run_hb()
        self.assertEqual(self.keys(ctx), {"heartbeat.Zapp.stopped"})
        self.assertEqual(ctx.agents["Zapp"]["state"], "stopped")

    def test_zapp_stop_request_file(self):
        self.healthy()
        self.beat("Zapp", 1000)
        self.put("Zapp/data/control/stop.request", "2026-11-26 01:43:00 owner", mtime=self.now - 990)
        self.assertEqual(self.keys(self.run_hb()), {"heartbeat.Zapp.stopped"})

    def test_leftover_marker_does_not_excuse_a_later_crash(self):
        self.healthy()
        self.put("Meowth/data/stopped_on_purpose", "", mtime=self.now - 5 * 86400)
        self.beat("Meowth", 3000)       # ran for days after that marker, then died
        ctx = self.run_hb()
        self.assertEqual(self.find(ctx, "heartbeat.Meowth.stale").level, "critical")
        self.assertNotIn("heartbeat.Meowth.stopped", self.keys(ctx))

    def test_kill_switches_do_not_excuse_a_dead_program(self):
        # These block buying but leave the program running, so silence is still a fault.
        self.healthy()
        self.put("Meowth/STOP", "")
        self.put("Zapp/KILL_SWITCH", "")
        self.put("Zapp/AGENT_PAUSED.txt", "")
        self.put("Claudia/STOP", "")
        for name in ("Meowth", "Zapp", "Claudia"):
            self.beat(name, 3000)
        ctx = self.run_hb()
        self.assertEqual(self.find(ctx, "heartbeat.Meowth.stale").level, "critical")
        self.assertEqual(self.find(ctx, "heartbeat.Zapp.stale").level, "critical")
        self.assertEqual(self.find(ctx, "heartbeat.Claudia.stale").level, "warning")

    def test_marker_ignored_while_alive(self):
        self.healthy()
        self.put("Meowth/data/stopped_on_purpose", "", mtime=self.now - 10)
        ctx = self.run_hb()
        self.assertEqual(self.keys(ctx), set())
        self.assertEqual(ctx.agents["Meowth"]["state"], "ok")


class TestCurrentAndVersions(HeartbeatCase):
    def test_current_missing_or_pointing_nowhere(self):
        self.healthy()
        (self.root / "NineS/CURRENT").unlink()
        self.put("Key_v1.0.0/CURRENT", "Key_v9.9.9\n")
        self.put("Claudia/CURRENT", "   \r\n")
        ctx = self.run_hb()
        for name in ("NineS", "Key", "Claudia"):
            f = self.find(ctx, f"heartbeat.{name}.current")
            self.assertEqual((f.level, f.confirm), ("warning", 2), name)

    def test_version_switch_is_one_info_event(self):
        self.healthy()
        self.assertEqual(self.keys(self.run_hb(first_run=True)), set())
        self.put("Zapp/releases/Zapp_v6.0.1/health.json", {"ts": util.iso(self.now + 100), "version": "6.0.1", "pid": 2})
        self.put("Zapp/CURRENT", "C:\\AI Agent\\Zapp\\releases\\Zapp_v6.0.1\n")
        ctx = self.run_hb(now=self.now + 120)
        events = [f for f in ctx.findings if f.kind == "event"]
        self.assertEqual(len(events), 1)
        self.assertEqual((events[0].level, events[0].title), ("info", "Zapp was switched from 6.0.0 to 6.0.1"))
        ctx = self.run_hb(now=self.now + 240)
        self.assertEqual([f for f in ctx.findings if f.kind == "event"], [])

    def later(self, seconds: float, key_version: str):
        """Move the clock on, with everyone still reporting in and Key saying key_version."""
        self.now += seconds
        self.healthy()
        self.beat("Key", 20, version=key_version)
        return self.run_hb()

    def test_version_mismatch_needs_time(self):
        self.healthy()
        self.assertEqual(self.keys(self.later(0, "2.0.1")), set())
        self.assertEqual(self.keys(self.later(600, "2.0.1")), set())
        ctx = self.later(300, "2.0.1")
        f = self.find(ctx, "heartbeat.Key.version")
        self.assertEqual(f.level, "warning")
        self.assertIn("2.1.0", f.detail)
        # Back in step: the clock starts over.
        self.assertEqual(self.keys(self.later(120, "2.1.0")), set())
        self.assertEqual(self.keys(self.later(120, "2.0.1")), set())

    def test_no_private_text_leaks(self):
        self.healthy()
        self.put("Key_v1.0.0/CURRENT", "Key_v2.1.0_token=abcdefghijklmnop123456789012345678\n")
        self.beat("NineS", 20, version="123456789012345678")
        self.state.setdefault("mem", {})["heartbeat"] = {"mismatch": {"NineS": self.now - 5000}}
        ctx = self.run_hb()
        text = " ".join(f.title + f.detail + f.where for f in ctx.findings)
        self.assertIn("heartbeat.Key.current", self.keys(ctx))
        self.assertNotIn("abcdefghijklmnop", text)
        self.assertNotIn("123456789012345678", text)


if __name__ == "__main__":
    unittest.main()
