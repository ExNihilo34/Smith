"""Advice (new in 2.0.0): for each kind of flag, why it matters and what to do, in plain words.

The longest matching prefix wins. ``minutes`` is a rough guess of the owner's time.
"""

from __future__ import annotations

ADVICE: dict = {
    "security.zip_token": dict(
        why="A zip with the Robinhood login token inside is a spare key to a real-money account.",
        do="Delete the zips listed (they are old sign-in backups), then sign Meowth out of Robinhood and back in "
           "so any copied token stops working.", minutes=5),
    "security.robinhood_token.copy": dict(
        why="A loose copy of the Robinhood token can place trades until it expires.",
        do="Delete the copy, then sign Meowth out of Robinhood and back in.", minutes=5),
    "security.zip_keys": dict(
        why="Old zips with .env files inside are how keys end up in a cloud folder or an upload by mistake.",
        do="Ask Claude to rebuild the backup zips without their .env files, or delete the zips you no longer "
           "need. If you would rather keep them, accept the flag with accept_smith.bat.", minutes=10),
    "meowth.lagging": dict(
        why="A slow link to Discord delays Meowth's messages and buttons, not its trading.",
        do="Nothing, if the PC was busy (an install, a backup, a game). If it keeps coming back on a quiet PC, tell Claude.",
        minutes=1),
    "security.repo_keys": dict(
        why="A key file that git tracks is published with the next push and stays in the repo's history for good.",
        do="Ask Claude to take the file out of git in that repo (git rm --cached) and add it to .gitignore before "
           "the next push. If it was pushed already, replace every key in it.", minutes=10),
    "security.stray_keys": dict(
        why="Spare copies of live keys sit in folders that are meant to be thrown away.",
        do="Empty the _to_delete folders listed, or switch fixing on (fix_mode_smith.bat) and I move them into "
           "my quarantine with an undo.", minutes=3),
    "security.startup_changed": dict(
        why="A file Windows starts by itself is the classic hiding place for unwanted code.",
        do="If you or Claude changed it on purpose, double-click approve_smith.bat. If not, ask Claude to look "
           "at what changed before the next restart.", minutes=2),
    "security.startup_missing": dict(
        why="A Windows task points at a file that is gone, so that agent will not start.",
        do="If you removed it on purpose, run approve_smith.bat; otherwise ask Claude to put it back.", minutes=2),
    "security.defender_off": dict(
        why="With real-time protection off nothing checks the files the agents download.",
        do="Start > Windows Security > Virus & threat protection > Manage settings > Real-time protection: On.",
        minutes=1),
    "security.defender_old": dict(
        why="An old virus list misses new threats.",
        do="Windows Security > Virus & threat protection > Protection updates > Check for updates.", minutes=2),
    "security.firewall_off": dict(
        why="Without the firewall every program that listens on this PC is reachable from the network.",
        do="Start > Windows Security > Firewall & network protection: switch every profile on.", minutes=1),
    "security.agent_mode": dict(
        why="Agent Mode would run that command with your full rights.",
        do="Open the file shown and empty agent_launch_command unless you set it yourself.", minutes=2),
    "exposure.fleet_listeners": dict(
        why="A fleet program that accepts connections from other devices can be reached by anything on the same "
            "Wi-Fi (and by the internet where Tailscale Funnel is on).",
        do="If each one is meant to be reachable (your iPhone apps, the travel tracker), accept the flag with "
           "accept_smith.bat. If not, ask Claude to make that program listen on 127.0.0.1 only.", minutes=3),
    "autostart.new": dict(
        why="Something new was set to start by itself. That is how unwanted software stays on a PC.",
        do="If you installed it (or Claude did), double-click approve_smith.bat. If you do not recognise it, "
           "ask Claude to look before the next restart.", minutes=3),
    "posture.uac_off": dict(
        why="With User Account Control off any program can change Windows without asking you.",
        do="Start > type UAC > Change User Account Control settings > move the slider up one step.", minutes=2),
    "posture.rdp_on": dict(
        why="Remote Desktop lets another device sign in to this PC with your password.",
        do="Settings > System > Remote Desktop: Off, unless you use it.", minutes=1),
    "posture.updates_old": dict(
        why="Windows security fixes arrive monthly; a PC that skips them stays open to known attacks.",
        do="Settings > Windows Update > Check for updates, then restart when it asks.", minutes=15),
    "posture.tamper_off": dict(
        why="Tamper Protection stops other programs from switching Defender off behind your back.",
        do="Windows Security > Virus & threat protection > Manage settings > Tamper Protection: On.", minutes=1),
    "posture.guest_on": dict(
        why="The Guest account lets anyone at the keyboard sign in without a password.",
        do="Ask Claude to switch the Guest account off (one command).", minutes=2),
    "posture.firewall_off": dict(
        why="The firewall is what keeps other devices on the network away from the programs on this PC.",
        do="Windows Security > Firewall & network protection > click each network type > switch it On.", minutes=2),
    "posture.realtime_off": dict(
        why="With real-time protection off, nothing checks a file when it is downloaded or started.",
        do="Windows Security > Virus & threat protection > Manage settings > Real-time protection: On.", minutes=1),
    "posture.defs_old": dict(
        why="Defender recognises threats from a list that is renewed several times a day. An old list misses new ones.",
        do="Windows Security > Virus & threat protection > Protection updates > Check for updates.", minutes=3),
    "leak.logs": dict(
        why="An agent wrote a key or login token into a plain log file. Logs get zipped, shared and uploaded.",
        do="Ask Claude to stop that agent logging the secret and to clean the log. Then replace the key that "
           "leaked (make a new one where it came from), because the old one must be treated as known.",
        minutes=15),
    "leak.scripts": dict(
        why="A key typed straight into a script travels with every copy, backup and upload of that script.",
        do="Ask Claude to move the key into that agent's .env file (or Windows Credential Manager) and replace "
           "the key.", minutes=15),
    "deps.": dict(
        why="An add-on this agent uses has a publicly known security hole.",
        do="Ask Claude to upgrade the add-ons listed in that agent's next update.", minutes=5),
    "zapp.down": dict(
        why="Zapp trades real money and is not watching its coins while it is off.",
        do="Open the Zapp app to start it. If you switched it off on purpose, accept the flag with "
           "accept_smith.bat so I stop repeating it.", minutes=1),
    "heartbeat.": dict(
        why="An agent that should be running has stopped reporting.",
        do="Open the fleet app and start it again; if it keeps stopping, tell Claude.", minutes=2),
    "smith.check.": dict(
        why="One of my own checks is broken, so part of the watch is blind.",
        do="Tell Claude; the reason is in Smith\\logs\\smith.log.", minutes=1),
}
DEFAULT = dict(why="", do="", minutes=None)


def for_key(key: str) -> dict:
    best = ""
    for prefix in ADVICE:
        if str(key).startswith(prefix) and len(prefix) > len(best):
            best = prefix
    return ADVICE.get(best, DEFAULT)
