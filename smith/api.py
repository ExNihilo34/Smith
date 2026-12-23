"""What Smith's desktop app may ask for (new in 3.0.0). No window code here, so every line can be tested.

The app reads data\\status.json (already redacted by the engine) and changes only what the owner clicks:
accept a flag or take that back (data\\triage.json), pause or resume (the PAUSED file), the watch-only switch
(one line of config.toml) and the approval of startup scripts. Longer jobs (look now, self-check, test message)
run the same commands the .bat files run, as a hidden child program, and hand back their words.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import time
from pathlib import Path

from smith import __version__, advice, config, engine, triage, util
from smith.store import HomeStore

LEVELS = ("critical", "warning", "info")
LEVEL_WORD = {"critical": "Look now", "warning": "Worth a look", "info": "For your information"}
LOOK_EVERY_S = 120                 # Smith's Windows task starts a look every 2 minutes
STALE_S = 600                      # no finished look for this long: the app says so instead of showing old news
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
JOBS = {                           # the only commands the app can start
    "check": ("check",),
    "doctor": ("doctor",),
    "test-alert": ("test-alert",),
    "tick": ("tick",),
}


# ---------------------------------------------------------------------------- reading
def snapshot(home, now: float | None = None) -> dict:
    """Everything one screen refresh needs. Never raises: a missing or half-written file gives an empty picture.

    What the owner accepted a moment ago is applied here at once (the engine only learns of it at its next look),
    so the score, the counts and "do next" answer a click immediately.
    """
    now = time.time() if now is None else now
    store = HomeStore(home)
    status = util.read_json(store.path("data", "status.json"))
    ok = util.is_dict(status)
    status = dict(status) if ok else {}
    accepted = engine.load_accepted(store)
    flags = []
    for raw in _list(status.get("flags")):
        if not util.is_dict(raw) or not raw.get("key"):
            continue
        f = dict(raw)
        f["level"] = f.get("level") if f.get("level") in LEVELS else "info"
        f["count"] = int(f.get("count") or 1)
        f["accepted"] = triage.is_accepted(accepted, f["key"], f["level"], f["count"], now)
        tip = advice.for_key(f["key"])
        f.setdefault("why", tip.get("why", ""))
        if not f.get("do"):
            f["do"] = tip.get("do", "")
        f["items"] = [plain(p) for p in _list(f.get("items")) if isinstance(p, str)]
        f["since_ts"] = util.parse_iso(f.get("since")) or now
        f["age"] = util.age_words(now - f["since_ts"])
        f["age_short"] = age_short(now - f["since_ts"])
        # Smith says in the flag's own words when it could put this right itself; the app turns that into a button.
        f["fixable"] = any(words in str(f.get("detail") or "") for words in FIXABLE_WORDS)
        # The answer to these flags is "they are fine as they are now": approve_smith.bat, or the button in the app.
        f["approvable"] = any(BAT in str(f.get(field) or "") for field in ("do", "detail") for BAT in APPROVE_BAT)
        for field in ("do", "detail"):              # in the app the switch is a button, not a .bat file
            if isinstance(f.get(field), str):
                f[field] = f[field].replace(" (fix_mode_smith.bat)", "")
                for bat in APPROVE_BAT:
                    f[field] = f[field].replace(bat, APPROVE_IN_APP)
        f["title"] = plain(f.get("title"))
        f["detail"] = plain(f.get("detail"))
        if f["accepted"]:
            until = (accepted.get(f["key"]) or {}).get("until")
            f["accepted_words"] = ("accepted until " + time.strftime("%b %d", time.localtime(until))) if until \
                else "accepted until it grows or gets worse"
        flags.append(f)
    order = {lv: i for i, lv in enumerate(LEVELS)}
    flags.sort(key=lambda f: (1 if f["accepted"] else 0, order[f["level"]], f["since_ts"]))
    as_open = {f["key"]: {"level": f["level"], "count": f["count"], "accepted": f["accepted"], "agent": f.get("agent", ""),
                          "title": f["title"], "first_seen": f["since_ts"]} for f in flags}
    live = [f for f in flags if not f["accepted"]]
    looked = util.parse_iso(status.get("time"))
    age = (now - looked) if looked else None
    agents = []
    for name, info in sorted(_dict(status.get("agents")).items()):
        if util.is_dict(info):
            beat = info.get("heartbeat_age_s")
            agents.append({"name": name, "state": str(info.get("state") or "?"), "version": str(info.get("version") or ""),
                           "words": plain(info.get("words")), "age": util.age_words(beat) if beat is not None else "",
                           "age_short": age_short(beat) if beat is not None else "",
                           "flags": sum(1 for f in flags if f.get("agent") == name and not f["accepted"]
                                        and f["level"] != "info")})
    checks = [{"name": name, "label": check_words(name), "avg_s": float(rec.get("avg_s") or 0),
               "fails": int(rec.get("fails") or 0)}
              for name, rec in sorted(_dict(status.get("checks")).items()) if util.is_dict(rec)]
    return {
        "ok": ok,
        "home": str(store.home),
        "version": str(status.get("version") or __version__),
        "app_version": __version__,
        "looked_ts": looked,
        "looked_age_s": age,
        "looked_words": (util.age_words(age) + " ago") if age is not None else "never",
        "stale": age is None or age > STALE_S,
        "paused": store.exists("PAUSED"),
        "watch_only": bool(status.get("watch_only", True)),
        "mode": str(status.get("watching") or "watch-only"),
        "score": triage.score(as_open) if ok else {"value": 0, "grade": "unknown", "counted": 0},
        "score_parts": score_parts(flags, as_open) if ok else [],
        "do_next": [dict(step, do=str(step.get("do") or "").replace(" (fix_mode_smith.bat)", ""))
                    for step in triage.do_next(as_open, now, limit=5)],
        "flags": flags,
        "open_flags": len([f for f in live if f["level"] != "info"]),
        "open_critical": len([f for f in live if f["level"] == "critical"]),
        "open_info": len([f for f in live if f["level"] == "info"]),
        "accepted_flags": len(flags) - len(live),
        "agents": agents,
        "pc": pc_facts(status, now),
        "checks": checks,
        "week": status.get("week") if util.is_dict(status.get("week")) else {},
        "discord": plain(status.get("discord")),
        "messages_today": int(status.get("messages_today") or 0),
        "messages_waiting": int(status.get("messages_waiting") or 0),
        "looks_total": int(status.get("looks_total") or 0),
        "fixes_changed": util.mtime(store.path("data", "fixes.jsonl")),
        "log_changed": util.mtime(store.path("logs", "smith.log")),
        "fingerprint": (util.mtime(store.path("data", "status.json")), util.mtime(store.path("data", "triage.json")),
                        store.exists("PAUSED")),
    }


def score_parts(flags: list, as_open: dict) -> list[dict]:
    """Where the points went: [{key, title, level, points, gain}], the most costly first.

    `gain` is what the score would rise by if this one flag were fixed or accepted. It is smaller than `points`
    only when the score sits at 0 with more lost than there was to lose."""
    parts = triage.score_parts(as_open)
    lost = sum(points for _key, points in parts)
    by_key = {f["key"]: f for f in flags}
    out = []
    for key, points in parts:
        f = by_key.get(key, {})
        gain = max(0, 100 - (lost - points)) - max(0, 100 - lost)
        out.append({"key": key, "title": f.get("title", key), "level": f.get("level", "warning"), "points": points, "gain": gain})
    return out


# How the checks and the advice say "tell me these are fine" (longest first), and what the app says instead.
APPROVE_BAT = ("double-click approve_smith.bat", "run approve_smith.bat")
APPROVE_IN_APP = "press 'These are fine' below"

# How Smith says "I could put this right myself": checks.security.WATCH_ONLY_NOTE for one flag, triage.group_findings
# for a group. A test keeps these equal to the sentences the engine really writes.
FIXABLE_WORDS = ("I fix this kind of thing myself", "I fix the ones I may fix myself")

CHECK_WORDS = {"security": "Key copies and startup scripts", "exposure": "Open doors and autostarts",
               "leaks": "Keys leaked into files", "deps": "Add-ons with known holes", "repos": "Key files on their way to GitHub", "shared": "The shared fleet folder",
               "heartbeats": "Is every agent alive", "heartbeat": "Is every agent alive"}


def check_words(name: str) -> str:
    """A check's name as a person would say it; an agent's own check is "<Agent>'s own records"."""
    name = str(name)
    if name in CHECK_WORDS:
        return CHECK_WORDS[name]
    agent = {"nines": "NineS", "nines_key": "NineS and Key"}.get(name, name.replace("_", " ").capitalize())
    return f"{agent}'s own records"


def age_short(seconds) -> str:
    """How long something has been open, in whole everyday units: 'just now', '12 minutes', '19 hours', '25 days'."""
    try:
        seconds = max(0.0, float(seconds))
    except (TypeError, ValueError):
        return ""
    if seconds < 90:
        return "just now"
    for size, one, many in ((60, "minute", "minutes"), (3600, "hour", "hours"), (86400, "day", "days")):
        top = {60: 5400, 3600: 36 * 3600, 86400: 60 * 86400}[size]
        if seconds < top:
            n = max(1, int(round(seconds / size)))
            return f"{n} {one if n == 1 else many}"
    n = int(round(seconds / (30.4 * 86400)))
    return f"{n} months"


def _dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _list(value) -> list:
    return value if isinstance(value, list) else []


def pc_facts(status: dict, now: float) -> dict:
    """The Windows settings Smith asked about: {"facts": [{name, state, words}], "bad": n, "age": words}."""
    pc = _dict(status.get("pc"))
    rows = []
    for item in _list(pc.get("facts")):
        if isinstance(item, dict) and item.get("name"):
            state = item.get("state") if item.get("state") in ("ok", "bad", "unknown") else "unknown"
            rows.append({"name": str(item["name"]), "state": state, "words": str(item.get("words") or "")})
    at = util.num(pc.get("at"))
    return {"facts": rows, "bad": sum(1 for r in rows if r["state"] == "bad"),
            "age": util.age_words(max(0.0, now - at)) if at and rows else ""}


def plain(text) -> str:
    """Discord marks taken out, for showing in a window."""
    return str(text if text is not None else "").replace("**", "").replace("`", "")


def headline(snap: dict) -> tuple[str, str]:
    """(short verdict, one calm sentence) for the top of the overview."""
    if not snap.get("ok"):
        return "Waiting for Smith", "Smith has not finished a look yet. The first one comes within two minutes of starting."
    if snap.get("paused"):
        return "Paused", "Smith is paused and is not checking anything. Resume it under Controls."
    if snap.get("stale"):
        return "Not looking", f"The last finished look was {snap['looked_words']}. Smith's Windows task may be off."
    crit, warn = snap["open_critical"], snap["open_flags"] - snap["open_critical"]
    if crit:
        return "Needs you now", f"{count_words(crit, 'thing needs', 'things need')} you now" + \
            (f", and {count_words(warn, 'more is', 'more are')} worth a look." if warn else ".")
    if warn:
        return "Worth a look", f"Nothing urgent. {count_words(warn, 'thing is', 'things are')} worth a look when you have time."
    return "All clear", "Nothing needs you. Smith keeps watching."


def count_words(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def filter_flags(flags: list, which: str) -> list:
    if which == "accepted":
        return [f for f in flags if f["accepted"]]
    if which in LEVELS:
        return [f for f in flags if f["level"] == which and not f["accepted"]]
    if which == "open":
        return [f for f in flags if not f["accepted"] and f["level"] != "info"]
    return list(flags)


NEWS_ENTRY = re.compile(r"^- v(\d+(?:\.\d+)+) \| (\d{4}-\d\d-\d\d) \| [^|]* \| (.*)$")


def whats_new(home, limit: int = 5, code_dir=None) -> list[dict]:
    """The newest changelog entries, newest first: {version, date, headline, text}.

    Read from the CHANGELOG.md this version ships (every version, also the ones never installed here); if that is
    missing, from the one the installer keeps in the home."""
    code_dir = Path(code_dir) if code_dir else Path(__file__).resolve().parents[1]
    text = util.read_text(code_dir / "CHANGELOG.md") or util.read_text(Path(home) / "CHANGELOG.md") or ""
    out = []
    for line in text.splitlines():
        m = NEWS_ENTRY.match(line.strip())
        if not m:
            continue
        version, day, words = m.groups()
        words = re.sub(r"^Smith " + re.escape(version) + r"[:,]\s*", "", plain(words)).strip()
        headline, dot, rest = words.partition(". ")
        try:
            when = time.strftime("%b ", time.strptime(day, "%Y-%m-%d")) + str(int(day[8:]))
        except ValueError:
            when = day
        out.append({"version": version, "date": when, "headline": (headline + ("." if dot else "")).strip()[:1].upper()
                    + (headline + ("." if dot else "")).strip()[1:], "text": rest.strip()})
    out.sort(key=lambda e: tuple(int(p) for p in e["version"].split(".")), reverse=True)
    return out[:limit]


LOG_LINE = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d),\d+ (\w+) ([\w.]+): (.*)$")
NEWS_LINE = re.compile(r"^(CRITICAL|WARNING|INFO|CLEARED)\s+\S*\s*\*\*(.+?)\*\*: (.*)$")
ROUTINE_LINE = re.compile(r"^Look \d+ done")


def when_words(ts: float, now: float) -> str:
    """'1:48 AM' today, 'Yesterday 7:14 PM', otherwise 'Dec 22, 7:14 PM' (local time)."""
    t, n = time.localtime(ts), time.localtime(now)
    clock = time.strftime("%I:%M %p", t).lstrip("0")
    if (t.tm_year, t.tm_yday) == (n.tm_year, n.tm_yday):
        return clock
    y = time.localtime(now - 86400)
    if (t.tm_year, t.tm_yday) == (y.tm_year, y.tm_yday):
        return "Yesterday " + clock
    return time.strftime("%b ", t) + str(t.tm_mday) + ", " + clock


def timeline(home, limit: int = 40, now: float | None = None) -> dict:
    """Smith's log as a readable list, newest first: {"items": [{when, level, who, title, detail}], "looks": n}.

    The routine "Look 123 done" lines are counted, not listed. level is critical, warning, info, cleared or note.
    Everything is redacted once more on the way out."""
    now = time.time() if now is None else now
    path = HomeStore(home).path("logs", "smith.log")
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - 200_000))
            rows = fh.read().decode("utf-8", errors="replace").splitlines()
    except OSError:
        return {"items": [], "looks": 0}
    if size > 200_000:
        rows = rows[1:]
    items, looks = [], 0
    for raw in rows:
        m = LOG_LINE.match(raw)
        if not m:
            if items and raw.strip() and not raw.startswith(" "):      # a message that ran over several lines
                items[-1]["detail"] = (items[-1]["detail"] + " " + util.redact(plain(raw.strip()))).strip()
            continue
        stamp, log_level, _logger, message = m.groups()
        if ROUTINE_LINE.match(message):
            looks += 1
            continue
        try:
            ts = time.mktime(time.strptime(stamp, "%Y-%m-%d %H:%M:%S"))
        except (ValueError, OverflowError):
            continue
        news = NEWS_LINE.match(message)
        if news:
            level, who, rest = news.group(1).lower(), news.group(2), news.group(3)
        else:
            level = {"ERROR": "critical", "CRITICAL": "critical", "WARNING": "warning"}.get(log_level, "note")
            who, rest = "Smith", message
        title, _, detail = rest.partition(" | ")
        items.append({"ts": ts, "when": when_words(ts, now), "level": level, "who": plain(who),
                      "title": util.redact(plain(title)).strip(), "detail": util.redact(plain(detail)).strip().replace(" | ", "  \u00b7  ")})
    items.reverse()
    return {"items": items[:limit], "looks": looks}


def history(home, days: float = 7, now: float | None = None, buckets: int = 56) -> dict:
    """Smith's own numbers over the last days, from logs\\metrics.jsonl, evened out into `buckets` columns.

    Returns {"open": [...], "score": [...], "look_s": [...], "points": n}. A column with no line in it repeats the one
    before it (the numbers are states, not counts), so a sleeping PC leaves no holes. Older versions wrote no score.
    """
    import json
    now = time.time() if now is None else now
    path = HomeStore(home).path("logs", "metrics.jsonl")
    rows = []
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            fh.seek(max(0, fh.tell() - 400_000))
            lines = fh.read().decode("utf-8", errors="replace").splitlines()
    except OSError:
        lines = []
    start = now - days * 86400
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        ts = util.parse_iso(row.get("ts")) if isinstance(row, dict) else None
        if ts is None or ts < start or ts > now + 60:
            continue
        rows.append((ts, row))
    span = (now - start) / buckets
    out = {"open": [], "need": [], "score": [], "look_s": [], "points": len(rows), "until": now, "span_s": span}
    if not rows:
        return out
    last = {"open": None, "need": None, "score": None, "look_s": None}
    i = 0
    for b in range(buckets):
        end = start + (b + 1) * span
        slow = None
        while i < len(rows) and rows[i][0] <= end:
            row = rows[i][1]
            if isinstance(row.get("value"), (int, float)):
                last["open"] = row["value"]
            if isinstance(row.get("need"), (int, float)):      # what the "Open flags" tile counts (3.3.0 and later)
                last["need"] = row["need"]
            if isinstance(row.get("score"), (int, float)):
                last["score"] = row["score"]
            if isinstance(row.get("look_s"), (int, float)):
                slow = max(slow or 0.0, float(row["look_s"]))
            i += 1
        last["look_s"] = slow if slow is not None else 0.0
        for key in ("open", "need", "score", "look_s"):
            if last[key] is not None:
                out[key].append(last[key])
    return out


def score_change(home, value: int, now: float | None = None, hours: float = 24) -> dict | None:
    """How the score moved against about a day ago: {"delta": +3, "words": "up 3 since yesterday"}, or None when
    it did not move or nothing that old was written down (the score is in logs\\metrics.jsonl since 3.2.0)."""
    import json
    now = time.time() if now is None else now
    try:
        with open(HomeStore(home).path("logs", "metrics.jsonl"), "rb") as fh:
            fh.seek(0, os.SEEK_END)
            fh.seek(max(0, fh.tell() - 200_000))
            lines = fh.read().decode("utf-8", errors="replace").splitlines()
    except OSError:
        return None
    then = None
    for line in lines:                               # oldest first: keep the last score written before the mark
        try:
            row = json.loads(line)
        except ValueError:
            continue
        ts = util.parse_iso(row.get("ts")) if isinstance(row, dict) else None
        if ts is None or not isinstance(row.get("score"), (int, float)):
            continue
        if ts <= now - hours * 3600:
            then = (ts, int(row["score"]))
        elif then is None and ts <= now - hours * 1800:
            then = (ts, int(row["score"]))            # nothing a full day old yet: the oldest that is half a day old
            break
        else:
            break
    if then is None or now - then[0] > 4 * hours * 3600:
        return None
    delta = int(value) - then[1]
    if not delta:
        return None
    since = "since yesterday" if now - then[0] >= 20 * 3600 else f"in the last {age_short(now - then[0])}"
    return {"delta": delta, "words": f"{'up' if delta > 0 else 'down'} {abs(delta)} {since}"}


def trend(values, what: str, days: int = 7):
    """(values, words) for a small trend line, or None when there is nothing to draw: under two numbers, or a
    line that never moved (a flat line next to a number says nothing the number does not)."""
    values = [float(v) for v in values or ()]
    if len(values) < 2 or min(values) == max(values):
        return None
    first, last, top = int(values[0]), int(values[-1]), int(max(values))
    moved = "up from" if last > first else "down from" if last < first else "back at"
    words = (f"The last {days} days: {moved} {first} to {last} {what}" if last != first else
             f"The last {days} days: {moved} {last} {what}")
    if top > max(first, last):
        words += f", with {top} at the most"
    return values, words + ". The dot is now."


def history_when(hist: dict, length: int, index: int) -> str:
    """When column `index` of a history line with `length` columns ends, in words: 'now', 'today 3 PM', 'Tue 3 PM'.

    Every line ends now; a shorter line (the score, which older versions did not write) simply starts later."""
    back = (length - 1 - index) * float(hist.get("span_s") or 0)
    if index >= length - 1 or back <= 0:
        return "now"
    until = float(hist.get("until") or time.time())
    then = time.localtime(until - back)
    hour = time.strftime("%I %p", then).lstrip("0")
    if time.strftime("%Y%j", then) == time.strftime("%Y%j", time.localtime(until)):
        return f"today {hour}"
    return f"{time.strftime('%a', then)} {hour}"


PREFS = ("data", "app.json")
TEXT_SIZES = (("Normal", 1.0), ("Large", 1.15), ("Larger", 1.3))      # 3.36.0: the owner's text size in the app


def text_size(prefs: dict) -> float:
    """The saved text size, or normal when the file says anything else."""
    value = prefs.get("zoom") if util.is_dict(prefs) else None
    return value if any(value == z for _name, z in TEXT_SIZES) and not isinstance(value, bool) else 1.0


def load_prefs(home) -> dict:
    data = util.read_json(HomeStore(home).path(*PREFS))
    return data if util.is_dict(data) else {}


def save_prefs(home, prefs: dict) -> None:
    try:
        HomeStore(home).write_json(prefs, *PREFS)
    except OSError:
        pass


def search_flags(flags: list, words: str) -> list:
    """Flags whose title, agent, advice or details hold every word typed (upper or lower case)."""
    parts = [w for w in str(words or "").lower().split() if w]
    if not parts:
        return list(flags)
    out = []
    for f in flags:
        hay = " ".join(str(f.get(k, "")) for k in ("title", "agent", "detail", "why", "do", "where", "key")).lower()
        if all(w in hay for w in parts):
            out.append(f)
    return out


def full_detail(f: dict) -> str:
    """What Smith saw, with the whole list where Discord only got the first few ("and 11 more")."""
    detail, items = str(f.get("detail") or ""), _list(f.get("items"))
    if not items:
        return detail
    out, placed = [], False
    for line in detail.splitlines():
        if line.lstrip().startswith("\u2022"):
            if not placed:
                out += [f"\u2022 {plain(p)}" for p in items]
                placed = True
            continue
        out.append(line)
    return "\n".join(out) if placed else detail


def flag_text(f: dict) -> str:
    """One flag as plain text, for the clipboard (to paste to Claude or into a note)."""
    lines = [f"{f.get('agent', '')}: {f.get('title', '')}", f"Level: {LEVEL_WORD.get(f.get('level'), f.get('level'))}"
             + (f" (open {f['age']})" if f.get("age") else "")]
    if f.get("why"):
        lines.append("Why it matters: " + f["why"])
    if f.get("do"):
        lines.append("What to do: " + f["do"])
    if f.get("detail"):
        lines.append("What Smith saw:\n" + full_detail(f))
    if f.get("where"):
        lines.append("Seen in: " + plain(f["where"]))
    return util.redact("\n".join(lines))


def report_text(snap: dict, flags: list, now: float | None = None) -> str:
    """Several flags as one plain text, for the clipboard: what to paste when the advice is "ask Claude"."""
    now = time.time() if now is None else now
    score = _dict(snap.get("score"))
    head = [f"Smith report, {time.strftime('%Y-%m-%d %H:%M', time.localtime(now))}",
            f"Smith {snap.get('version') or '?'}, security score {score.get('value', '?')} of 100"
            + (f" ({score['grade']})" if score.get("grade") else "") + ", "
            + ("watch-only" if snap.get("watch_only") else "fixing on") + ".",
            count_words(len(flags), "flag", "flags") + " listed, most serious first."]
    parts = ["\n".join(head)]
    for i, f in enumerate(flags, 1):
        parts.append(f"--- {i} of {len(flags)} ---\n" + flag_text(f))
    return util.redact("\n\n".join(parts))


def write_icon(home) -> Path:
    """Smith's icon file in the Smith folder (made once; used by the desktop shortcut)."""
    from smith.app import ui
    store = HomeStore(home)
    path = store.path("smith.ico")
    if not path.exists():
        store.write_bytes(ui.ico_bytes(), "smith.ico")
    return path


