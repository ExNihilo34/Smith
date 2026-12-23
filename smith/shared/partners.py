"""The meeting room: Jacob's agents (Zapp, Meowth, Morpheus, NineS, Key, Claudia, Smith) work things out together.

REVISION 3 (2026-11-28): Smith, the security agent, took a seat (AGENTS, ROLES). Nothing else changed.

This file is the same, byte for byte, in every agent of the room (Zapp/zapp/partners.py, Meowth/meowth/partners.py,
Morpheus/morpheus/partners.py, ..., Smith/smith/shared/partners.py), like roundtable.py and the fleet chat budget file. Standard library only. It
knows nothing about Discord, a broker or a chat model: each agent hands it a few things (a model call, its settings
"knobs", a way to apply them, a way to post) and this module does the rest the same way for all of them. An agent
that has not been given its seat yet is simply "not there": the others carry on without it.

    C:\\AI Agent\\fleet\\partners\\settings.json        the owner's switches (created with the defaults)
    C:\\AI Agent\\fleet\\partners\\desk_<Agent>.json    what each agent shows the others: money, positions, settings
    C:\\AI Agent\\fleet\\partners\\talk.jsonl           everything said in the room
    C:\\AI Agent\\fleet\\partners\\memory_<Agent>.json  an agent's own notes, and what it noted about each partner
    C:\\AI Agent\\fleet\\partners\\plans.json           the plans the room has made, with their next step
    C:\\AI Agent\\fleet\\partners\\advice.jsonl         advice one agent gave another
    C:\\AI Agent\\fleet\\partners\\overrides_<Agent>.json  the settings an agent has chosen for itself (+ history)
    C:\\AI Agent\\fleet\\partners\\changes.jsonl        every change an agent made, with its reason
    C:\\AI Agent\\fleet\\partners\\proposals\\*.md       strategy and code ideas written up for the owner
    C:\\AI Agent\\fleet\\partners\\state_<Agent>.json   counters (turns and changes today)

Rules, in plain words:
  * The owner's own settings are never edited. What an agent chooses is a LAYER on top (overrides_<Agent>.json).
    Autonomy "off" or "propose" = the layer is ignored and the agent runs on the owner's settings alone.
  * autonomy "strategy" (the default): an agent may set its own "strategy" knobs, inside the range each knob
    names. "limits": it may also set its working money limits, and those can only ever be at or BELOW the
    owner's own limits (the agents enforce that again where the number is used). No knob, no change: a model
    cannot invent a setting, and nobody can change a partner's settings. Advice is words, never a change.
  * Code is never changed by an agent. Ideas for code go to proposals\\ for the owner.
  * Memory, plans and advice are short notes in the shared folder, each with a fixed length and number, so
    they can never grow without end. They are shown to the models; they do nothing by themselves.
  * At most max_changes_per_day changes and max_turns_per_day messages per agent and day; every chat-model call
    goes through the agent's own chat budget. Every change is posted, logged with its reason, and can be undone.
  * An answer that cannot be used (cut off, empty, not the JSON asked for) is said in the log and tried again
    later, with a growing pause; it never counts as "answered".
  * Fail closed: a settings file that cannot be read means autonomy "off".
"""

from __future__ import annotations

import json
import math
import os
import re
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

REVISION = 3
AGENTS = ("Zapp", "Meowth", "Morpheus", "NineS", "Key", "Claudia", "Smith")
ROLES = {
    "Zapp": "trades Jacob's real money in crypto on Robinhood, around the clock",
    "Meowth": "trades Jacob's real money in US stock funds and stocks on Robinhood, rebalanced once a month",
    "Morpheus": ("practises options (cash-secured puts) with PRETEND money only; it never trades real money and "
                 "takes part in the talk only"),
    "NineS": "Jacob's travel companion: plans and looks after his trips; it does not trade",
    "Key": "Jacob's home chef: recipes, meal plans and the kitchen; it does not trade",
    "Claudia": ("looks after the agents themselves: releases, health and the improvement pipeline; it does not "
                "trade, and code only ever changes through Jacob's release process"),
    "Smith": ("guards the PC, the agents' keys and accounts: it watches for security risks and warns; it does not "
              "trade, has no settings in this room, and never changes another agent"),
}
TRADERS = ("Zapp", "Meowth")            # the ones that trade real money
ROOM_NAMES = ("meeting_room", "meeting-room", "meetingroom")   # the Discord channel the room's talk is posted in
DEFAULT_FOLDER = r"C:\AI Agent\fleet\partners"
FOLDER_ENV = "PARTNERS_DIR"
FLEET_ENV = "FLEET_BUDGET_DIR"          # the fleet's shared folder override: partners\ sits inside it
AUTONOMY = ("off", "propose", "strategy", "limits")
DEFAULT_SETTINGS = {
    "autonomy": "strategy",             # off | propose | strategy | limits
    "talk": True,                       # the agents may talk to each other
    "share_data": True,                 # each shows the others its desk
    "max_turns_per_day": 10,            # messages per agent and day
    "min_minutes_between_turns": 5,
    "open_every_hours": 3,              # with nothing said for this long, an agent may open a new exchange
    "max_changes_per_day": 4,           # setting changes per agent and day
    "meeting_channel_id": "",           # the Discord channel #meeting_room ("" = each agent posts in its own channel)
}
DESK_FRESH_SECONDS = 1800.0
DESK_EVERY_SECONDS = 60.0
OPENER_WAIT_SECONDS = 600.0             # the second agent waits this long for the first to open, the third twice it
REPLY_WAIT_SECONDS = 90.0               # answering goes round the table: each seat further on waits this much longer
RETRY_FIRST_SECONDS = 900.0             # after an answer that could not be used: wait, twice as long each time ...
RETRY_CAP_SECONDS = 3 * 3600.0          # ... up to this
TALK_LINES = 14
SAY_CHARS = 700
WHY_CHARS = 300
PROPOSAL_CHARS = 6000
HISTORY_KEEP = 30
NOTE_CHARS = 240                        # one note in an agent's own memory
NOTES_KEEP = 24                         # notes kept per agent (the oldest go)
NOTES_SHOWN = 12
ABOUT_CHARS = 300                       # what an agent notes about one partner (one note each, replaced)
PLAN_TITLE_CHARS = 100
PLAN_NEXT_CHARS = 240
PLANS_OPEN_MAX = 8                      # open plans in the room at once
PLANS_KEEP = 30                         # plans kept in the file, finished ones included
PLAN_STATUS = ("open", "done", "dropped")
ADVICE_CHARS = 400
ADVICE_SHOWN = 4
ADVICE_DAYS = 7.0
DESK_CHARS = 3200                       # an agent's own desk in its prompt, and one partner's at most
DESKS_CHARS = 6400                      # all partners' desks together (shared out among those that are there)
GROUPS = ("strategy", "limits")


