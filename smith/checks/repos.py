"""Git repos in the fleet folder: is a key file about to travel to GitHub? (new in 3.29.0)

The fleet pushes its own code to GitHub by itself every week. The one mistake that cannot be taken back is a
key file (.env, mcp_auth.json) that git has been told to track: the next push publishes it, and it stays in the
repo's history even after it is deleted.

This check finds the git repos in the fleet folder and reads each repo's own list of tracked files (the file
.git\\index). It never runs git, never opens a tracked file and changes nothing. It only reads names.
"""

from __future__ import annotations

import os
import re
import struct
from pathlib import Path

from smith import util
from smith.checks import security

AGENT = "Smith"
EVERY_S = 600.0                    # the folders are walked again this often; in between the last answer stands
DEPTH = 3                          # C:\AI Agent\<agent>\_github_repo and C:\AI Agent\_iterations\repos\<name>
MAX_REPOS = 80
MAX_INDEX_BYTES = 32 * 1024 * 1024
SKIP_DIRS = {".venv", "venv", "node_modules", "site-packages", "__pycache__", "backups", "logs", "data", ".git",
             "quarantine"}
PRETEND_PARTS = {"tests", "test", "fixtures", "evals", "examples", "example", "testdata"}   # made-up keys live here
_URL_USER = re.compile(r"(?<=://)[^/@\s]+@")


def find_repos(root: Path, depth: int = DEPTH, limit: int = MAX_REPOS) -> list[Path]:
    """Folders up to `depth` levels below root that hold a .git folder. Version folders' insides are not walked."""
    found: list[Path] = []

    def walk(folder: Path, left: int) -> None:
        if len(found) >= limit:
            return
        try:
            with os.scandir(folder) as it:
                subs = sorted((e.name for e in it if e.is_dir(follow_symlinks=False)), key=str.lower)
        except OSError:
            return
        if ".git" in subs:
            found.append(folder)
            return                                   # a repo inside a repo is the outer one's business
        if left <= 0:
            return
        for name in subs:
            low = name.lower()
            if low in SKIP_DIRS or low.startswith("_to_delete"):
                continue
            walk(folder / name, left - 1)

    walk(Path(root), depth)
    return found[:limit]


def tracked(repo: Path) -> list[str] | None:
    """The paths git tracks in this repo, read from .git/index (versions 2, 3 and 4). None when it cannot be read."""
    path = Path(repo) / ".git" / "index"
    try:
        if path.stat().st_size > MAX_INDEX_BYTES:
            return None
    except OSError:
        return None
    data = util.read_bytes(path)
    if not data or len(data) < 12 or data[:4] != b"DIRC":
        return None
    version, count = struct.unpack(">II", data[4:12])
    if version not in (2, 3, 4) or count > 2_000_000:
        return None
    out, pos, previous = [], 12, b""
    try:
        for _ in range(count):
            start = pos
            flags = struct.unpack(">H", data[pos + 60:pos + 62])[0]
            pos += 62
            if version >= 3 and flags & 0x4000:      # an extended entry carries two more bytes of flags
                pos += 2
            if version == 4:                         # names are stored as "drop N bytes of the last name, add these"
                byte = data[pos]
                pos += 1
                drop = byte & 0x7F
                while byte & 0x80:                   # git's own way of writing a number in several bytes
                    byte = data[pos]
                    pos += 1
                    drop = ((drop + 1) << 7) + (byte & 0x7F)
                end = data.index(b"\0", pos)
                name = previous[:len(previous) - drop] + data[pos:end]
                pos = end + 1
            else:
                length = flags & 0x0FFF
                end = pos + length if length < 0x0FFF else data.index(b"\0", pos)
                name = data[pos:end]
                pos = end
                pos += 8 - ((pos - start) % 8)       # 1 to 8 NUL bytes pad each entry to a multiple of eight
            if not name:
                return None
            previous = name
            out.append(name.decode("utf-8", "replace"))
    except (struct.error, ValueError, IndexError):
        return None
    return out


