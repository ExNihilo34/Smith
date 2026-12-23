import io
import json
import tempfile
import unittest
import urllib.error
from pathlib import Path

from smith import backtest, core, notify, util
from smith.store import HomeStore, OutsideHome

HOOK = "https://discord.com/api/webhooks/123456789012345678/abcDEF_ghi-JKL"


class CoreTests(unittest.TestCase):
    def test_original_detector_unchanged(self):
        values = [10, 11, 10, 12, 11, 10, 95, 11, 10]
        self.assertEqual(core.flag_anomalies(values, window=5, threshold=3.0), [6])

    def test_benchmark_still_perfect(self):
        report = backtest.run()
        self.assertEqual(report["rows"], 200)
        self.assertEqual(report["f1"], 1.0)

    def test_robust_needs_history(self):
        self.assertIsNone(core.robust_flag([50] * 5, 500, floor_abs=1))

    def test_robust_floor_stops_tiny_wobbles(self):
        history = [50.0] * 20
        self.assertIsNone(core.robust_flag(history, 50.4, floor_rel=0.5))
        self.assertIsNotNone(core.robust_flag(history, 250.0, floor_rel=0.5, k=3))

    def test_robust_one_sided(self):
        history = [50.0, 51, 49, 50, 52, 48, 50, 51, 49, 50, 50, 51]
        self.assertIsNone(core.robust_flag(history, 1.0, floor_abs=1, side="high"))
        self.assertIsNotNone(core.robust_flag(history, 1.0, floor_abs=1, side="low"))

    def test_robust_ignores_rubbish(self):
        self.assertIsNone(core.robust_flag([1, 2, "x", None] * 5, float("nan")))
        self.assertIsNone(core.robust_flag([0.0] * 20, 5.0))  # no yardstick at all -> stay quiet


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.base = Path(self.tmp.name)
        (self.base / "Smith").mkdir()
        (self.base / "Zapp").mkdir()
        self.store = HomeStore(self.base / "Smith")

    def tearDown(self):
        self.tmp.cleanup()

    def test_writes_inside_home(self):
        self.store.write_json({"a": 1}, "data", "x.json")
        self.assertEqual(json.loads((self.base / "Smith" / "data" / "x.json").read_text()), {"a": 1})

    def test_refuses_outside_home(self):
        for parts in (("..", "Zapp", "KILL_SWITCH"), ("..", "Smith2", "x"), (str(self.base / "Zapp" / "LIVE_OK"),)):
            with self.assertRaises(OutsideHome):
                self.store.write_text("x", *parts)
            with self.assertRaises(OutsideHome):
                self.store.append_line("x", *parts)
            with self.assertRaises(OutsideHome):
                self.store.copy_in(__file__, *parts)
        self.assertEqual(list((self.base / "Zapp").iterdir()), [])

    def test_copy_in_leaves_source_alone(self):
        src = self.base / "Zapp" / "ledger.db"
        src.write_bytes(b"abc")
        before = src.stat().st_mtime_ns
        self.store.copy_in(src, "data", "tmp", "ledger.db")
        self.assertEqual(src.read_bytes(), b"abc")
        self.assertEqual(src.stat().st_mtime_ns, before)
        self.assertIsNone(self.store.copy_in(self.base / "Zapp" / "missing.db", "data", "tmp", "m.db"))


class FakeResponse:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        return b""


class NotifyTests(unittest.TestCase):
    def test_off_without_address(self):
        calls = []
        n = notify.Notifier({}, opener=lambda *a, **k: calls.append(a))
        self.assertEqual(n.send("hello"), "off")
        self.assertEqual(calls, [])

    def test_dry_run_never_sends(self):
        calls = []
        n = notify.Notifier({"SMITH_DISCORD_WEBHOOK": HOOK, "DRY_RUN": "1"}, opener=lambda *a, **k: calls.append(a))
        self.assertEqual(n.send("hello"), "off")
        self.assertEqual(calls, [])

    def test_rejects_non_discord_addresses(self):
        for bad in ("http://discord.com/api/webhooks/1/a", "https://evil.example/api/webhooks/1/a",
                    "https://discord.com.evil.example/api/webhooks/1/a", "", None):
            self.assertFalse(notify.valid_webhook(bad))
        self.assertTrue(notify.valid_webhook(HOOK))

    def test_sends_safely(self):
        sent = []

        def opener(request, timeout=None):
            sent.append(json.loads(request.data.decode()))
            return FakeResponse()

        n = notify.Notifier({"SMITH_DISCORD_WEBHOOK": HOOK}, opener=opener, sleeper=lambda s: None)
        self.assertEqual(n.send("!restart zapp\n@everyone token=abcdef1234567890"), "sent")
        body = sent[0]
        self.assertFalse(body["content"].startswith("!"))
        self.assertNotIn("@everyone", body["content"])
        self.assertNotIn("abcdef1234567890", body["content"])
        self.assertEqual(body["allowed_mentions"], {"parse": []})

    def test_long_message_is_split(self):
        sent = []

        def opener(request, timeout=None):
            sent.append(json.loads(request.data.decode())["content"])
            return FakeResponse()

        n = notify.Notifier({"SMITH_DISCORD_WEBHOOK": HOOK}, opener=opener, sleeper=lambda s: None)
        self.assertEqual(n.send("\n".join(["line " * 20] * 60)), "sent")
        self.assertGreater(len(sent), 1)
        self.assertTrue(all(len(part) <= notify.MAX_CHARS for part in sent))

    def test_deleted_hook_is_broken_and_network_is_retry(self):
        def gone(request, timeout=None):
            raise urllib.error.HTTPError(HOOK, 404, "gone", {}, io.BytesIO(b"{}"))

        def offline(request, timeout=None):
            raise OSError("no network")

        n = notify.Notifier({"SMITH_DISCORD_WEBHOOK": HOOK}, opener=gone, sleeper=lambda s: None)
        self.assertEqual(n.send("x"), "broken")
        self.assertNotIn("webhooks", n.last_problem)
        n = notify.Notifier({"SMITH_DISCORD_WEBHOOK": HOOK}, opener=offline, sleeper=lambda s: None)
        self.assertEqual(n.send("x"), "retry")


class RedactTests(unittest.TestCase):
    def test_redacts(self):
        text = util.redact(f"posting to {HOOK} account=12345678 id 123456789012345678 Bearer abcdefghijklmnopqrstuvwxyz123")
        for secret in ("abcDEF_ghi", "12345678", "abcdefghijklmnopqrstuvwxyz123"):
            self.assertNotIn(secret, text)


if __name__ == "__main__":
    unittest.main()
