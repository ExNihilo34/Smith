"""The only part of Smith that may change a file outside its own folder, and only when watch-only is OFF.

Rules every fix follows (the tests prove each one):

  * Nothing happens while watch-only is on (the default), while Smith is
    paused, or once ``max_fixes_per_day`` fixes were made today.
  * Before anything is changed, a before-copy is zipped into Smith's own folder
    (``quarantine\\<fix id>.zip``). The fix is written to ``data\\fixes.jsonl``.
  * Every fix can be undone with ``smith undo <fix id>`` (undo_smith.bat).
  * A fix may only touch the kinds of file it was written for:
      - a stray key copy: a file inside a ``_to_delete`` folder, or a loose zip
        that is not in the backups folder;
      - a startup script Smith fingerprinted: it is put back as it was approved;
      - an old one-off helper script ``Guides\\_claude_*.bat/.ps1``.
  * Never inside a protected folder (live homes and rollback targets), never
    inside Smith's own folder, never outside the fleet folder, and never the
    Robinhood token.
"""

from __future__ import annotations

import json
import logging
import os
import time
import zipfile
from pathlib import Path, PurePosixPath

from smith import config, util

log = logging.getLogger("smith.fixer")

KINDS = {
    "stray_key": "stray_keys",
    "stray_zip": "stray_keys",
    "startup_restore": "startup_scripts",
    "helper_archive": "helper_scripts",
}


class Refused(Exception):
    """A fix was asked for something Smith is not allowed to touch."""


# ---------------------------------------------------------------------------- the rules
def _under(path: Path, base: Path) -> bool:
    try:
        path.resolve().relative_to(base.resolve())
        return True
    except (ValueError, OSError):
        return False


def _parts_lower(path: Path, root: Path) -> list[str]:
    try:
        return [p.lower() for p in path.resolve().relative_to(root.resolve()).parts]
    except (ValueError, OSError):
        return []


def protected(path: Path, root: Path, cfg: dict) -> bool:
    parts = _parts_lower(path, root)
    if not parts:
        return True
    names = {str(p).strip("\\/").lower() for p in cfg["security"].get("protected", [])}
    if parts[0] in names:
        return True
    token = Path(root) / str(cfg["security"].get("robinhood_token", "")).replace("\\", "/")
    try:
        if path.resolve() == token.resolve():
            return True
    except OSError:
        return True
    return path.name.lower() == "mcp_auth.json"


def allowed(kind: str, path: Path, root: Path, home: Path, cfg: dict, startup_known: set | None = None) -> None:
    """Raise Refused unless this kind of fix may touch this path."""
    path = Path(path)
    if not _under(path, root):
        raise Refused(f"{path} is outside the fleet folder")
    if _under(path, home):
        raise Refused(f"{path} is inside Smith's own folder")
    if protected(path, root, cfg):
        raise Refused(f"{path} is in a protected place")
    parts = _parts_lower(path, root)
    if kind == "stray_key":
        if not any(p.startswith("_to_delete") for p in parts[:-1]):
            raise Refused(f"{path} is not inside a _to_delete folder")
    elif kind == "stray_zip":
        if not path.name.lower().endswith(".zip") or parts[0] == "backups":
            raise Refused(f"{path} is not a loose zip outside the backups folder")
    elif kind == "startup_restore":
        if startup_known is None or str(path) not in startup_known:
            raise Refused(f"{path} is not a startup file Smith fingerprinted")
    elif kind == "helper_archive":
        name = path.name.lower()
        if not (len(parts) == 2 and parts[0] == "guides" and name.startswith("_claude_")
                and name.endswith((".bat", ".ps1"))):
            raise Refused(f"{path} is not a one-off helper script in Guides")
    else:
        raise Refused(f"unknown kind of fix: {kind}")


# ---------------------------------------------------------------------------- bookkeeping
def fixes_today(store, now: float) -> int:
    today = util.local_day(now)
    return sum(1 for row in read_log(store) if row.get("day") == today and row.get("status") == "done")


def read_log(store) -> list[dict]:
    text = util.read_text(store.path("data", "fixes.jsonl")) or ""
    rows: dict = {}
    order: list = []
    for line in text.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict) or "id" not in row:
            continue
        if row["id"] not in rows:
            order.append(row["id"])
            rows[row["id"]] = row
        else:
            rows[row["id"]].update(row)
    return [rows[i] for i in order]


def _new_id(store, now: float) -> str:
    base = time.strftime("%Y%m%d-%H%M%S", time.localtime(now))
    taken = {row["id"] for row in read_log(store)}
    n = 1
    while f"{base}-{n}" in taken:
        n += 1
    return f"{base}-{n}"


def _rel(path: Path, root: Path) -> str:
    return str(PurePosixPath(*Path(path).resolve().relative_to(Path(root).resolve()).parts))


# ---------------------------------------------------------------------------- doing a fix
def can_fix(cfg: dict, kind: str) -> bool:
    if config.watch_only(cfg):
        return False
    return bool(cfg.get("fixing", {}).get(KINDS.get(kind, ""), False))


