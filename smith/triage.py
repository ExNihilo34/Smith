"""Triage (new in 2.0.0): fewer, clearer flags.

Four things live here, all pure functions so they are easy to test:

  grouping   - twenty "a zip holds a key file" flags become ONE flag that counts twenty
  accepting  - the owner can say "I know, leave it" about a flag (for some days, or for good);
               an accepted flag stays on the books but is never posted or repeated, and it comes
               back by itself if it gets worse or grows
  back-off   - a critical flag that stays open is repeated after 6 hours, then a day, then three
               days, then weekly (1.x repeated it every 6 hours for ever)
  score      - one number from 0 to 100 for the security posture, and the three things to do next
"""

from __future__ import annotations

from smith import advice

LEVELS = {"critical": 0, "warning": 1, "info": 2}
SHOW_MAX = 8
ITEMS_MAX = 200                    # the app can show every place behind a group, up to this many

# ---------------------------------------------------------------------------- grouping
# prefix of the per-item keys -> the one key they are told under.
GROUPS = [
    dict(prefix="security.zip_keys.", key="security.zip_keys",
         one="A zip holds key files", many="{n} zips hold key files",
         detail="A zip like this is easy to send or upload without thinking. Zips in the backups folder are "
                "only flagged: rebuild them without the .env files (or delete the ones you no longer need)."),
    dict(prefix="security.zip_token.", key="security.zip_token",
         one="A zip holds a copy of the Robinhood login token",
         many="{n} zips hold a copy of the Robinhood login token",
         detail="Whoever has one of these zips can trade on your account until the token inside expires. "
                "I never touch them: delete them yourself, then sign Meowth out of Robinhood and back in."),
    dict(prefix="security.robinhood_token.copy.", key="security.robinhood_token.copy",
         one="A COPY of the Robinhood login token is lying around",
         many="{n} COPIES of the Robinhood login token are lying around",
         detail="Whoever has one of these files can trade on your Robinhood account until it expires. Delete the "
                "copies yourself (I never touch them), and if you did not make them, sign Meowth out of "
                "Robinhood and back in so the old token stops working."),
    dict(prefix="security.startup_changed.", key="security.startup_changed",
         one="A startup script was changed", many="{n} startup scripts were changed",
         detail="Windows starts these files by itself, so they are a natural place for trouble to hide. "
                "If you or Claude changed them on purpose, double-click approve_smith.bat."),
    dict(prefix="security.startup_missing.", key="security.startup_missing",
         one="A startup script has disappeared", many="{n} startup scripts have disappeared",
         detail="A Windows task still starts them. If you removed them on purpose, run approve_smith.bat."),
    dict(prefix="security.unpinned.", key="security.unpinned",          # 3.21.0: one line instead of one per agent
         one="An agent installs add-ons without a fixed version",
         many="{n} agents install add-ons without a fixed version",
         detail="If one of those add-ons were hijacked, the next setup would pull it in. Pin exact versions (==) "
                "in each requirements.txt once things work; ask Claude to do it in the agent's next update."),
    dict(prefix="security.agent_mode.", key="security.agent_mode",
         one="Agent Mode has a launch command set", many="Agent Mode has {n} launch commands set",
         detail="agent_mode_windows.py will run that command with your full rights. "
                "Leave agent_launch_command empty unless you set it on purpose."),
]
_WATCH_NOTE = "Watch-only is on, so I changed nothing."


def group_key(key: str) -> str:
    """The key a finding is told under (its own key when it belongs to no group)."""
    for rule in GROUPS:
        if key.startswith(rule["prefix"]):
            return rule["key"]
    return key


def bullet_list(paths: list, limit: int = SHOW_MAX) -> str:
    shown = paths[:limit]
    more = len(paths) - len(shown)
    text = "\n".join(f"• `{p}`" for p in shown)
    return text + (f"\n• and {more} more" if more > 0 else "")


def group_findings(findings: list, make) -> list:
    """Merge the flags of each group into one. ``make`` builds a finding (engine.Finding)."""
    out, buckets = [], {}
    for f in findings:
        rule = None
        if f.kind == "flag":
            rule = next((r for r in GROUPS if f.key.startswith(r["prefix"])), None)
        if rule is None:
            out.append(f)
        else:
            buckets.setdefault(rule["key"], (rule, []))[1].append(f)
    for key, (rule, members) in buckets.items():
        members.sort(key=lambda f: (LEVELS.get(f.level, 9), f.where))
        n = len(members)
        level = members[0].level
        places = [m.where for m in members if m.where]
        detail = rule["detail"]
        if any(_WATCH_NOTE in (m.detail or "") for m in members):
            detail += ("\nWatch-only is on, so I changed nothing. If you switch watch-only off "
                       "(fix_mode_smith.bat), I fix the ones I may fix myself and you can undo it.")
        if n > 1 and places:
            detail += "\n" + bullet_list(places)
        out.append(make(key=key, agent=members[0].agent, level=level,
                        title=rule["one"] if n == 1 else rule["many"].format(n=n), detail=detail,
                        where=places[0] if n == 1 and places else "", kind="flag",
                        confirm=max(m.confirm for m in members), stale=False, count=n,
                        items=tuple(places[:ITEMS_MAX]) if len(places) > SHOW_MAX else ()))
    return out