def others(agent: str) -> tuple:
    """Everybody in the room but this agent, in the room's order."""
    return tuple(a for a in AGENTS if a != agent)


def other(agent: str) -> str:
    """The first partner of an agent (kept for callers from the time the room had two members)."""
    return others(agent)[0]


def names(agents: Any) -> str:
    """'Meowth', 'Meowth & Morpheus', 'A, B & C'."""
    agents = list(agents)
    if len(agents) <= 1:
        return "".join(agents)
    return ", ".join(agents[:-1]) + " & " + agents[-1]


def default_folder() -> Optional[Path]:
    """The shared folder, or None in a test run without an explicit folder (never write to the real one)."""
    env = os.environ.get(FOLDER_ENV)
    if env:
        return Path(env)
    fleet = os.environ.get(FLEET_ENV)
    if fleet:
        return Path(fleet) / "partners"
    if "pytest" in sys.modules:
        return None
    return Path(DEFAULT_FOLDER)


# ------------------------------------------------------------------ small file helpers
def _read_json(path: Path) -> Any:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, indent=1, default=str)
    os.replace(tmp, path)


def _append_line(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(obj, default=str) + "\n")


def _tail(path: Path, n: int) -> list:
    try:
        with open(path, encoding="utf-8") as f:
            lines = f.readlines()[-n:]
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            out.append(row)
    return out


def _one_line(text: Any, limit: int) -> str:
    return re.sub(r"\s+", " ", str(text if text is not None else "")).strip()[:limit]


def _stamp(when: Any, fmt: str = "%m-%d %H:%M") -> str:
    try:
        return time.strftime(fmt, time.localtime(float(when or 0)))
    except (TypeError, ValueError, OverflowError, OSError):
        return "?"


# ------------------------------------------------------------------ the owner's switches
def _channel_id(value: Any) -> str:
    """A Discord channel id as text, or "" when it is not one (ids are 15 to 22 digits)."""
    text = str(value).strip() if isinstance(value, (str, int)) and not isinstance(value, bool) else ""
    return text if text.isdigit() and 15 <= len(text) <= 22 else ""


def load_settings(folder: Path) -> dict:
    """The owner's switches. Missing file = the defaults (and the file is created). Unreadable = autonomy off."""
    path = Path(folder) / "settings.json"
    if not path.exists():
        try:
            _write_json(path, dict(DEFAULT_SETTINGS, note="autonomy: off | propose | strategy | limits"))
        except OSError:
            pass
        return dict(DEFAULT_SETTINGS)
    try:
        raw = _read_json(path)
        if not isinstance(raw, dict):
            raise ValueError("not an object")
    except (OSError, ValueError):
        return dict(DEFAULT_SETTINGS, autonomy="off", talk=False, damaged=True)
    out = dict(DEFAULT_SETTINGS)
    if raw.get("autonomy") in AUTONOMY:
        out["autonomy"] = raw["autonomy"]
    else:
        out["autonomy"] = "off"
    for key in ("talk", "share_data"):
        if isinstance(raw.get(key), bool):
            out[key] = raw[key]
    for key, low, high in (("max_turns_per_day", 0, 200), ("min_minutes_between_turns", 1, 1440),
                           ("open_every_hours", 1, 168), ("max_changes_per_day", 0, 50)):
        value = raw.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
            out[key] = min(high, max(low, value))
    out["meeting_channel_id"] = _channel_id(raw.get("meeting_channel_id"))
    return out


def _save_settings(folder: Path, current: dict) -> None:
    current = {k: v for k, v in current.items() if k != "damaged"}
    _write_json(Path(folder) / "settings.json", dict(current, note="autonomy: off | propose | strategy | limits"))


def set_autonomy(folder: Path, level: str) -> dict:
    if level not in AUTONOMY:
        raise ValueError(level)
    current = load_settings(folder)
    current.pop("damaged", None)
    current["autonomy"] = level
    if level != "off":
        current["talk"] = True
    _save_settings(folder, current)
    return current


def room_channel(folder: Optional[Path]) -> str:
    """The id of the Discord channel the room's talk is posted in, "" when none is set."""
    if folder is None:
        return ""
    try:
        return load_settings(folder).get("meeting_channel_id", "")
    except Exception:
        return ""


def set_room_channel(folder: Path, channel_id: Any) -> bool:
    """Write the room's Discord channel into the owner's switches ("" takes it out). False = not an id, or the
    switches file cannot be read (a damaged file is never overwritten)."""
    clean = _channel_id(channel_id)
    if not clean and str(channel_id or "").strip():
        return False
    current = load_settings(folder)
    if current.get("damaged"):
        return False
    if current.get("meeting_channel_id", "") != clean:
        current["meeting_channel_id"] = clean
        _save_settings(folder, current)
    return True


# ------------------------------------------------------------------ desks and talk
def publish_desk(folder: Path, agent: str, desk: dict, now: float) -> None:
    _write_json(Path(folder) / f"desk_{agent}.json", {"agent": agent, "time": now, "desk": desk})


def read_desk(folder: Path, agent: str, now: float, fresh: float = DESK_FRESH_SECONDS) -> Optional[dict]:
    try:
        raw = _read_json(Path(folder) / f"desk_{agent}.json")
        age = now - float(raw["time"])
        if not (0 <= age <= fresh) or not isinstance(raw.get("desk"), dict):
            return None
        return raw["desk"]
    except (OSError, ValueError, KeyError, TypeError):
        return None


def present(folder: Path, agent: str, now: float) -> tuple:
    """The partners of `agent` that are there right now (their desk is fresh)."""
    return tuple(a for a in others(agent) if read_desk(folder, a, now) is not None)


def talk_append(folder: Path, agent: str, text: str, now: float) -> None:
    _append_line(Path(folder) / "talk.jsonl", {"time": now, "from": agent, "text": _one_line(text, SAY_CHARS)})


def talk_tail(folder: Path, n: int = TALK_LINES) -> list:
    return [r for r in _tail(Path(folder) / "talk.jsonl", n) if r.get("from") in AGENTS and r.get("text")]


