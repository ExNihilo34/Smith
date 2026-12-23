"""Commands. Run as:  python -m smith <command> --home "C:\\AI Agent\\Smith"

  tick        one look at the fleet (this is what the scheduled task runs)
  check       show what Smith sees right now; posts nothing, remembers nothing
  status      show the result of the last look
  setup       paste the Discord web hook address and send a test message
  test-alert  send a test message to Discord
  doctor      self-check
  backtest    the old AnomalyFlagger benchmark
  fixes       list the fixes Smith made (only when watch-only is off)
  undo ID     put back what fix ID changed
  approve     accept the startup scripts as they are now (after you or Claude changed one on purpose)
  mode        show watch-only or fixing; "mode watch" / "mode fix" switches it
  rooms       Smith in #break_room and #meeting_room (the "Smith Rooms" task runs this; it keeps running)
  setup-rooms give Smith its Discord bot token and Anthropic key, and find the rooms
  accept      (2.0.0) list the open flags; "accept N [DAYS]" = I know, leave it; "accept undo N" takes it back
  advice      (2.0.0) the security score and what to do next, in plain words
  app         (3.0.0) open Smith's desktop app (it replaced the browser page of 2.0.0)
  brief       (2.0.0) Smith's own numbers for the weekly iteration
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import traceback
from pathlib import Path

import re
import tomllib

from smith import (__version__, advice, agent_schedule, backtest, config, engine, fixer, fleetmap, notify,
                   plans, telemetry, triage, util)
from smith.store import HomeStore, OutsideHome

MARK = {"critical": "[!!]", "warning": "[! ]", "info": "[i ]"}


def default_home() -> Path:
    env = os.environ.get("SMITH_HOME")
    if env:
        return Path(env)
    # The code folder (Smith_v1.0.0) sits inside the home folder.
    return Path(__file__).resolve().parents[2]


def _say(text: str = "") -> None:
    try:
        print(text)
    except UnicodeEncodeError:
        print(text.encode("ascii", "replace").decode("ascii"))


def _plain(text: str) -> str:
    return text.replace("**", "").replace("`", "")


def cmd_tick(args) -> int:
    home = Path(args.home)
    try:
        result = engine.tick(home, root=args.root)
    except Exception as exc:
        # Last line of defence: write the reason where the owner (or Claude) can find it.
        try:
            HomeStore(home).append_line(
                f"{time.strftime('%Y-%m-%d %H:%M:%S')} look failed: {type(exc).__name__}: {util.quote_line(exc)}\n"
                + util.redact(traceback.format_exc()), "logs", "crash.log")
            HomeStore(home).trim_lines(500_000, "logs", "crash.log")
        except Exception:
            pass
        return 1
    if args.verbose:
        _say(f"Look done. New items: {len(result.get('items', []))}.")
    return 0


def cmd_check(args) -> int:
    home = Path(args.home)
    ctx, findings = engine.look_once(home, root=args.root)
    _say(f"Smith {__version__} - what I see right now")
    _say(f"Fleet folder: {ctx.root}")
    _say("(This is only a look. Nothing is posted, changed or remembered.)")
    _say()
    if not ctx.root.exists():
        _say(f"[!!] I cannot find the fleet folder {ctx.root}.")
        return 1
    _say("Agents:")
    for name in fleetmap.AGENTS:
        info = ctx.agents.get(name)
        if info:
            version = f" {info['version']}" if info.get("version") else ""
            _say(f"  {name}{version}: {info.get('words', '')}")
    _say()
    order = sorted(findings, key=lambda f: engine.LEVELS.get(f.level, 9))
    seen = set()
    shown = 0
    for f in order:
        if f.key in seen:
            continue
        seen.add(f.key)
        shown += 1
        _say(f"{MARK.get(f.level, '[? ]')} {f.agent}: {_plain(f.title)}")
        if f.detail:
            _say(f"      {_plain(util.redact(f.detail))}")
        if f.where:
            _say(f"      Seen in: {f.where}")
    if not shown:
        _say("Nothing to flag. All quiet.")
    else:
        _say()
        _say("[!!] = look now   [! ] = worth a look today   [i ] = for your information")
    _say()
    _say("Note: things that need two looks in a row to be sure, and new lines in logs,")
    _say("only show up in the real looks that run every couple of minutes.")
    return 0


def cmd_status(args) -> int:
    home = Path(args.home)
    now = getattr(args, "now", None) or time.time()       # tests pass a fixed time
    status = util.read_json(home / "data" / "status.json")
    if not util.is_dict(status):
        _say("Smith has not finished a look yet. Run the installer, or double-click start_smith.bat.")
        return 1
    cfg, _ = config.load(home)
    root = Path(args.root) if getattr(args, "root", None) else Path(cfg["fleet_folder"])
    sched = agent_schedule.load(agent_schedule.default_path(root))
    last = util.parse_iso(status.get("time"))
    age = util.age_words(now - last) if last else "an unknown time"
    _say(f"Smith {status.get('version')} - last look {age} ago")
    if last and now - last > 600:
        _say("  !! That is too long ago. The scheduled task may be off. Double-click start_smith.bat.")
    if status.get("paused"):
        _say("  PAUSED: a file named PAUSED is in the Smith folder, so nothing is being checked.")
    _say(f"  Discord: {status.get('discord')}")
    _say(f"  Messages sent today: {status.get('messages_today')}   waiting to be sent: {status.get('messages_waiting')}")
    score = status.get("score")
    if isinstance(score, dict):
        _say(f"  Security score: {score.get('value')}/100 ({score.get('grade')})")
    _say(f"  Open flags: {status.get('open_flags')} (critical: {status.get('open_critical')})"
         + (f"   accepted by you: {status.get('accepted_flags')}" if status.get("accepted_flags") else ""))
    for flag in status.get("flags", []):
        if isinstance(flag, dict) and flag.get("accepted"):
            continue
        if isinstance(flag, dict):
            _say(f"    {MARK.get(flag.get('level'), '[? ]')} {flag.get('agent')}: {_plain(str(flag.get('title')))} (since {flag.get('since')})")
    agents = status.get("agents", {})
    if isinstance(agents, dict) and agents:
        _say("  Agents:")
        for name, info in agents.items():
            if isinstance(info, dict):
                hb = info.get("heartbeat_age_s")
                hb_words = util.age_words(hb) + " ago" if isinstance(hb, (int, float)) else "none found"
                _say(f"    {name} {info.get('version') or ''}: {plans.calm_words(info)} (last heartbeat {hb_words})")
    _say_schedule(home, sched, status, now, cfg)
    _say_rooms(home, now, sched)
    return 0


def _say_schedule(home: Path, sched, status: dict, now: float, cfg=None) -> None:
    """One line per agent with a plan (new in 1.1.2), and the schedule file's problems.
    cfg is Smith's settings: the "stopped early" limit is the one the looks use (fix round 1, S3)."""
    from smith.checks import heartbeat as hb_check
    hb_cfg = cfg.get("heartbeat", {}) if util.is_dict(cfg) else {}
    if not util.is_dict(hb_cfg):
        hb_cfg = {}
    shown = util.DEFAULT_ROOT + "\\" + agent_schedule.FOLDER_NAME + "\\" + agent_schedule.FILE_NAME
    if not sched.found:
        _say(f"  Schedule: no file at {sched.path}, so every agent is expected to run all the time.")
        for problem in sched.problems:
            _say(f"    problem: {problem}")
        return
    _say(f"  Schedule ({sched.path}):" if sched.path else f"  Schedule ({shown}):")
    looked = util.parse_iso(status.get("time"))
    agents = status.get("agents", {}) if isinstance(status.get("agents"), dict) else {}
    for plan in sched.plans.values():
        last = None
        if plan.name.strip().lower() == plans.ROOMS.lower():
            last = _rooms_time(home)
        else:
            info = next((v for k, v in agents.items() if str(k).lower() == plan.name.strip().lower()), None)
            age = None
            if isinstance(info, dict):
                # Fix round 2 (SM-2): the heartbeat the look judged the plan on, when the look wrote it (a status.json
                # from before this fix does not have it, and then the visible heartbeat is used, as before).
                age = info.get("plan_heartbeat_age_s")
                if not isinstance(age, (int, float)) or isinstance(age, bool):
                    age = info.get("heartbeat_age_s")
            if looked and isinstance(age, (int, float)) and not isinstance(age, bool):
                last = looked - age
        limit = plans.stopped_early_limit_s(plan, hb_check._warn_after(hb_cfg, plan.name))
        exp = agent_schedule.expect(plan, now, last, watcher_limit_s=limit)
        _say(f"    {plan.name}: {exp.words} ({agent_schedule.describe(plan)})")
    for problem in sched.problems:
        _say(f"    problem: {problem}")
    if not sched.plans and not sched.problems:
        _say("    no agent is listed, so every agent is expected to run all the time.")


