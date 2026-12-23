"""Smith in the rooms: a full member of #break_room and #meeting_room (new in Smith 1.1.0).

This runs as its own long-lived program (the Windows task "Smith Rooms", started at sign-in), next to the
2-minute look. Every few seconds it reads the two channels with Smith's own Discord bot and:

  * GUARDS them (smith.guard): a key pasted into a room, a message steering an agent toward something risky,
    a stranger posting. Alerts go to #smith; for a pasted key Smith also says in the room to delete it.
  * TALKS in #break_room by the same rules as the other agents (shared/roundtable.py, revision 4): it answers
    when Jacob names it, may answer an unnamed question in its area, answers an agent that addresses it (3 a
    day) and may start one exchange a day. Its voice is Claude (smith.voice) with Smith's own key and caps.
  * SITS in #meeting_room by the room's shared rules (shared/partners.py, revision 3): it shows the others a
    security desk and talks, gives advice and keeps notes. It has no settings there, so it changes nothing.

What it may write: its own folder, and (as every agent in the rooms does) the room's shared folder
C:\\AI Agent\\fleet\\partners and the fleet chat budget C:\\AI Agent\\fleet\\chat_budget.json. Nothing else.
Nothing said in a room can make Smith trade, approve, restart or pause an agent, switch fixing on, undo a fix
or change a setting: the only room commands are !status, !fixes and !help, and they only read.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from pathlib import Path

from smith import __version__, config, fixer, guard, notify, persona, plans, util
from smith.discord_rest import Discord, bot_id_from_token, snowflake
from smith.shared import partners, roundtable
from smith.store import HomeStore

log = logging.getLogger("smith.rooms")

BREAK_ROOM_NAMES = ("break_room", "break-room", "breakroom", "agents")
MEETING_EVERY_S = 30.0
ALERTS_PER_DAY = 12
SECRET_REPEAT_S = 600.0
STEERING_REPEAT_S = 3600.0
STATUS_EVERY_S = 30.0
OWN_COMMANDS = ("!status", "!health", "!fixes", "!help", "!commands")
REFUSED = ("!stop", "!pause", "!resume", "!restart", "!approve", "!reject", "!undo", "!apply", "!revert")


def channel_key(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(name or "").lower())


class Rooms:
    def __init__(self, home, cfg: dict | None = None, discord: Discord | None = None, voice=None,
                 notifier: notify.Notifier | None = None, clock=time.time, partners_folder=None,
                 background: bool = True):
        self.store = HomeStore(home)
        self.cfg = cfg if cfg is not None else config.load(self.store.home)[0]
        self.rc = self.cfg.get("rooms", {})
        self.clock = clock
        self.discord = discord
        self.voice = voice
        self.notifier = notifier or notify.Notifier(config.load_env(self.store.home))
        fleet = Path(self.cfg.get("fleet_folder", r"C:\AI Agent"))
        self.partners_folder = Path(partners_folder) if partners_folder else fleet / "fleet" / "partners"

        peers = roundtable.parse_peers(str(self.rc.get("peers", "")))
        me = str(self.rc.get("bot_id") or "")
        if me.isdigit():
            peers["Smith"] = int(me)
        self.me_id = peers.get("Smith", 0)
        self.owner_id = int(self.rc["owner_id"]) if str(self.rc.get("owner_id", "")).isdigit() else 0
        self.break_id = str(self.rc.get("break_room_channel_id") or "")
        self.table = roundtable.Roundtable("Smith", self.break_id, peers, self.owner_id,
                                           state_dir=str(self.store.path("data", "rooms")), now=clock)
        now = clock()
        self.last_break = snowflake(now)          # only what is said from now on counts
        self.last_meeting = snowflake(now)
        self.next_meeting_read = 0.0
        self.next_status = 0.0
        self.problems: dict[str, str] = {}
        self._seen: dict = {}
        self.partner = None
        if self.rc.get("meeting_room", True):
            self.partner = partners.Partner(
                "Smith", persona.voice(self.cfg), call=self._meeting_call, knobs=lambda: {},
                apply=lambda values: None, desk=self.desk, say=self._say_smith, folder=self.partners_folder,
                clock=clock, background=background, log=log, room=self._post_meeting)

    # ---------------------------------------------------------------- what Smith knows
    def _status(self) -> dict:
        data = util.read_json(self.store.path("data", "status.json"))
        return data if isinstance(data, dict) else {}

    def security_context(self) -> str:
        """What Smith saw at its last look, for the model (titles only, redacted)."""
        st = self._status()
        if not st:
            return "YOUR LAST LOOK: none yet (the 2-minute look has not run). Say so if asked about findings."
        lines = [f"YOUR LAST LOOK ({st.get('time', '?')}): mode {st.get('watching', '?')}, "
                 f"{st.get('open_flags', 0)} open flag(s), {st.get('open_critical', 0)} of them critical."]
        for flag in (st.get("flags") or [])[:10]:
            if isinstance(flag, dict):
                lines.append(f"- {flag.get('level')}: {flag.get('agent')}: {util.clip(flag.get('title'), 160)}")
        agents = st.get("agents") or {}
        if isinstance(agents, dict) and agents:
            lines.append("Agents: " + ", ".join(f"{name} {info.get('version') or ''} {plans.calm_words(info)}".strip()
                                                for name, info in agents.items() if isinstance(info, dict)))
            lines.append("An agent shown 'off by schedule' or 'starting' is meant to be off or just starting "
                         "(the fleet's agent schedule): that is normal, not a problem.")
        lines.append("Only these are your findings. Do not invent others; for details, point to #smith or "
                     "check_now_smith.bat on the PC.")
        return util.redact("\n".join(lines))

    def desk(self) -> dict:
        """What Smith shows the meeting room: counts and titles only, never a path or a key."""
        st = self._status()
        flags = [f for f in (st.get("flags") or []) if isinstance(f, dict)]
        return {
            "what": "security watch of the PC and the fleet: keys, startup scripts, Windows defences, agent health",
            "version": __version__,
            "mode": st.get("watching", "unknown"),
            "last_look": st.get("time"),
            "open_flags": {"critical": sum(1 for f in flags if f.get("level") == "critical"),
                           "warning": sum(1 for f in flags if f.get("level") == "warning")},
            "top_flags": [util.redact(util.clip(f"{f.get('agent')}: {f.get('title')}", 120)) for f in flags[:6]],
            "can_do": "watch and warn; fixes a short list itself only when Jacob switched fixing on; never trades",
        }

    def system_prompt(self) -> str:
        return persona.voice(self.cfg) + "\n\n" + self.security_context()

    # ---------------------------------------------------------------- posting
    def _say_smith(self, text: str) -> None:
        self.notifier.send(text)

    def say_break(self, text: str) -> bool:
        if not (self.discord and self.break_id):
            return False
        return self.discord.post(self.break_id, text)

    def _post_meeting(self, text: str):
        channel = partners.room_channel(self.partners_folder) if self.partners_folder else ""
        if not (self.discord and channel):
            return False
        return self.discord.post(channel, text)

    def _meeting_call(self, system: str, user: str):
        if self.voice is None:
            return None
        return self.voice.ask(system + "\n\n" + self.security_context(), user, kind="peer")

    # ---------------------------------------------------------------- the guard
    def _alerts_left(self) -> int:
        today = util.local_day(self.clock())
        if self._seen.get("day") != today:
            self._seen = {"day": today, "alerts": 0, "keys": {}}
        return ALERTS_PER_DAY - self._seen["alerts"]

    def _strangers(self) -> dict:
        data = util.read_json(self.store.path("data", "rooms", "strangers.json"))
        return data if isinstance(data, dict) else {}

    def guard_message(self, room: str, m: dict, channel_id: str) -> list:
        """Check one raw Discord message; raise what needs raising. Returns the concerns found."""
        author = m.get("author") or {}
        author_id = str(author.get("id") or "")
        if author_id and author_id == str(self.me_id):
            return []
        content = str(m.get("content") or "")
        is_webhook = bool(m.get("webhook_id"))
        from_owner = author_id == str(self.owner_id) and not is_webhook
        known = bool(author.get("bot")) and author_id.isdigit() and int(author_id) in self.table.peers.values()
        concerns = guard.check(content, from_owner=from_owner, known_member=known, webhook=is_webhook)
        if not concerns:
            return []
        who = (persona.owner(self.cfg) if from_owner else
               (self.table.peer_name(int(author_id)) if known else None)
               or util.clip(author.get("global_name") or author.get("username") or "someone", 40))
        now = self.clock()
        self._alerts_left()
        strangers = self._strangers()
        posted = []
        for c in concerns:
            seen_key = f"{c.kind}|{author_id}|{c.what}"
            if c.kind == "stranger":
                if author_id in strangers:
                    continue
                strangers[author_id] = util.iso(now)
                self.store.write_json(strangers, "data", "rooms", "strangers.json")
            else:
                repeat = SECRET_REPEAT_S if c.kind == "secret" else STEERING_REPEAT_S
                if now - self._seen["keys"].get(seen_key, -1e18) < repeat:
                    continue
                self._seen["keys"][seen_key] = now
            self.store.append_jsonl({"ts": util.iso(now), "room": room, "kind": c.kind, "what": c.what,
                                     "level": c.level, "who": who}, "data", "room_flags.jsonl")
            if c.level == "info":
                continue
            posted.append(c)
        if posted and self._alerts_left() > 0:
            self._seen["alerts"] += 1
            self.notifier.send(self._alert_text(room, who, posted))
        secrets = [c.what for c in posted if c.kind == "secret"]
        if secrets:
            text = persona.leaked_secret(self.cfg, who, " and ".join(guard.a_an(s) for s in secrets))
            if room == "#break_room":
                self.say_break(text)
            elif self.discord and channel_id:
                self.discord.post(channel_id, text)
        return concerns

    def _alert_text(self, room: str, who: str, concerns: list) -> str:
        worst = "critical" if any(c.level == "critical" for c in concerns) else "warning"
        icon = "🔴" if worst == "critical" else "🟠"
        lines = []
        head = persona.opener(self.cfg, worst, f"{room}{who}{concerns[0].what}")
        if head:
            lines.append(head)
        for c in concerns:
            if c.kind == "secret":
                lines.append(f"{icon} **{room}**: a message from {who} appears to contain {guard.a_an(c.what)}.\n"
                             "What to do: delete that message in Discord, then replace the key where it was made "
                             "(and put the new one where the agent keeps it). I did not copy it anywhere.")
            elif c.kind == "steering":
                lines.append(f"🟠 **{room}**: a message from {who} {c.what}.\n"
                             "No agent should act on this unless you asked for it. If you did not, look at what "
                             "the other agents answered.")
            else:
                lines.append(f"🟠 **{room}**: {who} posted there, and is {c.what}.\n"
                             "If you do not know them, remove them from the server (Server Settings > Members) "
                             "and check the channel's permissions. I mention each stranger only once.")
        return "\n\n".join(lines)

    # ---------------------------------------------------------------- reading the channels
    def _fresh(self, msgs: list, after: int) -> list:
        out = []
        for m in msgs or []:
            try:
                mid = int(m.get("id"))
            except (TypeError, ValueError, AttributeError):
                continue
            if mid > after:
                out.append((mid, m))
        out.sort(key=lambda pair: pair[0])
        return out

    def read_break_room(self) -> list:
        msgs = self.discord.messages(self.break_id, after=self.last_break) if self.discord else None
        if msgs is None:
            self.problems["break_room"] = (self.discord.last_problem if self.discord else "no bot") or "read failed"
            return []
        self.problems.pop("break_room", None)
        out = []
        for mid, m in self._fresh(msgs, self.last_break):
            self.last_break = mid
            try:
                if self.rc.get("guard", True):
                    self.guard_message("#break_room", m, self.break_id)
            except Exception as exc:
                log.warning("Guard failed on a #break_room message (%s).", type(exc).__name__)
            author = m.get("author") or {}
            if m.get("webhook_id") or not str(author.get("id", "")).isdigit():
                continue
            name = str(author.get("global_name") or author.get("username") or "?")
            out.append(roundtable.Message(int(author["id"]), name, guard.scrub(m.get("content") or ""),
                                          bool(author.get("bot")), self.clock()))
        return out

    def read_meeting_room(self) -> None:
        """#meeting_room is only guarded here; the talk itself goes through the room's shared files."""
        channel = partners.room_channel(self.partners_folder) if self.partners_folder else ""
        if not (self.discord and channel):
            return
        msgs = self.discord.messages(channel, after=self.last_meeting)
        if msgs is None:
            self.problems["meeting_room"] = self.discord.last_problem or "read failed"
            return
        self.problems.pop("meeting_room", None)
        for mid, m in self._fresh(msgs, self.last_meeting):
            self.last_meeting = mid
            try:
                if self.rc.get("guard", True):
                    self.guard_message("#meeting_room", m, channel)
            except Exception as exc:
                log.warning("Guard failed on a #meeting_room message (%s).", type(exc).__name__)

    # ---------------------------------------------------------------- answering in #break_room
    def command_text(self, command: str) -> str:
        word = (command.split() or ["!help"])[0].lower()
        if word in ("!status", "!health"):
            return self.status_words()
        if word == "!fixes":
            rows = [r for r in fixer.read_log(self.store) if r.get("status") in ("done", "undone")][-5:]
            if not rows:
                return "No fixes have been made. " + ("I am watch-only." if config.watch_only(self.cfg) else "")
            lines = ["The last fixes (undo any of them on the PC with undo_smith.bat):"]
            lines += [f"• {r['id']} ({r.get('status')}): {util.clip(r.get('title'), 120)}" for r in rows]
            return "\n".join(lines)
        if word in REFUSED:
            return persona.refused_command(self.cfg)
        if word in ("!help", "!commands"):
            return ("My commands here: @Smith !status (what I see), @Smith !fixes (what I changed), @Smith !help. "
                    "They only read. Anything that changes something is done on the PC, never from a chat.")
        return "That is not one of my commands. Mine are !status, !fixes and !help."

    def status_words(self) -> str:
        st = self._status()
        if not st:
            return "My first look has not finished yet."
        flags = [f for f in st.get("flags") or [] if isinstance(f, dict)]
        crit = [f for f in flags if f.get("level") == "critical"]
        warn = [f for f in flags if f.get("level") == "warning"]
        lines = [f"Last look {st.get('time', '?')}. Mode: {st.get('watching')}. "
                 f"{len(crit)} critical, {len(warn)} warning."]
        for f in (crit + warn)[:5]:
            lines.append(f"{'🔴' if f.get('level') == 'critical' else '🟠'} {f.get('agent')}: "
                         f"{util.clip(f.get('title'), 140)}")
        if not flags:
            lines.append(persona.all_quiet(self.cfg))
        return util.redact("\n".join(lines))

    def handle(self, msg) -> None:
        d = self.table.decide(msg)
        if d.kind == "ignore":
            return
        if d.kind == "command":
            self.say_break(self.command_text(d.command))
            return
        if self.voice is None or not self.voice.ready:
            if d.must_answer:
                self.say_break(persona.voice_off(self.cfg))
            return
        kind = "peer" if d.kind == "peer_reply" else "owner"
        text = self.voice.ask(self.system_prompt(), self.table.prompt_for(msg, d), kind=kind)
        if text is None:
            if d.must_answer:
                self.say_break(persona.budget_spent(self.cfg) if "cap" in self.voice.last_problem
                               or "budget" in self.voice.last_problem
                               else "I could not answer just now. Ask me again shortly.")
            return
        if self.table.is_pass(text):
            return
        if d.kind == "peer_reply":
            text = self.table.outgoing(d.peer, text)
            self.table.record_peer_reply()
        self.say_break(text)

    def daily_start(self) -> None:
        if not self.rc.get("daily_start", True) or self.voice is None or not self.voice.ready:
            return
        if not self.table.start_due():
            return
        self.table.record_start()                      # one try a day, whatever the model decides
        text = self.voice.ask(self.system_prompt(), self.table.start_prompt(), kind="peer")
        choice = self.table.parse_start(text or "")
        if choice is not None:
            self.say_break(self.table.outgoing(*choice))

    # ---------------------------------------------------------------- one round, and the loop
    def step(self) -> None:
        now = self.clock()
        if self.break_id and self.table.enabled:
            for msg in self.read_break_room():
                try:
                    self.handle(msg)
                except Exception as exc:
                    log.warning("A #break_room message could not be handled (%s: %s).", type(exc).__name__,
                                util.quote_line(exc))
            try:
                self.daily_start()
            except Exception as exc:
                log.warning("Smith's daily #break_room message failed (%s).", type(exc).__name__)
        if now >= self.next_meeting_read:
            self.next_meeting_read = now + MEETING_EVERY_S
            try:
                self.read_meeting_room()
            except Exception as exc:
                log.warning("Reading #meeting_room failed (%s).", type(exc).__name__)
        if self.partner is not None:
            self.partner.tick()                         # never raises
        if now >= self.next_status:
            self.next_status = now + STATUS_EVERY_S
            self.write_status(paused=False)

    def write_status(self, paused: bool) -> None:
        spent = self.voice.spent_today() if self.voice is not None else 0.0
        self.store.write_json({
            "version": __version__, "time": util.iso(self.clock()), "pid": os.getpid(), "paused": paused,
            "break_room": "off" if not self.table.enabled else self.problems.get("break_room", "ok"),
            "meeting_room": "off" if self.partner is None else self.problems.get("meeting_room", "ok"),
            "voice": "ready" if self.voice is not None and self.voice.ready else "no key",
            "model": getattr(self.voice, "model", ""),
            "spent_today_usd": round(spent, 4),
            "daily_cap_usd": getattr(self.voice, "daily_cap", 0.0),
            "last_voice_problem": getattr(self.voice, "last_problem", ""),
        }, "data", "rooms_status.json")

    def run(self, rounds: int | None = None, sleep=time.sleep) -> None:
        wait = max(3.0, float(self.rc.get("poll_seconds", 10)))
        done = 0
        while rounds is None or done < rounds:
            done += 1
            if self.store.exists("PAUSED"):
                self.write_status(paused=True)
                sleep(30)
                continue
            try:
                self.step()
            except Exception as exc:  # the loop must keep going
                log.error("Rooms round failed: %s: %s", type(exc).__name__, util.quote_line(exc))
            sleep(wait)