def migrate_open(open_flags: dict, now: float) -> int:
    """Once, when 2.0.0 takes over 1.x's memory: fold the per-item open flags into their group, silently.

    Without this the first look would say "cleared" twenty times and then open the group as if it were news.
    Returns how many old records were folded.
    """
    folded = 0
    for rule in GROUPS:
        old = [k for k in open_flags if k.startswith(rule["prefix"])]
        if not old:
            continue
        recs = [open_flags.pop(k) for k in old]
        folded += len(recs)
        recs.sort(key=lambda r: LEVELS.get(r.get("level"), 9))
        n = len(recs)
        open_flags[rule["key"]] = {
            "first_seen": min(r.get("first_seen", now) for r in recs), "last_seen": now,
            "posted": max(r.get("posted", 0) for r in recs), "missing": 0, "level": recs[0].get("level", "warning"),
            "title": rule["one"] if n == 1 else rule["many"].format(n=n), "detail": rule["detail"],
            "where": "", "agent": recs[0].get("agent", "Smith"), "stale": False, "count": n, "repeats": 3,
        }
    return folded


# ---------------------------------------------------------------------------- accepting
def is_accepted(accepted: dict, key: str, level: str, count: int, now: float) -> bool:
    """True while the owner's "I know, leave it" still covers this flag.

    It stops covering it when the days ran out, when the flag became more serious than it was when
    accepted, or when it grew (more items than the owner said yes to).
    """
    rec = accepted.get(key) if isinstance(accepted, dict) else None
    if not isinstance(rec, dict):
        return False
    until = rec.get("until")
    if until is not None and now >= float(until):
        return False
    if LEVELS.get(level, 9) < LEVELS.get(rec.get("level"), 9):
        return False
    return int(count or 1) <= int(rec.get("count") or 1)


def why_back(accepted: dict, key: str, level: str, count: int, now: float) -> str:
    rec = accepted.get(key) or {}
    until = rec.get("until")
    if until is not None and now >= float(until):
        return "the time you gave it has run out"
    if LEVELS.get(level, 9) < LEVELS.get(rec.get("level"), 9):
        return "it has become more serious since you accepted it"
    return f"it has grown since you accepted it (was {rec.get('count', 1)}, now {count})"


def accept(accepted: dict, key: str, rec: dict, now: float, days: float | None = None, note: str = "") -> dict:
    entry = {"at": now, "until": (now + float(days) * 86400) if days else None, "note": str(note)[:200],
             "level": rec.get("level", "warning"), "count": int(rec.get("count") or 1),
             "title": rec.get("title", ""), "agent": rec.get("agent", "")}
    accepted[key] = entry
    return entry


# ---------------------------------------------------------------------------- back-off
BACKOFF = (1, 4, 12, 28)      # x the base (6 h): 6 hours, 1 day, 3 days, 7 days, then every 7 days


def repeat_after_s(base_s: float, repeats: int) -> float:
    return float(base_s) * BACKOFF[min(max(int(repeats or 0), 0), len(BACKOFF) - 1)]


# ---------------------------------------------------------------------------- score and "do next"
SECURITY_PREFIXES = ("security.", "exposure.", "autostart.", "posture.", "leak.", "deps.", "rooms.")
WEIGHT = {"critical": 25, "warning": 6, "info": 0}
GRADES = ((90, "strong"), (70, "fair"), (50, "needs attention"), (0, "at risk"))


def is_security(key: str) -> bool:
    return str(key).startswith(SECURITY_PREFIXES)


def merge_accepted(before: dict, mine: dict, theirs: dict) -> dict:
    """Three-way merge of the accepted list: `mine` is what a look made of `before`; `theirs` is what is in the
    file now (the owner may have accepted or taken back something in the meantime).

    The look's own changes win for the keys it changed; everything else is taken as the owner left it."""
    out = dict(theirs)
    for key in set(before) | set(mine):
        if mine.get(key) != before.get(key):       # the look changed or removed this one
            if key in mine:
                out[key] = mine[key]
            else:
                out.pop(key, None)
    return out


def score_parts(open_flags: dict) -> list:
    """[(key, points)] for every open security flag that costs points, the most costly first."""
    parts = []
    for key, rec in open_flags.items():
        if not is_security(key) or rec.get("accepted"):
            continue
        w = WEIGHT.get(rec.get("level"), 0)
        if not w:
            continue
        extra = min(max(int(rec.get("count") or 1) - 1, 0), 4)      # a group of many weighs a little more
        parts.append((key, w + extra * (5 if rec.get("level") == "critical" else 1)))
    parts.sort(key=lambda p: (-p[1], p[0]))
    return parts


def score(open_flags: dict) -> dict:
    """0-100 for the security posture: 100 minus points for each open security flag nobody accepted."""
    parts = score_parts(open_flags)
    value = max(0, 100 - sum(points for _key, points in parts))
    grade = next(words for floor, words in GRADES if value >= floor)
    return {"value": value, "grade": grade, "counted": len(parts)}


def do_next(open_flags: dict, now: float, limit: int = 3) -> list:
    """The most useful things for the owner to do, most serious and oldest first."""
    rows = []
    for key, rec in open_flags.items():
        if rec.get("accepted") or rec.get("level") not in ("critical", "warning"):
            continue
        tip = advice.for_key(key)
        rows.append((LEVELS[rec["level"]], 0 if is_security(key) else 1, rec.get("first_seen", now), key, rec, tip))
    rows.sort(key=lambda r: r[:3])
    out = []
    for _lv, _sec, _first, key, rec, tip in rows[:limit]:
        out.append({"key": key, "agent": rec.get("agent", ""), "level": rec["level"], "title": rec.get("title", ""),
                    "do": tip.get("do", ""), "why": tip.get("why", ""), "minutes": tip.get("minutes")})
    return out