ROOMS_FRESH_S = 300.0   # a rooms report at most this old (and at most 2 minutes ahead) is "fresh"


def _rooms_time(home: Path) -> float | None:
    rs = util.read_json(home / "data" / "rooms_status.json")
    return util.parse_iso(rs.get("time")) if util.is_dict(rs) else None


def _say_rooms(home: Path, now: float | None = None, sched=None) -> None:
    now = time.time() if now is None else now
    cfg, _ = config.load(home)
    if not cfg.get("rooms", {}).get("enabled"):
        _say("  Rooms: not set up (setup_rooms_smith.bat puts Smith in #break_room and #meeting_room).")
        return
    rs = util.read_json(home / "data" / "rooms_status.json")
    last = util.parse_iso(rs.get("time")) if util.is_dict(rs) else None
    plan = sched.plan_for(plans.ROOMS) if sched is not None else None
    exp = agent_schedule.expect(plan, now, last, watcher_limit_s=300) if plan is not None else None
    # Fix round 1 (S4): a fresh rooms report always gets the normal Rooms line, whatever the plan says.
    fresh = last is not None and -120 <= now - last <= ROOMS_FRESH_S
    calm = exp is not None and exp.state in plans.CALM_STATES and not fresh
    if calm:
        # Smith Rooms runs only in its windows (1.1.2): being off now, or just starting, is normal.
        if exp.state == "starting":
            _say(f"  Rooms: Smith's chat seat is {exp.words}; it sits in #break_room and #meeting_room "
                 f"{plans.hours(plan)}.")
        else:
            when = f" until {plans.at(exp.next_start, now)}" if exp.next_start is not None else ""
            _say(f"  Rooms: Smith's chat seat is off by schedule{when}; it sits in #break_room and #meeting_room "
                 f"{plans.hours(plan)}.")
        if util.is_dict(rs) and rs.get("last_voice_problem"):
            _say(f"     last voice problem: {rs.get('last_voice_problem')}")
        return
    if not util.is_dict(rs):
        _say("  Rooms: set up, but the rooms program has not reported yet (the 'Smith Rooms' task starts it).")
        return
    age = util.age_words(now - last) if last else "an unknown time"
    _say(f"  Rooms ({age} ago): #break_room {rs.get('break_room')}, #meeting_room {rs.get('meeting_room')}, "
         f"voice {rs.get('voice')} ({rs.get('model')}), spent today ${rs.get('spent_today_usd', 0):.2f} "
         f"of ${float(rs.get('daily_cap_usd') or 0):.2f}")
    if exp is not None and exp.state == "missed":
        _say(f"  ! Smith's chat seat {exp.words} (the 'Smith Rooms' task starts it at {plans.start_times(plan)}). "
             "If the PC was off then, nothing is wrong.")
    elif last and now - last > 300:
        _say("  !! The rooms program has not reported for a while. Double-click start_smith.bat.")
    if rs.get("last_voice_problem"):
        _say(f"     last voice problem: {rs.get('last_voice_problem')}")


