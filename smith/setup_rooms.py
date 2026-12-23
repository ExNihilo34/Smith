"""setup_rooms_smith.bat: give Smith its Discord bot and its Claude key, and find the rooms by itself.

  1. You paste Smith's bot token (hidden). Discord is asked who the bot is: that proves the token works.
  2. You paste Smith's Anthropic key (hidden). Anthropic is asked to list its models: that proves the key works
     and costs nothing.
  3. Smith looks at the server its bot was invited to and finds #break_room, #meeting_room, you (the server
     owner) and the other agents' bots (from who has posted in #break_room lately).
  4. You check what it found. Both secrets go into Windows Credential Manager; the ids (not secret) go into
     config.toml under [rooms].
Nothing is posted anywhere until you say yes at the end.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

from smith import discord_rest, keystore, voice as voice_mod
from smith.rooms import BREAK_ROOM_NAMES, channel_key
from smith.shared import partners

OTHER_AGENTS = ("Zapp", "NineS", "Key", "Meowth")


def find_rooms(dc: discord_rest.Discord) -> dict:
    """{guild_id, guild_name, owner_id, break_room, meeting_room} from the servers the bot is in."""
    found = {"guild_id": "", "guild_name": "", "owner_id": "", "break_room": "", "meeting_room": ""}
    breaks = {channel_key(n) for n in BREAK_ROOM_NAMES}
    meets = {channel_key(n) for n in partners.ROOM_NAMES}
    for g in dc.guilds():
        gid = str(g.get("id") or "")
        if not gid.isdigit():
            continue
        chans = dc.channels(gid)
        brk = next((str(c["id"]) for c in chans if c.get("type") == 0 and channel_key(c.get("name")) in breaks
                    and channel_key(c.get("name")) != "agents"), "")
        brk = brk or next((str(c["id"]) for c in chans if c.get("type") == 0
                           and channel_key(c.get("name")) == "agents"), "")
        meet = next((str(c["id"]) for c in chans if c.get("type") == 0 and channel_key(c.get("name")) in meets), "")
        if not (brk or meet) and found["guild_id"]:
            continue
        info = dc.guild(gid) or {}
        found.update(guild_id=gid, guild_name=str(g.get("name") or info.get("name") or ""),
                     owner_id=str(info.get("owner_id") or ""), break_room=brk, meeting_room=meet)
        if brk:
            break
    return found


def find_peers(dc: discord_rest.Discord, channel_id: str, me_id: str) -> dict:
    """{agent name: bot id} for the agents' bots that posted in #break_room lately (newest 100 messages)."""
    out: dict = {}
    for m in dc.messages(channel_id, limit=100) or []:
        author = m.get("author") or {}
        aid = str(author.get("id") or "")
        if not author.get("bot") or not aid.isdigit() or aid == me_id:
            continue
        names = " ".join(str(author.get(k) or "") for k in ("username", "global_name")).lower()
        for agent in OTHER_AGENTS:
            if agent not in out and re.search(rf"(?<![a-z]){agent.lower()}(?![a-z])", names):
                out[agent] = aid
    return out


def peers_text(peers: dict) -> str:
    return ",".join(f"{name}={peers[name]}" for name in OTHER_AGENTS if peers.get(name))


def rooms_section(values: dict) -> str:
    def q(v):
        return '"' + str(v).replace("\\", "\\\\").replace('"', '\\"') + '"'
    return ("[rooms]\n"
            "# Written by setup_rooms_smith.bat. Ids are not secret; the bot token and the Anthropic key are in\n"
            "# Windows Credential Manager. Set enabled = false to take Smith out of the rooms.\n"
            f"enabled = {'true' if values.get('enabled', True) else 'false'}\n"
            f"bot_id = {q(values.get('bot_id', ''))}\n"
            f"owner_id = {q(values.get('owner_id', ''))}\n"
            f"break_room_channel_id = {q(values.get('break_room_channel_id', ''))}\n"
            f"peers = {q(values.get('peers', ''))}\n"
            f"daily_cap_usd = {float(values.get('daily_cap_usd', 0.30)):.2f}\n"
            f"model = {q(values.get('model', voice_mod.DEFAULT_MODEL))}\n")


def write_rooms_config(home: Path, values: dict) -> None:
    """Replace the [rooms] part of config.toml (or add it), keeping everything else; refuse a broken result."""
    path = Path(home) / "config.toml"
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    kept, skipping = [], False
    for line in text.splitlines():
        header = re.match(r"^\s*\[([^\]]+)\]\s*(#.*)?$", line)
        if header:
            skipping = header.group(1).strip() == "rooms"
            if skipping:
                continue
        if not skipping:
            kept.append(line)
    new = "\n".join(kept).rstrip() + "\n\n" + rooms_section(values)
    tomllib.loads(new)
    tmp = path.with_name("config.toml.tmp")
    tmp.write_text(new, encoding="utf-8", newline="\r\n")
    tmp.replace(path)


def _ask_secret(name: str, label: str, check_shape, check_live, say, ask_hidden, tries: int = 3) -> str | None:
    for _ in range(tries):
        value = keystore.ask_hidden(label, ask_hidden)
        if not value:
            say("  Nothing was pasted. (Right-click in this window pastes.)")
            continue
        problem = check_shape(value)
        if problem:
            say(f"  That is not it: {problem}.")
            continue
        ok, words = check_live(value)
        say(f"  {words}.")
        if ok:
            return value
    return None


