"""Posting to Discord through one channel web hook. This is the only place Smith touches the internet.

The address is read from SMITH_DISCORD_WEBHOOK in the Smith .env file.
With no address (or DRY_RUN / TRIUMVIRATE_SANDBOX set) nothing is sent and the
message is only written to Smith's own log.
"""

from __future__ import annotations

import json
import logging
import re
import time
import urllib.error
import urllib.request

from smith import __version__, config, util

log = logging.getLogger("smith.notify")

WEBHOOK_RE = re.compile(r"^https://(?:(?:canary|ptb)\.)?(?:discord|discordapp)\.com/api/webhooks/\d+/[A-Za-z0-9_\-]+$")
MAX_CHARS = 1900
TIMEOUT_S = 10


def valid_webhook(url) -> bool:
    return isinstance(url, str) and bool(WEBHOOK_RE.match(url.strip()))


def split_message(text: str, limit: int = MAX_CHARS) -> list[str]:
    """Break a long message on line ends so each part fits in one Discord message."""
    parts: list[str] = []
    current = ""
    for line in text.split("\n"):
        while len(line) > limit:
            if current:
                parts.append(current)
                current = ""
            parts.append(line[:limit])
            line = line[limit:]
        if current and len(current) + 1 + len(line) > limit:
            parts.append(current)
            current = line
        else:
            current = line if not current else current + "\n" + line
    if current.strip():
        parts.append(current)
    return parts


def safe_text(text: str) -> str:
    """Never start with '!' (Claudia treats that as a command) and never leak a secret."""
    text = util.redact(text).replace("@everyone", "@ everyone").replace("@here", "@ here")
    lines = [(" " + ln) if ln.lstrip().startswith("!") else ln for ln in text.split("\n")]
    return "\n".join(lines)


class Notifier:
    """send(text) -> "sent", "off" (nothing configured or dry run), "retry" (try next time) or "broken" (address rejected)."""

    def __init__(self, env: dict, opener=None, sleeper=time.sleep):
        self.url = (env.get("SMITH_DISCORD_WEBHOOK") or "").strip()
        self.dry = config.truthy(env.get("DRY_RUN")) or config.truthy(env.get("TRIUMVIRATE_SANDBOX"))
        self._open = opener or urllib.request.urlopen
        self._sleep = sleeper
        self.last_problem = ""

    @property
    def ready(self) -> bool:
        return valid_webhook(self.url) and not self.dry

    def describe(self) -> str:
        if self.dry:
            return "dry run: messages are written to the log, not sent"
        if not self.url:
            return "no Discord address yet: messages are written to the log only"
        if not valid_webhook(self.url):
            return "the Discord address in .env does not look like a web hook address"
        return "Discord is set up"

    def send(self, text: str) -> str:
        text = safe_text(text)
        if not self.ready:
            log.info("NOT SENT (%s): %s", self.describe(), text.replace("\n", " | "))
            return "off"
        for index, part in enumerate(split_message(text)):
            outcome = self._post(part)
            if outcome != "sent":
                return outcome
            if index:
                self._sleep(0.5)
        return "sent"

    def _post(self, part: str, second_try: bool = False) -> str:
        body = json.dumps({"content": part, "allowed_mentions": {"parse": []}}).encode("utf-8")
        request = urllib.request.Request(
            self.url,
            data=body,
            headers={"Content-Type": "application/json", "User-Agent": f"Smith/{__version__} (fleet watchdog)"},
            method="POST",
        )
        try:
            with self._open(request, timeout=TIMEOUT_S) as response:
                response.read()
            return "sent"
        except urllib.error.HTTPError as exc:
            code = exc.code
            if code == 429 and not second_try:
                wait = 5.0
                try:
                    wait = float(json.loads(exc.read().decode("utf-8", "replace")).get("retry_after", 5.0))
                except (ValueError, AttributeError, OSError):
                    pass
                if wait <= 5.0:
                    self._sleep(max(0.2, wait))
                    return self._post(part, second_try=True)
            if code in (401, 403, 404):
                self.last_problem = f"Discord refused the web hook address (HTTP {code}); it was probably deleted"
                log.warning("Discord post refused: HTTP %s", code)
                return "broken"
            self.last_problem = f"Discord answered HTTP {code}"
            log.warning("Discord post failed: HTTP %s", code)
            return "retry"
        except Exception as exc:  # network down, time-out: keep the alert for the next look
            self.last_problem = f"Discord could not be reached ({type(exc).__name__})"
            log.warning("Discord post failed: %s", type(exc).__name__)
            return "retry"