VOICE_BLOCK = """
[voice]
# How Smith speaks (new in 1.1.0). style = "agent_smith" (in the manner of Agent Smith from The Matrix)
# or "plain" (Smith 1.0.0's plain wording). The facts in alerts are the same either way.
style = "agent_smith"
# How Smith addresses you, for example "Mr. <your surname>" or "Sir".
owner_address = "Jacob"
"""


def cmd_upgrade_config(args) -> int:
    """Add the settings new in this version to config.toml (only what is missing; nothing is changed)."""
    path = Path(args.home) / "config.toml"
    try:
        text = path.read_text(encoding="utf-8") if path.exists() else ""
    except OSError as exc:
        _say(f"config.toml could not be read ({type(exc).__name__}); built-in settings apply.")
        return 1
    if re.search(r"^\s*\[voice\]\s*$", text, re.M):
        _say("config.toml already has the [voice] settings.")
        return 0
    new = text.rstrip() + "\n" + VOICE_BLOCK
    try:
        tomllib.loads(new)
    except tomllib.TOMLDecodeError as exc:
        _say(f"config.toml was left as it was: adding [voice] would not read back ({exc}).")
        return 1
    path.write_text(new.replace("\r\n", "\n"), encoding="utf-8", newline="\r\n")
    _say("Added the [voice] settings to config.toml (Smith speaks in the manner of Agent Smith; "
         "style = \"plain\" switches that off).")
    return 0


