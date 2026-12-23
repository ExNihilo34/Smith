import sqlite3
import unittest
from datetime import datetime, timezone

from smith.checks import nines_key
from tests.helpers import FleetCase

KEY_LOG = "Key_v1.0.0/data/bot.err.log"
NINES_LOG = "NineS/logs/nines.log"


def iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat()


class NinesKeyCase(FleetCase):
    def setUp(self):
        super().setUp()
        self.put("NineS/CURRENT", "NineS_v1.4.0")
        self.put(NINES_LOG, "2026-11-26 01:00:00,000 [INFO] nines: hello\n")
        self.put("NineS/logs/service.err.log", "", mtime=self.now - 86400)
        self.put("NineS/logs/service.stderr.log", "", mtime=self.now - 86400)
        self.put("NineS/data/backups/nines_companion-20261126.db", "x", mtime=self.now - 3600)
        self.put("Key_v1.0.0/CURRENT", "Key_v2.1.0")
        self.put(KEY_LOG, "2026-11-26 01:00:00,000 INFO key: hello\n")
        self.make_db([(self.now - 600, 0.001, 1, None)])

    def make_db(self, rows):
        path = self.root / "Key_v1.0.0" / "data" / "agent.db"
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            path.unlink()
        conn = sqlite3.connect(path)
        conn.execute("CREATE TABLE anthropic_usage (id INTEGER PRIMARY KEY, month_key TEXT, created_at TEXT, model TEXT, "
                     "input_tokens INTEGER, output_tokens INTEGER, cost REAL, ok INTEGER, error TEXT)")
        for ts, cost, ok, error in rows:
            month = datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m")
            conn.execute("INSERT INTO anthropic_usage (month_key, created_at, model, input_tokens, output_tokens, cost, ok, error) "
                         "VALUES (?,?,?,?,?,?,?,?)", (month, iso(ts), "m", 1, 1, cost, ok, error))
        conn.commit()
        conn.close()

    def both(self, now=None, first_run=False):
        ctx = self.ctx(now, first_run)
        nines_key.run_nines(ctx)
        nines_key.run_key(ctx)
        return ctx

    def test_quiet_when_healthy(self):
        self.assertEqual(self.keys(self.both(first_run=True)), set())
        self.assertEqual(self.keys(self.both(now=self.now + 120)), set())

    def test_key_runaway_bill_is_critical(self):
        self.make_db([(self.now - 60 * i, 0.02, 1, None) for i in range(1, 40)])
        f = self.find(self.both(), "key.cost.day")
        self.assertEqual(f.level, "critical")
        self.assertIn("$0.78", f.detail)

    def test_key_small_overspend_is_warning(self):
        self.make_db([(self.now - 60, 0.08, 1, None)])
        self.assertEqual(self.find(self.both(), "key.cost.day").level, "warning")

    def test_key_failing_calls_are_redacted(self):
        self.make_db([(self.now - 60 * i, 0.0, 0, "401 for key sk-ant-abcdefghijklmnopqrstuv") for i in range(1, 5)])
        f = self.find(self.both(), "key.calls.failing")
        self.assertEqual(f.level, "warning")
        self.assertNotIn("abcdefghijklmnopqrstuv", f.detail)

    def test_key_database_is_only_copied_never_changed(self):
        src = self.root / "Key_v1.0.0" / "data" / "agent.db"
        before = (src.read_bytes(), src.stat().st_mtime_ns)
        self.both()
        self.assertEqual(before, (src.read_bytes(), src.stat().st_mtime_ns))
        self.assertFalse(any(p.name.endswith(("-wal", "-shm", "-journal")) for p in src.parent.iterdir()))

    def test_first_look_does_not_replay_logs(self):
        self.put(NINES_LOG, "".join(f"2026-11-26 01:00:0{i},000 [ERROR] nines: boom\n" for i in range(9)))
        self.put(KEY_LOG, "".join(f"2026-11-26 01:00:0{i},000 ERROR key: boom\n" for i in range(9)))
        self.assertEqual(self.keys(self.both(first_run=True)), set())

    def test_many_new_errors_flag(self):
        self.both(first_run=True)
        self.append(NINES_LOG, "".join(f"2026-11-26 02:00:0{i},000 [ERROR] nines: boom\n" for i in range(6)))
        self.append(KEY_LOG, "".join(f"2026-11-26 02:00:0{i},000 ERROR key: boom\n" for i in range(6)))
        keys = self.keys(self.both(now=self.now + 120))
        self.assertIn("nines.log.errors", keys)
        self.assertIn("key.log.errors", keys)

    def test_nines_restart_loop(self):
        self.both(first_run=True)
        self.append("NineS/logs/service.err.log", "".join(f"[t{i}] NineS exited with code 1; restarting\n" for i in range(4)))
        self.assertIn("nines.restart_loop", self.keys(self.both(now=self.now + 120)))

    def test_nothing_above_warning_except_key_bill(self):
        self.both(first_run=True)
        self.append(NINES_LOG, "".join(f"2026-11-26 02:00:{i:02d},000 [CRITICAL] nines: boom\n" for i in range(50)))
        self.append("NineS/logs/service.stderr.log", "x" * 90000)
        ctx = self.both(now=self.now + 120)
        self.assertNotIn("critical", {f.level for f in ctx.findings})

    def test_survives_garbage(self):
        (self.root / "Key_v1.0.0" / "data" / "agent.db").write_bytes(b"this is not a database")
        self.put(NINES_LOG, b"\xff\x00\xfe\n")
        self.put("NineS/logs/service.err.log", b"\x00\x01exited with code banana\n")
        for i in range(4):
            ctx = self.both(now=self.now + 120 * i)
        self.assertNotIn("critical", {f.level for f in ctx.findings})

    def test_missing_folders_are_silent(self):
        import shutil
        shutil.rmtree(self.root / "NineS")
        shutil.rmtree(self.root / "Key_v1.0.0")
        self.assertEqual(self.keys(self.both()), set())

    def test_touches_nothing_outside_home(self):
        before = self.snapshot_outside_home()
        self.both(first_run=True)
        self.both(now=self.now + 120)
        self.assertEqual(before, self.snapshot_outside_home())


if __name__ == "__main__":
    unittest.main()
