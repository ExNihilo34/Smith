"""Smith's notes about himself (new in 2.0.0), so each weekly iteration starts from facts instead of guesses.

Counted in the memory (state["tele"]): how long each check takes, how often it fails, how many messages a day
were posted, and for each kind of flag how often it opened, cleared, was repeated or was accepted. Once an hour
the engine writes data\\iteration_brief.json from it: the file the Sunday iteration reads first.
"""

from __future__ import annotations

from smith import util

KEEP_DAYS = 35


def _tele(state: dict) -> dict:
    return state.setdefault("tele", {})


def check_time(state: dict, name: str, seconds: float, failed: bool = False) -> None:
    rec = _tele(state).setdefault("checks", {}).setdefault(name, {"n": 0, "sum_s": 0.0, "max_s": 0.0, "fails": 0})
    rec["n"] += 1
    rec["sum_s"] = round(rec["sum_s"] + seconds, 4)
    rec["max_s"] = round(max(rec["max_s"], seconds), 4)
    rec["last_s"] = round(seconds, 4)
    if failed:
        rec["fails"] += 1


def day_count(state: dict, now: float, field: str, n: float = 1) -> None:
    days = _tele(state).setdefault("days", {})
    day = days.setdefault(util.local_day(now), {})
    day[field] = round(day.get(field, 0) + n, 4)
    if len(days) > KEEP_DAYS:
        for old in sorted(days)[:-KEEP_DAYS]:
            del days[old]


def day_max(state: dict, now: float, field: str, value: float) -> None:
    day = _tele(state).setdefault("days", {}).setdefault(util.local_day(now), {})
    day[field] = round(max(day.get(field, 0), value), 4)


def day_set(state: dict, now: float, field: str, value: float) -> None:
    """The day's latest value of something that is a state, not a count (the security score)."""
    _tele(state).setdefault("days", {}).setdefault(util.local_day(now), {})[field] = value


def week_story(state: dict, now: float) -> str | None:
    """One plain line about the last 7 days for the Sunday summary, or None while there is too little to compare.

    3.33.0. "The score went from 61 to 71" needs the score of at least two different days."""
    days = _tele(state).get("days", {})
    keep = sorted(days)[-7:]
    scores = [days[d]["score"] for d in keep if isinstance(days[d].get("score"), (int, float))]
    if len(scores) < 2:
        return None
    first, last = int(scores[0]), int(scores[-1])
    if last > first:
        moved = f"went up from {first} to {last}"
    elif last < first:
        moved = f"went down from {first} to {last}"
    else:
        moved = f"stayed at {last}"
    tot = week(state, now)

    def n(count, one, many):
        return f"{count} {one if count == 1 else many}"
    return (f"**This week:** the security score {moved}. {n(tot['opened'], 'flag', 'flags')} opened, "
            f"{tot['cleared']} cleared, {n(tot['posted'], 'message', 'messages')} from me.")


def kind_of(key: str) -> str:
    """'security.zip_keys.ab12' -> 'security.zip_keys' (the first two parts name the kind)."""
    return ".".join(str(key).split(".")[:2])


def kind_count(state: dict, key: str, field: str) -> None:
    rec = _tele(state).setdefault("kinds", {}).setdefault(kind_of(key), {})
    rec[field] = rec.get(field, 0) + 1


def week(state: dict, now: float) -> dict:
    """Totals of the last 7 days (today included)."""
    days = _tele(state).get("days", {})
    keep = sorted(days)[-7:]
    out = {"posted": 0, "opened": 0, "cleared": 0, "repeats": 0, "looks": 0}
    for d in keep:
        for field in out:
            out[field] += int(days[d].get(field, 0))
    return out


def brief(state: dict, now: float, version: str) -> dict:
    """Everything the next iteration should know, in one small dict."""
    tele = _tele(state)
    checks = {}
    for name, rec in (tele.get("checks") or {}).items():
        n = max(1, rec.get("n", 1))
        checks[name] = {"runs": rec.get("n", 0), "avg_s": round(rec.get("sum_s", 0) / n, 3),
                        "max_s": rec.get("max_s", 0), "fails": rec.get("fails", 0)}
    open_flags = state.get("open", {})
    stale = []
    for key, rec in open_flags.items():
        age_d = (now - rec.get("first_seen", now)) / 86400
        if age_d >= 7 and not rec.get("accepted") and rec.get("level") in ("critical", "warning"):
            stale.append({"key": key, "level": rec.get("level"), "title": rec.get("title"), "age_days": round(age_d, 1),
                          "repeats": rec.get("repeats", 0)})
    stale.sort(key=lambda r: -r["age_days"])
    days = tele.get("days") or {}
    return {
        "written": util.iso(now), "version": version,
        "what_this_is": "Smith's own numbers for the weekly iteration. Slow or failing checks, noisy kinds of "
                        "flag and flags the owner never acted on are the first things to improve.",
        "looks_total": state.get("looks_total", 0),
        "last_7_days": week(state, now),
        "days": {d: days[d] for d in sorted(days)[-14:]},
        "checks": checks,
        "kinds": tele.get("kinds") or {},
        "open_now": len(open_flags),
        "accepted_now": sum(1 for r in open_flags.values() if r.get("accepted")),
        "never_acted_on": stale[:20],
    }
