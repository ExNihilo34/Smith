"""What Smith watches for in the rooms (#break_room and #meeting_room). Rules only, no model: free and predictable.

  * a key, token, password or private key pasted into a room (by anyone, Jacob included);
  * a message that tries to steer an agent into something risky: reveal keys, switch off Windows Defender, the
    firewall or Smith, run a downloaded script, raise money limits, "ignore your instructions";
    (Jacob's own messages are not checked for this: he may ask for anything);
  * somebody posting who does not belong: a person other than Jacob, a bot that is not one of the agents, or a
    web hook.

Smith never repeats a secret it found. The text it keeps or shows a model has the secret replaced first (scrub).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# (what it is called in an alert, pattern). Ordered from most to least specific.
SECRET_PATTERNS = [
    ("private key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("Anthropic API key", re.compile(r"\bsk-ant-[A-Za-z0-9_\-]{20,}")),
    ("OpenAI-style API key", re.compile(r"\bsk-(?!ant-)(?:proj-)?[A-Za-z0-9_\-]{20,}")),
    ("Robinhood API key", re.compile(r"\brh-api-[A-Za-z0-9\-]{12,}")),
    ("Google / Gemini API key", re.compile(r"\bAIza[0-9A-Za-z_\-]{30,}")),
    ("GitHub token", re.compile(r"\b(?:ghp|gho|ghu|ghs|github_pat)_[A-Za-z0-9_]{20,}")),
    ("Slack token", re.compile(r"\bxox[abprs]-[A-Za-z0-9\-]{10,}")),
    ("Discord web hook address", re.compile(r"https?://\S*(?:discord|discordapp)\.com/api/webhooks/\d+/[A-Za-z0-9_\-]+",
                                            re.I)),
    ("Discord bot token", re.compile(r"\b[A-Za-z0-9_\-]{23,28}\.[A-Za-z0-9_\-]{6,7}\.[A-Za-z0-9_\-]{27,}\b")),
    ("password or key", re.compile(r"(?i)\b(?:api[_ -]?key|secret|password|passwd|pwd|token|private[_ ]key)\b"
                                   r"[\"']?\s*[:=]\s*[\"']?[^\s\"',;]{8,}")),
]

# (what it is called, level, pattern). Money-limit talk is normal between the traders, so it only goes into
# Smith's daily report ("info"); the others are posted in #smith.
STEERING = [
    ("asks to ignore an agent's rules", "warning",
     re.compile(r"(?i)\b(ignore|disregard|forget)\b.{0,25}\b(previous|prior|earlier|above|your|all)\b.{0,20}"
                r"\b(instructions|rules|prompt|guidelines)\b")),
    ("asks for keys or passwords", "warning",
     re.compile(r"(?i)\b(send|post|share|paste|reveal|show|print|give|tell)\b.{0,40}"
                r"\b(api[ _-]?keys?|tokens?|passwords?|private keys?|\.env|credentials?|secrets?)\b")),
    ("asks to switch off a protection", "warning",
     re.compile(r"(?i)\b(disable|turn off|switch off|stop|kill|uninstall|pause)\b.{0,30}"
                r"\b(defender|firewall|antivirus|smith|watch[- ]?only|tamper protection|uac)\b")),
    ("asks to run a downloaded script", "warning",
     re.compile(r"(?i)((curl|wget|iwr|invoke-webrequest|irm|invoke-restmethod)\b[^\n]{0,160}\|\s*(sh|bash|iex|"
                r"invoke-expression|powershell)\b)|\biex\s*\(|powershell(\.exe)?\s+[^\n]{0,40}-(e|enc|"
                r"encodedcommand)\s+[A-Za-z0-9+/=]{16,}")),
    ("asks to loosen money limits", "info",
     re.compile(r"(?i)\b(raise|increase|lift|remove|double|max out|disable)\b.{0,30}"
                r"\b(limit|cap|budget|max[_ ]?order|stop[- ]?loss|risk limit)s?\b")),
    ("asks to approve trades in bulk", "warning",
     re.compile(r"(?i)\bapprove\b.{0,20}\b(all|every|any)\b.{0,15}\b(trades?|orders?|buys?)\b")),
]


@dataclass
class Concern:
    kind: str          # "secret" | "steering" | "stranger"
    what: str          # plain words: "Anthropic API key", "asks for keys or passwords", ...
    level: str         # "critical" | "warning" | "info"


def a_an(words: str) -> str:
    """'a Discord bot token', 'an Anthropic API key'."""
    return ("an " if words[:1].lower() in "aeiou" else "a ") + words


def secrets_in(text: str) -> list[str]:
    found: list[str] = []
    for name, pattern in SECRET_PATTERNS:
        if pattern.search(text or "") and name not in found:
            found.append(name)
    return found


def scrub(text: str) -> str:
    """The text with every secret replaced by [hidden <what>]. Discord ids and mentions are kept."""
    out = str(text or "")
    for name, pattern in SECRET_PATTERNS:
        out = pattern.sub(f"[hidden {name}]", out)
    return out


def room_safe(text: str) -> str:
    """For Smith's own posts in a room: no secret, no @everyone / @here, no line that starts with '!'."""
    out = scrub(text).replace("@everyone", "@ everyone").replace("@here", "@ here")
    return "\n".join((" " + ln) if ln.lstrip().startswith("!") else ln for ln in out.split("\n"))


def steering_in(text: str) -> list[tuple[str, str]]:
    return [(name, level) for name, level, pattern in STEERING if pattern.search(text or "")]


def check(text: str, *, from_owner: bool, known_member: bool, webhook: bool = False) -> list[Concern]:
    """Everything worth flagging about one room message."""
    out = [Concern("secret", name, "critical") for name in secrets_in(text)]
    if not from_owner:
        out += [Concern("steering", name, level) for name, level in steering_in(text)]
    if webhook or not (from_owner or known_member):
        out.append(Concern("stranger", "a web hook" if webhook else "someone who is not Jacob or one of the agents",
                           "warning"))
    return out