def cmd_rooms_ready(args) -> int:
    """Exit code 0 when the rooms are set up (used by the .bat files), 1 when not."""
    from smith import keystore
    cfg, _ = config.load(Path(args.home))
    return 0 if cfg.get("rooms", {}).get("enabled") and keystore.stored("discord_bot_token") else 1


def cmd_rooms(args) -> int:
    from smith import rooms
    return rooms.main(Path(args.home))


def cmd_setup_rooms(args) -> int:
    from smith import setup_rooms
    return setup_rooms.run(Path(args.home), say=_say)


def _save_webhook(store: HomeStore, url: str) -> None:
    """Write SMITH_DISCORD_WEBHOOK into .env, keeping any other lines that are there."""
    path = store.path(".env")
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except OSError:
        lines = ["# Smith settings that must stay private. Never share this file."]
    kept = [ln for ln in lines if not ln.strip().startswith("SMITH_DISCORD_WEBHOOK")]
    kept.append(f"SMITH_DISCORD_WEBHOOK={url}")
    store.write_text("\n".join(kept) + "\n", ".env")


def cmd_setup(args) -> int:
    store = HomeStore(args.home)
    _say("Smith - Discord setup")
    _say("------------------------")
    _say("Smith posts its alerts into ONE Discord channel through a 'web hook'.")
    _say("A web hook can only post messages into that channel. It cannot read")
    _say("anything and cannot control anything.")
    _say()
    _say("1. In Discord make a new channel called  smith  (do not reuse #claudia")
    _say("   or #break_room: the other agents listen there).")
    _say("2. Hover over the channel, click the gear (Edit Channel) > Integrations >")
    _say("   Webhooks > New Webhook. Name it Smith. Click 'Copy Webhook URL'.")
    _say("3. Paste it below (right-click pastes in this window) and press Enter.")
    _say("   Just press Enter with nothing typed to leave things as they are.")
    _say()
    try:
        url = input("Web hook address: ").strip().strip('"').strip("'")
    except (EOFError, KeyboardInterrupt):
        url = ""
    if not url:
        _say("Nothing was changed.")
        return 0
    if not notify.valid_webhook(url):
        _say("That does not look like a Discord web hook address. It should start with")
        _say("https://discord.com/api/webhooks/ . Nothing was saved. Try again.")
        return 1
    _save_webhook(store, url)
    _say("Saved (in the private file .env in the Smith folder).")
    return _send_test(store, first=True)


def _send_test(store: HomeStore, first: bool = False) -> int:
    notifier = notify.Notifier(config.load_env(store.home))
    if not notifier.ready:
        _say(f"Cannot send: {notifier.describe()}.")
        _say("Double-click setup_discord_smith.bat to paste the web hook address.")
        return 1
    text = (f"🕶️ **Smith {__version__} test message.** If you can read this, alerts will reach you here. "
            + engine.mode_words(config.load(store.home)[0]))
    outcome = notifier.send(text)
    if outcome == "sent":
        store.remove("DISCORD_NEEDS_ATTENTION.txt")
        _say("Test message sent. Look in your Discord channel.")
        return 0
    _say(f"The test message did NOT go through: {notifier.last_problem or outcome}.")
    if outcome == "broken":
        _say("Discord refused that address. Make a new web hook and run this again.")
    else:
        _say("This may just be the internet. Try again in a minute.")
    return 1


