"""Everything Smith writes goes through here, and only inside its own home folder.

This is the lock on the door: ``HomeStore`` refuses any path that is not
inside the Smith home. Only smith.fixer may change a file outside it, and only
when the owner has switched watch-only off.
"""

from __future__ import annotations

import json
import os
import shutil
import time
from pathlib import Path


class OutsideHome(Exception):
    """Raised if any code tries to write outside the Smith home folder."""


class HomeStore:
    def __init__(self, home):
        self.home = Path(home).resolve()

    def path(self, *parts) -> Path:
        target = self.home.joinpath(*parts).resolve()
        if target != self.home and self.home not in target.parents:
            raise OutsideHome(f"refused: {target} is outside {self.home}")
        return target

    def _ready(self, *parts) -> Path:
        target = self.path(*parts)
        target.parent.mkdir(parents=True, exist_ok=True)
        return target

    def write_text(self, text: str, *parts) -> Path:
        target = self._ready(*parts)
        tmp = target.with_name(target.name + ".tmp")
        with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        for attempt in range(5):
            try:
                os.replace(tmp, target)
                break
            except PermissionError:
                if attempt == 4:
                    raise
                time.sleep(0.1)
        return target

    def write_bytes(self, data: bytes, *parts) -> Path:
        target = self._ready(*parts)
        tmp = target.with_name(target.name + ".tmp")
        with open(tmp, "wb") as handle:
            handle.write(data)
        os.replace(tmp, target)
        return target

    def write_json(self, data, *parts) -> Path:
        return self.write_text(json.dumps(data, indent=1, sort_keys=True, default=str), *parts)

    def append_line(self, line: str, *parts) -> Path:
        target = self._ready(*parts)
        with open(target, "a", encoding="utf-8", newline="\n") as handle:
            handle.write(line.rstrip("\n") + "\n")
        return target

    def append_jsonl(self, row: dict, *parts) -> Path:
        return self.append_line(json.dumps(row, sort_keys=True, default=str), *parts)

    def trim_lines(self, max_bytes: int, *parts) -> None:
        """Keep a growing file from growing forever: when too big, keep the newer half."""
        target = self.path(*parts)
        try:
            if target.stat().st_size <= max_bytes:
                return
            lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return
        self.write_text("\n".join(lines[len(lines) // 2:]) + "\n", *parts)

    def copy_in(self, source, *parts) -> Path | None:
        """Copy another agent's file INTO the Smith home (the source is only read)."""
        target = self._ready(*parts)
        try:
            shutil.copyfile(source, target)
        except FileNotFoundError:
            try:
                target.unlink()
            except OSError:
                pass
            return None
        return target

    def remove(self, *parts) -> None:
        try:
            self.path(*parts).unlink()
        except OSError:
            pass

    def exists(self, *parts) -> bool:
        return self.path(*parts).exists()