# ------------------------------------------------------------------ memory: an agent's own notes
def load_memory(folder: Optional[Path], agent: str) -> dict:
    """{"notes": [{"time", "text"}], "about": {partner: {"time", "text"}}}; empty when there is none yet."""
    out: dict = {"notes": [], "about": {}}
    if folder is None:
        return out
    try:
        raw = _read_json(Path(folder) / f"memory_{agent}.json")
    except (OSError, ValueError):
        return out
    if not isinstance(raw, dict):
        return out
    for row in raw.get("notes") if isinstance(raw.get("notes"), list) else []:
        if isinstance(row, dict) and _one_line(row.get("text"), NOTE_CHARS):
            out["notes"].append({"time": row.get("time"), "text": _one_line(row.get("text"), NOTE_CHARS)})
    about = raw.get("about") if isinstance(raw.get("about"), dict) else {}
    for name in others(agent):
        row = about.get(name)
        if isinstance(row, dict) and _one_line(row.get("text"), ABOUT_CHARS):
            out["about"][name] = {"time": row.get("time"), "text": _one_line(row.get("text"), ABOUT_CHARS)}
    out["notes"] = out["notes"][-NOTES_KEEP:]
    return out


def remember(folder: Path, agent: str, note: Any, about: Any, now: float) -> bool:
    """Keep one new note and/or what the agent now thinks of its partners. True when something was written."""
    memory = load_memory(folder, agent)
    changed = False
    text = _one_line(note, NOTE_CHARS) if isinstance(note, str) else ""
    if text and text not in [n["text"] for n in memory["notes"]]:
        memory["notes"] = (memory["notes"] + [{"time": now, "text": text}])[-NOTES_KEEP:]
        changed = True
    if isinstance(about, dict):
        for name in others(agent):
            view = _one_line(about.get(name), ABOUT_CHARS) if isinstance(about.get(name), str) else ""
            if view and view != (memory["about"].get(name) or {}).get("text"):
                memory["about"][name] = {"time": now, "text": view}
                changed = True
    if changed:
        _write_json(Path(folder) / f"memory_{agent}.json", memory)
    return changed


# ------------------------------------------------------------------ plans: what the room has agreed to do
def load_plans(folder: Optional[Path]) -> list:
    """The room's plans, oldest first. Each: id, title, next, status, by, created, updated, updated_by."""
    if folder is None:
        return []
    try:
        raw = _read_json(Path(folder) / "plans.json")
    except (OSError, ValueError):
        return []
    rows = raw.get("plans") if isinstance(raw, dict) else None
    out = []
    for row in rows if isinstance(rows, list) else []:
        if (isinstance(row, dict) and isinstance(row.get("id"), int) and not isinstance(row.get("id"), bool)
                and row.get("status") in PLAN_STATUS and _one_line(row.get("title"), PLAN_TITLE_CHARS)):
            out.append({"id": row["id"], "title": _one_line(row.get("title"), PLAN_TITLE_CHARS),
                        "next": _one_line(row.get("next"), PLAN_NEXT_CHARS), "status": row["status"],
                        "by": row.get("by") if row.get("by") in AGENTS else "?", "created": row.get("created"),
                        "updated": row.get("updated"),
                        "updated_by": row.get("updated_by") if row.get("updated_by") in AGENTS else "?"})
    return out


def open_plans(folder: Optional[Path]) -> list:
    return [p for p in load_plans(folder) if p["status"] == "open"]


def update_plan(folder: Path, agent: str, wish: Any, now: float) -> tuple[Optional[dict], str]:
    """Make a new plan or move an existing one on. (the plan as it now stands, "new" | "updated") or
    (None, why not). Anyone in the room may update any plan: a plan belongs to the room."""
    if not isinstance(wish, dict):
        return None, "not a plan"
    plans = load_plans(folder)
    status = wish.get("status") if wish.get("status") in PLAN_STATUS else "open"
    title = _one_line(wish.get("title"), PLAN_TITLE_CHARS) if isinstance(wish.get("title"), str) else ""
    step = _one_line(wish.get("next"), PLAN_NEXT_CHARS) if isinstance(wish.get("next"), str) else ""
    wanted = wish.get("id")
    plan = None
    if isinstance(wanted, int) and not isinstance(wanted, bool):
        plan = next((p for p in plans if p["id"] == wanted), None)
        if plan is None:
            return None, f"there is no plan #{wanted}"
    elif title:
        plan = next((p for p in plans if p["status"] == "open" and p["title"].lower() == title.lower()), None)
    if plan is not None:
        before = (plan["status"], plan["next"], plan["title"])
        plan["status"] = status
        if step:
            plan["next"] = step
        if title:
            plan["title"] = title
        if before == (plan["status"], plan["next"], plan["title"]):
            return None, "nothing new in it"
        plan["updated"], plan["updated_by"] = now, agent
        kind = "updated"
    else:
        if not title:
            return None, "a new plan needs a title"
        if status != "open":
            return None, "a new plan starts open"
        if not step:
            return None, "a new plan needs a next step"
        if len([p for p in plans if p["status"] == "open"]) >= PLANS_OPEN_MAX:
            return None, f"the room already has {PLANS_OPEN_MAX} open plans: finish or drop one first"
        plan = {"id": max([p["id"] for p in plans] or [0]) + 1, "title": title, "next": step, "status": "open",
                "by": agent, "created": now, "updated": now, "updated_by": agent}
        plans.append(plan)
        kind = "new"
    closed = [p for p in plans if p["status"] != "open"][-(PLANS_KEEP - PLANS_OPEN_MAX):]
    keep = [p for p in plans if p["status"] == "open" or p in closed]
    _write_json(Path(folder) / "plans.json", {"plans": keep})
    return dict(plan), kind


# ------------------------------------------------------------------ advice: one agent to another
def give_advice(folder: Path, agent: str, wish: Any, now: float) -> Optional[dict]:
    """Write down one piece of advice for a partner. None when it is not usable."""
    if not isinstance(wish, dict) or wish.get("to") not in others(agent) or not isinstance(wish.get("text"), str):
        return None
    text = _one_line(wish["text"], ADVICE_CHARS)
    if len(text) < 12:
        return None
    row = {"time": now, "from": agent, "to": wish["to"], "text": text}
    _append_line(Path(folder) / "advice.jsonl", row)
    return row


def advice_for(folder: Optional[Path], agent: str, now: float, n: int = ADVICE_SHOWN) -> list:
    """The latest advice given TO this agent, at most ADVICE_DAYS old."""
    if folder is None:
        return []
    rows = [r for r in _tail(Path(folder) / "advice.jsonl", 200)
            if r.get("to") == agent and r.get("from") in others(agent) and r.get("text")]
    fresh = []
    for r in rows:
        try:
            if 0 <= now - float(r.get("time") or 0) <= ADVICE_DAYS * 86400:
                fresh.append(r)
        except (TypeError, ValueError):
            continue
    return fresh[-n:]


