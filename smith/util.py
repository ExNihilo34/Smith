"""Small helpers: careful file reading, time, wording and redaction."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path, PureWindowsPath

DEFAULT_ROOT = r"C:\AI Agent"
READ_TRIES = 3


def parse_iso(text) -> float | None:
    """ISO time text -> epoch seconds. A time with no zone is taken as UTC."""
    if not isinstance(text, str) or not text.strip():
        return None
    try:
        dt = datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds")


def utc_day(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d")


def local_day(ts: float) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(ts))


def num(value) -> float | None:
    """A finite number, or None. Booleans are not numbers here."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) else None


def read_bytes(path, tries: int = READ_TRIES) -> bytes | None:
    """Read a whole file. Other programs replace their files while we look, so try a few times."""
    for attempt in range(tries):
        try:
            with open(path, "rb") as handle:
                return handle.read()
        except FileNotFoundError:
            return None
        except OSError:
            if attempt + 1 < tries:
                time.sleep(0.15)
    return None


def read_text(path, tries: int = READ_TRIES) -> str | None:
    raw = read_bytes(path, tries)
    if raw is None:
        return None
    return raw.decode("utf-8-sig", errors="replace")


class Unreadable:
    """Marker: the file exists but its contents could not be understood."""

    def __repr__(self) -> str:
        return "UNREADABLE"

    def __bool__(self) -> bool:
        return False


UNREADABLE = Unreadable()


def read_json(path, tries: int = READ_TRIES):
    """Parsed JSON, None if the file is missing, UNREADABLE if it exists but will not parse."""
    for attempt in range(tries):
        raw = read_bytes(path, 1)
        if raw is None:
            if not os.path.exists(path):
                return None
        else:
            try:
                return json.loads(raw.decode("utf-8-sig", errors="replace"))
            except ValueError:
                pass
        if attempt + 1 < tries:
            time.sleep(0.15)
    return UNREADABLE


def is_dict(value) -> bool:
    return isinstance(value, dict)


def mtime(path) -> float | None:
    try:
        return os.stat(path).st_mtime
    except OSError:
        return None


def size(path) -> int | None:
    try:
        return os.stat(path).st_size
    except OSError:
        return None


def exists(path) -> bool:
    return os.path.exists(path)


def sha(text) -> str:
    if not isinstance(text, bytes):
        text = str(text).encode("utf-8", errors="replace")
    return hashlib.sha256(text).hexdigest()[:16]


def join_words(words) -> str:
    """['a'] -> 'a'; ['a', 'b'] -> 'a and b'; ['a', 'b', 'c'] -> 'a, b and c'."""
    words = [str(w) for w in words]
    if len(words) <= 1:
        return "".join(words)
    return ", ".join(words[:-1]) + " and " + words[-1]


def age_words(seconds: float | None) -> str:
    if seconds is None:
        return "never"
    seconds = max(0.0, seconds)
    if seconds < 90:
        return f"{int(seconds)} seconds"
    if seconds < 5400:
        return f"{int(round(seconds / 60))} minutes"
    if seconds < 36 * 3600:
        return f"{seconds / 3600:.1f} hours"
    return f"{seconds / 86400:.1f} days"


def money(value) -> str:
    v = num(value)
    if v is None:
        return "an unknown amount"
    return f"-${abs(v):,.2f}" if v < 0 else f"${v:,.2f}"


_SECRET_PATTERNS = [
    (re.compile(r"https?://\S*(?:discord|discordapp)\.com/api/webhooks/\S+", re.I), "[webhook address hidden]"),
    (re.compile(r"(?i)\b(bearer|bot)\s+[A-Za-z0-9._\-]{20,}"), r"\1 [hidden]"),
    (re.compile(r"(?i)((?:api[_-]?key|token|secret|password|passwd|authorization|credential)\w*[\"']?\s*[:=]\s*[\"']?)[^\s\"',;]{6,}"), r"\1[hidden]"),
    (re.compile(r"\b[A-Za-z0-9_\-]{24,}\.[A-Za-z0-9_\-]{6,}\.[A-Za-z0-9_\-]{20,}\b"), "[hidden]"),
    (re.compile(r"\b(?:sk|pk|rk|ghp|xox[abp])[-_][A-Za-z0-9_\-]{16,}\b"), "[hidden]"),
    (re.compile(r"\b\d{12,}\b"), "[number hidden]"),
    (re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"), "[id]"),
    (re.compile(r"(?i)(account\w*[\"']?\s*[:=#]?\s*[\"']?)[A-Za-z0-9*\-]{3,}"), r"\1[hidden]"),
]


def redact(text) -> str:
    """Remove anything that looks like a key, a web hook, an account or a long id."""
    out = str(text)
    for pattern, repl in _SECRET_PATTERNS:
        out = pattern.sub(repl, out)
    return out


def clip(text, limit: int = 220) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def clip_lines(text, limit: int = 1200) -> str:
    """Shorten a text but keep its line breaks (clip() joins everything into one line)."""
    text = str(text)
    return text if len(text) <= limit else text[: limit - 1] + "…"


def quote_line(text, limit: int = 220) -> str:
    """A log line made safe to show: one line, redacted, shortened."""
    return clip(redact(text), limit)


def map_path(root: Path, text: str) -> Path:
    r"""Turn a path written by an agent (e.g. C:\AI Agent\Zapp\releases\Zapp_v6.0.0) into a real path.

    When Smith looks at a copy of the fleet somewhere else (tests), a path
    that starts with the usual fleet folder is moved under ``root``.
    """
    text = (text or "").strip().strip('"')
    win = PureWindowsPath(text)
    if win.is_absolute():
        base = PureWindowsPath(DEFAULT_ROOT)
        try:
            rel = win.relative_to(base)
        except ValueError:
            low_parts = [p.lower() for p in win.parts]
            base_parts = [p.lower() for p in base.parts]
            if low_parts[: len(base_parts)] == base_parts:
                rel = PureWindowsPath(*win.parts[len(base_parts):])
            else:
                return Path(text)
        return Path(root).joinpath(*rel.parts)
    return Path(text)


def version_tuple(text) -> tuple:
    found = re.findall(r"\d+", str(text or ""))
    return tuple(int(x) for x in found[:4])


def version_from_name(name: str) -> str | None:
    match = re.search(r"_v(\d+(?:\.\d+)*)\s*$", str(name or "").strip().rstrip("\\/"))
    return match.group(1) if match else None
