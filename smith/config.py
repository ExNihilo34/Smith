"""Settings. Every number here can be changed in config.toml in the Smith home folder."""

from __future__ import annotations

import copy
import os
import tomllib
from pathlib import Path

DEFAULTS: dict = {
    "fleet_folder": r"C:\AI Agent",
    "tick_minutes": 2,
    "alerts": {
        "post_levels": ["critical", "warning"],   # "info" items go to the daily summary only
        "repeat_critical_hours": 6,
        "max_messages_per_tick": 4,
        "max_messages_per_day": 40,
        "daily_summary": True,
        "daily_summary_hour": 8,                  # local PC time
        "week_review_day": 6,                     # the summary of this day looks back a week (0 = Monday, 6 = Sunday)
        "post_cleared": True,
    },
    "heartbeat": {
        # seconds without a heartbeat before Smith speaks. Claudia already says
        # "not responding" at 5 minutes for the others, so Smith waits longer.
        "warn_after_s": 900,
        "critical_after_s": 2700,
        "claudia_warn_after_s": 300,
        "morpheus_warn_after_s": 1800,
        "version_mismatch_after_s": 900,
        "money_agents": ["Zapp", "Meowth"],
    },
    "zapp": {
        "enabled": True,
        "supervisor_stale_s": 180,
        "loop_stale_s": 420,
        "errors_warn": 3,
        "errors_critical": 5,
        "no_stop_ticks": 3,
        "same_coin_buys_per_hour": 4,
        "buys_per_day_warn": 20,
        "log_errors_per_hour": 10,
        "quotes_stale_s": 900,
    },
    "meowth": {
        "enabled": True,
        "needs_attention_critical_s": 3600,
        "orders_per_day_warn": 20,
        "stuck_order_s": 1800,
        "quotes_stale_s": 900,
        "equity_unexplained_usd": 25.0,
        "equity_unexplained_pct": 8.0,
        "chat_month_warn_usd": 4.0,
    },
    "shared": {
        "enabled": True,
        "chat_day_warn_usd": 1.0,
        "chat_day_critical_usd": 1.8,
        "chat_jump_usd": 0.5,
        "desk_stale_s": 1800,
        "desk_warmup_s": 600,                     # (1.1.2) an agent's shared notes lag its start: wait this long
    },
    "claudia": {
        "enabled": True,
        "frozen_warn_s": 86400,
        "in_flight_warn_s": 5400,
        "deploy_warn_s": 1200,
        "log_errors_per_hour": 5,
        "call_cost_warn_usd": 0.25,
    },
    "nines": {"enabled": True, "log_errors_per_day": 3, "log_errors_per_hour_critical": 20, "backup_stale_s": 180000},
    "key": {"enabled": True, "day_cost_warn_usd": 0.05, "day_cost_critical_usd": 0.5, "month_cost_warn_usd": 16.0},
    "morpheus": {"enabled": True},
    "series": {"window": 20, "min_points": 10, "k": 5.0},
    # Smith's security watch (new in Smith 1.0.0).
    "security": {
        "enabled": True,
        "scan_minutes": 10,               # how often the fleet folder is searched for stray keys
        "system_check_hours": 6,          # how often Windows Defender, the firewall and Tailscale are asked
        "startup_list_minutes": 60,       # (2.0.0) how often Windows is asked which files its tasks start
        "defender_signature_days": 7,     # virus definitions older than this: warning
        # Folders whose key files are needed (live homes and rollback targets). Never treated as strays.
        "protected": ["Key_v1.0.0", "NineS_v1.4.0", "Key_v2.1.0"],
        "skip_dirs": [".venv", "venv", "__pycache__", "node_modules", ".git", "site-packages", ".pytest_cache"],
        "max_zip_mb": 500,                # zips bigger than this are not opened
        "startup_files": [],              # extra startup files to fingerprint (full paths)
        "agent_mode_dirs": ["~/.ai_agent_mode"],
        "robinhood_token": "Meowth\\data\\mcp_auth.json",
        # Other agents' OWN Robinhood sign-ins (new in 1.1.1). Each is a separate sign-in, not a copy of
        # Meowth's: reported as info, never as a stray copy. Morpheus only reads prices with its own.
        "known_tokens": ["Morpheus\\data\\mcp_auth.json"],
    },
    # What the fleet exposes (new in 2.0.0): listeners, things that start by themselves, Windows settings.
    "exposure": {
        "enabled": True,
        "minutes": 30,                    # how often Windows is asked about listeners and autostarts
        "listeners": True,
        "autostart": True,
        "posture": True,
        "posture_hours": 6,
        "defs_age_days": 7,
        "update_age_days": 60,            # no Windows update installed for this long: warning
    },
    # Keys written into logs or typed into scripts (new in 2.0.0). Found by shape; never shown.
    "leaks": {"enabled": True, "minutes": 60, "budget_s": 15},
    # Add-ons with published security holes, asked from api.osv.dev once a day (new in 2.0.0).
    "deps": {"enabled": True, "hours": 24},
    # What Smith may change by itself. With watch_only = true (the default) Smith changes NOTHING.
    "fixing": {
        "watch_only": True,
        "max_fixes_per_day": 10,
        "stray_keys": True,               # move stray key copies (in _to_delete folders, loose zips) into quarantine
        "startup_scripts": True,          # put back the approved copy of a changed startup script
        "helper_scripts": True,           # archive old one-off _claude_ helper scripts in Guides
        "startup_restore_after_minutes": 30,
        "helper_min_age_days": 14,
    },
    # How Smith speaks (new in 1.1.0). style: "agent_smith" or "plain".
    "voice": {
        "style": "agent_smith",
        "owner_address": "Jacob",         # how Smith addresses you, for example "Mr. <your surname>" or "Sir"
    },
    # Smith in #break_room and #meeting_room (new in 1.1.0). setup_rooms_smith.bat fills in the ids.
    "rooms": {
        "enabled": False,
        "bot_id": "",                     # Smith's own bot user id
        "owner_id": "",                   # your Discord user id
        "break_room_channel_id": "",
        "peers": "",                      # the other agents' bot ids: "Zapp=<id>,NineS=<id>,Key=<id>,Meowth=<id>"
        "meeting_room": True,
        "daily_start": True,              # may start one exchange a day with another agent
        "guard": True,
        "poll_seconds": 10,
        "model": "claude-opus-5-5",
        "effort": "low",
        "max_tokens": 2000,
        "daily_cap_usd": 0.30,            # Smith's own cap; the fleet's shared $2/day budget applies as well
    },
}


