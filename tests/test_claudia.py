import json
import unittest

from smith.checks import claudia
from tests.helpers import FleetCase

LOG = "Claudia/logs/claudia.log"


class ClaudiaCase(FleetCase):
    def setUp(self):
        super().setUp()
        self.put("Claudia/state.json", {"frozen": False, "blocked_agents": [], "in_flight": None, "deploys_in_progress": {}})
        for name in ("locked.toml", "tiers.toml", "agents.toml", "claudia.toml"):
            self.put(f"Claudia/config/{name}", f"# {name}\nvalue = 1\n")
        self.put(LOG, "2026-11-26 01:00:00,000 INFO claudia: hello\n")
        self.put("Claudia/logs/usage.jsonl", "")

    def run_c(self, now=None, first_run=False):
        return self.look(claudia.run, now=now, first_run=first_run)

    def test_quiet_when_healthy(self):
        self.assertEqual(self.keys(self.run_c(first_run=True)), set())
        self.assertEqual(self.keys(self.run_c(now=self.now + 120)), set())

    def test_frozen_is_info_then_warning(self):
        self.put("Claudia/state.json", {"frozen": True})
        f = self.find(self.run_c(), "claudia.frozen")
        self.assertEqual(f.level, "info")
        f = self.find(self.run_c(now=self.now + 90000), "claudia.frozen")
        self.assertEqual(f.level, "warning")

    def test_safety_rules_change_is_a_warning_and_shows_no_content(self):
        self.run_c(first_run=True)
        self.put("Claudia/config/locked.toml", "secret_rule = 'token=abcdef1234567890'\n")
        ctx = self.run_c(now=self.now + 120)
        hits = [f for f in ctx.findings if f.title == "Claudia's safety rules file was changed"]
        self.assertEqual(len(hits), 1)
        self.assertEqual((hits[0].level, hits[0].kind), ("warning", "event"))
        self.assertNotIn("abcdef1234567890", hits[0].detail + hits[0].title + hits[0].key)

    def test_other_settings_change_is_info(self):
        self.run_c(first_run=True)
        self.put("Claudia/config/claudia.toml", "value = 2\n")
        ctx = self.run_c(now=self.now + 120)
        self.assertEqual([f.level for f in ctx.findings], ["info"])

    def test_first_look_does_not_replay_the_log(self):
        self.put(LOG, "".join(f"2026-11-26 01:00:0{i},000 ERROR claudia: boom\n" for i in range(9)))
        self.assertEqual(self.keys(self.run_c(first_run=True)), set())

    def test_many_new_errors_flag_and_gave_up_event(self):
        self.run_c(first_run=True)
        self.append(LOG, "".join(f"2026-11-26 02:00:0{i},000 ERROR claudia.discord: failed id 123456789012345678\n" for i in range(7)))
        self.append(LOG, "2026-11-26 02:00:09,000 ERROR claudia.discord: Gave up on a Discord message after 5 tries\n")
        ctx = self.run_c(now=self.now + 120)
        self.assertIn("claudia.log.errors", self.keys(ctx))
        self.assertTrue(any(k.startswith("claudia.log.gaveup.") for k in self.keys(ctx)))
        for f in ctx.findings:
            self.assertNotIn("123456789012345678", f.detail)

    def test_expensive_call_is_flagged_once(self):
        self.run_c(first_run=True)
        self.append("Claudia/logs/usage.jsonl", json.dumps({"ts": "2026-11-26T10:01:00+00:00", "model": "m", "input_tokens": 1,
                                                            "output_tokens": 1, "cost": 0.9}) + "\n")
        ctx = self.run_c(now=self.now + 120)
        self.assertTrue(any(k.startswith("claudia.usage.call.") for k in self.keys(ctx)))
        ctx = self.run_c(now=self.now + 240)
        self.assertFalse(any(k.startswith("claudia.usage.call.") for k in self.keys(ctx)))

    def test_stop_file_is_only_a_note(self):
        self.put("Claudia/STOP", "")
        f = self.find(self.run_c(), "claudia.stop")
        self.assertEqual(f.level, "info")

    def test_survives_garbage(self):
        self.put("Claudia/state.json", "[1, 2")
        self.put("Claudia/logs/usage.jsonl", "not json\n{\"cost\": \"x\"}\n[]\n")
        self.put(LOG, b"\xff\xfe\x00 rubbish\n")
        for i in range(4):
            ctx = self.run_c(now=self.now + 120 * i)
        self.assertLessEqual({f.level for f in ctx.findings}, {"warning", "info"})
        self.put("Claudia/state.json", {"frozen": "yes", "blocked_agents": {"a": 1}, "in_flight": 7, "deploys_in_progress": [1]})
        self.run_c(now=self.now + 600)

    def test_missing_folder_is_silent(self):
        import shutil
        shutil.rmtree(self.root / "Claudia")
        self.assertEqual(self.keys(self.run_c()), set())

    def test_touches_nothing_outside_home(self):
        before = self.snapshot_outside_home()
        self.run_c(first_run=True)
        self.append(LOG, "2026-11-26 02:00:00,000 ERROR claudia: x\n")
        self.run_c(now=self.now + 120)
        self.assertEqual(before.keys(), self.snapshot_outside_home().keys())
        after = self.snapshot_outside_home()
        self.assertEqual({k: v for k, v in before.items() if not k.endswith("claudia.log")},
                         {k: v for k, v in after.items() if not k.endswith("claudia.log")})


if __name__ == "__main__":
    unittest.main()