# ---------------------------------------------------------------- starting it
class SingleInstance:
    """Only one rooms program at a time (the lock is let go when the program ends)."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.handle = None

    def acquire(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = open(self.path, "a+b")
        try:
            if os.name == "nt":
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            handle.close()
            return False
        self.handle = handle
        return True


def build(home) -> Rooms | None:
    """Everything wired up from config.toml and Credential Manager, or None when rooms are not set up."""
    from smith import keystore, voice as voice_mod
    store = HomeStore(home)
    cfg, problem = config.load(store.home)
    if problem:
        log.warning(problem)
    rc = cfg.get("rooms", {})
    if not rc.get("enabled", False):
        log.info("Rooms are off ([rooms] enabled = false). Run setup_rooms_smith.bat to set them up.")
        return None
    token = keystore.get("discord_bot_token")
    if not token:
        log.error("Rooms: Smith's Discord bot token is not in Credential Manager. Run setup_rooms_smith.bat.")
        return None
    if not str(rc.get("bot_id") or "").isdigit():
        rc["bot_id"] = bot_id_from_token(token)
    key = keystore.get("anthropic_api_key")
    budget = voice_mod.make_budget(Path(cfg.get("fleet_folder", r"C:\AI Agent")))
    talk = voice_mod.Voice(key, store, rc, budget=budget)
    return Rooms(store.home, cfg=cfg, discord=Discord(token), voice=talk)


def main(home) -> int:
    from smith.engine import setup_logging
    store = HomeStore(home)
    setup_logging(store)
    lock = SingleInstance(store.path("data", "rooms.lock"))
    if not lock.acquire():
        log.info("Rooms: already running.")
        return 0
    rooms = build(store.home)
    if rooms is None:
        return 2
    log.info("Rooms: Smith %s is in #break_room and #meeting_room (voice: %s).", __version__,
             rooms.voice.model if rooms.voice and rooms.voice.ready else "none")
    rooms.run()
    return 0