PATH_RE = re.compile(r"[A-Za-z]:\\[^\n\r\t<>|*?\"`]+")


def flag_paths(flag: dict, limit: int = 12) -> list[str]:
    """The file and folder paths a flag names (in what Smith saw), in order, without repeats."""
    found: list[str] = []
    text = full_detail(flag) + "\n" + str(flag.get("where") or "").replace("`", "\n").replace(", ", "\n")
    for line in text.splitlines():
        for match in PATH_RE.finditer(line):
            path = match.group(0).strip().rstrip(".,;:)")
            if " (" in path:
                path = path.split(" (", 1)[0]
            if path and path not in found:
                found.append(path)
    return found[:limit]


def reveal_target(path: str) -> tuple[str, str] | None:
    """What to show for a path: ("select", file) if it exists, else ("open", the nearest folder that does)."""
    p = Path(path)
    try:
        if p.is_file():
            return "select", str(p)
        for folder in (p, *p.parents):
            if folder.is_dir():
                return "open", str(folder)
    except OSError:
        return None
    return None


def reveal(path: str, run=None) -> tuple[bool, str]:
    """Show a path in File Explorer. Only ever opens Explorer on a folder; never starts the file itself."""
    target = reveal_target(path)
    if target is None:
        return False, "That place is not there any more."
    kind, where = target
    args = ["explorer.exe", "/select," + where] if kind == "select" else ["explorer.exe", where]
    try:
        (run or subprocess.Popen)(args)
    except OSError as exc:
        return False, f"Windows could not open File Explorer: {exc}"
    gone = kind == "open" and Path(where) != Path(path)
    return True, ("That file is gone; opened the nearest folder that is still there." if gone
                  else "Opened in File Explorer.")