def remote(repo: Path) -> str:
    """Where this repo is pushed to (its first remote's address, without any name or password in it), or ''."""
    text = util.read_text(Path(repo) / ".git" / "config") or ""
    inside = False
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("["):
            inside = line.lower().startswith("[remote ")
        elif inside and line.lower().startswith("url") and "=" in line:
            url = _URL_USER.sub("", line.split("=", 1)[1].strip())
            return safe_name(util.redact(url), 200, loose=True)
    return ""


def safe_name(path: str, limit: int = 180, loose: bool = False) -> str:
    """A name made safe to print. A file name is whatever its author typed, so line breaks, anything unprintable
    and the backtick (it would end the code span the name is shown in) become '?', and it is cut to a sane length.
    loose=True is for names shown outside a code span (a title): Discord's formatting marks go as well."""
    bad = "`*~|<>@" if loose else "`"
    text = "".join(ch if ch.isprintable() and ch not in bad else "?" for ch in str(path))
    return text if len(text) <= limit else text[:limit - 3] + "..."


def key_files(paths: list[str]) -> list[str]:
    """The tracked paths that are real key files (the made-up ones under tests and examples are not)."""
    out = []
    for p in paths:
        parts = p.replace("\\", "/").split("/")
        if security.is_key_file(parts[-1]) and not any(part.lower() in PRETEND_PARTS for part in parts[:-1]):
            out.append(safe_name(p))
    return out


def scan(ctx) -> list[dict]:
    found = []
    for repo in find_repos(Path(ctx.root)):
        paths = tracked(repo)
        if not paths:
            continue
        keys = key_files(paths)
        if not keys:
            continue
        url = remote(repo)
        n = len(keys)
        where = ctx.rel(repo)
        shown = keys[:8]
        detail = ("Git has been told to keep " + ("this key file" if n == 1 else "these key files") + ", so "
                  + (f"the next push sends {'it' if n == 1 else 'them'} to {url}, where {'it stays' if n == 1 else 'they stay'} "
                     "in the history even after a later delete. If a push has already happened, treat every key in "
                     f"{'it' if n == 1 else 'them'} as known to others and replace it."
                     if url else
                     f"{'it travels' if n == 1 else 'they travel'} with every copy of this repo and with the first push.")
                  + " I only read the names; I did not open the files.\n"
                  + "\n".join(f"\u2022 `{p}`" for p in shown) + (f"\n\u2022 and {n - 8} more" if n > 8 else ""))
        name = safe_name(repo.name, 60, loose=True)
        found.append(dict(key=f"security.repo_keys.{util.sha(str(repo).lower())}", level="critical" if url else "warning",
                          title=(f"A key file is set to be pushed to GitHub from {name}" if url and n == 1 else
                                 f"{n} key files are set to be pushed to GitHub from {name}" if url else
                                 f"Git is tracking a key file in {name}" if n == 1 else
                                 f"Git is tracking {n} key files in {name}"),
                          detail=detail, where=where, count=n, items=keys if n > 8 else []))
    return found


def run(ctx) -> None:
    mem = ctx.mem("repos")
    cfg = ctx.cfg.get("repos", {}) if util.is_dict(ctx.cfg) else {}
    every = util.num(cfg.get("every_s")) if util.is_dict(cfg) else None
    every = EVERY_S if every is None else every
    last = util.num(mem.get("at"))
    if last is None or ctx.now - last >= every or ctx.now < last or not isinstance(mem.get("found"), list):
        mem["found"] = scan(ctx)
        mem["at"] = ctx.now
    for item in mem["found"]:
        if not util.is_dict(item) or not item.get("key"):
            continue
        ctx.flag(item["key"], AGENT, item.get("level", "warning"), item.get("title", ""), item.get("detail", ""),
                 item.get("where", ""), count=int(item.get("count") or 1), items=item.get("items") or ())