def _merge(base: dict, extra: dict) -> dict:
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            _merge(base[key], value)
        else:
            base[key] = value
    return base


def load(home: Path) -> tuple[dict, str | None]:
    """Returns (settings, problem). A broken config.toml never stops Smith: defaults are used and the problem is reported."""
    cfg = copy.deepcopy(DEFAULTS)
    path = Path(home) / "config.toml"
    problem = None
    if path.exists():
        try:
            with open(path, "rb") as handle:
                user = tomllib.load(handle)
            if isinstance(user, dict):
                _merge(cfg, user)
        except (OSError, tomllib.TOMLDecodeError) as exc:
            problem = f"config.toml could not be read ({type(exc).__name__}: {exc}); built-in settings are used"
    return cfg, problem


def load_env(home: Path) -> dict:
    """KEY=VALUE lines from .env in the Smith home. Real environment variables win."""
    out: dict = {}
    path = Path(home) / ".env"
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError:
        text = ""
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        out[key.strip()] = value.strip().strip('"').strip("'")
    for key in ("SMITH_DISCORD_WEBHOOK", "DRY_RUN", "TRIUMVIRATE_SANDBOX"):
        if key in os.environ:
            out[key] = os.environ[key]
    return out


def truthy(value) -> bool:
    return str(value or "").strip().lower() in ("1", "true", "yes", "on")


def watch_only(cfg: dict) -> bool:
    """True unless the owner switched watch-only off. Anything that is not exactly false keeps it on."""
    value = cfg.get("fixing", {}).get("watch_only", True)
    return value is not False
