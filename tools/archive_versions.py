"""Packs outdated Smith version folders into zips and removes the unpacked copies, safely.

    python -B tools\\archive_versions.py <Smith home> [--keep N] [--dry-run]

What it does, for every folder named Smith_vX.Y.Z in the home:
  * It never touches the version named in CURRENT, nor the N newest other versions (default 1, so the installer's
    "go back one version" still works), nor anything that is not a version folder.
  * Each other version is zipped to <home>\\backups\\Smith_vX.Y.Z_code.zip. The Python environment (.venv) and the
    __pycache__ folders are left out: they are not part of the version and are rebuilt by the installer.
  * The zip is then opened and checked file by file (names, sizes and check sums) against the folder.
    Only when every file matches is the unpacked folder removed. If anything differs, nothing is removed.

To bring a version back: unzip it into the home as Smith_vX.Y.Z and run the installer's `rollback`, or ask Claude.
"""

from __future__ import annotations

import re
import shutil
import sys
import zipfile
import zlib
from pathlib import Path

VERSION_DIR = re.compile(r"^Smith_v(\d+)\.(\d+)\.(\d+)$")
SKIP_DIRS = {".venv", "__pycache__"}


def versions(home: Path) -> list[tuple[tuple, Path]]:
    """[(version tuple, folder)] for every version folder in the home, oldest first."""
    out = []
    for child in home.iterdir():
        m = VERSION_DIR.match(child.name)
        if m and child.is_dir():
            out.append((tuple(int(g) for g in m.groups()), child))
    return sorted(out)


def current(home: Path) -> str:
    try:
        return (home / "CURRENT").read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def plan(home: Path, keep: int = 1) -> tuple[list[Path], list[Path]]:
    """(folders to archive, folders to keep). Without a readable CURRENT nothing is archived at all."""
    found = versions(home)
    cur = current(home)
    if not cur or not any(folder.name == cur for _v, folder in found):
        return [], [folder for _v, folder in found]
    others = [folder for _v, folder in found if folder.name != cur]
    kept = others[len(others) - keep:] if keep > 0 else []
    return [f for f in others if f not in kept], kept + [home / cur]


def code_files(folder: Path) -> list[Path]:
    out = []
    for path in folder.rglob("*"):
        rel = path.relative_to(folder)
        if any(part in SKIP_DIRS for part in rel.parts) or path.suffix == ".pyc":
            continue
        if path.is_file():
            out.append(path)
    return sorted(out)


def crc_of(path: Path) -> int:
    crc = 0
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            crc = zlib.crc32(block, crc)
    return crc & 0xFFFFFFFF


def matches(zip_path: Path, folder: Path) -> tuple[bool, str]:
    """True when the zip opens, passes its own check and holds exactly the folder's code files, byte for byte."""
    try:
        with zipfile.ZipFile(zip_path) as zf:
            bad = zf.testzip()
            if bad is not None:
                return False, f"{bad} is damaged inside the zip"
            inside = {info.filename: info for info in zf.infolist() if not info.is_dir()}
    except (OSError, zipfile.BadZipFile) as exc:
        return False, f"the zip does not open ({type(exc).__name__})"
    files = code_files(folder)
    names = {folder.name + "/" + f.relative_to(folder).as_posix(): f for f in files}
    if set(names) != set(inside):
        return False, f"the zip holds {len(inside)} files, the folder {len(names)}"
    for name, path in names.items():
        if inside[name].file_size != path.stat().st_size or inside[name].CRC != crc_of(path):
            return False, f"{name} differs between the zip and the folder"
    return True, f"{len(names)} files match"


def archive_one(folder: Path, backups: Path) -> tuple[bool, str, int]:
    """Zip one version folder, check the zip, remove the folder. Returns (done, words, bytes freed)."""
    target = backups / f"{folder.name}_code.zip"
    backups.mkdir(parents=True, exist_ok=True)
    if target.exists():
        ok, why = matches(target, folder)
        if not ok:                          # an older, different zip of the same name is never overwritten
            target = backups / f"{folder.name}_code_2.zip"
    if not target.exists():
        part = target.with_suffix(".part")
        try:
            with zipfile.ZipFile(part, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
                for path in code_files(folder):
                    zf.write(path, folder.name + "/" + path.relative_to(folder).as_posix())
            part.replace(target)
        except OSError as exc:
            part.unlink(missing_ok=True)
            return False, f"{folder.name}: could not write the zip ({exc}). Nothing was removed.", 0
    ok, why = matches(target, folder)
    if not ok:
        return False, f"{folder.name}: the zip failed its check ({why}). Nothing was removed.", 0
    size = sum(p.stat().st_size for p in folder.rglob("*") if p.is_file())
    try:
        shutil.rmtree(folder)
    except OSError as exc:
        return False, (f"{folder.name}: zipped and checked ({target.name}), but Windows would not remove the folder "
                       f"({type(exc).__name__}: a file in it is in use). Try again later."), 0
    return True, f"{folder.name}: packed into backups\\{target.name} ({why}), folder removed.", size


def run(home: Path, keep: int = 1, dry_run: bool = False, say=print) -> int:
    home = Path(home)
    if not (home / "CURRENT").is_file():
        say(f"STOPPED: {home} has no CURRENT file, so I cannot tell which version is in use. Nothing was changed.")
        return 1
    todo, kept = plan(home, keep)
    say("Kept as they are: " + (", ".join(f.name for f in kept) or "nothing"))
    if not todo:
        say("Nothing to pack.")
        return 0
    freed, failed = 0, 0
    for folder in todo:
        if dry_run:
            say(f"{folder.name}: would be packed into backups\\{folder.name}_code.zip")
            continue
        ok, words, size = archive_one(folder, home / "backups")
        say(words)
        freed += size
        failed += 0 if ok else 1
    if not dry_run:
        say(f"Freed {freed / 1_048_576:.0f} MB." + (f" {failed} folder(s) were left as they are." if failed else ""))
    return 1 if failed else 0


def main(argv) -> int:
    rest, keep, dry = list(argv[1:]), 1, False
    if "--dry-run" in rest:
        rest.remove("--dry-run")
        dry = True
    if "--keep" in rest:
        at = rest.index("--keep")
        try:
            keep = max(0, int(rest[at + 1]))
        except (IndexError, ValueError):
            print(__doc__)
            return 2
        del rest[at:at + 2]
    if len(rest) != 1 or rest[0].startswith("--"):
        print(__doc__)
        return 2
    return run(Path(rest[0]), keep, dry)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
