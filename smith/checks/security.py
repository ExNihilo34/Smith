"""Smith's security watch: stray key copies, the Robinhood token, startup scripts, helper scripts,
add-ons, Agent Mode, and (on Windows) Defender, the firewall and Tailscale Funnel.

Key files are found by their NAME only. Smith never opens a key file and never
shows what is inside one. Zips are looked at by their table of contents only.

The search of the fleet folder runs every ``security.scan_minutes``; between
searches the last results are repeated so open flags stay open. Windows is
asked every ``security.system_check_hours``.

When watch-only is OFF, three kinds of finding are fixed through smith.fixer
(before-copy first, undo always possible). With watch-only ON (the default)
everything here only flags.
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
from pathlib import Path

from smith import config, fixer, fleetmap, util

log = logging.getLogger("smith")

AGENT = "Smith"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if os.name == "nt" else 0
SCRIPT_EXT = (".bat", ".cmd", ".ps1", ".py", ".pyw", ".vbs")
SHOW_MAX = 8
UNDO_HOW = "To undo it, double-click undo_smith.bat and type {id}."
WATCH_ONLY_NOTE = ("Watch-only is on, so I changed nothing. If you switch watch-only off "
                   "(fix_mode_smith.bat), I fix this kind of thing myself and you can undo it.")


# ---------------------------------------------------------------------------- what counts as a key file
def is_key_file(name: str) -> bool:
    low = name.lower()
    if low == ".env":
        return True
    if low.startswith(".env.") and not low.endswith((".example", ".sample", ".template", ".dist")):
        return True
    return low == "mcp_auth.json"


def is_token(name: str) -> bool:
    return name.lower() == "mcp_auth.json"


def in_to_delete(rel_parts: list[str]) -> bool:
    return any(p.lower().startswith("_to_delete") for p in rel_parts[:-1])


# ---------------------------------------------------------------------------- things Windows is asked (replaceable in tests)
def run_command(args: list[str], timeout: int = 60) -> tuple[int, str]:
    """Run a read-only command with no window. Returns (exit code, output). (-1, "") if it cannot run."""
    try:
        done = subprocess.run(args, capture_output=True, text=True, timeout=timeout, creationflags=NO_WINDOW,
                              encoding="utf-8", errors="replace")
        return done.returncode, (done.stdout or "") + (done.stderr or "")
    except (OSError, subprocess.SubprocessError, ValueError):
        return -1, ""


RUN = run_command
IS_WINDOWS = os.name == "nt"


def powershell_json(command: str):
    code, out = RUN(["powershell", "-NoProfile", "-NonInteractive", "-Command", command + " | ConvertTo-Json -Compress"])
    if code != 0 or not out.strip():
        return None
    try:
        return json.loads(out.strip().splitlines()[-1] if out.strip().startswith("WARNING") else out)
    except ValueError:
        return None


def scheduled_task_files(root: Path) -> list[str]:
    """Script files under the fleet folder that a Windows task starts (Task To Run column of schtasks)."""
    if not IS_WINDOWS:
        return []
    code, out = RUN(["schtasks", "/query", "/fo", "CSV", "/v"], timeout=90)
    if code != 0:
        return []
    import csv
    import io
    found: set[str] = set()
    rows = list(csv.reader(io.StringIO(out)))
    col = None
    for row in rows:
        if col is None or (row and row[0] == "HostName"):
            for i, head in enumerate(row):
                if head.strip().lower() in ("task to run", "aufgabe zum ausführen"):
                    col = i
            continue
        if col is not None and len(row) > col:
            found.update(paths_in(row[col], root))
    return sorted(found)


def paths_in(text: str, root: Path) -> list[str]:
    """Script paths under the fleet folder named in a command line."""
    out = []
    candidates = re.findall(r'"([^"]+)"', text or "") + re.split(r"\s+", re.sub(r'"[^"]*"', " ", text or ""))
    for cand in candidates:
        cand = cand.strip()
        if not cand.lower().endswith(SCRIPT_EXT):
            continue
        mapped = util.map_path(root, cand)
        try:
            mapped.resolve().relative_to(Path(root).resolve())
        except (ValueError, OSError):
            continue
        out.append(str(mapped))
    return out


def startup_folder_files() -> list[str]:
    appdata = os.environ.get("APPDATA")
    if not IS_WINDOWS or not appdata:
        return []
    folder = Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
    try:
        return [str(p) for p in folder.iterdir() if p.is_file() and p.suffix.lower() in SCRIPT_EXT]
    except OSError:
        return []


# ---------------------------------------------------------------------------- the search
def walk(ctx, sec: dict):
    """Yield (path, rel_parts) for every file under the fleet folder, skipping add-on and cache folders and Smith's own home."""
    root = Path(ctx.root)
    skip = {s.lower() for s in sec.get("skip_dirs", [])}
    home = ctx.store.home.resolve()
    for dirpath, dirnames, filenames in os.walk(root):
        here = Path(dirpath)
        keep = []
        for d in dirnames:
            if d.lower() in skip:
                continue
            try:
                if (here / d).resolve() == home:
                    continue
            except OSError:
                continue
            keep.append(d)
        dirnames[:] = keep
        try:
            rel = here.relative_to(root).parts
        except ValueError:
            rel = ()
        for name in filenames:
            yield here / name, list(rel) + [name]