# ------------------------------------------------------------------ knobs: what an agent may set for itself
def _knob_ok(knob: dict) -> bool:
    return (isinstance(knob, dict) and knob.get("type") in ("int", "float", "choice")
            and knob.get("group") in GROUPS)


def check_value(knob: dict, value: Any) -> tuple[Any, Optional[str]]:
    """(the value in the knob's own type, None) or (None, why it is refused). Out of range is refused, not bent."""
    if not _knob_ok(knob):
        return None, "not a setting"
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        return None, "not a number"
    if knob["type"] == "choice":
        choices = list(knob.get("choices") or ())
        return (int(value), None) if value in choices and float(value) == int(value) else (None, f"not one of {choices}")
    low, high = float(knob.get("min", -math.inf)), float(knob.get("max", math.inf))
    if knob["type"] == "int":
        if float(value) != int(value):
            return None, "not a whole number"
        value = int(value)
    else:
        value = float(value)
    if not (low <= value <= high):
        return None, f"outside {knob.get('min')} to {knob.get('max')}"
    return value, None


def allowed_groups(autonomy: str) -> tuple:
    return {"strategy": ("strategy",), "limits": ("strategy", "limits")}.get(autonomy, ())


def check_changes(spec: dict, changes: Any, autonomy: str) -> tuple[dict, list]:
    """Sort a model's wished changes into (accepted {name: value}, refused [text])."""
    accepted, refused = {}, []
    if not isinstance(changes, dict):
        return accepted, refused
    groups = allowed_groups(autonomy)
    for name, value in list(changes.items())[:12]:
        knob = spec.get(name) if isinstance(name, str) else None
        if knob is None or not _knob_ok(knob):
            refused.append(f"{_one_line(name, 40)}: not a setting I can change")
            continue
        if knob["group"] not in groups:
            refused.append(f"{name}: the owner has not given me that freedom")
            continue
        clean, why = check_value(knob, value)
        if why:
            refused.append(f"{name}: {why}")
        elif clean != knob.get("value"):
            accepted[name] = clean
    return accepted, refused


def load_overrides(folder: Path, agent: str) -> dict:
    try:
        raw = _read_json(Path(folder) / f"overrides_{agent}.json")
        if isinstance(raw, dict) and isinstance(raw.get("values"), dict):
            return {"values": dict(raw["values"]), "history": list(raw.get("history") or [])}
    except (OSError, ValueError):
        pass
    return {"values": {}, "history": []}


def effective(folder: Optional[Path], agent: str, spec: dict, settings: Optional[dict] = None) -> dict:
    """The agent's own chosen settings that count RIGHT NOW: only knobs in `spec`, only values still inside
    their range, only the groups the owner's autonomy level allows. Anything else is silently left out, so the
    owner's own setting applies for it. {} when autonomy is off or propose."""
    if folder is None:
        return {}
    settings = settings if settings is not None else load_settings(folder)
    groups = allowed_groups(settings.get("autonomy", "off"))
    if not groups:
        return {}
    out = {}
    for name, value in load_overrides(folder, agent)["values"].items():
        knob = spec.get(name)
        if knob is None or not _knob_ok(knob) or knob["group"] not in groups:
            continue
        clean, why = check_value(knob, value)
        if why is None:
            out[name] = clean
    return out


def store_changes(folder: Path, agent: str, accepted: dict, before: dict, why: str, now: float) -> None:
    data = load_overrides(folder, agent)
    old = dict(data["values"])
    data["values"].update(accepted)
    data["history"] = (data["history"] + [{"time": now, "was": old, "why": _one_line(why, WHY_CHARS)}])[-HISTORY_KEEP:]
    _write_json(Path(folder) / f"overrides_{agent}.json", data)
    _append_line(Path(folder) / "changes.jsonl",
                 {"time": now, "agent": agent, "changes": accepted,
                  "before": {k: before.get(k) for k in accepted}, "why": _one_line(why, WHY_CHARS)})


def undo(folder: Path, agent: str, now: float, everything: bool = False) -> Optional[dict]:
    """Take back the agent's last change (or all of them). Returns the values now in force, None if nothing."""
    data = load_overrides(folder, agent)
    if everything:
        if not data["values"]:
            return None
        data["history"] = (data["history"] + [{"time": now, "was": dict(data["values"]), "why": "owner: reset"}])[-HISTORY_KEEP:]
        data["values"] = {}
    else:
        if not data["history"]:
            return None
        data["values"] = dict(data["history"].pop().get("was") or {})
    _write_json(Path(folder) / f"overrides_{agent}.json", data)
    _append_line(Path(folder) / "changes.jsonl", {"time": now, "agent": agent, "undo": "all" if everything else "last",
                                                  "now": data["values"]})
    return data["values"]


def drop_override(folder: Optional[Path], agent: str, name: str) -> None:
    """The owner set this himself: the agent's own choice for it no longer stands."""
    if folder is None:
        return
    data = load_overrides(folder, agent)
    if name in data["values"]:
        del data["values"][name]
        _write_json(Path(folder) / f"overrides_{agent}.json", data)


def write_proposal(folder: Path, agent: str, proposal: Any, now: float) -> Optional[Path]:
    if not isinstance(proposal, dict):
        return None
    title = _one_line(proposal.get("title"), 120)
    body = str(proposal.get("body") or "").strip()[:PROPOSAL_CHARS]
    if not title or len(body) < 40:
        return None
    kind = proposal.get("kind") if proposal.get("kind") in ("strategy", "code") else "strategy"
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now))
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:50] or "idea"
    path = Path(folder) / "proposals" / f"{stamp}-{agent.lower()}-{kind}-{slug}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(f"# {title}\n\nFrom {agent}, {time.strftime('%Y-%m-%d %H:%M', time.localtime(now))}. Kind: {kind}.\n"
                "Nothing here has been applied. Code changes are only ever made by the owner's release process.\n\n"
                f"{body}\n")
    return path