def run(home: Path, say=print, ask=input, ask_hidden=None, urlopen=None) -> int:
    import getpass
    ask_hidden = ask_hidden or getpass.getpass
    usable, words = keystore.backend()
    if not usable:
        say(f"Windows Credential Manager cannot be used here: {words}. Nothing was changed.")
        return 1
    say("Smith joins #break_room and #meeting_room. You need two things, made beforehand:")
    say("  - Smith's own Discord bot token (Discord Developer Portal > your Smith app > Bot > Reset Token).")
    say("  - Smith's own Anthropic API key, with a monthly limit (console.anthropic.com > API Keys).")
    say("Both are typed hidden and go straight into Windows Credential Manager.")
    say()

    me: dict = {}

    def check_token(token):
        nonlocal me
        dc = discord_rest.Discord(token, urlopen=urlopen)
        me = dc.me() or {}
        if me.get("id") and me.get("bot"):
            return True, f"Discord knows this bot: {me.get('username')}"
        if dc.token_rejected:
            return False, "Discord rejected that token (was it reset after you copied it?)"
        if me.get("id"):
            return False, "that is a person's token, not a bot's. Use the token from the Bot page"
        return False, dc.last_problem or "Discord could not be reached"

    token = _ask_secret("discord_bot_token", "Smith's Discord bot token", keystore.check_bot_token, check_token,
                        say, ask_hidden)
    if not token:
        say("No working bot token, so nothing was changed.")
        return 1
    key = _ask_secret("anthropic_api_key", "Smith's Anthropic API key", keystore.check_anthropic_key,
                      lambda k: voice_mod.check_key(k, urlopen=urlopen), say, ask_hidden)
    if not key:
        say("No working Anthropic key, so nothing was changed.")
        return 1

    dc = discord_rest.Discord(token, urlopen=urlopen)
    bot_id = str(me.get("id"))
    found = find_rooms(dc)
    while not found["guild_id"]:
        say()
        say("Smith's bot is not in your Discord server yet. Open this link, pick your server and click Authorise:")
        say("  " + discord_rest.invite_link(bot_id))
        if ask("Press Enter when that is done (or type Q and Enter to stop): ").strip().lower() == "q":
            say("Stopped. Nothing was changed.")
            return 1
        found = find_rooms(dc)
    peers = find_peers(dc, found["break_room"], bot_id) if found["break_room"] else {}

    say()
    say(f"Server: {found['guild_name']}")
    say(f"  #break_room:   {found['break_room'] or 'NOT FOUND (Smith cannot see it: check its permissions)'}")
    say(f"  #meeting_room: {found['meeting_room'] or 'NOT FOUND (Smith cannot see it: check its permissions)'}")
    say(f"  You (the server owner): {found['owner_id'] or 'not found'}")
    for agent in OTHER_AGENTS:
        say(f"  {agent}'s bot: {peers.get(agent) or 'not seen in #break_room lately'}")
    say()
    if not found["owner_id"].isdigit():
        found["owner_id"] = ask("Your Discord user id (Discord: Settings > Advanced > Developer Mode, then "
                                "right-click your name > Copy User ID): ").strip()
    if not found["break_room"].isdigit():
        found["break_room"] = ask("The #break_room channel id (right-click the channel > Copy Channel ID), "
                                  "or Enter to skip: ").strip()
    missing = [a for a in OTHER_AGENTS if not peers.get(a)]
    for agent in missing:
        typed = ask(f"{agent}'s bot user id (right-click {agent} > Copy User ID), or Enter to skip: ").strip()
        if typed.isdigit():
            peers[agent] = typed
    if ask("Save this? Type YES and Enter: ").strip().upper() != "YES":
        say("Not saved. Nothing was changed.")
        return 1

    keystore.put("discord_bot_token", token)
    keystore.put("anthropic_api_key", key)
    if found["meeting_room"].isdigit() and not partners.room_channel(_partners_folder(home)):
        try:
            partners.set_room_channel(_partners_folder(home), found["meeting_room"])
        except OSError:
            pass
    write_rooms_config(home, {"enabled": True, "bot_id": bot_id, "owner_id": found["owner_id"],
                              "break_room_channel_id": found["break_room"], "peers": peers_text(peers)})
    say()
    say("Saved. The token and the key are in Windows Credential Manager (as Smith:...), the ids in config.toml.")
    say(f"For the other agents (their AGENT_PEERS setting), Smith is:  Smith={bot_id}")
    if found["break_room"].isdigit() and ask("Let Smith introduce itself in #break_room now? "
                                             "Type YES and Enter: ").strip().upper() == "YES":
        from smith import config, persona
        cfg, _ = config.load(Path(home))
        who = persona.owner(cfg)
        intro = (f"Good day, {who}. Zapp. NineS. Key. Meowth. I am Smith. I have been assigned to watch this "
                 "system: its keys, its defences, its agents. I do not trade. I do not take orders from chat "
                 "rooms. I watch, and I warn. Name me if you need me." if persona.smith_style(cfg) else
                 "Hello. I am Smith, the fleet's security agent. Name me if you need me.")
        dc.post(found["break_room"], intro)
    return 0


def _partners_folder(home: Path) -> Path:
    from smith import config
    cfg, _ = config.load(Path(home))
    return Path(cfg.get("fleet_folder", r"C:\AI Agent")) / "fleet" / "partners"