def cmd_test_alert(args) -> int:
    return _send_test(HomeStore(args.home))


def cmd_doctor(args) -> int:
    home = Path(args.home)
    problems = 0

    def line(ok, text: str, hard: bool = True) -> None:
        nonlocal problems
        if ok:
            _say(f"  [ok] {text}")
        elif hard:
            problems += 1
            _say(f"  [XX] {text}")
        else:
            _say(f"  [--] {text}")

    _say(f"Smith {__version__} self-check")
    line(sys.version_info >= (3, 11), f"Python {sys.version_info.major}.{sys.version_info.minor} (needs 3.11 or newer)")
    store = HomeStore(home)
    try:
        store.write_text("ok", "data", "doctor_probe.txt")
        store.remove("data", "doctor_probe.txt")
        line(True, f"can write inside its own folder ({store.home})")
    except OSError as exc:
        line(False, f"cannot write inside its own folder {store.home}: {type(exc).__name__}")
    try:
        store.path("..", "Zapp", "doctor_probe.txt")
        line(False, "the lock that keeps Smith inside its own folder is NOT working")
    except OutsideHome:
        line(True, "refuses to write anywhere outside its own folder (the lock works)")
    cfg, cfg_problem = config.load(store.home)
    line(cfg_problem is None, "settings file is readable" if cfg_problem is None else cfg_problem)
    root = Path(args.root) if args.root else Path(cfg["fleet_folder"])
    line(root.exists(), f"fleet folder found: {root}")
    if root.exists():
        for name in fleetmap.AGENTS:
            cur = fleetmap.read_current(root, name)
            line(cur is not None, f"{name}: " + (f"in use is {fleetmap.current_version(root, name) or cur}" if cur else "no CURRENT file found (it will be reported as not installed)"), hard=False)
    try:
        import sqlite3  # noqa: F401
        line(True, "database reader available")
    except ImportError:
        line(False, "the sqlite3 part of Python is missing")
    notifier = notify.Notifier(config.load_env(store.home))
    line(notifier.ready, "Discord: " + notifier.describe(), hard=False)
    from smith import keystore
    usable, words = keystore.backend()
    line(usable, f"key store: {words}", hard=False)
    if cfg.get("rooms", {}).get("enabled"):
        line(keystore.stored("discord_bot_token"), "rooms: Smith's Discord bot token is stored", hard=False)
        line(keystore.stored("anthropic_api_key"), "rooms: Smith's Anthropic key is stored", hard=False)
    else:
        line(False, "rooms: not set up yet (setup_rooms_smith.bat)", hard=False)
    try:
        from smith.shared import fleet_budget, partners, roundtable
        line("Smith" in roundtable.AGENTS and "Smith" in partners.AGENTS and fleet_budget.DAILY_CAP_USD == 2.0,
             f"room rules: roundtable revision {roundtable.REVISION}, partners revision {partners.REVISION}")
    except Exception as exc:
        line(False, f"the shared room files could not be loaded: {type(exc).__name__}")
    try:
        report = backtest.run()
        line(report["rows"] > 0, f"detector maths works (benchmark F1 {report['f1']})")
    except Exception as exc:
        line(False, f"detector benchmark failed: {type(exc).__name__}")
    _say("All good." if not problems else f"{problems} problem(s) found. Tell Claude what the [XX] lines say.")
    return 0 if not problems else 1


def cmd_fixes(args) -> int:
    store = HomeStore(args.home)
    rows = fixer.read_log(store)
    cfg, _ = config.load(store.home)
    _say(f"Smith {__version__} - fixes. " + _plain(engine.mode_words(cfg)))
    if not rows:
        _say("No fixes have been made.")
        return 0
    for row in rows[-40:]:
        status = {"done": "made", "undone": "UNDONE", "failed": "failed"}.get(row.get("status"), row.get("status"))
        _say(f"  {row['id']}  {status:<6}  {row.get('ts', '')}  {_plain(str(row.get('title', '')))}")
        for path in row.get("paths", [])[:6]:
            _say(f"        {path}")
    _say()
    _say("To undo one: double-click undo_smith.bat and type its number (the first column).")
    return 0


