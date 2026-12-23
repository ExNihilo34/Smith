"""Made-up fleets used to show that Smith 1.1.2 WITHOUT a schedule file sees exactly what 1.1.1 saw.

tests/data/findings_111.json holds what Smith 1.1.1 found on these fleets. It was made on the build PC
by running the 1.1.1 code (a copy of Smith_v1.1.1) through run_all() below; test_schedule_smith runs
1.1.2 through the same fleets and compares every finding (key, level, title, detail, where, ...) and
every agent line. Only plain Python and the given Smith modules are used, so 1.1.1 can run this file too.
All files are written under a temporary folder; nothing on the PC is read.
"""

from __future__ import annotations

import copy
import json
import os
from datetime import datetime, timezone
from pathlib import Path

NOW = 1795687200.0  # 2026-11-26 10:00:00 UTC (the same fixed time as tests/helpers.py)

VERSIONS = {"Zapp": "6.0.0", "Meowth": "1.9.2", "Claudia": "3.1.0", "NineS": "1.4.0", "Key": "2.1.0", "Morpheus": "1.1.0"}
HB = {
    "Zapp": "Zapp/releases/Zapp_v6.0.0/health.json",
    "Meowth": "Meowth/health.json",
    "Claudia": "Claudia/health.json",
    "NineS": "NineS_v1.4.0/health.json",
    "Key": "Key_v2.1.0/health.json",
    "Morpheus": "Morpheus/data/health.json",
}


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds")


def put(root: Path, rel: str, content, mtime: float) -> Path:
    path = Path(root) / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, (dict, list)):
        content = json.dumps(content)
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content, encoding="utf-8")
    os.utime(path, (mtime, mtime))
    return path


def fleet(root: Path, now: float, ages: dict | None = None, versions: dict | None = None, drop=()) -> None:
    """Every agent's folders, CURRENT files and heartbeats (age in seconds before now)."""
    ages = ages or {}
    versions = versions or {}
    put(root, "Zapp/CURRENT", "C:\\AI Agent\\Zapp\\releases\\Zapp_v6.0.0\n", NOW - 86400)
    put(root, "Meowth/CURRENT", "Meowth_v1.9.2\r\n", NOW - 86400)
    put(root, "Meowth/Meowth_v1.9.2/README.md", "x", NOW - 86400)
    put(root, "Claudia/CURRENT", "Claudia_v3.1.0\r\n", NOW - 86400)
    put(root, "Claudia_v3.1.0/README.md", "x", NOW - 86400)
    put(root, "NineS/CURRENT", "NineS_v1.4.0\n", NOW - 86400)
    put(root, "Key_v1.0.0/CURRENT", "Key_v2.1.0\n", NOW - 86400)
    put(root, "Morpheus/CURRENT", "Morpheus_v1.1.0\r\n", NOW - 86400)
    put(root, "Morpheus/Morpheus_v1.1.0/README.md", "x", NOW - 86400)
    for name in VERSIONS:
        if name in drop:
            path = Path(root) / HB[name]
            if path.exists():
                path.unlink()
            continue
        ts = now - ages.get(name, 400.0 if name == "Morpheus" else 20.0)
        version = versions.get(name, VERSIONS[name])
        if name == "Morpheus":
            body = {"version": version, "last_check": iso(ts), "messages": 0}
        else:
            body = {"ts": iso(ts), "timestamp": iso(ts), "version": version, "pid": 4321}
        put(root, HB[name], body, ts)
    old = NOW - 18 * 86400
    put(root, "NineS/health.json", {"ts": iso(old), "version": "1.0.0", "pid": 1}, old)
    put(root, "Key_v1.0.0/health.json", {"ts": iso(old), "version": "1.0.0", "pid": 1}, old)
    put(root, "Zapp/data/supervisor.json", {"state": "running", "heartbeat": now - 5, "mode": "live"}, now - 5)


def partners(root: Path, now: float, desks: dict) -> None:
    """The shared folder with sharing on, and desk_<Agent>.json files of the given ages."""
    put(root, "fleet/partners/settings.json",
        {"autonomy": "strategy", "talk": True, "share_data": True, "max_turns_per_day": 10,
         "min_minutes_between_turns": 5, "open_every_hours": 3, "max_changes_per_day": 4}, now - 3600)
    for agent, age in desks.items():
        put(root, f"fleet/partners/desk_{agent}.json",
            {"agent": agent, "time": now - age, "desk": {"what": "made up", "buying_blocked_because": None}}, now - age)


# Each scenario: a list of looks (seconds after NOW, builder(root, now, look number)).
def _healthy(root, now, i):
    fleet(root, now)


def _quiet(root, now, i):
    fleet(root, now, ages={"Key": 1000, "NineS": 1000, "Claudia": 400, "Morpheus": 1900, "Zapp": 2701, "Meowth": 1000})


