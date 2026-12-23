"""Smith's own keys (its Discord bot token and its Anthropic key), kept in Windows Credential Manager.

Windows encrypts these for your Windows account. Smith never writes them to a file or a log and never shows
them. You can see (not read) them in Control Panel > Credential Manager > Windows Credentials, listed as
"Smith:discord_bot_token" and "Smith:anthropic_api_key".

Standard library only: Credential Manager is reached through ctypes (advapi32 CredReadW / CredWriteW /
CredDeleteW), the same store the `keyring` package uses. For tests, SMITH_SECRETS=memory keeps them in memory.
"""

from __future__ import annotations

import getpass
import os
import re

SERVICE = "Smith"
ITEMS = {
    "discord_bot_token": "Smith's Discord bot token",
    "anthropic_api_key": "Smith's Anthropic API key",
    "selftest": "Smith self-test entry (the installer writes and removes it; safe to delete)",
}
_mem: dict[str, str] = {}

CRED_TYPE_GENERIC = 1
CRED_PERSIST_LOCAL_MACHINE = 2
ERROR_NOT_FOUND = 1168


class SecretsUnavailable(RuntimeError):
    """Credential Manager cannot be used on this computer."""


def _memory() -> bool:
    return os.environ.get("SMITH_SECRETS") == "memory"


def target(name: str) -> str:
    return f"{SERVICE}:{name}"


def _win():
    """(advapi32, CREDENTIAL type) or raise SecretsUnavailable."""
    if os.name != "nt":
        raise SecretsUnavailable("Windows Credential Manager only exists on Windows")
    import ctypes
    from ctypes import wintypes

    class CREDENTIAL(ctypes.Structure):
        _fields_ = [
            ("Flags", wintypes.DWORD),
            ("Type", wintypes.DWORD),
            ("TargetName", wintypes.LPWSTR),
            ("Comment", wintypes.LPWSTR),
            ("LastWritten", wintypes.FILETIME),
            ("CredentialBlobSize", wintypes.DWORD),
            ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
            ("Persist", wintypes.DWORD),
            ("AttributeCount", wintypes.DWORD),
            ("Attributes", ctypes.c_void_p),
            ("TargetAlias", wintypes.LPWSTR),
            ("UserName", wintypes.LPWSTR),
        ]

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    advapi32.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                   ctypes.POINTER(ctypes.POINTER(CREDENTIAL))]
    advapi32.CredReadW.restype = wintypes.BOOL
    advapi32.CredWriteW.argtypes = [ctypes.POINTER(CREDENTIAL), wintypes.DWORD]
    advapi32.CredWriteW.restype = wintypes.BOOL
    advapi32.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
    advapi32.CredDeleteW.restype = wintypes.BOOL
    advapi32.CredFree.argtypes = [ctypes.c_void_p]
    advapi32.CredFree.restype = None
    return ctypes, advapi32, CREDENTIAL


def backend() -> tuple[bool, str]:
    """(usable, description)."""
    if _memory():
        return True, "in memory (tests)"
    try:
        _win()
        return True, "Windows Credential Manager"
    except (SecretsUnavailable, OSError, AttributeError) as exc:
        return False, str(exc)


def get(name: str) -> str | None:
    if name not in ITEMS:
        raise KeyError(name)
    if _memory():
        value = _mem.get(name)
        return value.strip() if value else None
    try:
        ctypes, advapi32, CREDENTIAL = _win()
    except (SecretsUnavailable, OSError, AttributeError):
        return None
    pcred = ctypes.POINTER(CREDENTIAL)()
    if not advapi32.CredReadW(target(name), CRED_TYPE_GENERIC, 0, ctypes.byref(pcred)):
        return None
    try:
        cred = pcred.contents
        raw = ctypes.string_at(cred.CredentialBlob, cred.CredentialBlobSize)
    finally:
        advapi32.CredFree(pcred)
    try:
        value = raw.decode("utf-16-le")
    except UnicodeDecodeError:
        value = raw.decode("utf-8", "replace")
    return value.strip() or None


def put(name: str, value: str) -> None:
    if name not in ITEMS:
        raise KeyError(name)
    value = (value or "").strip()
    if not value:
        raise ValueError("empty")
    if _memory():
        _mem[name] = value
        return
    ctypes, advapi32, CREDENTIAL = _win()
    blob = value.encode("utf-16-le")
    buffer = (ctypes.c_ubyte * len(blob)).from_buffer_copy(blob)
    cred = CREDENTIAL()
    cred.Type = CRED_TYPE_GENERIC
    cred.TargetName = target(name)
    cred.Comment = ITEMS[name]
    cred.CredentialBlobSize = len(blob)
    cred.CredentialBlob = ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte))
    cred.Persist = CRED_PERSIST_LOCAL_MACHINE
    cred.UserName = SERVICE
    if not advapi32.CredWriteW(ctypes.byref(cred), 0):
        raise SecretsUnavailable(f"Credential Manager refused to save it (Windows error {ctypes.get_last_error()})")


def delete(name: str) -> bool:
    if name not in ITEMS:
        raise KeyError(name)
    if _memory():
        return _mem.pop(name, None) is not None
    try:
        ctypes, advapi32, _ = _win()
    except (SecretsUnavailable, OSError, AttributeError):
        return False
    return bool(advapi32.CredDeleteW(target(name), CRED_TYPE_GENERIC, 0))


def stored(name: str) -> bool:
    return bool(get(name))


# ---------------------------------------------------------------- shape checks (never echo the value)
def check_bot_token(text: str) -> str | None:
    text = (text or "").strip()
    if len(text.split(".")) != 3:
        return ("a Discord bot token has three parts separated by dots "
                "(Developer Portal > your app > Bot > Reset Token)")
    if not re.fullmatch(r"[A-Za-z0-9._-]+", text):
        return "it contains characters a bot token never has (an extra space or quote?)"
    return None


def check_anthropic_key(text: str) -> str | None:
    text = (text or "").strip()
    if not text.startswith("sk-ant-"):
        return "an Anthropic API key starts with 'sk-ant-' (console.anthropic.com > API Keys)"
    if len(text) < 40 or not re.fullmatch(r"[A-Za-z0-9_-]+", text):
        return "that does not look like a whole Anthropic API key (was it cut off when copied?)"
    return None


CHECKS = {"discord_bot_token": check_bot_token, "anthropic_api_key": check_anthropic_key}


def ask_hidden(prompt: str, ask=getpass.getpass) -> str:
    """Hidden input. Pasting works (right-click or Ctrl+V in the window); nothing is shown."""
    return (ask(prompt + " (hidden: paste it, then press Enter): ") or "").strip()