def cmd_undo(args) -> int:
    store = HomeStore(args.home)
    cfg, _ = config.load(store.home)
    root = Path(args.root) if args.root else Path(cfg["fleet_folder"])
    fix_id = (args.fix_id or "").strip()
    if not fix_id:
        try:
            fix_id = input("Number of the fix to undo (see the list above): ").strip()
        except (EOFError, KeyboardInterrupt):
            fix_id = ""
    if not fix_id:
        _say("Nothing was undone.")
        return 0
    row = {r["id"]: r for r in fixer.read_log(store)}.get(fix_id)
    ok, words = fixer.undo(store, root, fix_id)
    _say(words)
    if ok and row and row.get("kind") == "startup_restore":
        # The owner wants the changed version: accept it so Smith does not put the old one back again.
        _approve(store, root, only=[str(root.joinpath(*Path(p).parts)) for p in row.get("changed", [])])
    if ok:
        engine.setup_logging(store)
        engine.log.info("Owner undid fix %s", fix_id)
    return 0 if ok else 1


def _approve(store: HomeStore, root: Path, only: list[str] | None = None) -> int:
    state, _ = engine.load_state(store)
    recs = state.setdefault("sec", {}).setdefault("startup", {})
    count = 0
    for name, rec in recs.items():
        if only is not None and str(Path(name)) not in {str(Path(o)) for o in only}:
            continue
        data = util.read_bytes(name)
        if data is None:
            continue
        digest = util.sha(data)
        if digest != rec.get("approved"):
            store.write_bytes(data, "approved", f"{digest}.bak")
            rec["approved"] = digest
            rec.pop("changed_since", None)
            count += 1
    store.write_json(state, "data", "state.json")
    return count


def cmd_approve(args) -> int:
    store = HomeStore(args.home)
    with engine.state_lock(store, 40.0) as held:     # wait for a look in progress: it would overwrite the approval
        if not held:
            _say("Smith is in the middle of a look and did not finish in 40 seconds. Nothing was approved; try again.")
            return 1
        return _cmd_approve(args, store)


def _cmd_approve(args, store: HomeStore) -> int:
    cfg, _ = config.load(store.home)
    root = Path(args.root) if args.root else Path(cfg["fleet_folder"])
    count = _approve(store, root)
    _say(f"Accepted {count} changed startup script(s) as they are now." if count
         else "No startup script has changed since it was last accepted. Nothing to do.")
    from smith.checks import exposure
    state, _ = engine.load_state(store)
    n = exposure.approve_autostarts(state)
    if n:
        engine.write_state(store, state)
        _say(f"Accepted {n} new thing(s) that start by themselves.")
        engine.setup_logging(store)
        engine.log.info("Owner approved %d autostart(s)", n)
    return 0


# ---------------------------------------------------------------------------- 2.0.0: accept, advice, page, brief
def _open_rows(store: HomeStore) -> tuple[dict, dict, list]:
    state, _ = engine.load_state(store)
    accepted = engine.load_accepted(store)
    rows = sorted(state.get("open", {}).items(),
                  key=lambda kv: (1 if kv[0] in accepted else 0, engine.LEVELS.get(kv[1].get("level"), 9),
                                  kv[1].get("first_seen", 0)))
    return state, accepted, rows