def view_key(snap: dict, screen: str) -> tuple:
    """Everything `screen` shows that does not change just because time passed.

    Smith writes its status file every 2 minutes. Redrawing a screen each time made it flicker and threw the owner
    out of the search box, so the app redraws only when this key changes."""
    base = (snap["ok"], snap["paused"], snap["stale"], snap["watch_only"], snap["version"])
    flags = tuple((f["key"], f["level"], f["accepted"], f["title"], f.get("count"), f.get("detail"), f.get("where"),
                   f.get("accepted_words")) for f in snap["flags"])
    agents = tuple((a["name"], a["state"], a["version"]) for a in snap["agents"])
    if screen == "overview":
        return base + (snap["score"].get("value"), flags, agents, tuple(p["key"] for p in snap["score_parts"]), tuple(d.get("key") for d in snap["do_next"]),
                       snap["discord"], snap["messages_today"])
    if screen == "flags":
        return base + (flags,)
    if screen == "fleet":
        return base + (tuple((a["name"], a["state"], a["version"], a["words"], a["flags"]) for a in snap["agents"]),
                       tuple((f["name"], f["state"], f["words"]) for f in snap["pc"]["facts"]))
    if screen == "controls":
        return base + (snap["mode"], snap["fixes_changed"])
    if screen == "activity":                        # the look counter catches up at the next redraw
        week = snap.get("week") or {}
        return base + (flags, week.get("opened"), week.get("cleared"), week.get("posted"), snap["log_changed"])
    return base + (snap["mode"], snap["discord"], snap["messages_waiting"])