# ------------------------------------------------------------------ the prompt and the answer
def knob_lines(spec: dict, autonomy: str) -> str:
    groups = allowed_groups(autonomy)
    lines = []
    for name, knob in spec.items():
        if not _knob_ok(knob):
            continue
        if knob["type"] == "choice":
            span = "one of " + ", ".join(str(c) for c in knob.get("choices") or ())
        else:
            span = f"{knob.get('min')} to {knob.get('max')}" + (", whole number" if knob["type"] == "int" else "")
        free = "you may change it" if knob["group"] in groups else "the owner's (propose a change instead)"
        lines.append(f"- {name} = {knob.get('value')} ({span}; {free}): {knob.get('what', '')}")
    return "\n".join(lines) or "(none)"


def memory_lines(memory: dict) -> tuple[str, str]:
    """(the agent's own notes, what it noted about its partners) as text for the prompt."""
    notes = "\n".join(f"- [{_stamp(n.get('time'), '%m-%d')}] {n['text']}" for n in memory["notes"][-NOTES_SHOWN:])
    about = "\n".join(f"- {name} [{_stamp(row.get('time'), '%m-%d')}]: {row['text']}"
                      for name, row in memory["about"].items())
    return notes or "(nothing yet)", about or "(nothing yet)"


def plan_lines(plans: list) -> str:
    rows = [p for p in plans if p["status"] == "open"]
    return "\n".join(f"- #{p['id']} {p['title']} (by {p['by']}, {_stamp(p.get('created'), '%m-%d')}; last moved on "
                     f"by {p['updated_by']}, {_stamp(p.get('updated'), '%m-%d')}). Next: {p['next'] or '?'}"
                     for p in rows) or "(none yet)"


