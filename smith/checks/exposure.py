"""What the fleet exposes (new in 2.0.0): programs that listen for connections, things set to start by
themselves, and a few Windows settings 1.x did not ask about.

Windows is asked with ONE PowerShell call per round (every ``exposure.minutes``), not one per question. Between
rounds the last answers are repeated so open flags stay open. "Check now" never asks Windows itself: it shows
the answers of the last real look. Command lines are redacted before they are remembered or shown.
"""

from __future__ import annotations

import json
import logging
import os
import re
from pathlib import Path

from smith import util
from smith.checks import security

log = logging.getLogger("smith")
AGENT = "Smith"

QUICK_PS = r"""
$ErrorActionPreference='SilentlyContinue'
$l=@(Get-NetTCPConnection -State Listen | Select-Object LocalAddress,LocalPort,OwningProcess)
$ids=@($l | ForEach-Object { $_.OwningProcess } | Sort-Object -Unique)
$p=@(Get-CimInstance Win32_Process | Where-Object { $ids -contains $_.ProcessId } | Select-Object ProcessId,Name,ExecutablePath,CommandLine)
$t=@(Get-ScheduledTask | Where-Object { $_.TaskPath -notlike '\Microsoft\*' } | ForEach-Object { [pscustomobject]@{ Name=$_.TaskName; Path=$_.TaskPath; Run=(@($_.Actions | ForEach-Object { ([string]$_.Execute + ' ' + [string]$_.Arguments).Trim() }) -join ' ; '); Dir=(@($_.Actions | ForEach-Object { [string]$_.WorkingDirectory } | Where-Object { $_ }) -join ' ; ') } })
$r=@()
foreach($k in 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run','HKLM:\Software\Microsoft\Windows\CurrentVersion\Run','HKLM:\Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Run'){ $i=Get-ItemProperty $k; if($i){ $i.PSObject.Properties | Where-Object { $_.Name -notlike 'PS*' } | ForEach-Object { $r += [pscustomobject]@{ Key=$k; Name=$_.Name; Run=[string]$_.Value } } } }
[pscustomobject]@{ ok=$true; listeners=$l; procs=$p; tasks=$t; runkeys=$r } | ConvertTo-Json -Depth 4 -Compress
"""

POSTURE_PS = r"""
$ErrorActionPreference='SilentlyContinue'
$uac=(Get-ItemProperty 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System').EnableLUA
$rdp=(Get-ItemProperty 'HKLM:\System\CurrentControlSet\Control\Terminal Server').fDenyTSConnections
$hf=(Get-HotFix | Where-Object { $_.InstalledOn } | Sort-Object InstalledOn -Descending | Select-Object -First 1).InstalledOn
$mp=Get-MpComputerStatus
$g=(Get-LocalUser -Name Guest).Enabled
$d=$null; if($hf){ $d=[int]((Get-Date) - $hf).TotalDays }
$fp=@(Get-NetFirewallProfile); $fw=$null; if($fp.Count){ $fw=@($fp | Where-Object { -not $_.Enabled } | ForEach-Object { [string]$_.Name }) -join ',' }
[pscustomobject]@{ ok=$true; uac=$uac; rdp_deny=$rdp; update_age_days=$d; tamper=$mp.IsTamperProtected; guest=$g; fw_off=$fw; realtime=$mp.RealTimeProtectionEnabled; av_mode=[string]$mp.AMRunningMode; defs_age_days=$mp.AntivirusSignatureAge } | ConvertTo-Json -Compress
"""


