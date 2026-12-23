"""Where each agent lives and where its heartbeat is written."""

from __future__ import annotations

from pathlib import Path

from smith import util

# home: folder under the fleet folder. Key's home really is named Key_v1.0.0.
AGENTS: dict = {
    "Zapp": {"home": "Zapp", "what": "the crypto trader (real money)"},
    "Meowth": {"home": "Meowth", "what": "the stock and fund investor (real money)"},
    "Claudia": {"home": "Claudia", "what": "the fleet builder"},
    "NineS": {"home": "NineS", "what": "the travel guide"},
    "Key": {"home": "Key_v1.0.0", "what": "the kitchen coach"},
    "Morpheus": {"home": "Morpheus", "what": "the practice-money options agent"},
}


def home(root: Path, name: str) -> Path:
    return Path(root) / AGENTS[name]["home"]


def read_current(root: Path, name: str) -> str | None:
    text = util.read_text(home(root, name) / "CURRENT")
    if text is None:
        return None
    text = text.strip().splitlines()[0].strip() if text.strip() else ""
    return text or None


def code_dir(root: Path, name: str) -> Path | None:
    """The folder of the version in use, following the agent's CURRENT file."""
    cur = read_current(root, name)
    h = home(root, name)
    if not cur:
        return None
    mapped = util.map_path(Path(root), cur)
    if mapped.is_absolute() or ":" in cur or cur.startswith(("\\", "/")):
        return mapped if mapped.exists() else None
    for candidate in (h / "releases" / cur, h / cur, Path(root) / cur):
        if candidate.exists():
            return candidate
    return None


def current_version(root: Path, name: str) -> str | None:
    return util.version_from_name(read_current(root, name) or "")


def heartbeat(root: Path, name: str, now: float) -> dict:
    """The freshest heartbeat among the places this fleet writes them.

    Returns {found, age_s, ts, version, pid, path}. Old dead copies in home
    folders are ignored automatically because the freshest one wins.
    """
    h = home(root, name)
    places = []
    code = code_dir(root, name)
    if code is not None:
        places.append(code / "health.json")
    places += [h / "health.json", h / "data" / "health.json"]
    best = {"found": False, "age_s": None, "ts": None, "version": None, "pid": None, "path": None}
    seen = set()
    for place in places:
        if place in seen:
            continue
        seen.add(place)
        data = util.read_json(place)
        if not util.is_dict(data):
            continue
        ts = None
        for key in ("ts", "timestamp", "last_check"):
            ts = util.parse_iso(data.get(key))
            if ts is not None:
                break
        if ts is None:
            ts = util.mtime(place)
        if ts is None:
            continue
        if best["ts"] is None or ts > best["ts"]:
            pid = data.get("pid")
            best = {
                "found": True,
                "ts": ts,
                "age_s": now - ts,
                "version": str(data.get("version")) if data.get("version") is not None else None,
                "pid": pid if isinstance(pid, int) and not isinstance(pid, bool) else None,
                "path": place,
            }
    return best
