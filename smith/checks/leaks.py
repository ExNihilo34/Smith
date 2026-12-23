"""Keys that leaked into plain files (new in 2.0.0): a key or login token written into a log by an agent, or
typed straight into a script.

Only shapes that are almost certainly real secrets are looked for. What was found is NEVER shown, stored or
logged: only the kind ("a Discord web hook"), the file and how many lines. Logs are read from where the last
round stopped; scripts are read again only when they changed. One round may take ``leaks.budget_s`` seconds;
what is left waits for the next round.
"""

from __future__ import annotations

import os
import json
import re
import time
from pathlib import Path

from smith import util

AGENT = "Smith"
LOG_EXT = (".log", ".out", ".err")
SCRIPT_EXT = (".py", ".pyw", ".bat", ".cmd", ".ps1", ".vbs")
SKIP_PARTS = {"tests", "test", "evals", "fixtures", "site-packages", "node_modules", ".git", ".venv", "venv",
              "__pycache__", ".pytest_cache", "quarantine"}
FIRST_TAIL = 262_144          # a log seen for the first time: its last 256 KB
MAX_CHUNK = 1_048_576
MAX_SCRIPT = 400_000
KEEP_DAYS = 14

SHAPES = [
    ("a Discord web hook address", re.compile(rb"https://(?:canary\.|ptb\.)?discord(?:app)?\.com/api/webhooks/\d{15,}/[A-Za-z0-9_\-]{40,}")),
    ("an Anthropic key", re.compile(rb"\bsk-ant-[A-Za-z0-9_\-]{24,}")),
    ("a GitHub token", re.compile(rb"\b(?:ghp|gho|ghs|ghu)_[A-Za-z0-9]{36,}\b|\bgithub_pat_[A-Za-z0-9_]{40,}")),
    ("a Slack token", re.compile(rb"\bxox[abp]-[A-Za-z0-9\-]{20,}")),
    ("a Discord bot token", re.compile(rb"\b[MNO][A-Za-z0-9_\-]{23,25}\.[A-Za-z0-9_\-]{6}\.[A-Za-z0-9_\-]{27,}")),
    ("a login token (JWT)", re.compile(rb"\beyJ[A-Za-z0-9_\-]{12,}\.eyJ[A-Za-z0-9_\-]{12,}\.[A-Za-z0-9_\-]{16,}")),
    ("an AWS key", re.compile(rb"\bAKIA[0-9A-Z]{16}\b")),
    ("a private key", re.compile(rb"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----")),
]


def kinds_in(chunk: bytes) -> dict:
    """{kind: number of hits}. The hits themselves are thrown away here."""
    out = {}
    for kind, pattern in SHAPES:
        n = sum(1 for _ in pattern.finditer(chunk))
        if n:
            out[kind] = n
    return out


def _walk(ctx):
    root = Path(ctx.root)
    home = ctx.store.home.resolve()
    for dirpath, dirnames, filenames in os.walk(root):
        here = Path(dirpath)
        dirnames[:] = [d for d in dirnames if d.lower() not in SKIP_PARTS and not d.lower().startswith("_to_delete")]
        try:
            if here.resolve() == home or home in here.resolve().parents:
                dirnames[:] = []
                continue
        except OSError:
            continue
        for name in filenames:
            low = name.lower()
            if low.endswith(LOG_EXT):
                yield "log", here / name
            elif low.endswith(SCRIPT_EXT) and not low.startswith("test_"):
                yield "script", here / name


def _read(path: Path, start: int, length: int) -> bytes | None:
    try:
        with open(path, "rb") as fh:
            fh.seek(start)
            return fh.read(length)
    except OSError:
        return None


def scan(ctx, mem: dict, clock=time.monotonic) -> None:
    budget = float(ctx.cfg["leaks"].get("budget_s", 15))
    began = clock()
    logs = mem.setdefault("logs", {})
    scripts = mem.setdefault("scripts", {})
    seen = set()
    finished = True
    for what, path in _walk(ctx):
        if clock() - began > budget:
            finished = False
            break
        name = str(path)
        seen.add(name)
        size = util.size(path)
        if size is None:
            continue
        if what == "log":
            rec = logs.setdefault(name, {"pos": None, "hits": {}, "at": 0})
            pos = rec["pos"]
            if pos is None:
                pos = max(0, size - FIRST_TAIL)
            if size < pos:                      # rotated or restarted: what was flagged is gone
                pos, rec["hits"] = 0, {}
            if size == pos:
                rec["pos"] = pos
                continue
            if size - pos > MAX_CHUNK:
                pos = size - MAX_CHUNK
            chunk = _read(path, pos, size - pos)
            if chunk is None:
                continue
            rec["pos"] = size
            found = kinds_in(chunk)
            if found:
                for kind, n in found.items():
                    rec["hits"][kind] = rec["hits"].get(kind, 0) + n
                rec["at"] = ctx.now
        else:
            sig = f"{size}:{util.mtime(path)}"
            rec = scripts.get(name)
            if rec and rec.get("sig") == sig:
                continue
            found = {}
            if size <= MAX_SCRIPT:
                chunk = _read(path, 0, size)
                found = kinds_in(chunk) if chunk else {}
            scripts[name] = {"sig": sig, "hits": found}
    if finished:                                 # forget files that are gone (only after a full walk)
        for table in (logs, scripts):
            for gone in [k for k in table if k not in seen]:
                del table[gone]
    mem["finished"] = finished


