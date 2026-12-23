import contextlib
import io
import json
import unittest
from unittest import mock

from smith import cli, notify
from tests.helpers import FleetCase

HOOK = "https://discord.com/api/webhooks/123456789012345678/abcDEF_ghi-JKL"


class CliTests(FleetCase):
    def run_cli(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cli.main([argv[0], "--home", str(self.home), "--root", str(self.root), *argv[1:]])
        return code, out.getvalue()

    def test_doctor_passes_on_an_empty_fleet(self):
        code, text = self.run_cli("doctor")
        self.assertEqual(code, 0, text)
        self.assertIn("the lock works", text)

    def test_tick_then_status(self):
        with mock.patch.dict("os.environ", {"DRY_RUN": "1"}):
            code, _ = self.run_cli("tick")
        self.assertEqual(code, 0)
        self.assertTrue((self.home / "health.json").exists())
        code, text = self.run_cli("status")
        self.assertEqual(code, 0)
        self.assertIn("last look", text)

    def test_status_before_first_look(self):
        code, text = self.run_cli("status")
        self.assertEqual(code, 1)
        self.assertIn("not finished a look yet", text)

    def test_check_posts_nothing_and_remembers_nothing(self):
        code, text = self.run_cli("check")
        self.assertEqual(code, 0)
        self.assertIn("Nothing is posted", text)
        self.assertFalse((self.home / "data" / "state.json").exists())
        self.assertFalse((self.home / "health.json").exists())

    def test_setup_saves_address_without_showing_it(self):
        (self.home / ".env").write_text("# mine\nOTHER=1\nSMITH_DISCORD_WEBHOOK=old\n")
        with mock.patch("builtins.input", return_value=HOOK), \
                mock.patch.object(notify.Notifier, "send", return_value="sent"):
            code, text = self.run_cli("setup")
        self.assertEqual(code, 0)
        env = (self.home / ".env").read_text()
        self.assertIn("OTHER=1", env)
        self.assertEqual(env.count("SMITH_DISCORD_WEBHOOK="), 1)
        self.assertIn(HOOK, env)
        self.assertNotIn("abcDEF_ghi", text)

    def test_setup_rejects_wrong_address_and_blank_changes_nothing(self):
        with mock.patch("builtins.input", return_value="https://example.com/hook"):
            code, text = self.run_cli("setup")
        self.assertEqual(code, 1)
        self.assertFalse((self.home / ".env").exists())
        with mock.patch("builtins.input", return_value=""):
            code, text = self.run_cli("setup")
        self.assertEqual(code, 0)
        self.assertFalse((self.home / ".env").exists())

    def test_test_alert_without_address(self):
        with mock.patch.dict("os.environ", {}, clear=False):
            code, text = self.run_cli("test-alert")
        self.assertEqual(code, 1)
        self.assertIn("Cannot send", text)

    def test_backtest(self):
        code, text = self.run_cli("backtest")
        self.assertEqual(json.loads(text)["f1"], 1.0)


if __name__ == "__main__":
    unittest.main()