def arrived(before: dict, after: dict) -> list[dict]:
    """Flags that are open in `after` but were not in `before` (both snapshots), most serious first.

    For-your-information and accepted flags never count, and nothing counts until a first look was read."""
    if not before.get("ok") or not after.get("ok"):
        return []
    known = {f["key"] for f in before.get("flags", [])}
    fresh = [f for f in after.get("flags", []) if f["key"] not in known and not f["accepted"] and f["level"] != "info"]
    return sorted(fresh, key=lambda f: 0 if f["level"] == "critical" else 1)


def new_since(flags: list, seen_ts) -> set:
    """Keys of the flags (not the for-your-information ones) that opened after the owner last had the app open."""
    seen = util.num(seen_ts)
    if not seen:
        return set()
    return {f["key"] for f in flags if not f.get("accepted") and f.get("level") != "info"
            and (util.num(f.get("since_ts")) or 0) > seen}


def desktop_shortcut(home) -> tuple[bool, str]:
    """Put 'Smith' on the owner's desktop: a shortcut to open_smith.bat with Smith's icon. Only on the owner's click."""
    store = HomeStore(home)
    target = store.path("open_smith.bat")
    if not target.exists():
        return False, "open_smith.bat is not in the Smith folder, so there is nothing to point a shortcut at."
    icon = write_icon(home)
    script = ("$d=[Environment]::GetFolderPath('Desktop'); $s=(New-Object -ComObject WScript.Shell).CreateShortcut("
              "(Join-Path $d 'Smith.lnk')); $s.TargetPath=$env:SMITH_TARGET; $s.WorkingDirectory=$env:SMITH_HOME; "
              "$s.IconLocation=$env:SMITH_ICON; $s.WindowStyle=7; $s.Description='Smith, your security agent'; $s.Save(); "
              "Write-Output (Join-Path $d 'Smith.lnk')")
    exe = Path(os.environ.get("SystemRoot", r"C:\\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    env = dict(os.environ, SMITH_TARGET=str(target), SMITH_HOME=str(store.home), SMITH_ICON=str(icon))
    try:
        done = subprocess.run([str(exe), "-NoProfile", "-NonInteractive", "-Command", script], capture_output=True, text=True,
                              timeout=30, creationflags=NO_WINDOW, stdin=subprocess.DEVNULL, env=env)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, f"The shortcut could not be made: {type(exc).__name__}"
    if done.returncode != 0:
        return False, "The shortcut could not be made. Windows said no."
    _log(store, "Owner put a Smith shortcut on the desktop")
    return True, "Smith is on your desktop now. Double-click it to open this app."


def week_words(snap: dict) -> list[tuple[str, str]]:
    wk = snap.get("week") or {}
    return [("Looks this week", f"{int(wk.get('looks') or 0):,}"), ("Flags opened", str(int(wk.get("opened") or 0))),
            ("Flags cleared", str(int(wk.get("cleared") or 0))), ("Messages posted", str(int(wk.get("posted") or 0))),
            ("Reminders", str(int(wk.get("repeats") or 0)))]


# ---------------------------------------------------------------------------- changing (only on the owner's click)
def _open_record(store: HomeStore, key: str) -> dict | None:
    status = util.read_json(store.path("data", "status.json"))
    for f in _list(status.get("flags")) if util.is_dict(status) else []:
        if util.is_dict(f) and f.get("key") == key:
            return f
    return None


def accept(home, key: str, days: float | None = None, now: float | None = None) -> tuple[bool, str]:
    store = HomeStore(home)
    now = time.time() if now is None else now
    rec = _open_record(store, key)
    if rec is None:
        return False, "That flag is no longer open. Nothing was changed."
    if days is not None and days <= 0:
        return False, "The number of days must be more than zero."
    accepted = engine.load_accepted(store)
    triage.accept(accepted, key, rec, now, days=days)
    engine.save_accepted(store, accepted)
    _log(store, "Owner accepted %s (%s) in the app", key, f"{days:g} days" if days else "until it changes")
    words = f"Accepted for {days:g} days." if days else "Accepted until it grows or gets more serious."
    if rec.get("level") == "critical":
        words += " It is marked critical: this only stops the reminders, the risk is still there."
    return True, words


def take_back(home, key: str) -> tuple[bool, str]:
    store = HomeStore(home)
    accepted = engine.load_accepted(store)
    if key not in accepted:
        return False, "That flag was not accepted. Nothing was changed."
    del accepted[key]
    engine.save_accepted(store, accepted)
    _log(store, "Owner took back the acceptance of %s in the app", key)
    return True, "Taken back. It counts again from now."


def set_paused(home, paused: bool) -> str:
    store = HomeStore(home)
    if paused:
        store.write_text("Paused in the Smith app on " + time.strftime("%Y-%m-%d %H:%M") + "\n", "PAUSED")
        _log(store, "Owner paused Smith in the app")
        return "Smith is paused. It checks and posts nothing until you resume it."
    store.remove("PAUSED")
    _log(store, "Owner resumed Smith in the app")
    return "Smith is watching again. The next look comes within two minutes."


def set_watch_only(home, watch_only: bool) -> str:
    from smith import cli
    store = HomeStore(home)
    cli.set_watch_only(store.home, bool(watch_only))
    cfg, _ = config.load(store.home)
    _log(store, "Owner set the mode in the app: %s", "watch-only" if config.watch_only(cfg) else "fixing on")
    return plain(engine.mode_words(cfg))


FIX_WORDS = {"done": "Fixed", "undone": "Undone", "failed": "Did not work"}


def fixes(home, now: float | None = None, limit: int = 30) -> list[dict]:
    """What Smith changed by itself, newest first: {id, status, status_words, title, age, paths, can_undo}."""
    from smith import fixer
    now = time.time() if now is None else now
    store = HomeStore(home)
    rows = []
    for row in reversed(fixer.read_log(store)[-limit:]):
        ts = util.parse_iso(row.get("ts"))
        status = str(row.get("status") or "")
        rows.append({"id": str(row["id"]), "status": status, "status_words": FIX_WORDS.get(status, status or "unknown"),
                     "title": plain(row.get("title")), "age": util.age_words(max(0.0, now - ts)) if ts else "",
                     "paths": [str(p) for p in _list(row.get("paths"))][:6],
                     "can_undo": status == "done" and store.exists("quarantine", f"{row['id']}.zip")})
    return rows


def undo_fix(home, fix_id: str, root=None) -> tuple[bool, str]:
    """Put back what one fix changed (what undo_smith.bat does)."""
    from smith import fixer
    store = HomeStore(home)
    if root is None:
        cfg, _ = config.load(store.home)
        root = cfg["fleet_folder"]
    ok, words = fixer.undo(store, Path(root), str(fix_id))
    _log(store, "Owner asked the app to undo fix %s: %s", fix_id, "done" if ok else "not done")
    return ok, words


def approve_startup(home, wait_s: float = 30.0) -> str:
    """Accept the startup scripts and self-starting things as they are now (what approve_smith.bat does)."""
    from smith import cli
    from smith.checks import exposure
    store = HomeStore(home)
    cfg, _ = config.load(store.home)
    with engine.state_lock(store, wait_s) as held:   # a look in progress would overwrite the approval when it ends
        if not held:
            return "Smith is in the middle of a look right now. Nothing was approved; try again in a few seconds."
        count = cli._approve(store, Path(cfg["fleet_folder"]))
        state, _ = engine.load_state(store)
        n = exposure.approve_autostarts(state)
        if n:
            engine.write_state(store, state)
    _log(store, "Owner approved %d startup script(s) and %d autostart(s) in the app", count, n)
    if not count and not n:
        return "Nothing has changed since you last approved. Nothing to do."
    return f"Approved {count} changed startup script(s) and {n} new thing(s) that start by themselves."


def note_app_error(home, text: str, now: float | None = None) -> str:
    """Keep a problem inside the app where a person (or the weekly improvement run) can find it:
    logs\\app_error.log, with anything that looks like a key hidden. Returns the file's path."""
    store = HomeStore(home)
    stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() if now is None else now))
    path = store.append_line(f"{stamp} Smith {__version__}\n{util.redact(str(text)).rstrip()}\n", "logs", "app_error.log")
    store.trim_lines(300_000, "logs", "app_error.log")
    return str(path)


