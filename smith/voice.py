"""Smith's voice in the rooms: Claude, through the Anthropic API, with Smith's OWN key and two spending caps.

  1. Smith's own cap, [rooms] daily_cap_usd in config.toml (0.30 dollars a day unless you change it).
  2. The fleet's shared chat budget (fleet_budget.py, 2 dollars a day for every agent together), so Smith can
     never talk the others out of theirs. Smith's talk with other agents counts as "peer" talk there.
Put a monthly limit on the key itself too (console.anthropic.com > Limits): that one Anthropic enforces.

Raw HTTP with the standard library (Smith has no add-ons to install). The key comes from Windows Credential
Manager (smith.keystore) and is never written to a file or a log.
"""

from __future__ import annotations

import json
import logging
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from smith import util

log = logging.getLogger("smith.voice")

API = "https://api.anthropic.com/v1"
API_VERSION = "2026-10-21"
TIMEOUT_S = 90
DEFAULT_MODEL = "claude-opus-5-5"
# dollars per million tokens (input, output)
PRICES = {
    "claude-opus-5-5": (4.0, 20.0),
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-haiku-5-5": (0.10, 0.50),
}
EFFORTS = ("low", "medium", "high")


def price(model: str) -> tuple[float, float]:
    return PRICES.get(model, PRICES[DEFAULT_MODEL])     # an unknown model is counted at the dearest price


def cost_usd(model: str, usage: dict) -> float:
    pin, pout = price(model)
    def n(key):
        value = usage.get(key) if isinstance(usage, dict) else 0
        return value if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0 else 0
    tokens_in = n("input_tokens") + n("cache_creation_input_tokens") * 1.25 + n("cache_read_input_tokens") * 0.1
    return round(tokens_in * pin / 1e6 + n("output_tokens") * pout / 1e6, 6)


def check_key(key: str, urlopen=None) -> tuple[bool, str]:
    """Ask Anthropic whether the key works (lists the models; costs nothing). Never shows the key."""
    req = urllib.request.Request(API + "/models?limit=5", method="GET")
    req.add_header("x-api-key", (key or "").strip())
    req.add_header("anthropic-version", API_VERSION)
    try:
        with (urlopen or urllib.request.urlopen)(req, timeout=20) as resp:
            resp.read()
        return True, "Anthropic accepted the key"
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            return False, f"Anthropic rejected the key (HTTP {exc.code}): check you copied all of it"
        return False, f"Anthropic answered HTTP {exc.code}; try again in a minute"
    except Exception as exc:
        return False, f"Anthropic could not be reached ({type(exc).__name__})"