def _list(paths: list[str]) -> str:
    shown = paths[:SHOW_MAX]
    more = len(paths) - len(shown)
    text = "\n".join(f"• `{p}`" for p in shown)
    return text + (f"\n• and {more} more" if more > 0 else "")


def scan(ctx) -> None:
    sec, cfg, root, state = ctx.cfg["security"], ctx.cfg, Path(ctx.root), ctx.state["sec"]
    findings: list[dict] = []
    stray: list[Path] = []
    zips: list[Path] = []
    tokens: list[Path] = []
    helpers: list[Path] = []
    token_path = root / str(sec.get("robinhood_token", "")).replace("\\", "/")
    known_tokens = {}
    for rel in sec.get("known_tokens", []) or []:
        rel = str(rel).replace("\\", "/").strip("/")
        if rel:
            try:
                known_tokens[(root / rel).resolve()] = rel.split("/")[0]
            except OSError:
                pass
    min_age = float(cfg["fixing"].get("helper_min_age_days", 14)) * 86400

    for path, parts in walk(ctx, sec):
        name = path.name
        low = name.lower()
        if low.endswith(".zip"):
            zips.append(path)
            continue
        if len(parts) == 2 and parts[0].lower() == "guides" and low.startswith("_claude_") and low.endswith((".bat", ".ps1")):
            age = ctx.now - (util.mtime(path) or ctx.now)
            if age >= min_age:
                helpers.append(path)
            continue
        if not is_key_file(name):
            continue
        if is_token(name):
            tokens.append(path)
            continue
        if fixer.protected(path, root, cfg):
            continue
        if in_to_delete(parts):
            stray.append(path)

    # 1. stray key copies in _to_delete folders
    if stray:
        shown = [ctx.rel(p) for p in sorted(stray)]
        findings.append(dict(
            key="security.stray_keys", level="warning", fix=("stray_key", [str(p) for p in sorted(stray)]),
            title=(f"1 stray copy of a key file in a folder marked to delete" if len(stray) == 1
                   else f"{len(stray)} stray copies of key files in folders marked to delete"),
            detail=("Each one is a spare copy of live keys. Copies like these are what gets swept into a backup, "
                    "a cloud sync or an upload by mistake. The live key files are not affected.\n" + _list(shown)),
            items=shown if len(shown) > SHOW_MAX else ()))

    # 2. the Robinhood token and copies of it
    for t in tokens:
        same, owner = False, None
        try:
            same = t.resolve() == token_path.resolve()
            owner = known_tokens.get(t.resolve())
        except OSError:
            pass
        if owner and not same:
            findings.append(dict(key=f"security.robinhood_token.known.{util.sha(str(t))}", level="info",
                                 title=f"{owner}'s own Robinhood sign-in is kept in a plain file",
                                 detail=(f"This is {owner}'s own sign-in, not a copy of Meowth's. Deleting it signs "
                                         f"{owner} out. Keep it out of zips and backups."),
                                 where=ctx.rel(t)))
        elif same:
            findings.append(dict(key="security.robinhood_token.plain", level="info",
                                 title="Meowth's Robinhood login token is kept in a plain file",
                                 detail="It can place trades for about a week. Keep it out of zips and backups.",
                                 where=ctx.rel(t)))
        else:
            findings.append(dict(key=f"security.robinhood_token.copy.{util.sha(str(t))}", level="critical",
                                 title="A COPY of the Robinhood login token is lying around",
                                 detail=("Whoever has this file can trade on your Robinhood account until it expires. "
                                         "Delete this copy yourself (I never touch it), and if you did not make it, "
                                         "sign Meowth out of Robinhood and back in so the old token stops working."),
                                 where=ctx.rel(t)))

    # 3. zips with key files inside
    cache = state.setdefault("zips", {})
    max_bytes = int(float(sec.get("max_zip_mb", 500)) * 1024 * 1024)
    live = set()
    for z in zips:
        sig = f"{util.size(z)}:{util.mtime(z)}"
        rec = cache.get(str(z))
        if not rec or rec.get("sig") != sig:
            names = fixer.zip_names(z, max_bytes)
            rec = {"sig": sig, "keys": [] if names is None else [n for n in names if is_key_file(n.rstrip("/").split("/")[-1])]}
            cache[str(z)] = rec
        live.add(str(z))
        if not rec["keys"]:
            continue
        parts = [p.lower() for p in z.relative_to(root).parts]
        has_token = any(is_token(n.rstrip("/").split("/")[-1]) for n in rec["keys"])
        if has_token:
            findings.append(dict(key=f"security.zip_token.{util.sha(str(z))}", level="critical",
                                 title="A zip holds a copy of the Robinhood login token",
                                 detail="Whoever has this zip can trade on your account. I never touch it: delete it yourself, "
                                        "then sign Meowth out of Robinhood and back in.", where=ctx.rel(z)))
            continue
        fixable = parts[0] != "backups" and not fixer.protected(z, root, cfg)
        findings.append(dict(
            key=f"security.zip_keys.{util.sha(str(z))}", level="warning",
            fix=("stray_zip", [str(z)]) if fixable else None,
            title=f"A zip holds {len(rec['keys'])} key file{'s' if len(rec['keys']) != 1 else ''}",
            detail=("A zip like this is easy to send or upload without thinking. "
                    + ("" if fixable else "It is in the backups folder, so I only flag it: rebuild it without the .env files.")),
            where=ctx.rel(z)))
    for gone in [k for k in cache if k not in live]:
        del cache[gone]

    # 4. old one-off helper scripts
    if helpers:
        findings.append(dict(key="security.helpers", level="info", fix=("helper_archive", [str(p) for p in sorted(helpers)]),
                             title=f"{len(helpers)} old one-off helper scripts are still in Guides",
                             detail="Some of them can write keys. Archiving them makes the target smaller."))

    # 5. add-ons that are not pinned to one version
    for name in fleetmap.AGENTS:
        code = fleetmap.code_dir(root, name) or fleetmap.home(root, name)
        req = util.read_text(Path(code) / "requirements.txt")
        if not req:
            continue
        loose = [ln.strip() for ln in req.splitlines()
                 if ln.strip() and not ln.strip().startswith(("#", "-")) and "==" not in ln]
        if loose:
            findings.append(dict(key=f"security.unpinned.{name}", level="info", where=str(Path(code) / "requirements.txt"),
                                 title=f"{name} installs {len(loose)} add-on{'s' if len(loose) != 1 else ''} without a fixed version",
                                 detail="If one of them were hijacked, the next setup would pull it in. Pin exact versions (==) once things work."))

    # 6. Agent Mode launch command
    for folder in sec.get("agent_mode_dirs", []):
        base = Path(os.path.expanduser(str(folder)))
        try:
            files = [p for p in base.iterdir() if p.suffix.lower() == ".json"] if base.is_dir() else []
        except OSError:
            files = []
        for p in files:
            data = util.read_json(p)
            cmd = data.get("agent_launch_command") if util.is_dict(data) else None
            if isinstance(cmd, str) and cmd.strip():
                findings.append(dict(key=f"security.agent_mode.{util.sha(str(p))}", level="warning",
                                     title="Agent Mode has a launch command set",
                                     detail="agent_mode_windows.py will run that command with your full rights. "
                                            "Leave agent_launch_command empty unless you set it on purpose.",
                                     where=str(p)))

    state["scan"] = findings
    state["last_scan"] = ctx.now


