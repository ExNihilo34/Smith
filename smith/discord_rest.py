"""Smith's own Discord bot, over Discord's REST API (standard library only, like the rest of Smith).

The agents of the fleet all poll Discord the same way: read a channel's new messages every few seconds, post
replies. Smith does the same with its own bot. The token comes from Windows Credential Manager (smith.keystore)
and is never written to a file or a log.
"""

from __future__ import annotations

import base64
import json
import logging
import time
import urllib.error
import urllib.request

from smith import __version__

log = logging.getLogger("smith.discord")

API = "https://discord.com/api/v10"
DISCORD_EPOCH_MS = 1420070400000
TIMEOUT_S = 10
# View Channels (1024) + Send Messages (2048) + Read Message History (65536)
INVITE_PERMISSIONS = 68608


def snowflake(unix_seconds: float) -> int:
    """The smallest Discord id that could have been made at this moment."""
    return max(0, int(unix_seconds * 1000) - DISCORD_EPOCH_MS) << 22


def bot_id_from_token(token: str) -> str:
    """A bot token's first part is the bot's user id in base64 (public). '' when it cannot be read."""
    first = (token or "").split(".")[0]
    try:
        text = base64.urlsafe_b64decode((first + "=" * (-len(first) % 4)).encode()).decode()
    except (ValueError, UnicodeDecodeError):
        return ""
    return text if text.isdigit() else ""


def invite_link(bot_id: str) -> str:
    return (f"https://discord.com/oauth2/authorize?client_id={bot_id}&scope=bot"
            f"&permissions={INVITE_PERMISSIONS}")


class Discord:
    """request() never raises. It returns (HTTP status, decoded JSON or None); status 0 = not reachable."""

    def __init__(self, token: str, urlopen=None, clock=time.time):
        self._token = (token or "").strip()
        self._urlopen = urlopen or urllib.request.urlopen
        self.clock = clock
        self.backoff_until = 0.0
        self.failures = 0
        self.token_rejected = False
        self.last_problem = ""

    def request(self, method: str, path: str, body: dict | None = None) -> tuple[int, object]:
        if self.token_rejected:
            return 401, None
        if self.clock() < self.backoff_until:
            return 0, None
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(API + path, data=data, method=method)
        req.add_header("Authorization", f"Bot {self._token}")
        req.add_header("User-Agent", f"DiscordBot (local, {__version__}) smith")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with self._urlopen(req, timeout=TIMEOUT_S) as resp:
                status = getattr(resp, "status", 200)
                raw = resp.read()
        except urllib.error.HTTPError as exc:
            status = exc.code
            try:
                raw = exc.read()
            except Exception:
                raw = b""
        except Exception as exc:  # no network, DNS, timeout
            self._fail(type(exc).__name__)
            return 0, None
        try:
            parsed = json.loads(raw.decode("utf-8")) if raw else None
        except (ValueError, UnicodeDecodeError):
            parsed = None
        if status == 429:
            wait = 5.0
            if isinstance(parsed, dict):
                try:
                    wait = float(parsed.get("retry_after", 5))
                except (TypeError, ValueError):
                    wait = 5.0
            self.backoff_until = self.clock() + min(60.0, max(1.0, wait))
            self.last_problem = "Discord asked Smith to slow down"
            return 429, None
        if status == 401:
            self.token_rejected = True
            self.last_problem = "Discord rejected Smith's bot token (run setup_rooms_smith.bat again)"
            log.error("Discord: %s.", self.last_problem)
            return 401, None
        if status == 403:
            self.last_problem = ("Smith's bot may not see or post in that channel (give it View Channels, "
                                 "Send Messages and Read Message History there)")
            return 403, None
        if status >= 500:
            self._fail(f"HTTP {status}")
            return status, None
        self.failures = 0
        return status, parsed

    def _fail(self, what: str) -> None:
        self.failures += 1
        self.backoff_until = self.clock() + min(120.0, 5.0 * self.failures)
        self.last_problem = f"Discord not reachable ({what})"
        if self.failures in (1, 10) or self.failures % 100 == 0:
            log.warning("Discord: %s, %d time(s) in a row.", self.last_problem, self.failures)

    # ---------------------------------------------------------------- the calls Smith uses
    def me(self) -> dict | None:
        status, data = self.request("GET", "/users/@me")
        return data if status == 200 and isinstance(data, dict) else None

    def guilds(self) -> list:
        status, data = self.request("GET", "/users/@me/guilds")
        return data if status == 200 and isinstance(data, list) else []

    def guild(self, guild_id: str) -> dict | None:
        status, data = self.request("GET", f"/guilds/{guild_id}")
        return data if status == 200 and isinstance(data, dict) else None

    def channels(self, guild_id: str) -> list:
        status, data = self.request("GET", f"/guilds/{guild_id}/channels")
        return data if status == 200 and isinstance(data, list) else []

    def messages(self, channel_id: str, after: int | None = None, limit: int = 50) -> list | None:
        """Newest first, as Discord gives them. None when the read failed."""
        query = f"?limit={int(limit)}" + (f"&after={int(after)}" if after else "")
        status, data = self.request("GET", f"/channels/{channel_id}/messages{query}")
        return data if status == 200 and isinstance(data, list) else None

    def post(self, channel_id: str, text: str) -> bool:
        """Post a message (split on line ends into at most 4 parts). Nobody is pinged by it."""
        from smith.guard import room_safe
        from smith.notify import split_message
        ok = True
        for part in split_message(room_safe(text), 1900)[:4]:
            status, _ = self.request("POST", f"/channels/{channel_id}/messages",
                                     {"content": part, "allowed_mentions": {"parse": []}})
            ok = ok and status in (200, 201)
        return ok