def ask_windows(script: str, timeout: int = 90):
    """Run one read-only PowerShell script and return its JSON answer as a dict, or None."""
    code, out = security.RUN(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], timeout=timeout)
    if code != 0 or not out.strip():
        return None
    for line in reversed(out.strip().splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                data = json.loads(line)
            except ValueError:
                return None
            return data if isinstance(data, dict) else None
    return None


ASK = ask_windows


def host_allowed() -> bool:
    """False inside the self-tests (tests/__init__.py sets SMITH_NO_HOST), so a test never asks the real PC."""
    return not os.environ.get("SMITH_NO_HOST")


def _rows(value) -> list:
    """PowerShell writes a list of one as a single object."""
    if isinstance(value, dict):
        return [value]
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


# ---------------------------------------------------------------------------- listeners
def _reach(addr: str) -> str:
    """'local' (this PC only), 'tailnet' (your own Tailscale devices) or 'network' (any device that can reach the PC)."""
    a = str(addr or "").strip().lower()
    if a in ("::1",) or a.startswith("127."):
        return "local"
    m = re.match(r"^100\.(\d+)\.", a)
    if m and 64 <= int(m.group(1)) <= 127:
        return "tailnet"
    if a.startswith("fd7a:115c:a1e0"):
        return "tailnet"
    return "network"


def _fleet_part(root: Path, text: str) -> str | None:
    """The first folder under the fleet folder that a command line names ('Apps', 'NineS', ...), or None."""
    low, base = str(text or "").lower().replace("/", "\\"), str(root).lower().rstrip("\\")
    alt = util.DEFAULT_ROOT.lower()
    for b in {base, alt}:
        i = low.find(b + "\\")
        if i >= 0:
            rest = str(text).replace("/", "\\")[i + len(b) + 1:]
            return re.split(r"[\\\"' ]", rest, maxsplit=1)[0] or None
    return None


def listeners(ctx, data: dict, mem: dict) -> list[dict]:
    root = Path(ctx.root)
    procs = {p.get("ProcessId"): p for p in _rows(data.get("procs"))}
    fleet, others = {}, set()
    for row in _rows(data.get("listeners")):
        port = util.num(row.get("LocalPort"))
        reach = _reach(row.get("LocalAddress"))
        if port is None or reach == "local":
            continue
        port = int(port)
        proc = procs.get(row.get("OwningProcess")) or {}
        name = str(proc.get("Name") or "an unknown program")
        part = _fleet_part(root, f"{proc.get('ExecutablePath') or ''} {proc.get('CommandLine') or ''}")
        if part:
            old = fleet.get((part, port))
            if old is None or (old == "tailnet" and reach == "network"):
                fleet[(part, port)] = reach
        elif port < 49152:                       # the high ports are short-lived
            others.add(f"{name.lower()}:{port}")

    out = []
    open_ones = sorted(k for k, reach in fleet.items() if reach == "network")
    if open_ones:
        n = len(open_ones)
        lines = "\n".join(f"• {part}: port {port}" for part, port in open_ones[:10])
        tail = sorted(k for k, reach in fleet.items() if reach == "tailnet")
        extra = ("\nOnly your own Tailscale devices can reach: " + ", ".join(f"{p} port {q}" for p, q in tail) + "."
                 if tail else "")
        out.append(dict(key="exposure.fleet_listeners", level="warning", count=n,
                        title=("1 fleet program accepts connections from other devices" if n == 1
                               else f"{n} fleet programs accept connections from other devices"),
                        detail=("Anything on the same network can try to talk to them. That is fine for the ones "
                                "you use from your phone; accept the flag (accept_smith.bat) and I only speak "
                                "again when a new one appears.\n" + lines + extra)))
    known = mem.get("other_listeners")
    if isinstance(known, list):
        new = sorted(others - set(known))
        for item in new[:5]:
            name, port = item.rsplit(":", 1)
            ctx.event(f"exposure.new_listener.{util.sha(item)}", AGENT, "info",
                      f"A program started listening for connections: {name} on port {port}",
                      "Not part of the fleet. Nothing to do if you installed it.")
    mem["other_listeners"] = sorted(others | set(known or []))[-400:]
    return out


# ---------------------------------------------------------------------------- things that start by themselves
_GUID = re.compile(r"\{?[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\}?", re.I)
_SID = re.compile(r"s-1-5-[\d-]+", re.I)
_VER = re.compile(r"\d+(?:[._]\d+)+")


_ARG = re.compile(r"(?i)((?:key|token|secret|passw(?:or)?d|pwd|auth\w*|credential\w*)[\"']?\s*[=: ]\s*[\"']?)[^\s\"']+")


def show_command(text: str, limit: int = 160) -> str:
    """A command line safe to show: anything that looks like a key or a password argument is hidden."""
    return util.clip(_ARG.sub(r"\1[hidden]", util.redact(text)), limit)


def normalise(text: str) -> str:
    """A command line with the parts that change on every update taken out (ids, version numbers)."""
    out = _GUID.sub("{id}", str(text or ""))
    out = _SID.sub("sid", out)
    out = _VER.sub("#", out)
    return " ".join(out.lower().split())


_DOES_NOTHING = re.compile(r'^"?(?:%systemroot%\\system32\\|[a-z]:\\windows\\system32\\)?cmd(?:\.exe)?"?\s+/c\s+rem$', re.I)


def does_nothing(cmd: str) -> bool:
    """True only for the one command that provably starts nothing: `cmd /c rem` with nothing after it.

    Builders leave such tasks behind as switched-off placeholders. Anything after `rem`, any other program and
    any other switch is NOT this, so a task that is later given a real command is flagged as changed."""
    return bool(_DOES_NOTHING.match(" ".join(str(cmd or "").split())))


def autostarts(ctx, data: dict, mem: dict) -> list[dict]:
    root = Path(ctx.root)
    now_set = {}
    for t in _rows(data.get("tasks")):
        ident = normalise(f"task:{t.get('Path') or ''}{t.get('Name') or ''}")
        now_set[ident] = (str(t.get("Name") or "a task"), str(t.get("Run") or ""), str(t.get("Dir") or ""))
    for r in _rows(data.get("runkeys")):
        hive = "you" if str(r.get("Key", "")).upper().startswith("HKCU") else "everyone"
        ident = normalise(f"run:{hive}:{r.get('Name') or ''}")
        now_set[ident] = (str(r.get("Name") or "a program"), str(r.get("Run") or ""), "")

    base = mem.get("autostart")
    if not isinstance(base, dict):            # the first round only remembers
        mem["autostart"] = {k: normalise(cmd) for k, (_n, cmd, _d) in now_set.items()}
        mem["autostart_pending"] = {}
        return []
    pending = mem.setdefault("autostart_pending", {})
    for ident, (name, cmd, folder) in now_set.items():
        norm = normalise(cmd)
        if base.get(ident) == norm:
            pending.pop(ident, None)
            continue
        what = "new" if ident not in base else "changed"
        shown = show_command(cmd)
        # 3.7.0: a task that starts inside the fleet folder is a fleet task even when its command names no folder
        # ("pythonw -B lookout.py" started in C:\AI Agent\Lookout\...). Before, those were called "not fleet programs".
        if _fleet_part(root, cmd) or _fleet_part(root, folder.rstrip("\\") + "\\"):
            base[ident] = norm                 # the fleet's own tasks change with every update: told once, accepted
            pending.pop(ident, None)
            ctx.event(f"autostart.fleet.{util.sha(ident + norm)}", AGENT, "info",
                      f"A fleet task is {what}: {name}", f"It starts: `{shown}`")
        elif does_nothing(cmd):                # 3.19.0: a placeholder task is news once, not a warning that stays
            base[ident] = norm
            pending.pop(ident, None)
            ctx.event(f"autostart.inert.{util.sha(ident + norm)}", AGENT, "info",
                      f"A task that does nothing is {what}: {name}",
                      f"It runs `{shown}`, which starts nothing. If it is ever changed to start a program, I will tell you.")
        else:
            pending[ident] = {"name": name, "what": what, "norm": norm, "shown": shown, "folder": folder,
                              "since": pending.get(ident, {}).get("since", ctx.now)}
    for ident in [k for k in pending if k not in now_set]:
        del pending[ident]                     # it is gone again
    for ident in [k for k in base if k not in now_set and not k.startswith("keep:")]:
        del base[ident]
    if not pending:
        return []
    rows = sorted(pending.values(), key=lambda r: r["since"])
    n = len(rows)
    lines = "\n".join(f"• {r['name']} ({r['what']}): `{r['shown']}`"
                      + (f" started in {r['folder']}" if r.get("folder") else "") for r in rows[:8])
    return [dict(key="autostart.new", level="warning", count=n,
                 title=("Something new is set to start by itself" if n == 1
                        else f"{n} new things are set to start by themselves"),
                 detail=("These are not fleet programs. If you installed them, double-click approve_smith.bat "
                         "and I will not mention them again.\n" + lines + (f"\n• and {n - 8} more" if n > 8 else "")))]


def approve_autostarts(state: dict) -> int:
    """The owner says the pending autostarts are fine (approve_smith.bat). Returns how many."""
    mem = state.setdefault("x2", {}).setdefault("exposure", {})
    pending = mem.get("autostart_pending") or {}
    base = mem.setdefault("autostart", {})
    for ident, rec in pending.items():
        base[ident] = rec.get("norm", "")
    n = len(pending)
    mem["autostart_pending"] = {}
    for item in list(mem.get("items") or []):
        if item.get("key") == "autostart.new":
            mem["items"].remove(item)
    return n


# ---------------------------------------------------------------------------- Windows settings
def posture(ctx, data: dict) -> list[dict]:
    cfg = ctx.cfg["exposure"]
    out = []
    if data.get("uac") in (0, "0", False):
        out.append(dict(key="posture.uac_off", level="critical", title="User Account Control is switched OFF",
                        detail="Any program can now change Windows without asking you. Start > type UAC > "
                               "Change User Account Control settings > move the slider up."))
    if data.get("rdp_deny") in (0, "0", False):
        out.append(dict(key="posture.rdp_on", level="warning", title="Remote Desktop is switched on",
                        detail="Another device could sign in to this PC with your password. "
                               "Settings > System > Remote Desktop: Off, unless you use it."))
    age = util.num(data.get("update_age_days"))
    if age is not None and age > float(cfg.get("update_age_days", 60)):
        out.append(dict(key="posture.updates_old", level="warning",
                        title=f"Windows has not installed an update for {int(age)} days",
                        detail="Settings > Windows Update > Check for updates, then restart when it asks."))
    if data.get("tamper") is False:
        out.append(dict(key="posture.tamper_off", level="warning", title="Defender's Tamper Protection is off",
                        detail="Other programs could switch Defender off. Windows Security > Virus & threat "
                               "protection > Manage settings > Tamper Protection: On."))
    if data.get("guest") is True:
        out.append(dict(key="posture.guest_on", level="warning", title="The Windows Guest account is switched on",
                        detail="Anyone at the keyboard can sign in without a password. Ask Claude to switch it off."))
    off = firewall_off(data)
    if off:
        every = len(off) >= 3
        out.append(dict(key="posture.firewall_off", level="critical" if every else "warning",
                        title="The Windows firewall is switched OFF" if every
                        else f"The Windows firewall is off for {util.join_words(off)} networks",
                        detail="Other devices on the network can reach programs on this PC. Windows Security > "
                               "Firewall & network protection > switch every network type On."))
    if data.get("realtime") is False and defender_is_the_antivirus(data):
        out.append(dict(key="posture.realtime_off", level="critical", title="Defender's real-time protection is OFF",
                        detail="Nothing checks files as they arrive or run. Windows Security > Virus & threat "
                               "protection > Manage settings > Real-time protection: On."))
    defs = util.num(data.get("defs_age_days"))
    if defs is not None and defs > float(cfg.get("defs_age_days", 7)) and defender_is_the_antivirus(data):
        out.append(dict(key="posture.defs_old", level="warning",
                        title=f"Defender's virus list is {int(defs)} days old",
                        detail="New threats are not recognised. Windows Security > Virus & threat protection > "
                               "Protection updates > Check for updates."))
    return out


FIREWALL_WORDS = {"domain": "work", "private": "home", "public": "public"}


def firewall_off(data: dict) -> list[str]:
    """The network types whose firewall is off, in plain words. Empty when all are on or Windows did not say."""
    text = data.get("fw_off")
    if not isinstance(text, str):
        return []
    return [FIREWALL_WORDS.get(part.strip().lower(), part.strip()) for part in text.split(",") if part.strip()]


def defender_is_the_antivirus(data: dict) -> bool:
    """False when another antivirus is installed: Windows then puts Defender in passive mode on purpose."""
    return "passive" not in str(data.get("av_mode") or "").lower()


def facts(ctx, data: dict) -> list[dict]:
    """What Windows answered, as a short list for the app: {name, state: ok/bad/unknown, words}."""
    cfg = ctx.cfg["exposure"]

    def row(name, good, yes, no):
        state = "unknown" if good is None else ("ok" if good else "bad")
        return {"name": name, "state": state, "words": {"ok": yes, "bad": no, "unknown": "Windows did not say"}[state]}

    def flag(value, good_when):
        if value in (0, 1, "0", "1", True, False):
            return (str(value) in ("1", "True")) == good_when
        return None

    age, defs = util.num(data.get("update_age_days")), util.num(data.get("defs_age_days"))
    ours = defender_is_the_antivirus(data)
    off = firewall_off(data)
    return [
        row("Firewall", None if not isinstance(data.get("fw_off"), str) else not off, "on for every network type",
            "off for " + util.join_words(off) + " networks"),
        row("Antivirus (Defender)", flag(data.get("realtime"), True) if ours else True,
            "checking files as they arrive" if ours else "another antivirus is in charge", "real-time protection is off"),
        row("Virus list", None if defs is None or not ours else defs <= float(cfg.get("defs_age_days", 7)),
            "updated today" if defs == 0 else f"{int(defs or 0)} days old", f"{int(defs or 0)} days old"),
        row("Tamper Protection", flag(data.get("tamper"), True), "on", "off"),
        row("Windows updates", None if age is None else age <= float(cfg.get("update_age_days", 60)),
            f"last installed {int(age or 0)} days ago", f"none for {int(age or 0)} days"),
        row("User Account Control", flag(data.get("uac"), True), "on", "off"),
        row("Remote Desktop", flag(data.get("rdp_deny"), True), "off", "on"),
        row("Guest account", flag(data.get("guest"), False), "off", "on"),
    ]


# ---------------------------------------------------------------------------- the check
def run(ctx) -> None:
    cfg = ctx.cfg.get("exposure", {})
    mem = ctx.state.setdefault("x2", {}).setdefault("exposure", {})
    may_ask = security.IS_WINDOWS and getattr(ctx, "can_act", False) and host_allowed()
    if may_ask and ctx.now - mem.get("at", 0) >= float(cfg.get("minutes", 30)) * 60:
        mem["at"] = ctx.now
        data = ASK(QUICK_PS)
        if util.is_dict(data) and data.get("ok"):
            items = []
            if cfg.get("listeners", True):
                items += listeners(ctx, data, mem)
            if cfg.get("autostart", True):
                items += autostarts(ctx, data, mem)
            mem["items"] = items
            mem["answered"] = ctx.now
        else:
            log.info("exposure: Windows gave no answer this round; the last answers are kept.")
    due = ctx.now - mem.get("posture_at", 0) >= float(cfg.get("posture_hours", 6)) * 3600
    first = "pc" not in mem and ctx.now - mem.get("posture_at", 0) >= 600        # 3.3.0: fill the app's list soon
    if may_ask and cfg.get("posture", True) and (due or first):
        mem["posture_at"] = ctx.now
        data = ASK(POSTURE_PS)
        if util.is_dict(data) and data.get("ok"):
            mem["posture"] = posture(ctx, data)
            mem["pc"] = {"at": ctx.now, "facts": facts(ctx, data)}
    for item in list(mem.get("items") or []) + list(mem.get("posture") or []):
        ctx.flag(item["key"], AGENT, item["level"], item["title"], item.get("detail", ""), item.get("where", ""),
                 count=int(item.get("count") or 1))
