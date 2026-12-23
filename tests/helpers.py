"""Shared test tools: build a pretend fleet in a temp folder and look at it."""

from __future__ import annotations

import copy
import json
import os
import tempfile
import unittest
from pathlib import Path

from smith import config, engine
from smith.store import HomeStore

NOW = 1795687200.0  # 2026-11-26 10:00:00 UTC, a fixed "now" so tests never depend on the clock


class FleetCase(unittest.TestCase):
    """Gives each test self.root (pretend C:\\AI Agent), self.home (pretend Smith home) and self.state."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        base = Path(self._tmp.name)
        self.root = base / "AI Agent"
        self.home = self.root / "Smith"
        self.root.mkdir()
        self.home.mkdir()
        self.state = {"state_version": engine.STATE_VERSION}
        self.cfg = copy.deepcopy(config.DEFAULTS)
        self.now = NOW

    def tearDown(self):
        # Close Smith's own log file first: Windows will not remove a folder with an open file in it.
        import logging
        logger = logging.getLogger("smith")
        for handler in list(logger.handlers):
            logger.removeHandler(handler)
            handler.close()
        self._tmp.cleanup()

    # ---- building the pretend fleet -------------------------------------
    def put(self, rel: str, content="", mtime: float | None = None) -> Path:
        """Write a file under the pretend fleet folder. dict/list content is written as JSON."""
        path = self.root / rel.replace("\\", "/")
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, (dict, list)):
            content = json.dumps(content)
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content, encoding="utf-8")
        if mtime is not None:
            os.utime(path, (mtime, mtime))
        return path

    def append(self, rel: str, text: str) -> Path:
        path = self.root / rel.replace("\\", "/")
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(text)
        return path

    # ---- looking ----------------------------------------------------------
    def ctx(self, now: float | None = None, first_run: bool = False, grace: bool = False) -> engine.Context:
        """A fresh Context that shares self.state, so calling it again acts like the next look."""
        return engine.Context(self.root, HomeStore(self.home), self.cfg, self.state,
                              self.now if now is None else now, first_run, grace)

    def look(self, run, now: float | None = None, first_run: bool = False) -> engine.Context:
        ctx = self.ctx(now, first_run)
        run(ctx)
        return ctx

    @staticmethod
    def keys(ctx, level: str | None = None) -> set:
        return {f.key for f in ctx.findings if level is None or f.level == level}

    @staticmethod
    def find(ctx, key: str):
        for f in ctx.findings:
            if f.key == key:
                return f
        return None

    def snapshot_outside_home(self) -> dict:
        """Every file outside the Smith home with its size and mtime, to prove nothing was touched."""
        out = {}
        for path in self.root.rglob("*"):
            if path.is_file() and self.home not in path.parents:
                st = path.stat()
                out[str(path)] = (st.st_size, st.st_mtime_ns)
        return out