# ---------------------------------------------------------------------------- startup scripts
def startup_files(ctx) -> list[str]:
    sec = ctx.cfg["security"]
    files = set(scheduled_task_files(Path(ctx.root))) | set(startup_folder_files())
    files |= {str(util.map_path(Path(ctx.root), str(p))) for p in sec.get("startup_files", [])}
    return sorted(files)


def _marker(ctx, path: Path) -> str:
    """A fingerprint of the CURRENT file of the agent that owns a startup file (a version switch explains a change)."""
    try:
        first = path.resolve().relative_to(Path(ctx.root).resolve()).parts[0]
    except (ValueError, OSError, IndexError):
        return ""
    text = util.read_text(Path(ctx.root) / first / "CURRENT")
    return util.sha(text) if text is not None else ""


def check_startup(ctx, files: list[str]) -> list[dict]:
    state = ctx.state["sec"].setdefault("startup", {})
    out: list[dict] = []
    restore_after = float(ctx.cfg["fixing"].get("startup_restore_after_minutes", 30)) * 60
    for name in files:
        path = Path(name)
        data = util.read_bytes(path)
        rec = state.get(name)
        if data is None:
            if rec:
                out.append(dict(key=f"security.startup_missing.{util.sha(name)}", level="warning",
                                title="A startup script has disappeared", where=ctx.rel(path),
                                detail="A Windows task still starts it. If you removed it on purpose, run approve_smith.bat."))
            continue
        digest = util.sha(data)
        if not rec:
            ctx.store.write_bytes(data, "approved", f"{digest}.bak")
            state[name] = {"approved": digest, "marker": _marker(ctx, path), "first_seen": ctx.now}
            continue
        if digest == rec["approved"]:
            rec.pop("changed_since", None)
            continue
        marker = _marker(ctx, path)
        if marker and marker != rec.get("marker"):
            ctx.store.write_bytes(data, "approved", f"{digest}.bak")
            rec.update(approved=digest, marker=marker)
            rec.pop("changed_since", None)
            ctx.event(f"security.startup_approved.{util.sha(name)}.{digest}", AGENT, "info",
                      "A startup script changed together with a version switch, so I accepted it", where=ctx.rel(path))
            continue
        rec.setdefault("changed_since", ctx.now)
        item = dict(key=f"security.startup_changed.{util.sha(name)}", level="warning", where=ctx.rel(path),
                    title="A startup script was changed",
                    detail=("Windows starts this file by itself, so it is a natural place for trouble to hide. "
                            "If you or Claude changed it on purpose, double-click approve_smith.bat."))
        if ctx.now - rec["changed_since"] >= restore_after:
            approved = util.read_bytes(ctx.store.path("approved", f"{rec['approved']}.bak"))
            if approved is not None:
                item["fix"] = ("startup_restore", [name])
                item["restore_bytes"] = approved
        out.append(item)
    return out


