"""3.14.0: one writer of Smith's memory at a time, and the accepted list survives a look that ran meanwhile."""

from __future__ import annotations

import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from smith import api, engine, triage
from smith.store import HomeStore

HOLDER = """
import sys, time
sys.path.insert(0, sys.argv[1])
from smith import engine
from smith.store import HomeStore
with engine.state_lock(HomeStore(sys.argv[2]), 5) as held:
    print("held" if held else "not held", flush=True)
    if sys.argv[3] == "die":
        import os
        os._exit(3)
    time.sleep(float(sys.argv[3]))
"""


class LockCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.home = Path(self._tmp.name) / "Smith"
        (self.home / "data").mkdir(parents=True)
        self.store = HomeStore(self.home)
        self.procs = []

    def tearDown(self):
        for proc in self.procs:
            if proc.poll() is None:
                proc.kill()
            proc.wait(10)
            proc.stdout.close()
        self._tmp.cleanup()

    def other_program(self, how: str):
        """Another Python holding the lock; returns once it really holds it."""
        repo = str(Path(engine.__file__).resolve().parents[1])
        proc = subprocess.Popen([sys.executable, "-B", "-c", HOLDER, repo, str(self.home), how],
                                stdout=subprocess.PIPE, text=True)
        self.procs.append(proc)
        self.assertEqual(proc.stdout.readline().strip(), "held")
        return proc

    def test_the_lock_is_free_then_taken_then_free_again(self):
        with engine.state_lock(self.store, 0) as first:
            self.assertTrue(first)
            got = []
            thread = threading.Thread(target=lambda: got.append(self._try(0.3)))
            thread.start()
            thread.join()
            self.assertEqual(got, [False], "a second taker waits, then gives up")
        with engine.state_lock(self.store, 0) as again:
            self.assertTrue(again)

    def _try(self, wait_s):
        with engine.state_lock(self.store, wait_s) as held:
            return held

    def test_another_program_holds_it_and_waiting_gets_it(self):
        self.other_program("1.0")
        began = time.monotonic()
        self.assertFalse(self._try(0.2), "held by the other program")
        self.assertTrue(self._try(10), "free once the other program is done")
        self.assertLess(time.monotonic() - began, 8)

    def test_a_program_that_dies_does_not_leave_smith_locked_out(self):
        proc = self.other_program("die")
        proc.wait(10)
        self.assertTrue(self._try(5))

    def test_approving_waits_for_a_look_and_says_so_when_it_cannot(self):
        self.other_program("1.5")
        words = api.approve_startup(self.home, wait_s=0.2)
        self.assertIn("middle of a look", words)
        self.assertIn("Nothing was approved", words)
        words = api.approve_startup(self.home, wait_s=10)
        self.assertNotIn("middle of a look", words)

    def test_a_look_never_waits_forever(self):
        calls = []
        original = engine._tick
        engine._tick = lambda *a: calls.append(a) or {"items": []}
        try:
            engine.tick(self.home, quiet=True)
        finally:
            engine._tick = original
        self.assertEqual(len(calls), 1)


class MergeTests(unittest.TestCase):
    def test_the_owner_s_changes_during_a_look_survive(self):
        before = {"a": {"level": "warning"}, "b": {"level": "warning"}, "c": {"level": "info"}}
        mine = {"a": {"level": "warning"}, "c": {"level": "info"}}                  # the look dropped b (it cleared)
        theirs = {"a": {"level": "warning"}, "b": {"level": "warning"}, "c": {"level": "info"},
                  "new": {"level": "critical"}}                                     # the owner accepted one meanwhile
        self.assertEqual(triage.merge_accepted(before, mine, theirs),
                         {"a": {"level": "warning"}, "c": {"level": "info"}, "new": {"level": "critical"}})

    def test_a_take_back_during_a_look_survives(self):
        before = {"a": 1, "b": 2}
        self.assertEqual(triage.merge_accepted(before, {"a": 1}, {"b": 2}), {}, "look dropped b, owner took back a")
        self.assertEqual(triage.merge_accepted(before, dict(before), {"b": 2}), {"b": 2})

    def test_the_look_wins_for_what_it_changed(self):
        self.assertEqual(triage.merge_accepted({"a": 1}, {"a": 5}, {"a": 1, "z": 9}), {"a": 5, "z": 9})
        self.assertEqual(triage.merge_accepted({}, {"n": 1}, {}), {"n": 1})
        self.assertEqual(triage.merge_accepted({"a": 1}, {"a": 1}, {}), {})


if __name__ == "__main__":
    unittest.main()