def _quieter(root, now, i):
    fleet(root, now, ages={"Key": 90000, "NineS": 899, "Claudia": 290, "Morpheus": 1700, "Zapp": 1000, "Meowth": 3000})


def _missing(root, now, i):
    fleet(root, now, drop=("Key", "Claudia"))
    if (Path(root) / "Key_v1.0.0/health.json").exists():
        (Path(root) / "Key_v1.0.0/health.json").unlink()


def _stopped(root, now, i):
    fleet(root, now, ages={"Meowth": 3600, "Zapp": 4000})
    put(root, "Meowth/data/stopped_on_purpose", "", now - 3590)
    put(root, "Zapp/data/supervisor.json", {"state": "stopped", "heartbeat": now - 3990}, now - 3990)


def _mismatch(root, now, i):
    fleet(root, now, versions={"Key": "2.0.1", "Morpheus": "1.0.9"})


def _current(root, now, i):
    fleet(root, now)
    (Path(root) / "NineS/CURRENT").unlink()
    put(root, "Key_v1.0.0/CURRENT", "Key_v9.9.9\n", now - 60)
    put(root, "Claudia/CURRENT", "   \r\n", now - 60)


def _switch(root, now, i):
    fleet(root, now)
    if i >= 1:
        put(root, "Zapp/releases/Zapp_v6.0.1/health.json", {"ts": iso(now - 10), "version": "6.0.1", "pid": 2}, now - 10)
        put(root, "Zapp/CURRENT", "C:\\AI Agent\\Zapp\\releases\\Zapp_v6.0.1\n", now - 30)


def _key_logs(root, now, i):
    fleet(root, now)
    sizes = [500, 100, 600, 50, 700, 20, 900]
    put(root, "Key_v1.0.0/data/bot.err.log", "x" * sizes[i % len(sizes)], now - 5)


def _morpheus_log(root, now, i):
    fleet(root, now, ages={"Morpheus": 3000})
    lines = ["2026-11-26 09:00:00 started\n", "2026-11-26 09:10:00 check failed: boom\n",
             "2026-11-26 09:20:00 sign-in needed\n", "2026-11-26 09:30:00 traceback (most recent call last)\n"]
    put(root, "Morpheus/logs/morpheus.log", "".join(lines[: i + 1]), now - 5)


def _desks(root, now, i):
    fleet(root, now)
    partners(root, now, {"Zapp": 2400, "Key": 2400, "Smith": 9000, "Meowth": 30})


def _empty(root, now, i):
    Path(root).mkdir(parents=True, exist_ok=True)


SCENARIOS = {
    "healthy": [(0, _healthy), (120, _healthy)],
    "quiet": [(0, _quiet), (120, _quiet)],
    "quieter": [(0, _quieter), (120, _quieter)],
    "missing": [(0, _missing), (120, _missing)],
    "stopped": [(0, _stopped), (120, _stopped)],
    "mismatch": [(0, _mismatch), (600, _mismatch), (960, _mismatch)],
    "current": [(0, _current), (120, _current)],
    "switch": [(0, _switch), (120, _switch)],
    "key_logs": [(120 * n, _key_logs) for n in range(7)],
    "morpheus_log": [(0, _morpheus_log), (120, _morpheus_log), (240, _morpheus_log), (360, _morpheus_log)],
    "desks": [(0, _desks), (120, _desks)],
    "empty": [(0, _empty)],
}


def run_all(engine, store_cls, checks, defaults: dict, tmp, extra_cfg=None) -> dict:
    """Run the given checks on every scenario. Returns {scenario: [one result per look]}."""
    out = {}
    for name, looks in SCENARIOS.items():
        root = Path(tmp) / name / "AI Agent"
        home = root / "Smith"
        home.mkdir(parents=True, exist_ok=True)
        cfg = copy.deepcopy(defaults)
        for section, values in (extra_cfg or {}).items():
            cfg.setdefault(section, {}).update(values)
        state = {"state_version": engine.STATE_VERSION}
        results = []
        for i, (offset, build) in enumerate(looks):
            now = NOW + offset
            build(root, now, i)
            ctx = engine.Context(root, store_cls(home), cfg, state, now, False, False)
            for fn in checks:
                fn(ctx)
            results.append({
                "findings": sorted([[f.key, f.agent, f.level, f.title, f.detail, f.where, f.kind, f.confirm, f.stale]
                                    for f in ctx.findings]),
                "agents": {k: dict(sorted(v.items())) for k, v in sorted(ctx.agents.items())},
            })
        out[name] = results
    return normalize(out, tmp)


def normalize(obj, tmp):
    """The same result as plain JSON data, with the temporary folder written as <TMP>."""
    text = json.dumps(obj, sort_keys=True, default=str)
    base = str(Path(tmp))
    for form in {base, base.replace("\\", "/"), json.dumps(base)[1:-1]}:
        text = text.replace(form, "<TMP>")
    return json.loads(text)
