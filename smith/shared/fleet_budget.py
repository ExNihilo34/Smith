"""One daily dollar cap on chat-model spending, shared by every agent on this PC.

This file is the same, byte for byte, in every agent that chats (like roundtable.py). It uses only
the standard library. Each agent calls `allow()` before a chat-model call and `add()` after it;
all of them read and write ONE small JSON file, under a cross-process lock, so the total is
fleet-wide however many agents are running.

    C:\\AI Agent\\fleet\\chat_budget.json            the day's spending (written by the agents)
    C:\\AI Agent\\fleet\\chat_budget.lock            the lock file (empty)
    C:\\AI Agent\\fleet\\chat_budget_settings.json   optional, the owner's: {"daily_cap_usd": 1.0}

Rules, in plain words:
  * The cap is DAILY_CAP_USD per local calendar day for the whole fleet. The owner's settings file
    can only LOWER it (0 switches all metered chat off); no file can raise it above the constant.
  * Bot-to-bot talk ("peer": starting a conversation, answering another bot) may use only
    PEER_SHARE of the cap, so the bots can never talk the owner out of his own replies.
  * Fail closed: a file that cannot be read, locked or understood means "no chat", never "free chat".
    A damaged file is kept aside as .bad and the day counts as fully spent.
  * A day can end above the cap by at most the replies that were already being written when it was
    reached (allow-then-add, one per agent at worst).
"""

from __future__ import annotations

import contextlib
import json
import math
import os
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterator

REVISION = 1
DAILY_CAP_USD = 2.0
PEER_SHARE = 0.75
DEFAULT_FOLDER = r"C:\AI Agent\fleet"
FOLDER_ENV = "FLEET_BUDGET_DIR"
LOCK_TRIES = 40
LOCK_WAIT_SECONDS = 0.05
KINDS = ("owner", "peer")


class BudgetBusy(OSError):
    """The lock could not be taken in time (another agent is writing, or Windows refuses access)."""


def budget_folder() -> Path:
    """Where the shared files live: FLEET_BUDGET_DIR when set, else C:\\AI Agent\\fleet."""
    return Path(os.environ.get(FOLDER_ENV) or DEFAULT_FOLDER)


def _money(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        return None
    return float(value)


def parse_state(raw: str) -> dict | None:
    """The day's state from the file's text, or None when it is not this module's own shape."""
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("day"), str) or len(data["day"]) != 10:
        return None
    spent = _money(data.get("spent_usd"))
    peer = _money(data.get("peer_usd", 0.0))
    agents = data.get("by_agent", {})
    if spent is None or peer is None or not isinstance(agents, dict):
        return None
    clean: dict[str, dict] = {}
    for name, entry in agents.items():
        if not isinstance(name, str) or not isinstance(entry, dict):
            return None
        usd, calls = _money(entry.get("usd")), entry.get("calls")
        if usd is None or isinstance(calls, bool) or not isinstance(calls, int) or calls < 0:
            return None
        clean[name] = {"usd": usd, "calls": calls}
    return {"day": data["day"], "spent_usd": spent, "peer_usd": peer, "by_agent": clean,
            "damaged": data.get("damaged") is True}