def cmd_accept(args) -> int:
    """"I know, leave it": an accepted flag is not posted or repeated and does not lower the score.
    It comes back by itself when it grows or gets more serious, or when its days run out."""
    store = HomeStore(args.home)
    now = getattr(args, "now", None) or time.time()
    state, accepted, rows = _open_rows(store)
    words = [w for w in (args.words or []) if w]
    if not rows:
        _say("There are no open flags. Nothing to accept.")
        return 0
    if not words:
        _say("Open flags (the number in front is what you type):")
        for i, (key, rec) in enumerate(rows, 1):
            mark = "[accepted]" if key in accepted else MARK.get(rec.get("level"), "[? ]")
            _say(f"  {i:>2}  {mark} {rec.get('agent')}: {_plain(str(rec.get('title')))} "
                 f"(open {util.age_words(now - rec.get('first_seen', now))})")
        _say()
        _say("Accepting means: I know about it, stop telling me. It comes back if it grows or gets worse.")
        try:
            words = input("Number to accept (add days, e.g. '3 30', or 'undo 3'; Enter = nothing): ").split()
        except (EOFError, KeyboardInterrupt):
            words = []
        if not words:
            _say("Nothing was changed.")
            return 0
    undo = words[0].lower() in ("undo", "un", "back")
    if undo:
        words = words[1:]
    try:
        index = int(words[0])
        days = float(words[1]) if len(words) > 1 else None
        if index < 1 or index > len(rows) or (days is not None and days <= 0):
            raise ValueError
    except (ValueError, IndexError):
        _say("I did not understand that. Type a number from the list, for example: 3   or: 3 30   or: undo 3")
        return 1
    key, rec = rows[index - 1]
    title = _plain(str(rec.get("title")))
    engine.setup_logging(store)
    if undo:
        if key not in accepted:
            _say(f"'{title}' was not accepted. Nothing was changed.")
            return 0
        del accepted[key]
        engine.save_accepted(store, accepted)
        engine.log.info("Owner took back the acceptance of %s", key)
        _say(f"Taken back: '{title}' counts again from the next look.")
        return 0
    triage.accept(accepted, key, rec, now, days=days)
    engine.save_accepted(store, accepted)
    with engine.state_lock(store, 30.0):             # count it in the memory as it is now, not as it was when asked
        fresh, _first = engine.load_state(store)
        telemetry.kind_count(fresh, key, "accepted")
        engine.write_state(store, fresh)
    engine.log.info("Owner accepted %s (%s)", key, f"{days:g} days" if days else "until it changes")
    _say(f"Accepted: '{title}' " + (f"for {days:g} days." if days else "until it grows or gets more serious."))
    if rec.get("level") == "critical":
        _say("Note: this one is marked critical. Accepting it only stops the reminders; the risk is still there.")
    return 0


def cmd_advice(args) -> int:
    store = HomeStore(args.home)
    now = getattr(args, "now", None) or time.time()
    state, _ = engine.load_state(store)
    open_flags = state.get("open", {})
    sc = triage.score(open_flags)
    _say(f"Smith {__version__} - security score {sc['value']}/100 ({sc['grade']})")
    steps = triage.do_next(open_flags, now, limit=5)
    if not steps:
        _say("Nothing to do right now. No open flag needs you.")
    for i, step in enumerate(steps, 1):
        _say()
        _say(f"{i}. {MARK.get(step['level'], '')} {step['agent']}: {_plain(step['title'])}")
        if step.get("why"):
            _say(f"   Why it matters: {step['why']}")
        if step.get("do"):
            mins = f" (about {int(step['minutes'])} minutes)" if step.get("minutes") else ""
            _say(f"   What to do: {step['do']}{mins}")
    _say()
    _say(_plain(engine.OPEN_RISK))
    return 0


def cmd_app(args) -> int:
    """Smith's desktop app (3.0.0). It replaced the browser page of 2.0.0."""
    from smith.app import window
    return window.main(args.home, getattr(args, "screen", None) or "overview")


def cmd_brief(args) -> int:
    store = HomeStore(args.home)
    state, _ = engine.load_state(store)
    _say(json.dumps(telemetry.brief(state, time.time(), __version__), indent=1))
    return 0


WATCH_LINE = re.compile(r"^\s*#?\s*watch_only\s*=.*$", re.M)


def set_watch_only(home: Path, value: bool) -> None:
    """Write watch_only = true/false into config.toml, keeping every other line. Refuses to leave a broken file."""
    path = Path(home) / "config.toml"
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError:
        text = ""
    line = f"watch_only = {'true' if value else 'false'}"
    if WATCH_LINE.search(text):
        new = WATCH_LINE.sub(line, text, count=1)
    elif re.search(r"^\[fixing\]\s*$", text, re.M):
        new = re.sub(r"^\[fixing\]\s*$", "[fixing]\n" + line, text, count=1, flags=re.M)
    else:
        new = text.rstrip("\n") + "\n\n[fixing]\n" + line + "\n"
    parsed = tomllib.loads(new)
    if parsed.get("fixing", {}).get("watch_only") is not value:
        raise ValueError("the setting did not take; config.toml was left as it was")
    HomeStore(home).write_text(new, "config.toml")