class Voice:
    """ask() returns Claude's text, or None (no key, a cap reached, an error, a refusal). Never raises."""

    def __init__(self, key: str | None, store, rooms_cfg: dict, budget=None, urlopen=None, clock=time.time):
        self._key = (key or "").strip()
        self.store = store
        self.model = str(rooms_cfg.get("model") or DEFAULT_MODEL)
        effort = str(rooms_cfg.get("effort") or "low").lower()
        self.effort = effort if effort in EFFORTS else "low"
        self.max_tokens = int(rooms_cfg.get("max_tokens", 2000))
        try:
            self.daily_cap = max(0.0, float(rooms_cfg.get("daily_cap_usd", 0.30)))
        except (TypeError, ValueError):
            self.daily_cap = 0.0                        # unreadable cap: no talk (fail closed)
        self.budget = budget
        self._urlopen = urlopen or urllib.request.urlopen
        self.clock = clock
        self.last_problem = ""
        self._lock = threading.Lock()      # the meeting room asks from its own thread

    @property
    def ready(self) -> bool:
        return bool(self._key)

    # ---------------------------------------------------------------- Smith's own cap
    def _spend(self) -> dict:
        data = util.read_json(self.store.path("data", "voice_spend.json"))
        today = util.local_day(self.clock())
        if not isinstance(data, dict) or data.get("day") != today:
            return {"day": today, "usd": 0.0, "calls": 0}
        usd = data.get("usd")
        if not isinstance(usd, (int, float)) or isinstance(usd, bool) or usd < 0:
            return {"day": today, "usd": self.daily_cap, "calls": 0}   # damaged file: the day counts as spent
        return {"day": today, "usd": float(usd), "calls": int(data.get("calls") or 0)}

    def spent_today(self) -> float:
        return self._spend()["usd"]

    def allowed(self, kind: str = "owner") -> tuple[bool, str]:
        if not self.ready:
            return False, "no Anthropic key"
        if self.spent_today() >= self.daily_cap:
            return False, "Smith's own daily cap is reached"
        if self.budget is None:
            return False, "the fleet's shared chat budget is not available (fail closed)"
        try:
            if not self.budget.allow(kind):
                return False, "the fleet's shared chat budget is used up for today"
        except Exception as exc:
            return False, f"the fleet chat budget could not be read ({type(exc).__name__})"
        return True, ""

    def _count(self, usd: float, kind: str) -> None:
        with self._lock:
            self._count_locked(usd, kind)

    def _count_locked(self, usd: float, kind: str) -> None:
        spend = self._spend()
        spend["usd"] = round(spend["usd"] + usd, 6)
        spend["calls"] += 1
        try:
            self.store.write_json(spend, "data", "voice_spend.json")
        except OSError as exc:
            log.warning("Smith's spending could not be saved (%s).", type(exc).__name__)
        if self.budget is not None:
            try:
                self.budget.add(usd, kind=kind)
            except Exception as exc:
                log.warning("The fleet chat budget could not be updated (%s).", type(exc).__name__)

    # ---------------------------------------------------------------- one question
    def ask(self, system: str, user: str, kind: str = "owner") -> str | None:
        ok, why = self.allowed(kind)
        if not ok:
            self.last_problem = why
            return None
        body = {
            "model": self.model,
            "max_tokens": self.max_tokens,
            "system": system,
            "messages": [{"role": "user", "content": user}],
            "output_config": {"effort": self.effort},
        }
        req = urllib.request.Request(API + "/messages", data=json.dumps(body).encode("utf-8"), method="POST")
        req.add_header("x-api-key", self._key)
        req.add_header("anthropic-version", API_VERSION)
        req.add_header("content-type", "application/json")
        try:
            with self._urlopen(req, timeout=TIMEOUT_S) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            self.last_problem = f"Anthropic answered HTTP {exc.code}"
            if exc.code in (401, 403):
                self.last_problem += " (the key was rejected: run setup_rooms_smith.bat again)"
            log.warning("Claude call failed: %s.", self.last_problem)
            return None
        except Exception as exc:
            self.last_problem = f"Anthropic could not be reached ({type(exc).__name__})"
            log.warning("Claude call failed: %s.", self.last_problem)
            return None
        if not isinstance(data, dict):
            self.last_problem = "Anthropic's answer could not be read"
            return None
        self._count(cost_usd(self.model, data.get("usage") or {}), kind)
        if data.get("stop_reason") == "refusal":
            self.last_problem = "Claude declined to answer that"
            log.info("Claude declined a room message (stop_reason refusal).")
            return None
        text = "".join(block.get("text", "") for block in data.get("content") or []
                       if isinstance(block, dict) and block.get("type") == "text").strip()
        if not text:
            self.last_problem = "Claude's answer was empty"
            return None
        return text


def make_budget(fleet_folder: Path, agent: str = "Smith"):
    """The fleet's shared chat budget (fleet\\chat_budget.json), or None if the module cannot load."""
    try:
        from smith.shared.fleet_budget import FleetBudget
        return FleetBudget(agent, folder=Path(fleet_folder) / "fleet")
    except Exception as exc:  # pragma: no cover
        log.error("The fleet chat budget could not be loaded (%s): Smith will not talk.", exc)
        return None
