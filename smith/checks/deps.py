"""Known security holes in the add-ons the agents use (new in 2.0.0).

Once a day Smith lists the Python add-ons installed for each agent's version in use (names and version numbers
only, read from the folder names in its site-packages) and asks the public OSV database (api.osv.dev, run by
Google's open-source security team) which of them have a published security hole. Nothing about you, your keys
or your files is sent: only lines such as "requests 2.31.0". No internet, no answer: nothing is flagged and the
last answer is kept.
"""

from __future__ import annotations

import json
import logging
import os
import re
import urllib.request
from pathlib import Path

from smith import fleetmap, util

log = logging.getLogger("smith")
AGENT = "Smith"
OSV_URL = "https://api.osv.dev/v1/querybatch"
DIST = re.compile(r"^(?P<name>[A-Za-z0-9][A-Za-z0-9._]*)-(?P<ver>\d[^-]*)\.dist-info$")
SKIP = {"pip", "setuptools", "wheel"}
MAX_PACKAGES = 400


def installed(code_dir: Path) -> list[tuple[str, str]]:
    """(name, version) of every add-on in the version folder's own Python, from folder names only."""
    out = set()
    for venv in (".venv", "venv"):
        site = Path(code_dir) / venv / "Lib" / "site-packages"
        try:
            names = [p.name for p in site.iterdir() if p.is_dir()]
        except OSError:
            continue
        for name in names:
            m = DIST.match(name)
            if m and m.group("name").lower() not in SKIP:
                out.add((m.group("name").replace("_", "-").lower(), m.group("ver")))
    return sorted(out)


def fetch(queries: list[dict], timeout: int = 20):
    """POST the batch to OSV. Returns the list of results (one per query) or None."""
    body = json.dumps({"queries": queries}).encode("utf-8")
    req = urllib.request.Request(OSV_URL, data=body, headers={"Content-Type": "application/json",
                                                              "User-Agent": "smith-security-agent"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read(4_000_000).decode("utf-8"))
    except Exception as exc:                      # no internet is not a problem worth a flag
        log.info("deps: OSV did not answer (%s).", type(exc).__name__)
        return None
    results = data.get("results") if isinstance(data, dict) else None
    return results if isinstance(results, list) else None


FETCH = fetch


def host_allowed() -> bool:
    """False inside the self-tests (tests/__init__.py sets SMITH_NO_HOST), so a test never uses the internet."""
    return not os.environ.get("SMITH_NO_HOST")


def check(ctx) -> list[dict] | None:
    root = Path(ctx.root)
    per_agent = {}
    for name in fleetmap.AGENTS:
        places = {fleetmap.code_dir(root, name), fleetmap.home(root, name)} - {None}     # some keep their Python in the home
        pkgs = sorted({p for place in places for p in installed(place)})
        if pkgs:
            per_agent[name] = pkgs
    every = sorted({p for pkgs in per_agent.values() for p in pkgs})[:MAX_PACKAGES]
    if not every:
        return []
    results = FETCH([{"package": {"name": n, "ecosystem": "PyPI"}, "version": v} for n, v in every])
    if results is None or len(results) != len(every):
        return None
    holes = {}
    for pkg, res in zip(every, results):
        vulns = res.get("vulns") if isinstance(res, dict) else None
        ids = [str(v.get("id")) for v in vulns if isinstance(v, dict) and v.get("id")] if isinstance(vulns, list) else []
        if ids:
            holes[pkg] = ids
    out = []
    for name, pkgs in per_agent.items():
        bad = [(p, holes[p]) for p in pkgs if p in holes]
        if not bad:
            continue
        n = len(bad)
        lines = "\n".join(f"• {p[0]} {p[1]} ({', '.join(ids[:2])}{' and more' if len(ids) > 2 else ''})"
                          for p, ids in bad[:8])
        out.append(dict(key=f"deps.{name}", agent=name, level="warning", count=n,
                        title=(f"{name} uses an add-on with a known security hole" if n == 1
                               else f"{name} uses {n} add-ons with known security holes"),
                        detail=("Published holes are the ones attackers try first. Ask Claude to upgrade these "
                                "in the agent's next update.\n" + lines + (f"\n• and {n - 8} more" if n > 8 else ""))))
    return out


def run(ctx) -> None:
    cfg = ctx.cfg.get("deps", {})
    mem = ctx.state.setdefault("x2", {}).setdefault("deps", {})
    if (getattr(ctx, "can_act", False) and host_allowed()
            and ctx.now - mem.get("at", 0) >= float(cfg.get("hours", 24)) * 3600):
        items = check(ctx)
        if items is None:
            mem["at"] = ctx.now - float(cfg.get("hours", 24)) * 3600 + 3600      # try again in an hour
        else:
            mem["at"] = ctx.now
            mem["items"] = items
    for item in mem.get("items") or []:
        ctx.flag(item["key"], item.get("agent", AGENT), item["level"], item["title"], item.get("detail", ""),
                 count=int(item.get("count") or 1))
