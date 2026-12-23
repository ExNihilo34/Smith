"""Installs the Smith version this file ships with next to the one in use, or goes back to the one before.

Written by Claude on 2026-12-20 from install_v113.py and made version-free, so every weekly iteration uses the
same tested installer: the new version is read from smith/__init__.py next to this file, the old one from
Smith's CURRENT file. Standard library only. Run it from the staging folder with the old version's Python.

    python -B install_smith.py ready    <home>   read-only check: writes nothing anywhere
    python -B install_smith.py apply    <home>   copy, Python, self-tests, backup zip, CHANGELOG line, home files,
                                                 CURRENT, tasks (stops and undoes by itself on any failure)
    python -B install_smith.py wait     <home>   up to 5 minutes for the new version's heartbeat; undoes if none
    python -B install_smith.py rollback <home>   CURRENT back to the version before, tasks set again for it

Exit codes: 0 done, 1 stopped (the lines say what was and was not changed), 2 wrong use, 3 already on this version.

It may touch only: <home>\\Smith_v<new> (create), <home>\\CURRENT, a line at the end of <home>\\CHANGELOG.md, the
launcher files listed in home/ next to this tool (copied into <home>), <home>\\logs\\, C:\\AI Agent\\backups\\Smith\\,
C:\\AI Agent\\_to_delete\\ and the Windows tasks "Smith" and "Smith Rooms" through the home schedule_smith.ps1.
It never runs a look itself and never opens Smith's settings, keys or notes.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path

PKG = Path(__file__).resolve().parents[1]
HOME_SRC = PKG / "home"                               # launcher files this version adds to the home folder
PS1_SRC = PKG / "tools" / "schedule_smith.ps1"
BACKUP_HOME_FILES = ("schedule_smith.ps1", "CHANGELOG.md", "VERSION_HISTORY.txt", "README.md", "shell.json")
WAIT_SECONDS, POLL_SECONDS, FRESH_SECONDS = 300, 10, 300
SKIP_DIRS = {".venv", "__pycache__", ".pytest_cache", ".git"}
POWERSHELL = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def new_version() -> str:
    m = re.search(r'__version__\s*=\s*"([^"]+)"', (PKG / "smith" / "__init__.py").read_text(encoding="utf-8"))
    return m.group(1) if m else ""


VERSION = new_version()
NEW = f"Smith_v{VERSION}"


class Stop(Exception):
    """A plain-word reason to stop."""


class Already(Exception):
    """CURRENT already names the new version."""


class Log:
    def __init__(self) -> None:
        self.path: Path | None = None

    def start(self, home: Path, what: str) -> None:
        (home / "logs").mkdir(exist_ok=True)
        self.path = home / "logs" / f"claude_install_v{VERSION.replace('.', '')}.txt"
        self.write(f"==== {what} started {datetime.now().strftime('%Y-%m-%d %H:%M:%S')} ====")

    def write(self, text: str) -> None:
        if self.path is not None:
            try:
                with open(self.path, "a", encoding="utf-8") as fh:
                    fh.write(text.rstrip("\n") + "\n")
            except OSError:
                pass

    def say(self, text: str = "") -> None:
        print(text.encode("ascii", "replace").decode("ascii"), flush=True)
        self.write(text)


LOG = Log()


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def stamp() -> str:
    return datetime.now().strftime("%Y-%m-%d_%H%M")


def read_current(home: Path) -> str:
    try:
        return (home / "CURRENT").read_text(encoding="utf-8-sig").strip()
    except OSError:
        return ""


def write_current(home: Path, folder: str) -> None:
    tmp = home / "CURRENT.tmp"
    tmp.write_bytes(folder.encode("ascii") + b"\r\n")
    tmp.replace(home / "CURRENT")


def secret_name(name: str) -> bool:
    low = name.lower()
    return low == ".env" or low.startswith(".env.") or low == "mcp_auth.json"


def code_files(folder: Path) -> list[Path]:
    out = []
    for dirpath, dirnames, filenames in os.walk(folder):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        out += [Path(dirpath) / n for n in sorted(filenames) if not secret_name(n)]
    return out


def python(home: Path, code: str, windowless: bool = False) -> Path:
    return home / code / ".venv" / "Scripts" / ("pythonw.exe" if windowless else "python.exe")


def run(cmd: list, cwd: Path | None = None, timeout: int = 900) -> tuple[int, str]:
    try:
        proc = subprocess.run([str(c) for c in cmd], cwd=str(cwd) if cwd else None, capture_output=True,
                              timeout=timeout, creationflags=NO_WINDOW)
    except subprocess.TimeoutExpired:
        return 124, f"(stopped after {timeout} seconds)"
    except OSError as exc:
        return 127, f"(could not be started: {exc})"
    return proc.returncode, (proc.stdout + proc.stderr).decode("utf-8", "replace")


def memo_path(home: Path) -> Path:
    return home / "logs" / f"install_memo_v{VERSION.replace('.', '')}.json"


def old_of(home: Path) -> str:
    """The version folder this install replaced (written by apply), for wait, undo and rollback."""
    try:
        return str(json.loads(memo_path(home).read_text(encoding="utf-8")).get("old") or "")
    except (OSError, ValueError):
        return ""


def set_tasks(home: Path, code: str) -> list[str]:
    """The tasks 'Smith' and (when it exists or the rooms are set up) 'Smith Rooms', both for `code`."""
    problems = []
    base = [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", home / "schedule_smith.ps1",
            "-HomeDir", home, "-CodeDir", home / code]
    rc, out = run(base, timeout=180)
    LOG.write(out.strip())
    if rc != 0:
        problems.append(f"the task 'Smith' could not be set (schedule_smith.ps1 exit {rc})")
    rc_e, _ = run([POWERSHELL, "-NoProfile", "-Command",
                   "if (Get-ScheduledTask -TaskName 'Smith Rooms' -ErrorAction SilentlyContinue) { exit 0 } else { exit 3 }"], timeout=60)
    rc_r, _ = run([python(home, code), "-B", home / code / "run_smith.py", "rooms-ready", "--home", home],
                  cwd=home / code, timeout=120)
    if rc_e == 0 or rc_r == 0:
        rc, out = run(base + ["-Rooms"], timeout=180)
        LOG.write(out.strip())
        if rc != 0:
            problems.append(f"the task 'Smith Rooms' could not be set (schedule_smith.ps1 -Rooms exit {rc})")
    else:
        LOG.say("   Smith's rooms are not set up on this PC, so 'Smith Rooms' was left as it is.")
    return problems


def move_aside(path: Path, root: Path) -> str:
    dest_dir = root / "_to_delete"
    dest = dest_dir / f"{path.name}_attempt_{stamp()}"
    n = 2
    while dest.exists():
        dest = dest_dir / f"{path.name}_attempt_{stamp()}_{n}"
        n += 1
    dest_dir.mkdir(exist_ok=True)
    last = None
    for _ in range(6):
        try:
            os.rename(path, dest)
            return f"{path} was moved to {dest}"
        except OSError as exc:
            last = exc
            time.sleep(5)
    return f"{path} could not be moved ({type(last).__name__}); it stays where it is"


def ready(home: Path) -> tuple[str, list[str]]:
    """Read-only. Returns (old version folder, lines to show)."""
    root = home.parent
    if not VERSION:
        raise Stop("The new code does not say its version. Nothing was changed.")
    if not home.is_dir() or not (home / "CURRENT").is_file():
        raise Stop(f"{home} is not Smith's home folder (no CURRENT file there). Nothing was changed.")
    old = read_current(home)
    if old == NEW:
        raise Already(f"Smith is already on {VERSION}. Nothing was changed.")
    if not re.fullmatch(r"Smith_v\d+(\.\d+)+", old):
        raise Stop(f"CURRENT names '{old or 'nothing'}', which is not a Smith version folder. Nothing was changed.")
    for need in (home / old / "run_smith.py", python(home, old), python(home, old, True), home / "schedule_smith.ps1"):
        if not need.is_file():
            raise Stop(f"{need} was not found, so there would be no way back. Nothing was changed.")
    if PKG == (home / NEW).resolve():
        raise Stop("Run this from the staging folder, not from the installed copy. Nothing was changed.")
    for need in (PKG / "run_smith.py", PKG / "smith" / "__init__.py", PS1_SRC, PKG / "CHANGELOG_LINE.txt"):
        if not need.is_file():
            raise Stop(f"The new code is incomplete: {need} is missing. Nothing was changed.")
    if sha256(PS1_SRC) != sha256(home / "schedule_smith.ps1"):
        raise Stop("The home schedule_smith.ps1 differs from the tested one this version ships. Nothing was changed.")
    for dirpath, _dirs, files in os.walk(PKG):
        if any(secret_name(f) for f in files):
            raise Stop(f"The new code folder holds a file it must not ship ({dirpath}). Nothing was changed.")
    if not (root / "backups").is_dir():
        raise Stop(f"The backups folder {root / 'backups'} was not found. Nothing was changed.")
    lines = [f"Smith runs {old} now; the new code in {PKG} is complete (version {VERSION})."]
    if (home / NEW).exists():
        lines.append(f"{home / NEW} already exists (an earlier try); it will be moved to {root / '_to_delete'} first.")
    return old, lines


def backup(home: Path, old: str) -> str:
    folder = home.parent / "backups" / "Smith"
    folder.mkdir(exist_ok=True)
    dest = folder / f"{old}_before_{VERSION}_{stamp()}.zip"
    n = 2
    while dest.exists():
        dest = folder / f"{old}_before_{VERSION}_{stamp()}_{n}.zip"
        n += 1
    tmp = dest.with_suffix(".zip.part")
    count = 0
    with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for f in code_files(home / old):
            zf.write(f, f"{old}/{f.relative_to(home / old).as_posix()}")
            count += 1
        for name in BACKUP_HOME_FILES + tuple(p.name for p in HOME_SRC.iterdir() if p.is_file()):
            if (home / name).is_file():
                zf.write(home / name, f"home/{name}")
                count += 1
    with zipfile.ZipFile(tmp) as zf:
        if zf.testzip() is not None:
            raise Stop("the backup zip could not be read back")
    tmp.replace(dest)
    return f"{dest} ({count} files)"


def undo(home: Path, old: str, switched: bool, tasks: bool) -> None:
    LOG.say(f"Undoing: Smith goes back to {old}.")
    if switched and read_current(home) != old:
        write_current(home, old)
        LOG.say(f"   CURRENT names {old} again.")
    if tasks:
        for p in set_tasks(home, old):
            LOG.say("   PROBLEM: " + p + ". Show this window to Claude.")
    if (home / NEW).exists():
        LOG.say("   " + move_aside(home / NEW, home.parent))


def apply(home: Path) -> str:
    root, target = home.parent, home / NEW
    old, _ = ready(home)
    LOG.start(home, f"Smith {VERSION} install")
    switched = tasks = False
    try:
        LOG.say(f"Step 2: copying the new code to {target} ...")
        if target.exists():
            LOG.say("   " + move_aside(target, root))
            if target.exists():
                raise Stop(f"{target} is in the way and could not be moved")
        target.mkdir()
        files = [f for f in code_files(PKG)]
        for src in files:
            dst = target / src.relative_to(PKG)
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
        bad = [str(s.relative_to(PKG)) for s in files if sha256(s) != sha256(target / s.relative_to(PKG))]
        if bad:
            raise Stop("these files did not copy correctly: " + ", ".join(bad[:6]))
        LOG.say(f"   {len(files)} files copied and checked.")

        LOG.say("Step 3: setting up Python for the new version ...")
        rc, out = run([python(home, old), "-m", "venv", target / ".venv"], timeout=600)
        LOG.write(out.strip())
        if rc != 0 or not python(home, NEW).is_file() or not python(home, NEW, True).is_file():
            raise Stop(f"Python for {VERSION} could not be set up (exit {rc})")
        rc, out = run([python(home, NEW), "-B", "-c", "import smith; print(smith.__version__)"], cwd=target, timeout=120)
        if rc != 0 or out.strip() != VERSION:
            raise Stop(f"the new code does not start (import check said: {out.strip()[:120]})")

        LOG.say("Step 4: running Smith's self-tests (about 5 minutes) ...")
        rc, out = run([python(home, NEW), "-B", "-W", "ignore", "-m", "unittest", "discover", "-s", "tests", "-t", "."],
                      cwd=target, timeout=2400)
        LOG.write(out.strip()[-6000:])
        summary = [ln.strip() for ln in out.splitlines() if ln.startswith(("Ran ", "OK", "FAILED"))]
        LOG.say("   " + (" / ".join(summary[-2:]) if summary else "(no test summary)"))
        if rc != 0:
            raise Stop(f"the self-tests failed (the details are in {LOG.path})")

        LOG.say(f"Step 5: zipping {old} into the backups folder ...")
        LOG.say("   " + backup(home, old))
        memo_path(home).write_text(json.dumps({"old": old, "new": NEW, "at": stamp()}), encoding="utf-8")

        LOG.say("Step 6: CHANGELOG line and the new launcher files ...")
        line = (PKG / "CHANGELOG_LINE.txt").read_text(encoding="utf-8").strip()
        with open(home / "CHANGELOG.md", "a", encoding="utf-8") as fh:
            fh.write(f"\n- v{VERSION} | {datetime.now().strftime('%Y-%m-%d')} | {line}\n")
        for src in sorted(HOME_SRC.iterdir()) if HOME_SRC.is_dir() else []:
            if src.is_file() and not secret_name(src.name):
                shutil.copy2(src, home / src.name)
                LOG.say(f"   {src.name} placed in {home}.")

        LOG.say(f"Step 7: switching CURRENT to {NEW} ...")
        write_current(home, NEW)
        switched = True

        LOG.say("Step 8: pointing the tasks 'Smith' and 'Smith Rooms' at the new version ...")
        tasks = True
        problems = set_tasks(home, NEW)
        if problems:
            raise Stop("; ".join(problems))
        LOG.write("OK: apply finished " + datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
        return f"Smith {VERSION} is in place."
    except Exception as exc:
        LOG.say(f"STOPPED: {exc if isinstance(exc, Stop) else type(exc).__name__ + ': ' + str(exc)}.")
        undo(home, old, switched, tasks)
        raise Stop(f"Smith {VERSION} was NOT installed. {old} keeps watching")


def beat(home: Path) -> tuple[str, datetime | None]:
    try:
        data = json.loads((home / "health.json").read_text(encoding="utf-8"))
        ts = datetime.fromisoformat(str(data.get("ts") or data.get("timestamp")))
        if ts.tzinfo is None:
            ts = ts.astimezone()
        return str(data.get("version")), ts
    except (OSError, ValueError, TypeError, AttributeError):
        return "", None


def wait(home: Path) -> str:
    LOG.start(home, f"Smith {VERSION} wait")
    old = old_of(home)
    if read_current(home) != NEW:
        raise Stop(f"CURRENT does not name {NEW}, so there is nothing to wait for")
    LOG.say("Step 9: waiting for the new version to report in (up to 5 minutes) ...")
    run([POWERSHELL, "-NoProfile", "-Command", "Start-ScheduledTask -TaskName 'Smith'"], timeout=60)
    deadline = time.time() + WAIT_SECONDS
    version = ""
    while True:
        version, ts = beat(home)
        if version == VERSION and ts is not None and -120 <= (datetime.now(timezone.utc) - ts).total_seconds() <= FRESH_SECONDS:
            LOG.say(f"   Smith {VERSION} reported in at {ts.astimezone().strftime('%H:%M:%S')}.")
            LOG.write("OK: installed " + datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
            return f"Smith {VERSION} is running."
        if time.time() >= deadline:
            break
        time.sleep(POLL_SECONDS)
    LOG.say(f"STOPPED: Smith {VERSION} did not report in (his heartbeat file says version {version or 'unknown'}).")
    if old:
        undo(home, old, switched=True, tasks=True)
    raise Stop(f"Smith {VERSION} was NOT installed. {old or 'The version before'} keeps watching")


def rollback(home: Path) -> str:
    if read_current(home) != NEW:
        return f"Smith is not on {VERSION}, so there is nothing to undo."
    old = old_of(home)
    if not old:
        raise Stop(f"{memo_path(home)} does not say which version came before. Nothing was changed")
    for need in (home / old / "run_smith.py", python(home, old), python(home, old, True), home / "schedule_smith.ps1"):
        if not need.is_file():
            raise Stop(f"{need} was not found, so Smith cannot go back to {old}. Nothing was changed")
    LOG.start(home, f"Smith {VERSION} rollback")
    write_current(home, old)
    LOG.say(f"CURRENT names {old} again. Setting the tasks for it ...")
    problems = set_tasks(home, old)
    if problems:
        raise Stop(f"CURRENT names {old} again, but " + "; ".join(problems))
    LOG.write("OK: rollback finished " + datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    return (f"Smith runs {old} again. The {NEW} folder and the new launcher files stay (the older version ignores "
            "what it does not know). Flags you accepted are simply reported again.")


def main(argv: list) -> int:
    if len(argv) != 3 or argv[1] not in ("ready", "apply", "wait", "rollback"):
        print(__doc__)
        return 2
    home = Path(argv[2]).resolve()
    try:
        if argv[1] == "ready":
            print("Step 1: checking before anything is changed (read-only) ...")
            for line in ready(home)[1]:
                print("   " + line)
            print("   Ready.")
        else:
            print({"apply": apply, "wait": wait, "rollback": rollback}[argv[1]](home))
        return 0
    except Already as exc:
        print("   " + str(exc))
        return 3
    except Stop as exc:
        text = str(exc).rstrip(".") + "."
        print("STOPPED: " + text)
        LOG.write("STOPPED: " + text)
        return 1
    except Exception as exc:
        print(f"STOPPED: {type(exc).__name__}: {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