# ---------------------------------------------------------------------------- Windows itself
def system_findings(ctx) -> list[dict]:
    out: list[dict] = []
    if not IS_WINDOWS:
        return out
    sec = ctx.cfg["security"]
    mp = powershell_json("Get-MpComputerStatus | Select-Object RealTimeProtectionEnabled,AntivirusEnabled,AntivirusSignatureAge")
    if util.is_dict(mp):
        if mp.get("RealTimeProtectionEnabled") is False or mp.get("AntivirusEnabled") is False:
            out.append(dict(key="security.defender_off", level="critical", title="Windows Defender protection is OFF",
                            detail="Turn it back on: Start > Windows Security > Virus & threat protection > Manage settings > Real-time protection."))
        age = util.num(mp.get("AntivirusSignatureAge"))
        if age is not None and age > float(sec.get("defender_signature_days", 7)):
            out.append(dict(key="security.defender_old", level="warning", title=f"Windows Defender's virus list is {int(age)} days old",
                            detail="Open Windows Security > Virus & threat protection > Protection updates > Check for updates."))
    fw = powershell_json("Get-NetFirewallProfile | Select-Object Name,Enabled")
    if isinstance(fw, dict):
        fw = [fw]
    if isinstance(fw, list):
        off = [str(p.get("Name")) for p in fw if util.is_dict(p) and p.get("Enabled") in (False, 0, "False")]
        if off:
            out.append(dict(key="security.firewall_off", level="warning", title=f"The Windows firewall is off for: {', '.join(off)}",
                            detail="Turn it back on: Start > Windows Security > Firewall & network protection."))
    code, text = RUN(["tailscale", "funnel", "status"], timeout=20)
    if code == 0 and "funnel on" in text.lower():
        out.append(dict(key="security.funnel_on", level="info", title="Tailscale Funnel is on (NineS's tracker is reachable from the internet)",
                        detail="Fine while you travel. Switch it off when you are home: tailscale funnel reset."))
    return out