def _summary(ctx, table: dict, fresh_only: bool) -> tuple[list, set]:
    rows, kinds = [], set()
    for name, rec in sorted(table.items()):
        hits = rec.get("hits") or {}
        if not hits:
            continue
        if fresh_only and ctx.now - rec.get("at", 0) > KEEP_DAYS * 86400:
            continue
        kinds.update(hits)
        rows.append(f"• `{ctx.rel(name)}`: " + ", ".join(sorted(hits)))
    return rows, kinds


CACHE = ("data", "leaks_cache.json")


def _load_cache(ctx, mem: dict) -> dict:
    """What each file looked like at the last scan. 3.1.0: kept in its own file, because it holds a line for every
    script on the PC (over a megabyte) and Smith's memory file is rewritten at every look."""
    cache = {"logs": mem.pop("logs", None), "scripts": mem.pop("scripts", None)}      # 2.0.0 kept them in the memory
    if cache["logs"] is None and cache["scripts"] is None:
        data = util.read_json(ctx.store.path(*CACHE))
        cache = data if util.is_dict(data) else {}
    return {"logs": cache.get("logs") if isinstance(cache.get("logs"), dict) else {},
            "scripts": cache.get("scripts") if isinstance(cache.get("scripts"), dict) else {}}


def _found(table: dict) -> dict:
    return {name: {"hits": rec["hits"], "at": rec.get("at", 0)} for name, rec in table.items()
            if isinstance(rec, dict) and rec.get("hits")}


def run(ctx) -> None:
    cfg = ctx.cfg.get("leaks", {})
    mem = ctx.state.setdefault("x2", {}).setdefault("leaks", {})
    if getattr(ctx, "can_act", False) and ctx.now - mem.get("at", 0) >= float(cfg.get("minutes", 60)) * 60:
        mem["at"] = ctx.now
        cache = _load_cache(ctx, mem)
        scan(ctx, cache)
        mem["finished"] = cache.pop("finished", True)
        mem["found_logs"], mem["found_scripts"] = _found(cache["logs"]), _found(cache["scripts"])
        try:
            ctx.store.write_text(json.dumps(cache, separators=(",", ":")), *CACHE)
        except OSError:
            pass
    elif "logs" in mem or "scripts" in mem:             # first look after 2.0.0: move the big tables out at once
        cache = _load_cache(ctx, mem)
        mem["found_logs"], mem["found_scripts"] = _found(cache["logs"]), _found(cache["scripts"])
        try:
            ctx.store.write_text(json.dumps(cache, separators=(",", ":")), *CACHE)
        except OSError:
            pass
    rows, kinds = _summary(ctx, mem.get("found_logs") or {}, fresh_only=True)
    if rows:
        n = len(rows)
        ctx.flag("leak.logs", AGENT, "critical",
                 "A key was written into a log file" if n == 1 else f"Keys were written into {n} log files",
                 "Found by shape only; I do not show or keep what was written (" + ", ".join(sorted(kinds)) + "). "
                 "Treat each one as known to others: have Claude stop the logging, then replace the key.\n"
                 + "\n".join(rows[:8]) + (f"\n• and {n - 8} more" if n > 8 else ""), count=n,
                 items=[r.removeprefix("• ") for r in rows] if n > 8 else ())
    rows, kinds = _summary(ctx, mem.get("found_scripts") or {}, fresh_only=False)
    if rows:
        n = len(rows)
        ctx.flag("leak.scripts", AGENT, "warning",
                 "A key is typed straight into a script" if n == 1 else f"Keys are typed straight into {n} scripts",
                 "Found by shape only (" + ", ".join(sorted(kinds)) + "). A key inside a script travels with every "
                 "copy and backup of it. Have Claude move it into the agent's .env file.\n"
                 + "\n".join(rows[:8]) + (f"\n• and {n - 8} more" if n > 8 else ""), count=n,
                 items=[r.removeprefix("• ") for r in rows] if n > 8 else ())