@contextlib.contextmanager
def _file_lock(path: Path) -> Iterator[None]:
    """Hold an exclusive lock on `path` across processes (msvcrt on Windows, fcntl elsewhere)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = None
    for _attempt in range(LOCK_TRIES):
        try:
            handle = open(path, "a+b")
            if os.name == "nt":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            break
        except OSError:
            if handle is not None:
                handle.close()
                handle = None
            time.sleep(LOCK_WAIT_SECONDS)
    if handle is None:
        raise BudgetBusy(f"{path.name} is locked by another program")
    try:
        yield
    finally:
        try:
            if os.name == "nt":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        handle.close()


class FleetBudget:
    """This agent's view of the shared daily chat budget. Safe to call from several threads."""

    def __init__(self, agent: str, folder: str | os.PathLike | None = None,
                 now: Callable[[], datetime] | None = None) -> None:
        if not isinstance(agent, str) or not agent.strip():
            raise ValueError("agent must be a non-empty name")
        self.agent = agent.strip()
        self.folder = Path(folder) if folder is not None else budget_folder()
        self.path = self.folder / "chat_budget.json"
        self.lock_path = self.folder / "chat_budget.lock"
        self.settings_path = self.folder / "chat_budget_settings.json"
        self._now = now if now is not None else datetime.now
        # Spending that could not be written yet (lock busy, disk refused): counted here until it can be.
        self._pending: list[tuple[str, float, int, bool]] = []
        self._mutex = threading.RLock()

    # ------------------------------------------------------------------ reading

    def _day(self) -> str:
        return self._now().strftime("%Y-%m-%d")

    def cap_usd(self) -> float:
        """The cap in force: DAILY_CAP_USD, or the owner's lower number from the settings file."""
        try:
            data = json.loads(self.settings_path.read_text(encoding="utf-8-sig"))
        except FileNotFoundError:
            return DAILY_CAP_USD
        except (OSError, ValueError, RecursionError):
            return DAILY_CAP_USD  # an unreadable settings file never RAISES anything: the constant stands
        wanted = _money(data.get("daily_cap_usd")) if isinstance(data, dict) else None
        return DAILY_CAP_USD if wanted is None else min(DAILY_CAP_USD, wanted)

    def _fresh(self, day: str) -> dict:
        return {"day": day, "spent_usd": 0.0, "peer_usd": 0.0, "by_agent": {}, "damaged": False}

    def _read(self) -> dict | None:
        """Today's state; None when the file exists but cannot be read right now. Never writes."""
        day = self._day()
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return self._fresh(day)
        except UnicodeDecodeError:
            return dict(self._fresh(day), spent_usd=DAILY_CAP_USD, damaged=True)
        except OSError:
            return None
        state = parse_state(raw)
        if state is None:
            return dict(self._fresh(day), spent_usd=DAILY_CAP_USD, damaged=True)
        if state["day"] != day:
            return self._fresh(day)  # a new day starts from zero (a damaged day ends with its day)
        return state

    def _pending_today(self) -> tuple[float, float]:
        day = self._day()
        total = sum(cost for d, cost, _calls, _peer in self._pending if d == day)
        peer = sum(cost for d, cost, _calls, is_peer in self._pending if d == day and is_peer)
        return total, peer

    def snapshot(self) -> dict:
        """For status pages: the day, the cap, what is spent and left, and each agent's share."""
        state = self._read()
        cap = self.cap_usd()
        if state is None:
            return {"day": self._day(), "cap_usd": cap, "spent_usd": cap, "left_usd": 0.0, "peer_usd": 0.0,
                    "peer_cap_usd": cap * PEER_SHARE, "by_agent": {}, "damaged": False, "unreadable": True}
        pending, pending_peer = self._pending_today()
        spent = state["spent_usd"] + pending
        return {"day": state["day"], "cap_usd": cap, "spent_usd": spent, "left_usd": max(0.0, cap - spent),
                "peer_usd": state["peer_usd"] + pending_peer, "peer_cap_usd": cap * PEER_SHARE,
                "by_agent": state["by_agent"], "damaged": state["damaged"], "unreadable": False}

    def allow(self, kind: str = "owner") -> bool:
        """May this agent make one more chat-model call now? `kind` is "owner" or "peer"."""
        if kind not in KINDS:
            raise ValueError(f"kind must be one of {KINDS}, got {kind!r}")
        view = self.snapshot()
        if view["unreadable"] or view["damaged"] or view["cap_usd"] <= 0:
            return False
        if view["spent_usd"] >= view["cap_usd"]:
            return False
        return kind == "owner" or view["peer_usd"] < view["peer_cap_usd"]

    def allow_peer(self) -> bool:
        return self.allow("peer")

    # ------------------------------------------------------------------ writing

    def add(self, cost_usd: float, kind: str = "owner", calls: int = 1) -> bool:
        """Count `cost_usd` dollars (and `calls` model calls) against today. True when it reached the file.

        Never raises for a busy or unwritable file: the amount is kept in memory, still counts in
        allow(), and is written with the next add().
        """
        cost = _money(cost_usd)
        if cost is None:
            raise ValueError("cost_usd must be a finite number of zero or more")
        if kind not in KINDS:
            raise ValueError(f"kind must be one of {KINDS}, got {kind!r}")
        if isinstance(calls, bool) or not isinstance(calls, int) or calls < 0:
            raise ValueError("calls must be a whole number of zero or more")
        with self._mutex:
            self._pending.append((self._day(), cost, calls, kind == "peer"))
            return self._flush()

    def flush(self) -> bool:
        """Write what is waiting in memory. True when nothing is left waiting."""
        with self._mutex:
            return self._flush()

    def _flush(self) -> bool:
        if not self._pending:
            return True
        try:
            with _file_lock(self.lock_path):
                state = self._read()
                if state is None:
                    return False
                if state["damaged"] and not self.path.with_name(self.path.name + ".bad").exists():
                    with contextlib.suppress(OSError):
                        os.replace(self.path, self.path.with_name(self.path.name + ".bad"))
                waiting, self._pending = self._pending, []
                for day, cost, calls, is_peer in waiting:
                    if day != state["day"]:
                        continue  # yesterday's leftovers do not count against today
                    state["spent_usd"] += cost
                    if is_peer:
                        state["peer_usd"] += cost
                    entry = state["by_agent"].setdefault(self.agent, {"usd": 0.0, "calls": 0})
                    entry["usd"] += cost
                    entry["calls"] += calls
                try:
                    self._write(state)
                except OSError:
                    self._pending = waiting + self._pending
                    return False
        except BudgetBusy:
            return False
        return True

    def _write(self, state: dict) -> None:
        payload = dict(state, revision=REVISION, updated=self._now().isoformat(timespec="seconds"))
        tmp = self.path.with_name(f"{self.path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(payload, sort_keys=True, indent=1), encoding="utf-8")
        for attempt in range(5):
            try:
                os.replace(tmp, self.path)
                return
            except PermissionError:  # a reader has the file open for an instant (Windows)
                if attempt == 4:
                    with contextlib.suppress(OSError):
                        tmp.unlink()
                    raise
                time.sleep(LOCK_WAIT_SECONDS)