# ---------------------------------------------------------------------------- the check
def _emit(ctx, item: dict, note_watch: bool) -> None:
    detail = item.get("detail", "")
    if item.get("fix") and note_watch:
        detail = (detail + "\n" if detail else "") + WATCH_ONLY_NOTE
    ctx.flag(item["key"], AGENT, item["level"], item["title"], detail, item.get("where", ""), items=item.get("items", ()))


def _try_fix(ctx, item: dict, startup_known: set) -> bool:
    kind, paths = item["fix"]
    if not getattr(ctx, "can_act", False) or not fixer.can_fix(ctx.cfg, kind):
        return False
    fix_id = fixer.apply(ctx, kind, paths, item["title"], restore_bytes=item.get("restore_bytes"),
                         startup_known=startup_known)
    if not fix_id:
        return False
    what = {"stray_key": "moved them into my quarantine (a zip inside the Smith folder)",
            "stray_zip": "moved it into my quarantine (a zip inside the Smith folder)",
            "startup_restore": "put back the copy you last approved",
            "helper_archive": "archived them in my quarantine (a zip inside the Smith folder)"}[kind]
    ctx.event(f"security.fixed.{fix_id}", AGENT, "warning", f"🛠️ Fixed: {item['title']}",
              f"I {what}. " + UNDO_HOW.format(id=fix_id), item.get("where", ""))
    ctx.fixes.append(fix_id)
    if kind == "startup_restore":
        rec = ctx.state["sec"]["startup"].get(paths[0])
        if rec:
            rec.pop("changed_since", None)
    return True


def run(ctx) -> None:
    sec_cfg = ctx.cfg.get("security", {})
    if not sec_cfg.get("enabled", True):
        return
    state = ctx.state.setdefault("sec", {})
    due = ctx.now - state.get("last_scan", 0) >= float(sec_cfg.get("scan_minutes", 10)) * 60
    if due:
        first = not state.get("last_scan")
        scan(ctx)
        # 2.0.0: asking Windows for its task list takes about 2 seconds, the slowest thing Smith does. The LIST of
        # startup files rarely changes (the files themselves are still fingerprinted at every look), so it is
        # asked once an hour instead of at every search.
        list_s = float(sec_cfg.get("startup_list_minutes", 60)) * 60
        if first or "startup_files" not in state or ctx.now - state.get("last_startup_list", 0) >= list_s:
            state["startup_files"] = startup_files(ctx)
            state["last_startup_list"] = ctx.now
    startup_known = set(state.get("startup_files", []))
    items = list(state.get("scan", [])) + check_startup(ctx, state.get("startup_files", []))

    if ctx.now - state.get("last_system", 0) >= float(sec_cfg.get("system_check_hours", 6)) * 3600:
        state["system"] = system_findings(ctx)
        state["last_system"] = ctx.now
    items += state.get("system", [])

    watch = config.watch_only(ctx.cfg)
    fixed_keys = set()
    for item in items:
        if item.get("fix") and due or (item.get("fix") and item["fix"][0] == "startup_restore"):
            if not ctx.first_run and _try_fix(ctx, item, startup_known):
                fixed_keys.add(item["key"])
                continue
        _emit(ctx, item, watch and bool(item.get("fix")))
    if fixed_keys:
        state["scan"] = [i for i in state.get("scan", []) if i["key"] not in fixed_keys]