def apply(ctx, kind: str, paths: list, title: str, *, restore_bytes: bytes | None = None,
          startup_known: set | None = None) -> str | None:
    """Make one fix. Returns the fix id, or None when nothing was done (the reason is logged)."""
    cfg, store, root, now = ctx.cfg, ctx.store, Path(ctx.root), ctx.now
    if not can_fix(cfg, kind):
        return None
    if store.exists("PAUSED"):
        return None
    if fixes_today(store, now) >= int(cfg["fixing"].get("max_fixes_per_day", 10)):
        ctx.state.setdefault("notes", []).append("Smith reached today's limit of fixes; the rest are only flagged.")
        return None
    paths = [Path(p) for p in paths]
    try:
        for p in paths:
            allowed(kind, p, root, store.home, cfg, startup_known)
            if not p.is_file():
                raise Refused(f"{p} is not there any more")
        if kind == "startup_restore" and (restore_bytes is None or len(paths) != 1):
            raise Refused("no approved copy to put back")
    except Refused as exc:
        log.warning("fix refused (%s): %s", kind, exc)
        return None

    fix_id = _new_id(store, now)
    before = store.path("quarantine", f"{fix_id}.zip")
    before.parent.mkdir(parents=True, exist_ok=True)
    try:
        with zipfile.ZipFile(before, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for p in paths:
                zf.write(p, _rel(p, root))
        with zipfile.ZipFile(before) as zf:  # prove the before-copy is complete before touching anything
            if zf.testzip() is not None or len(zf.namelist()) != len(paths):
                raise OSError("before-copy failed its check")
    except OSError as exc:
        log.error("fix %s not made: could not save the before-copy: %s", fix_id, exc)
        try:
            before.unlink()
        except OSError:
            pass
        return None

    done: list[str] = []
    try:
        for p in paths:
            if kind == "startup_restore":
                _write_back(p, restore_bytes)
            else:
                p.unlink()
            done.append(_rel(p, root))
    except OSError as exc:
        log.error("fix %s stopped part-way: %s", fix_id, exc)
    row = {"id": fix_id, "ts": util.iso(now), "day": util.local_day(now), "kind": kind, "title": title,
           "paths": [_rel(p, root) for p in paths], "changed": done, "before_copy": f"quarantine\\{fix_id}.zip",
           "status": "done" if done else "failed"}
    store.append_jsonl(row, "data", "fixes.jsonl")
    log.info("FIX %s %s: %s (%d file(s))", fix_id, kind, title, len(done))
    return fix_id if done else None


def _write_back(path: Path, data: bytes) -> None:
    tmp = path.with_name(path.name + ".smith-tmp")
    with open(tmp, "wb") as handle:
        handle.write(data)
    os.replace(tmp, path)


# ---------------------------------------------------------------------------- undo
def undo(store, root, fix_id: str, now: float | None = None) -> tuple[bool, str]:
    """Put back what fix ``fix_id`` changed, from its before-copy. Returns (ok, words)."""
    now = time.time() if now is None else now
    rows = {row["id"]: row for row in read_log(store)}
    row = rows.get(fix_id)
    if not row:
        return False, f"There is no fix numbered {fix_id}. Run 'fixes' to see the list."
    if row.get("status") == "undone":
        return False, f"Fix {fix_id} was already undone."
    if row.get("status") != "done":
        return False, f"Fix {fix_id} did not change anything, so there is nothing to undo."
    zpath = store.path("quarantine", f"{fix_id}.zip")
    if not zpath.exists():
        return False, f"The before-copy {zpath} is missing, so fix {fix_id} cannot be undone."
    root = Path(root)
    restored = []
    with zipfile.ZipFile(zpath) as zf:
        for name in zf.namelist():
            if name not in row.get("changed", []):
                continue
            target = root.joinpath(*PurePosixPath(name).parts)
            if not _under(target, root):
                continue
            data = zf.read(name)
            if row["kind"] != "startup_restore" and target.exists():
                return False, f"Something new is already at {target}, so I did not overwrite it. Nothing was undone."
            target.parent.mkdir(parents=True, exist_ok=True)
            _write_back(target, data)
            restored.append(name)
    store.append_jsonl({"id": fix_id, "status": "undone", "undone_ts": util.iso(now), "restored": restored},
                       "data", "fixes.jsonl")
    log.info("UNDO %s: %d file(s) put back", fix_id, len(restored))
    return True, f"Fix {fix_id} was undone: {len(restored)} file(s) put back as they were."


def before_copy_bytes(store, fix_id: str, name: str) -> bytes | None:
    try:
        with zipfile.ZipFile(store.path("quarantine", f"{fix_id}.zip")) as zf:
            return zf.read(name)
    except (OSError, KeyError, zipfile.BadZipFile):
        return None


def zip_names(path, max_bytes: int) -> list[str] | None:
    """The file names inside a zip (only its table of contents is read), or None if it cannot be opened."""
    size = util.size(path)
    if size is None or size > max_bytes:
        return None
    try:
        with zipfile.ZipFile(path) as zf:
            return zf.namelist()
    except (OSError, zipfile.BadZipFile, ValueError, NotImplementedError):
        return None

