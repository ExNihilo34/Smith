"""Copies exactly what the last git commit holds into a clean folder, ready for install_smith.py.

    python -B tools\\make_package.py <empty or new folder>

Why from the commit and not from the working folder: on 2026-12-23 a too-wide .gitignore line had kept three test
data files out of git without anyone noticing. Installing from the commit means the installer's self-tests run on
precisely what gets pushed, so a file that is missing from git fails the install instead of failing later.
Only the files a version folder needs are taken (no notes, no logs, nothing from the Smith home).
"""

from __future__ import annotations

import io
import subprocess
import sys
import tarfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
PARTS = ("smith", "tests", "tools", "home", "run_smith.py", "requirements.txt", "USER_GUIDE.txt", "CHANGELOG_LINE.txt",
         "CHANGELOG.md")


def main(argv) -> int:
    if len(argv) != 2:
        print(__doc__)
        return 2
    target = Path(argv[1]).resolve()
    if target.exists() and any(target.iterdir()):
        print(f"STOPPED: {target} is not empty.")
        return 1
    dirty = subprocess.run(["git", "status", "--porcelain"], cwd=REPO, capture_output=True, text=True).stdout.strip()
    if dirty:
        print("STOPPED: there are changes that are not committed yet. Commit first, then package.")
        return 1
    done = subprocess.run(["git", "archive", "--format=tar", "HEAD", *PARTS], cwd=REPO, capture_output=True)
    if done.returncode != 0:
        print("STOPPED: git could not export the commit: " + done.stderr.decode("utf-8", "replace").strip())
        return 1
    target.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(done.stdout)) as tar:
        tar.extractall(target, filter="data")
    count = sum(1 for p in target.rglob("*") if p.is_file())
    print(f"{count} files from the last commit are in {target}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