def _log(store: HomeStore, text: str, *args) -> None:
    try:
        engine.setup_logging(store)
        engine.log.info(text, *args)
    except Exception:
        pass


# ---------------------------------------------------------------------------- longer jobs
def job_command(home, job: str) -> list[str]:
    if job not in JOBS:
        raise ValueError(f"unknown job: {job}")
    runner = Path(__file__).resolve().parents[1] / "run_smith.py"
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe" and exe.with_name("python.exe").exists():
        exe = exe.with_name("python.exe")          # pythonw has no output to read
    return [str(exe), "-B", str(runner), *JOBS[job], "--home", str(HomeStore(home).home)]


def run_job(home, job: str, timeout: float = 180) -> tuple[int, str]:
    """Run one of JOBS hidden and return (exit code, what it said). Called from a worker thread by the app."""
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    try:
        done = subprocess.run(job_command(home, job), capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=timeout, creationflags=NO_WINDOW, stdin=subprocess.DEVNULL, env=env)
    except subprocess.TimeoutExpired:
        return 1, f"This took longer than {int(timeout)} seconds and was stopped."
    except OSError as exc:
        return 1, f"Could not start: {type(exc).__name__}"
    text = (done.stdout or "") + (("\n" + done.stderr) if done.returncode and done.stderr else "")
    return done.returncode, util.redact(plain(text)).strip() or "(no words came back)"