def cmd_mode(args) -> int:
    store = HomeStore(args.home)
    want = (args.what or "").strip().lower()
    if want in ("fix", "fixing", "off"):
        set_watch_only(store.home, False)
    elif want in ("watch", "watch-only", "on"):
        set_watch_only(store.home, True)
    elif want:
        _say("Say 'mode watch' (change nothing) or 'mode fix' (fix and tell me).")
        return 1
    cfg, problem = config.load(store.home)
    if problem:
        _say(problem)
    _say(_plain(engine.mode_words(cfg)))
    if want:
        engine.setup_logging(store)
        engine.log.info("Owner set the mode: %s", "watch-only" if config.watch_only(cfg) else "fixing on")
    return 0


def cmd_backtest(args) -> int:
    report = backtest.run(Path(args.csv) if args.csv else None, args.window, args.threshold)
    _say(json.dumps(report, indent=1))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="smith", description="Smith: the fleet's security agent. Watch-only unless you switch fixing on.")
    parser.add_argument("--version", action="version", version=f"Smith {__version__}")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--home", default=str(default_home()), help="the Smith home folder")
    common.add_argument("--root", default=None, help="the fleet folder (normally read from config.toml)")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("tick", parents=[common], help="one look at the fleet")
    p.add_argument("--verbose", action="store_true")
    p.set_defaults(fn=cmd_tick)
    sub.add_parser("check", parents=[common], help="show what Smith sees now").set_defaults(fn=cmd_check)
    sub.add_parser("status", parents=[common], help="show the last look").set_defaults(fn=cmd_status)
    sub.add_parser("setup", parents=[common], help="set the Discord web hook").set_defaults(fn=cmd_setup)
    sub.add_parser("test-alert", parents=[common], help="send a test message").set_defaults(fn=cmd_test_alert)
    sub.add_parser("doctor", parents=[common], help="self-check").set_defaults(fn=cmd_doctor)
    sub.add_parser("fixes", parents=[common], help="list the fixes Smith made").set_defaults(fn=cmd_fixes)
    p = sub.add_parser("undo", parents=[common], help="undo one fix")
    p.add_argument("fix_id", nargs="?", default="")
    p.set_defaults(fn=cmd_undo)
    sub.add_parser("approve", parents=[common], help="accept the startup scripts as they are now").set_defaults(fn=cmd_approve)
    p = sub.add_parser("mode", parents=[common], help="show or switch watch-only")
    p.add_argument("what", nargs="?", default="")
    p.set_defaults(fn=cmd_mode)
    sub.add_parser("rooms", parents=[common], help="Smith in #break_room and #meeting_room").set_defaults(fn=cmd_rooms)
    sub.add_parser("rooms-ready", parents=[common], help="exit 0 when the rooms are set up").set_defaults(fn=cmd_rooms_ready)
    sub.add_parser("upgrade-config", parents=[common], help="add this version's new settings").set_defaults(fn=cmd_upgrade_config)
    sub.add_parser("setup-rooms", parents=[common], help="set up Smith's bot and voice").set_defaults(fn=cmd_setup_rooms)
    p = sub.add_parser("accept", parents=[common], help="accept an open flag (I know, leave it)")
    p.add_argument("words", nargs="*", default=[])
    p.set_defaults(fn=cmd_accept)
    sub.add_parser("advice", parents=[common], help="the security score and what to do next").set_defaults(fn=cmd_advice)
    p = sub.add_parser("app", parents=[common], help="open Smith's desktop app")
    p.add_argument("screen", nargs="?", default="overview")
    p.set_defaults(fn=cmd_app)
    sub.add_parser("brief", parents=[common], help="Smith's own numbers for the weekly iteration").set_defaults(fn=cmd_brief)
    p = sub.add_parser("backtest", parents=[common], help="the old AnomalyFlagger benchmark")
    p.add_argument("--csv", default=None)
    p.add_argument("--window", type=int, default=5)
    p.add_argument("--threshold", type=float, default=3.0)
    p.set_defaults(fn=cmd_backtest)
    return parser


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass  # pythonw has no console; that is fine
    args = build_parser().parse_args(argv)
    return int(args.fn(args) or 0)


if __name__ == "__main__":
    sys.exit(main())