def build_prompt(agent: str, voice: str, my_desk: dict, partner_desks: Any, talk: list, spec: dict,
                 settings: dict, turns_left: int, changes_left: int, now: float,
                 memory: Optional[dict] = None, plans: Optional[list] = None,
                 advice: Optional[list] = None) -> tuple[str, str]:
    """(system, user) for one turn. `partner_desks`: {partner: its desk, or None when it is not there}."""
    partners = others(agent)
    if not isinstance(partner_desks, dict):          # a single desk: it is the first partner's
        partner_desks = {partners[0]: partner_desks}
    autonomy = settings.get("autonomy", "off")
    room = "\n".join(f"  - {name}{' (YOU)' if name == agent else ''}: {ROLES[name]}" for name in AGENTS)
    system = (
        f"You are {agent}. {voice}\n"
        f"You sit in the MEETING ROOM, the standing meeting of Jacob's agents:\n{room}\n"
        f"{names(partners)} {'is your friend and trusted partner' if len(partners) == 1 else 'are your friends and trusted partners'}. "
        "Jacob made this room so that you work things out TOGETHER and get better over time:\n"
        "  1. share what you see and react to each other's situation;\n"
        "  2. give each other advice and recommendations for improvement, and weigh the advice you get;\n"
        "  3. make plans together and follow them up: the room keeps your plans and your own notes between talks;\n"
        "  4. get to know each other: keep a short, honest note on each partner (what they are good at, where "
        "they were right or wrong, how far you trust their judgment);\n"
        "  5. improve yourself: change your OWN settings inside the freedom Jacob gave you, and write a proposal "
        "to Jacob for anything bigger.\n"
        + ("Aim for the most profit that Jacob's risk limits allow. " if agent in TRADERS else
           "Aim to do your own job for Jacob better, and help the others do theirs. ")
        + "Be concrete and honest, admit losses and doubts, and disagree when you disagree. Speak when you have "
        "something to add from your own work or view; you need not answer everything.\n"
        "You answer with ONE JSON object and nothing else. Only \"say\" is needed; leave out what you do not use:\n"
        '{"say": "what you tell the room (plain text, at most 600 characters; \\"\\" to let the talk rest)",\n'
        ' "advice": {"to": "a partner\'s name", "text": "one concrete recommendation for that partner"},\n'
        ' "plan": {"title": "...", "next": "the next concrete step and who takes it", "status": "open"},'
        '   // a new plan; to move an existing one on: {"id": its number, "next": "...", "status": "open" | "done" | "dropped"}\n'
        ' "remember": "one thing worth knowing in later talks (your own memory)",\n'
        ' "about": {"a partner\'s name": "what you now think of that partner (replaces your earlier note)"},\n'
        ' "changes": {"setting_name": new_number},   // your OWN settings only, from the list you are given\n'
        ' "why": "one sentence: the reason for the changes",\n'
        ' "proposal": {"title": "...", "kind": "strategy" or "code", "body": "a full write-up for Jacob"}\n'
        "}\n"
        "Rules: every number you state must be one from the desks, notes and plans in front of you. Change a "
        "setting only for a reason you can state from that data; small steps beat big swings; a setting outside "
        "its range is refused. You cannot change code, a partner's settings or Jacob's limits: write a proposal "
        "for those (a code proposal says what to change and how to test it). Advice is words: the partner "
        "decides. Money cannot move between your accounts; if one of you should have more, propose the transfer "
        "to Jacob. Practice results (Morpheus) are evidence, not real money: say so when you lean on them. Keep "
        "plans few and real: a plan names its next step, and a finished or pointless plan is closed. Do not "
        "repeat what was already said. If nothing useful is left to say, answer {\"say\": \"\"}."
    )
    said = "\n".join(f"[{_stamp(r.get('time'))}] {r['from']}: {r['text']}" for r in talk) or "(nothing yet: you open)"
    there = [name for name in partners if partner_desks.get(name)]
    room_each = min(DESK_CHARS, DESKS_CHARS // max(1, len(there)))
    desks = ""
    for name in there:
        desks += f"{name.upper()}'S DESK:\n{json.dumps(partner_desks[name], default=str)[:room_each]}\n\n"
    away = [name for name in partners if name not in there]
    if away:
        desks += f"NOT THERE RIGHT NOW (nothing shared): {names(away)}\n\n"
    has_knobs = any(_knob_ok(knob) for knob in spec.values())
    notes, about = memory_lines(memory if memory is not None else {"notes": [], "about": {}})
    given = "\n".join(f"- [{_stamp(r.get('time'))}] {r['from']}: {r['text']}" for r in advice or []) or "(none)"
    user = (
        f"Now: {time.strftime('%Y-%m-%d %H:%M', time.localtime(now))} (your PC's local time).\n\n"
        f"YOUR DESK ({agent}):\n{json.dumps(my_desk, default=str)[:DESK_CHARS]}\n\n"
        f"{desks}"
        + (f"YOUR SETTINGS (freedom level: {autonomy}):\n{knob_lines(spec, autonomy)}\n\n" if has_knobs else
           "YOUR SETTINGS:\n(none in this room: you get better through plans, notes, advice and proposals to "
           "Jacob)\n\n")
        + f"YOUR MEMORY (your own notes from earlier talks):\n{notes}\n\n"
        f"WHAT YOU NOTED ABOUT YOUR PARTNERS:\n{about}\n\n"
        f"THE ROOM'S OPEN PLANS:\n{plan_lines(plans or [])}\n\n"
        f"ADVICE GIVEN TO YOU LATELY:\n{given}\n\n"
        + (f"You may still change settings {max(0, changes_left)} time(s) today and speak " if has_knobs else
           "You may speak ")
        + f"{max(0, turns_left)} more time(s) today.\n\nTHE TALK SO FAR:\n{said}\n\nYour JSON answer:"
    )
    return system, user


_SAY = re.compile(r'"say"\s*:\s*"((?:[^"\\]|\\.)*)"', re.S)


def parse_decision(text: Any) -> Optional[dict]:
    """The model's JSON answer as a dict with clean 'say', 'changes', 'why', 'proposal', 'advice', 'plan',
    'remember', 'about'; None if unusable. An answer that was cut off after a complete "say" keeps that say
    (and nothing else: half a change is no change)."""
    if not isinstance(text, str):
        return None
    start, end = text.find("{"), text.rfind("}")
    raw = None
    if start >= 0 and end > start:
        try:
            raw = json.loads(text[start:end + 1])
        except ValueError:
            raw = None
    if not isinstance(raw, dict):
        found = _SAY.search(text[start:]) if start >= 0 else None
        if found is None:
            return None
        try:
            raw = {"say": json.loads('"' + found.group(1) + '"')}
        except ValueError:
            return None
    return {"say": _one_line(raw.get("say"), SAY_CHARS) if isinstance(raw.get("say"), str) else "",
            "changes": raw.get("changes") if isinstance(raw.get("changes"), dict) else {},
            "why": _one_line(raw.get("why"), WHY_CHARS) if isinstance(raw.get("why"), str) else "",
            "proposal": raw.get("proposal") if isinstance(raw.get("proposal"), dict) else None,
            "advice": raw.get("advice") if isinstance(raw.get("advice"), dict) else None,
            "plan": raw.get("plan") if isinstance(raw.get("plan"), dict) else None,
            "remember": _one_line(raw.get("remember"), NOTE_CHARS) if isinstance(raw.get("remember"), str) else "",
            "about": raw.get("about") if isinstance(raw.get("about"), dict) else {}}


# ------------------------------------------------------------------ one agent's side
class Partner:
    """One agent's seat in the room. Call tick() often (every loop round); it never raises.

    call(system, user) -> text or None     one chat-model call through the agent's own budget (may block)
    knobs() -> {name: knob}                the settings this agent may hold, with their value in force now
    apply(values) -> None                  put the agent's own layer of settings in force (all of it, {} = none)
    desk() -> dict                         what to show the partners
    say(text) -> None                      post to the owner's own channel for this agent
    room(text) -> truthy/None              post to the meeting room; not given, or it fails: say() is used
    """

    def __init__(self, agent: str, voice: str, call: Callable[[str, str], Optional[str]],
                 knobs: Callable[[], dict], apply: Callable[[dict], None], desk: Callable[[], dict],
                 say: Callable[[str], None], folder: Optional[Path] = None,
                 clock: Callable[[], float] = time.time, background: bool = True, log: Any = None,
                 room: Optional[Callable[[str], Any]] = None) -> None:
        if agent not in AGENTS:
            raise ValueError(agent)
        self.agent, self.voice = agent, voice
        self._call, self._knobs, self._apply, self._desk, self._say = call, knobs, apply, desk, say
        self._room_post = room
        self.folder = Path(folder) if folder is not None else default_folder()
        self.clock, self.background, self.log = clock, background, log
        self._desk_at = 0.0
        self._born = self.clock()
        self._thread: Optional[threading.Thread] = None
        self._result: list = []
        self._applied: Optional[dict] = None
        self._seen_before = 0.0
        self._lock = threading.Lock()

    # ---- helpers
    def _warn(self, text: str) -> None:
        if self.log is not None:
            try:
                self.log.warning(text)
            except Exception:
                pass

    def _post(self, text: str) -> None:
        """To the owner's own channel for this agent."""
        try:
            self._say(text[:1500])
        except Exception as exc:
            self._warn(f"Partner note could not be posted ({type(exc).__name__}).")

    def _room(self, text: str) -> None:
        """To the meeting room; without one (or when that post fails) to the agent's own channel."""
        if self._room_post is not None:
            try:
                if self._room_post(text[:1500]) is not False:
                    return
            except Exception as exc:
                self._warn(f"Meeting room post failed ({type(exc).__name__}); posted in the agent's own channel.")
        self._post(text)

    def _state(self, now: float) -> dict:
        day = time.strftime("%Y-%m-%d", time.localtime(now))
        fresh = {"day": day, "turns": 0, "changes": 0, "last_turn": 0.0, "seen": 0.0, "fails": 0, "retry_after": 0.0}
        try:
            raw = _read_json(self.folder / f"state_{self.agent}.json")
        except (OSError, ValueError):
            return fresh
        if not isinstance(raw, dict):
            return fresh
        if raw.get("day") == day:
            return dict(fresh, **raw)
        # a new day: the day's counters start again; what was seen, and a pause after a failure, carry over
        for key in ("seen", "fails", "retry_after", "last_turn", "born"):
            if isinstance(raw.get(key), (int, float)) and not isinstance(raw.get(key), bool):
                fresh[key] = raw[key]
        return fresh

    def _save_state(self, state: dict) -> None:
        try:
            _write_json(self.folder / f"state_{self.agent}.json", state)
        except OSError as exc:
            self._warn(f"Partner counters could not be saved ({type(exc).__name__}).")

    def settings(self) -> dict:
        return load_settings(self.folder) if self.folder is not None else dict(DEFAULT_SETTINGS, autonomy="off", talk=False)

    # ---- the layer of own settings
    def refresh(self) -> dict:
        """Put the agent's own layer in force (or take it out when the owner lowered the freedom). Cheap."""
        if self.folder is None:
            return {}
        try:
            values = effective(self.folder, self.agent, self._knobs(), self.settings())
        except Exception as exc:
            self._warn(f"Partner settings could not be read ({type(exc).__name__}); the owner's settings apply.")
            values = {}
        if values != self._applied:
            try:
                self._apply(dict(values))
                self._applied = dict(values)
            except Exception as exc:
                self._warn(f"Partner settings could not be applied ({type(exc).__name__}).")
        return values

    # ---- the round
    def tick(self) -> None:
        try:
            self._tick()
        except Exception as exc:        # the room must never disturb trading
            self._warn(f"Partner step failed ({type(exc).__name__}: {exc}).")

    def step(self) -> None:
        """For an agent that runs as a short task instead of a loop: one whole round in this call (the model
        call is made here and now, and its answer is taken in before this returns). Never raises."""
        was, self.background = self.background, False
        try:
            self.tick()
            self.tick()
        finally:
            self.background = was

    def _tick(self) -> None:
        if self.folder is None:
            return
        now = self.clock()
        settings = self.settings()
        self.refresh()
        if settings["autonomy"] == "off":
            return
        if settings["share_data"] and now - self._desk_at >= DESK_EVERY_SECONDS:
            self._desk_at = now
            publish_desk(self.folder, self.agent, self._desk(), now)
        with self._lock:
            done = self._result.pop() if self._result else None
        if done is not None:
            self._finish(done[0], settings, now)
        if self._thread is not None and self._thread.is_alive():
            return
        self._thread = None
        if settings["talk"] and self._due(settings, now):
            self._start(settings, now)

    def _due(self, settings: dict, now: float) -> bool:
        state = self._state(now)
        if state["turns"] >= settings["max_turns_per_day"]:
            return False
        last_turn = float(state.get("last_turn") or 0)
        if now - last_turn < settings["min_minutes_between_turns"] * 60:
            return False
        if now < float(state.get("retry_after") or 0):
            return False                # the last answer could not be used: the pause before the next try
        if not present(self.folder, self.agent, now):
            return False                # no partner is there (or shows anything): nobody to talk with
        talk = talk_tail(self.folder, TALK_LINES)
        # Opening a new exchange goes in the room's order: the first agent at once, the second only when the
        # first has not after OPENER_WAIT more seconds, the third after twice that, so they do not all open at
        # the same moment.
        wait = AGENTS.index(self.agent) * OPENER_WAIT_SECONDS
        if not talk:
            # counted from the first time this agent sat down, kept in its counters: an agent that runs as a
            # short task every few minutes is a new process each time and would otherwise never have waited
            born = float(state.get("born") or 0)
            if not 0 < born <= now:
                born = state["born"] = min(self._born, now)
                self._save_state(state)
            return now - min(born, self._born) >= wait
        seen = float(state.get("seen") or 0)
        unseen = [row for row in talk if row["from"] != self.agent and float(row.get("time") or 0) > seen]
        if unseen:
            # A partner said something this agent has not answered (or rested on) yet. Answering goes round the
            # table from the one who spoke last, so that each hears the ones before it instead of all talking at once.
            last = unseen[-1]
            there = present(self.folder, self.agent, now)
            ring = [a for a in AGENTS if a in (self.agent, last["from"]) or a in there]
            seats = (ring.index(self.agent) - ring.index(last["from"])) % len(ring)
            return now - float(last.get("time") or 0) >= (seats - 1) * REPLY_WAIT_SECONDS
        said_at = float(talk[-1].get("time") or 0)
        return now - max(said_at, last_turn) >= settings["open_every_hours"] * 3600 + wait

    def _start(self, settings: dict, now: float) -> None:
        state = self._state(now)
        state["turns"] += 1             # counted when the call starts: a failing model cannot loop
        state["last_turn"] = now
        talk = talk_tail(self.folder)
        self._seen_before = float(state.get("seen") or 0)
        state["seen"] = max([float(r.get("time") or 0) for r in talk] or [0.0])     # answering "" lets the talk rest
        self._save_state(state)
        spec = self._knobs()
        desks = {name: (read_desk(self.folder, name, now) if settings["share_data"] else None)
                 for name in others(self.agent)}
        system, user = build_prompt(self.agent, self.voice, self._desk(), desks, talk,
                                    spec, settings, settings["max_turns_per_day"] - state["turns"],
                                    settings["max_changes_per_day"] - state["changes"], now,
                                    memory=load_memory(self.folder, self.agent), plans=load_plans(self.folder),
                                    advice=advice_for(self.folder, self.agent, now))

        def work() -> None:
            try:
                answer = self._call(system, user)
            except Exception as exc:
                self._warn(f"Partner model call failed ({type(exc).__name__}).")
                answer = None
            with self._lock:
                self._result.append((answer,))

        if self.background:
            self._thread = threading.Thread(target=work, name=f"{self.agent.lower()}-partner", daemon=True)
            self._thread.start()
        else:
            work()

    def _unusable(self, answer: Optional[str], now: float) -> None:
        """No answer, or one that is not the JSON asked for: say so, and try again after a growing pause.
        What the partners said stays unanswered (it is not marked as seen)."""
        state = self._state(now)
        state["fails"] = int(state.get("fails") or 0) + 1
        pause = min(RETRY_CAP_SECONDS, RETRY_FIRST_SECONDS * 2 ** (state["fails"] - 1))
        state["retry_after"] = now + pause
        state["seen"] = min(float(state.get("seen") or 0), self._seen_before)
        self._save_state(state)
        what = ("no answer came back" if not isinstance(answer, str) or not answer.strip()
                else f"the answer was not the JSON asked for (it began: {_one_line(answer, 80)!r})")
        self._warn(f"Meeting room: {self.agent}'s turn was lost: {what}. Next try in {int(pause // 60)} minutes "
                   f"(try {state['fails']} in a row).")

    def _finish(self, answer: Optional[str], settings: dict, now: float) -> None:
        decision = parse_decision(answer)
        if decision is None:
            self._unusable(answer, now)
            return
        state = self._state(now)
        if state.get("fails") or state.get("retry_after"):
            state["fails"], state["retry_after"] = 0, 0.0
            self._save_state(state)
        there = present(self.folder, self.agent, now) or others(self.agent)
        if decision["say"]:
            talk_append(self.folder, self.agent, decision["say"], now)
            self._room(f"🤝 {self.agent} → {names(there)}: {decision['say']}")
        if decision["advice"]:
            row = give_advice(self.folder, self.agent, decision["advice"], now)
            if row is not None:
                self._room(f"💡 {self.agent} advises {row['to']}: {row['text']}")
        if decision["plan"]:
            try:
                plan, kind = update_plan(self.folder, self.agent, decision["plan"], now)
            except OSError:
                plan, kind = None, "the plans file could not be written"
            if plan is not None:
                head = {"open": "New plan" if kind == "new" else "Plan moved on", "done": "Plan done",
                        "dropped": "Plan dropped"}[plan["status"]]
                self._room(f"🗺️ {head} (#{plan['id']}, {self.agent}): **{plan['title']}**"
                           + (f"\nNext: {plan['next']}" if plan["status"] == "open" and plan["next"] else ""))
            else:
                self._warn(f"Meeting room: {self.agent}'s plan was not taken ({kind}).")
        if decision["remember"] or decision["about"]:
            try:
                remember(self.folder, self.agent, decision["remember"], decision["about"], now)
            except OSError as exc:
                self._warn(f"Meeting room: {self.agent}'s notes could not be saved ({type(exc).__name__}).")
        if decision["changes"]:
            self._change(decision, settings, now)
        if decision["proposal"]:
            try:
                path = write_proposal(self.folder, self.agent, decision["proposal"], now)
            except OSError:
                path = None
            if path is not None:
                title = _one_line(decision["proposal"].get("title"), 120)
                kind = decision["proposal"].get("kind", "strategy")
                self._post(f"📝 {self.agent} wrote up an idea for you ({kind}): **{title}**\n"
                           f"{_one_line(decision['proposal'].get('body'), 500)}\n"
                           f"Full text: {path}. Nothing was changed.")
                if self._room_post is not None:
                    self._room(f"📝 {self.agent} wrote a proposal for Jacob ({kind}): **{title}**. Nothing was changed.")

    def _change(self, decision: dict, settings: dict, now: float) -> None:
        spec = self._knobs()
        accepted, refused = check_changes(spec, decision["changes"], settings["autonomy"])
        if settings["autonomy"] == "propose" and decision["changes"]:
            wished = ", ".join(f"{k} → {v}" for k, v in list(decision["changes"].items())[:8])
            self._post(f"💡 {self.agent} would change its settings ({_one_line(wished, 300)}): "
                       f"{decision['why'] or 'no reason given'}. Not applied: you have me on 'propose'.")
            return
        if not accepted:
            if refused:
                self._warn(f"Partner changes refused: {'; '.join(refused)[:300]}")
            return
        state = self._state(now)
        if state["changes"] >= settings["max_changes_per_day"]:
            self._warn("Partner change not made: today's number of changes is used up.")
            return
        if not decision["why"]:
            self._warn("Partner change not made: no reason was given.")
            return
        before = {k: spec[k].get("value") for k in accepted}
        store_changes(self.folder, self.agent, accepted, before, decision["why"], now)
        state["changes"] += 1
        self._save_state(state)
        self.refresh()
        listed = ", ".join(f"{k} {before[k]} → {v}" for k, v in accepted.items())
        self._post(f"⚙️ {self.agent} changed its own settings: {listed}\nWhy: {decision['why']}\n"
                   f"Undo: `!partner undo {self.agent.lower()}` in #zapp (your own settings are untouched underneath).")
        if self._room_post is not None:
            self._room(f"⚙️ {self.agent} changed its own settings: {listed}. Why: {decision['why']}")


def status_text(folder: Optional[Path], now: float) -> str:
    """For the owner: the freedom level, who is there, and what each agent has chosen for itself."""
    if folder is None:
        return "Meeting room: off (no shared folder in this run)."
    s = load_settings(folder)
    levels = {"off": "off: each runs on your settings alone, no talk",
              "propose": "propose only: they talk and suggest, nothing changes without you",
              "strategy": "strategy: each may change its own strategy settings; your money limits are fixed",
              "limits": "limits: each may also set its working money limits, never above yours"}
    lines = [f"🤝 **Meeting room** - freedom: {levels[s['autonomy']]}"
             + (" (settings file unreadable!)" if s.get("damaged") else "")]
    lines.append("Posted in " + (f"<#{s['meeting_channel_id']}>" if s.get("meeting_channel_id")
                                 else "each agent's own channel (no #meeting_room channel is set)") + ".")
    for agent in AGENTS:
        data = load_overrides(folder, agent)
        desk = read_desk(folder, agent, now)
        chosen = ", ".join(f"{k}={v}" for k, v in data["values"].items()) or "nothing (your settings)"
        lines.append(f"• {agent}: {'here' if desk is not None else 'not sharing right now'}; has chosen: {chosen}")
    plans = open_plans(folder)
    if plans:
        lines.append("Open plans: " + " | ".join(f"#{p['id']} {_one_line(p['title'], 60)}" for p in plans))
    talk = talk_tail(folder, 3)
    if talk:
        lines.append("Last said: " + " | ".join(f"{r['from']}: {_one_line(r['text'], 140)}" for r in talk))
    lines.append("`!partner off|propose|strategy|limits` sets the freedom; `!partner plans` and `!partner memory` "
                 "show what they keep; `!partner undo zapp|meowth` takes back the last change; "
                 "`!partner reset zapp|meowth` takes back all of them.")
    return "\n".join(lines)[:1900]


def plans_text(folder: Optional[Path]) -> str:
    """For the owner: the room's plans in plain lines."""
    plans = load_plans(folder)
    if not plans:
        return "🗺️ The meeting room has made no plans yet."
    lines = ["🗺️ **The meeting room's plans**"]
    for p in [p for p in plans if p["status"] == "open"] + [p for p in plans if p["status"] != "open"][-5:]:
        mark = {"open": "▶", "done": "✅", "dropped": "✖"}[p["status"]]
        lines.append(f"{mark} #{p['id']} **{p['title']}** ({p['status']}; by {p['by']}, {_stamp(p.get('created'), '%b %d')}; "
                     f"last moved on by {p['updated_by']}, {_stamp(p.get('updated'), '%b %d')})"
                     + (f"\n   Next: {p['next']}" if p["status"] == "open" and p["next"] else ""))
    return "\n".join(lines)[:1900]


def memory_text(folder: Optional[Path], agent: str) -> str:
    """For the owner: what one agent keeps in mind, and what it noted about the others."""
    if agent not in AGENTS:
        return "Say which one: " + ", ".join(a.lower() for a in AGENTS) + "."
    memory = load_memory(folder, agent)
    if not memory["notes"] and not memory["about"]:
        return f"🧠 {agent} has not noted anything yet."
    lines = [f"🧠 **What {agent} keeps in mind**"]
    lines += [f"• [{_stamp(n.get('time'), '%b %d')}] {n['text']}" for n in memory["notes"][-NOTES_SHOWN:]]
    for name, row in memory["about"].items():
        lines.append(f"About {name} [{_stamp(row.get('time'), '%b %d')}]: {row['text']}")
    return "\n".join(lines)[:1900]
