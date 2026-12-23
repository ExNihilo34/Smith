"""One "look": run every check, decide what is new, tell the owner, remember.

Words used here:
  flag   - something that stays true for a while ("Zapp is halted"). Posted when it
           starts, repeated only if critical, and posted again as cleared when it ends.
  event  - something that happened once ("an order was above the limit"). Posted once.
"""

from __future__ import annotations

import contextlib
import copy
import logging
import logging.handlers
import os
import time
import traceback
from dataclasses import dataclass
from pathlib import Path

from smith import (__version__, agent_schedule, config, core, fleetmap, notify, persona, telemetry,
                   triage, util)
from smith.store import HomeStore

log = logging.getLogger("smith")

LEVELS = {"critical": 0, "warning": 1, "info": 2}
ICON = {"critical": "🔴", "warning": "🟠", "info": "🔵"}
FOOTER = "_Watch-only: Smith changed nothing._"
FOOTER_FIXED = "_Smith fixed what is marked 🛠️. Every fix can be undone with undo_smith.bat._"
OPEN_RISK = ("Known open risk: every agent runs as your own Windows user, so any one of them could read "
             "every key file. A separate Windows user for the agents (or a key vault) is the long-term fix.")
STATE_VERSION = 1
EVENT_MEMORY_S = 30 * 86400
TAIL_MAX_BYTES = 2_000_000
# Gaps between looks (new in 1.1.2). Separate from the "woke" test below, which is unchanged.
AWAY_AFTER_S = 300.0                  # a longer gap between looks means Smith was away (PC off or asleep)
AWAY_KEEP_S = 8 * 86400.0             # remember the gaps of the last 8 days
AWAY_MAX = 50


@dataclass
class Finding:
    key: str
    agent: str
    level: str
    title: str
    detail: str = ""
    where: str = ""
    kind: str = "flag"        # "flag" or "event"
    confirm: int = 1          # looks in a row needed before a flag is believed
    stale: bool = False       # a "has not written lately" finding (ignored just after the PC wakes)
    count: int = 1            # (2.0.0) how many things this one flag stands for (a group)
    items: tuple = ()         # (3.24.0) every place a group stands for; Discord gets the first few, the app all


class Context:
    """What a check is given: the fleet folder, the settings, a memory, and ways to report."""

    def __init__(self, root: Path, store: HomeStore, cfg: dict, state: dict, now: float, first_run: bool, grace: bool):
        self.root = Path(root)
        self.store = store
        self.cfg = cfg
        self.state = state
        self.now = now
        self.first_run = first_run
        self.grace = grace
        self.findings: list[Finding] = []
        self.agents: dict = {}
        self.notes: list[str] = []
        self.can_act = True               # False for "check now", which must never change anything
        self.fixes: list[str] = []        # ids of the fixes made in this look (only when watch-only is off)
        self.accepted: dict = {}          # (2.0.0) flags the owner accepted: key -> record (data/triage.json)
        self.accepted_dirty = False
        self._schedule = None

    @property
    def schedule(self) -> agent_schedule.Schedule:
        """When each agent is meant to run (new in 1.1.2). Read once per look, from
        <fleet folder>\\_schedules\\agent_schedule.toml; every check of the look uses the same one."""
        if self._schedule is None:
            self._schedule = agent_schedule.load(agent_schedule.default_path(self.root))
        return self._schedule

    # ---- reporting -------------------------------------------------------
    def flag(self, key, agent, level, title, detail="", where="", confirm=1, stale=False, count=1, items=()) -> None:
        """items: every place the flag stands for, when detail only names the first few (the app shows them all)."""
        self.findings.append(Finding(key, agent, level, title, detail, str(where), "flag", confirm, stale, count,
                                     tuple(str(i) for i in items)[:triage.ITEMS_MAX]))

    def event(self, key, agent, level, title, detail="", where="") -> None:
        self.findings.append(Finding(key, agent, level, title, detail, str(where), "event"))

    # ---- memory ----------------------------------------------------------
    def mem(self, tag: str) -> dict:
        return self.state.setdefault("mem", {}).setdefault(tag, {})

    def changed(self, tag: str, value):
        """(changed, old). The first time a value is seen it is remembered and not reported."""
        seen = self.state.setdefault("seen", {})
        if tag not in seen:
            seen[tag] = value
            return False, None
        old = seen[tag]
        if old != value:
            seen[tag] = value
            return True, old
        return False, old

    def rate(self, tag: str, add: int, window_s: float) -> int:
        """Add ``add`` happenings now and return how many happened in the last ``window_s`` seconds."""
        bucket = self.state.setdefault("rates", {}).setdefault(tag, [])
        if add:
            bucket.append([self.now, int(add)])
        keep = [pair for pair in bucket if self.now - pair[0] <= max(window_s, 86400)]
        self.state["rates"][tag] = keep
        return sum(n for ts, n in keep if self.now - ts <= window_s)

    def series(self, tag: str, values, *, floor_abs=0.0, floor_rel=0.0, side="both", seed=False) -> list[dict]:
        """Feed new numbers to the rolling-median detector. Returns the unusual ones."""
        s = self.cfg["series"]
        history = self.state.setdefault("series", {}).setdefault(tag, [])
        hits = []
        for value in values:
            v = util.num(value)
            if v is None:
                continue
            if not seed:
                hit = core.robust_flag(history, v, window=s["window"], min_points=s["min_points"], k=s["k"],
                                       floor_abs=floor_abs, floor_rel=floor_rel, side=side)
                if hit:
                    hits.append(hit)
            history.append(v)
        del history[:-60]
        return hits

    def new_lines(self, tag: str, path) -> list[str]:
        """Lines added to a growing text file since the last look.

        The first time a file is seen Smith starts at its end (history is not
        replayed). If the file got smaller (rotated or restarted) reading starts over.
        """
        offsets = self.state.setdefault("offsets", {})
        size = util.size(path)
        if size is None:
            return []
        if tag not in offsets:
            offsets[tag] = size
            return []
        start = offsets[tag]
        if size < start:
            start = 0
        if size == start:
            offsets[tag] = size
            return []
        if size - start > TAIL_MAX_BYTES:
            start = size - TAIL_MAX_BYTES
        try:
            with open(path, "rb") as handle:
                handle.seek(start)
                chunk = handle.read(size - start)
        except OSError:
            return []
        cut = chunk.rfind(b"\n")
        if cut < 0:
            return []
        offsets[tag] = start + cut + 1
        text = chunk[: cut + 1].decode("utf-8", errors="replace")
        return [ln.rstrip("\r") for ln in text.split("\n") if ln.strip()]

    def rel(self, path) -> str:
        """A path shown the way the owner knows it (C:\\AI Agent\\...)."""
        try:
            rel = Path(path).resolve().relative_to(self.root.resolve())
            return util.DEFAULT_ROOT + "\\" + str(rel).replace("/", "\\")
        except (ValueError, OSError):
            return str(path)


def setup_logging(store: HomeStore, console: bool = False) -> None:
    root = logging.getLogger("smith")
    root.setLevel(logging.INFO)
    for handler in list(root.handlers):
        root.removeHandler(handler)
        handler.close()
    path = store.path("logs", "smith.log")
    path.parent.mkdir(parents=True, exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(path, maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root.addHandler(handler)
    if console:
        stream = logging.StreamHandler()
        stream.setFormatter(logging.Formatter("%(message)s"))
        root.addHandler(stream)
    root.propagate = False


def load_state(store: HomeStore) -> tuple[dict, bool]:
    data = util.read_json(store.path("data", "state.json"))
    if util.is_dict(data) and data.get("state_version") == STATE_VERSION:
        return data, False
    if data is util.UNREADABLE:
        # Keep the damaged file for a human to look at, then start fresh.
        try:
            store.copy_in(store.path("data", "state.json"), "data", f"state.damaged-{int(time.time())}.json")
        except OSError:
            pass
    return {"state_version": STATE_VERSION, "created": time.time()}, True


def all_checks():
    from smith.checks import (claudia, deps, exposure, heartbeat, leaks, meowth, morpheus, nines_key, repos, security,
                              shared, zapp)
    return [
        ("security", "security", security.run),
        ("exposure", "exposure", exposure.run),      # 2.0.0: listeners, autostarts, Windows settings
        ("leaks", "leaks", leaks.run),               # 2.0.0: keys written into logs and scripts
        ("deps", "deps", deps.run),                  # 2.0.0: add-ons with known security holes
        ("repos", "repos", repos.run),               # 3.29.0: a key file that git would push to GitHub
        ("heartbeats", None, heartbeat.run),
        ("zapp", "zapp", zapp.run),
        ("meowth", "meowth", meowth.run),
        ("shared", "shared", shared.run),
        ("claudia", "claudia", claudia.run),
        ("nines", "nines", nines_key.run_nines),
        ("key", "key", nines_key.run_key),
        ("morpheus", "morpheus", morpheus.run),
    ]


def schedule_problems(ctx: Context) -> None:
    """One info flag when the schedule file has mistakes (a missing file is not a mistake)."""
    sched = ctx.schedule
    if not sched.problems:
        return
    lines = "\n".join(f"- {line}" for line in sched.problems[:12])
    ctx.flag("schedule.problems", "Smith", "info", "The agent schedule file has a mistake in it",
             f"I read {ctx.rel(sched.path)} and found:\n{lines}\n"
             "Until the file is fixed, an agent whose section was ignored (or every agent, when the whole "
             "file was ignored) is watched all the time, as before the schedule existed. Tell Claude.",
             ctx.rel(sched.path))


def record_away(state: dict, last, now: float) -> None:
    """Remember a gap of more than 5 minutes between two looks as [last look, this look]."""
    spans = state.get("away")
    if not isinstance(spans, list):
        spans = []
    if last is not None and util.num(last) is not None and now - last > AWAY_AFTER_S:
        spans.append([float(last), float(now)])
    keep = []
    for span in spans:
        if not isinstance(span, (list, tuple)) or len(span) != 2:
            continue
        a, b = util.num(span[0]), util.num(span[1])
        if a is None or b is None or b < now - AWAY_KEEP_S:
            continue
        keep.append([a, b])
    if keep or "away" in state:
        state["away"] = keep[-AWAY_MAX:]


def was_away(state: dict, t: float) -> tuple | None:
    """The recorded gap (start, end) that time t lies inside, or None."""
    spans = state.get("away") if util.is_dict(state) else None
    if not isinstance(spans, list) or util.num(t) is None:
        return None
    for span in spans:
        if isinstance(span, (list, tuple)) and len(span) == 2:
            a, b = util.num(span[0]), util.num(span[1])
            if a is not None and b is not None and a < t < b:
                return a, b
    return None


def run_checks(ctx: Context, checks=None) -> None:
    try:
        schedule_problems(ctx)
    except Exception as exc:  # never let the schedule file stop the look
        log.error("schedule check failed: %s", exc)
    for name, section, fn in (checks or all_checks()):
        if section and not ctx.cfg.get(section, {}).get("enabled", True):
            continue
        began = time.perf_counter()
        try:
            fn(ctx)
            telemetry.check_time(ctx.state, name, time.perf_counter() - began)
        except Exception as exc:  # one broken check must never silence the others
            telemetry.check_time(ctx.state, name, time.perf_counter() - began, failed=True)
            log.error("check %s failed: %s\n%s", name, exc, traceback.format_exc())
            ctx.flag(f"smith.check.{name}", "Smith", "warning",
                     f"My own '{name}' check is failing",
                     f"It stopped with {type(exc).__name__}: {util.quote_line(exc, 160)}. The other checks still ran. "
                     "The details are in Smith\\logs\\smith.log. Tell Claude.",
                     confirm=3)
    drop_repeats(ctx)
    ctx.findings = triage.group_findings(ctx.findings, Finding)


# One cause, one flag. When an agent's own check already says "it is down", the general "gone quiet" finding says
# the same thing twice. 3.28.0: while Morpheus waits for a new Robinhood sign-in, its failing checks and its
# silence are consequences of that one thing (they used to cost six Discord lines every weekday morning).
SAME_THING = {"zapp.down": ("heartbeat.Zapp.stale",),
              "morpheus.signin": ("morpheus.failing", "morpheus.stuck", "heartbeat.Morpheus.stale")}


def drop_repeats(ctx: Context) -> None:
    keys = {f.key for f in ctx.findings}
    hide = {quiet for loud, quiets in SAME_THING.items() if loud in keys for quiet in quiets}
    if not hide:
        return
    ctx.findings = [f for f in ctx.findings if f.key not in hide]
    # A consequence that was already open is folded into its cause without a "cleared" message: nothing was fixed.
    state = ctx.state if isinstance(ctx.state, dict) else {}
    for key in hide:
        folded = isinstance(state.get("open"), dict) and state["open"].pop(key, None) is not None
        if isinstance(state.get("pending"), dict):
            state["pending"].pop(key, None)
        if folded:
            log.info("Folded %s into its cause without a message.", key)


def format_item(icon: str, agent: str, title: str, detail: str = "", where: str = "") -> str:
    lines = [f"{icon} **{agent}**: {title}"]
    if detail:
        lines.append(detail)
    if where:
        lines.append(f"Seen in: `{where}`")
    return "\n".join(lines)


def decide(ctx: Context) -> list[dict]:
    """Compare this look's findings with what was already known. Returns the items worth telling."""
    state, now, cfg = ctx.state, ctx.now, ctx.cfg["alerts"]
    pending = state.setdefault("pending", {})
    open_flags = state.setdefault("open", {})
    events_seen = state.setdefault("events_seen", {})
    out: list[dict] = []

    best: dict = {}
    for f in ctx.findings:
        if f.kind != "flag":
            continue
        if f.stale and ctx.grace:
            continue
        if f.key not in best or LEVELS[f.level] < LEVELS[best[f.key].level]:
            best[f.key] = f

    for key in list(pending):
        if key not in best:
            del pending[key]

    accepted = ctx.accepted if isinstance(getattr(ctx, "accepted", None), dict) else {}
    repeat_s = float(cfg.get("repeat_critical_hours", 6)) * 3600
    for key, f in best.items():
        count = int(getattr(f, "count", 1) or 1)
        ok = triage.is_accepted(accepted, key, f.level, count, now)      # the owner said "I know, leave it"
        if key in open_flags:
            rec = open_flags[key]
            rec["last_seen"] = now
            rec["missing"] = 0
            was_accepted, old_count = bool(rec.get("accepted")), int(rec.get("count") or 1)
            rec.update(title=f.title, detail=f.detail, where=f.where, agent=f.agent, stale=f.stale, count=count)
            _keep_items(rec, f)
            worse = LEVELS[f.level] < LEVELS[rec["level"]]
            rec["level"] = f.level if worse else rec["level"]
            rec["accepted"] = ok
            if ok:
                continue
            if was_accepted:
                rec["posted"], rec["repeats"] = now, 0
                if key in accepted:           # it outgrew the acceptance (otherwise the owner took it back: no news)
                    why = triage.why_back(accepted, key, f.level, count, now)
                    out.append({"level": rec["level"], "key": key, "text": format_item(
                        ICON[rec["level"]], f.agent, f"{f.title} (back on my list: {why})", f.detail, f.where)})
            elif worse:
                rec["posted"], rec["repeats"] = now, 0
                out.append({"level": f.level, "text": format_item(ICON[f.level], f.agent, f.title + " (now more serious)", f.detail, f.where), "key": key})
            elif count > old_count:
                rec["posted"] = now
                out.append({"level": rec["level"], "key": key, "text": format_item(
                    ICON[rec["level"]], f.agent, f"{f.title} (was {old_count})", f.detail, f.where)})
            elif (rec["level"] == "critical" and repeat_s > 0
                  and now - rec.get("posted", 0) >= triage.repeat_after_s(repeat_s, rec.get("repeats", 0))):
                # 2.0.0: reminders back off (6 hours, a day, three days, then weekly) instead of every 6 hours for ever
                rec["posted"] = now
                rec["repeats"] = int(rec.get("repeats", 0)) + 1
                telemetry.kind_count(state, key, "repeats")
                telemetry.day_count(state, now, "repeats")
                since = util.age_words(now - rec["first_seen"])
                out.append({"level": "critical", "text": format_item("🔴", f.agent, f"STILL OPEN after {since}: {f.title}", f.detail, f.where), "key": key})
            continue
        pending[key] = pending.get(key, 0) + 1
        if pending[key] < max(1, f.confirm):
            continue
        del pending[key]
        open_flags[key] = {"first_seen": now, "last_seen": now, "posted": now, "missing": 0, "level": f.level,
                           "title": f.title, "detail": f.detail, "where": f.where, "agent": f.agent, "stale": f.stale,
                           "count": count, "accepted": ok, "repeats": 0}
        _keep_items(open_flags[key], f)
        telemetry.kind_count(state, key, "opened")
        telemetry.day_count(state, now, "opened")
        if not ok:
            out.append({"level": f.level, "text": format_item(ICON[f.level], f.agent, f.title, f.detail, f.where), "key": key})

    for key in list(open_flags):
        if key in best:
            continue
        rec = open_flags[key]
        if rec.get("stale") and ctx.grace:
            continue
        rec["missing"] = rec.get("missing", 0) + 1
        if rec["missing"] < 2:
            continue
        del open_flags[key]
        telemetry.kind_count(state, key, "cleared")
        telemetry.day_count(state, now, "cleared")
        was_accepted = bool(rec.get("accepted")) or key in accepted
        if key in accepted:                   # the next time it shows up it is news again
            del accepted[key]
            ctx.accepted_dirty = True
        if cfg.get("post_cleared", True) and rec["level"] in ("critical", "warning") and not was_accepted:
            lasted = util.age_words(now - rec["first_seen"])
            out.append({"level": rec["level"], "cleared": True, "key": key,
                        "text": f"✅ **{rec['agent']}**: cleared after {lasted}: {rec['title']}"})

    for f in ctx.findings:
        if f.kind != "event" or f.key in events_seen:
            continue
        events_seen[f.key] = now
        out.append({"level": f.level, "text": format_item(ICON[f.level], f.agent, f.title, f.detail, f.where), "key": f.key, "event": True})
    for key in [k for k, ts in events_seen.items() if now - ts > EVENT_MEMORY_S]:
        del events_seen[key]

    out.sort(key=lambda item: (LEVELS[item["level"]], 1 if item.get("cleared") else 0))
    return out


def summary_text(ctx: Context, hello: bool) -> str:
    open_flags = ctx.state.get("open", {})
    lines = []
    if hello:
        lines.append(persona.hello(ctx.cfg, __version__, ctx.cfg.get('tick_minutes', 2)))
    else:
        looks = ctx.state.get("looks_since_summary", 0)
        lines.append(persona.summary_head(ctx.cfg, time.strftime('%a %d %b', time.localtime(ctx.now)), looks))
    for name in fleetmap.AGENTS:
        info = ctx.agents.get(name)
        if not info:
            continue
        version = f" {info['version']}" if info.get("version") else ""
        lines.append(f"• {name}{version}: {info['words']}")
    serious = [r for r in open_flags.values() if r["level"] in ("critical", "warning") and not r.get("accepted")]
    sc = triage.score(open_flags)
    lines.append(f"**Security score: {sc['value']}/100** ({sc['grade']}).")
    if not hello and time.localtime(ctx.now).tm_wday == int(ctx.cfg["alerts"].get("week_review_day", 6)):
        story = telemetry.week_story(ctx.state, ctx.now)      # 3.33.0: on Sundays, one line that looks back
        if story:
            lines.append(story)
    if serious:
        lines.append(f"**Open flags: {len(serious)}**")
        for rec in sorted(serious, key=lambda r: LEVELS[r["level"]])[:8]:
            lines.append(f"{ICON[rec['level']]} {rec['agent']}: {rec['title']} (for {util.age_words(ctx.now - rec['first_seen'])})")
        steps = [s for s in triage.do_next(open_flags, ctx.now) if s.get("do")]
        if steps:
            lines.append("**Do next:**")
            for i, step in enumerate(steps, 1):
                lines.append(f"{i}. {step['title']}: {step['do']}")
    else:
        lines.append(persona.all_quiet(ctx.cfg))
    known = sum(1 for r in open_flags.values() if r.get("accepted"))
    if known:
        lines.append(f"Accepted by you and left alone: {known} (see the Smith app).")
    lines.append(mode_words(ctx.cfg))
    lines.append(OPEN_RISK)
    notes = ctx.state.get("notes", [])
    if notes:
        lines.append("**For your information** (not urgent):")
        for note in notes[-12:]:
            lines.append(f"🔵 {note}")
    if not ctx.state.get("discord_ok_once") and hello:
        lines.append("This is my first message, so Discord is working.")
    return "\n".join(lines)


def mode_words(cfg: dict) -> str:
    if config.watch_only(cfg):
        return "Mode: **watch-only** (I flag problems and change nothing)."
    return ("Mode: **fixing on**. I fix stray key copies, changed startup scripts and old helper scripts myself, "
            "always with a before-copy, and tell you here how to undo each fix.")


def deliver(ctx: Context, items: list[dict], notifier: notify.Notifier, allow_summary: bool = True) -> dict:
    """Turn items into Discord messages, respecting the caps. Unsent messages wait in the outbox."""
    state, cfg, now = ctx.state, ctx.cfg["alerts"], ctx.now
    store = ctx.store
    levels = set(cfg.get("post_levels", ["critical", "warning"]))
    notes = state.setdefault("notes", [])
    post_now: list[dict] = []
    for item in items:
        store.append_jsonl({"ts": util.iso(now), "level": item["level"], "cleared": bool(item.get("cleared")),
                            "key": item["key"], "text": util.redact(item["text"])}, "data", "flags.jsonl")
        if item["level"] in levels:
            post_now.append(item)
        else:
            first_line = item["text"].split("\n")[0].replace("🔵 ", "")
            notes.append(util.clip(util.redact(first_line), 260))
    del notes[:-40]

    outbox = state.setdefault("outbox", [])
    if post_now:
        body = "\n\n".join(item["text"] for item in post_now)
        worst = min((item["level"] for item in post_now if not item.get("cleared")), key=lambda lv: LEVELS.get(lv, 9),
                    default="cleared")
        head = persona.opener(ctx.cfg, worst, "|".join(item["key"] for item in post_now))
        if head:
            body = head + "\n" + body
        if ctx.fixes:
            body += "\n" + FOOTER_FIXED
        elif any(not item.get("cleared") for item in post_now) and config.watch_only(ctx.cfg):
            body += "\n" + FOOTER
        outbox.append({"ts": now, "text": body})

    today = util.local_day(now)
    hello = allow_summary and not state.get("said_hello")
    due = (allow_summary and cfg.get("daily_summary", True) and state.get("summary_day") != today
           and time.localtime(now).tm_hour >= int(cfg.get("daily_summary_hour", 8)))
    if hello or due:
        outbox.append({"ts": now, "text": summary_text(ctx, hello), "summary": True, "hello": hello})
        state["said_hello"] = True
        state["summary_day"] = today
        state["looks_since_summary"] = 0
        state["notes"] = []

    sent_day = state.setdefault("sent_day", {"day": today, "count": 0})
    if sent_day.get("day") != today:
        sent_day.update(day=today, count=0)
    result = {"sent": 0, "held": 0, "outcome": "nothing to send"}
    budget_tick = int(cfg.get("max_messages_per_tick", 4))
    while outbox:
        if result["sent"] >= budget_tick or sent_day["count"] >= int(cfg.get("max_messages_per_day", 40)):
            result["outcome"] = "cap reached, the rest waits"
            break
        message = outbox[0]
        outcome = notifier.send(message["text"])
        if outcome == "off" and message.get("hello") and not getattr(notifier, "dry", False):
            # Discord is not set up yet: the first hello (with every open flag in it) is sent again once it is,
            # instead of being lost (Smith 1.0.0 lost it).
            state["said_hello"] = False
        if outcome in ("sent", "off"):
            outbox.pop(0)
            if outcome == "sent":
                telemetry.day_count(state, now, "posted")
                result["sent"] += 1
                sent_day["count"] += 1
                state["discord_ok_once"] = True
                state["discord_problem"] = ""
                store.remove("DISCORD_NEEDS_ATTENTION.txt")
            result["outcome"] = outcome
            continue
        result["outcome"] = outcome
        state["discord_problem"] = notifier.last_problem
        if outcome == "broken":
            store.write_text(
                "Smith could not post to Discord: " + notifier.last_problem + ".\r\n"
                "Alerts are still written to logs\\smith.log and data\\flags.jsonl.\r\n"
                "Fix: double-click setup_discord_smith.bat and paste a new web hook address.\r\n",
                "DISCORD_NEEDS_ATTENTION.txt")
        break
    # Never let unsent messages pile up without end: keep the newest 30.
    if len(outbox) > 30:
        del outbox[:-30]
    result["held"] = len(outbox)
    return result


def _agent_status(info: dict) -> dict:
    """One agent in status.json. plan_heartbeat_age_s (fix round 2, SM-2) is there only for an agent with a plan:
    the age of the heartbeat its plan was judged on, which can be newer than the one visible now."""
    out = {"state": info["state"], "version": info.get("version"), "heartbeat_age_s": info.get("age_s"),
           "words": info.get("words", "")}
    if info.get("plan_heartbeat_age_s") is not None:
        out["plan_heartbeat_age_s"] = info["plan_heartbeat_age_s"]
    return out


def _keep_items(rec: dict, f) -> None:
    """Remember the full list behind a group (or forget it when the flag no longer has one)."""
    items = [str(p) for p in (getattr(f, "items", None) or ())]
    if items:
        rec["items"] = items
    else:
        rec.pop("items", None)


def _flag_status(key: str, r: dict, accepted: dict) -> dict:
    tip = triage.advice.for_key(key)
    out = {"key": key, "agent": r["agent"], "level": r["level"], "title": r["title"], "since": util.iso(r["first_seen"]),
           "count": int(r.get("count") or 1), "accepted": bool(r.get("accepted")),
           "detail": util.clip_lines(util.redact(r.get("detail", "")), 1200), "where": r.get("where", ""),
           "do": tip.get("do", ""), "why": tip.get("why", ""), "minutes": tip.get("minutes")}
    if r.get("items"):
        out["items"] = [util.redact(str(p)) for p in r["items"]]
    acc = accepted.get(key) if r.get("accepted") else None
    if isinstance(acc, dict):
        out["accepted_at"] = util.iso(acc.get("at", 0))
        out["accepted_until"] = util.iso(acc["until"]) if acc.get("until") else None
    return out


def write_status(ctx: Context, notifier: notify.Notifier, paused: bool, delivery: dict | None) -> None:
    state, now, store = ctx.state, ctx.now, ctx.store
    open_flags = state.get("open", {})
    live = {k: r for k, r in open_flags.items() if not r.get("accepted")}
    order = sorted(open_flags.items(), key=lambda kv: (1 if kv[1].get("accepted") else 0, LEVELS[kv[1]["level"]],
                                                       kv[1].get("first_seen", 0)))
    checks = {name: {"avg_s": round(rec.get("sum_s", 0) / max(1, rec.get("n", 1)), 3), "fails": rec.get("fails", 0)}
              for name, rec in (state.get("tele", {}).get("checks") or {}).items()}
    status = {
        "version": __version__,
        "time": util.iso(now),
        "paused": paused,
        "watching": "watch-only" if config.watch_only(ctx.cfg) else "fixing on",
        "watch_only": config.watch_only(ctx.cfg),
        "fixes_this_look": list(ctx.fixes),
        "looks_total": state.get("looks_total", 0),
        "open_flags": len([r for r in live.values() if r["level"] != "info"]),
        "open_critical": len([r for r in live.values() if r["level"] == "critical"]),
        "accepted_flags": len(open_flags) - len(live),
        "score": triage.score(open_flags),
        "do_next": triage.do_next(open_flags, now),
        "week": telemetry.week(state, now),
        "checks": checks,
        "discord": notifier.describe() + (f" (last problem: {state['discord_problem']})" if state.get("discord_problem") else ""),
        "messages_waiting": len(state.get("outbox", [])),
        "messages_today": state.get("sent_day", {}).get("count", 0),
        "last_delivery": (delivery or {}).get("outcome", ""),
        "flags": [_flag_status(k, r, ctx.accepted) for k, r in order][:40],
        "agents": {name: _agent_status(info) for name, info in ctx.agents.items()},
        "pc": (state.get("x2", {}).get("exposure", {}) or {}).get("pc") or {},
    }
    store.write_json(status, "data", "status.json")
    stamp = util.iso(now).replace("+00:00", "+00:00")
    store.write_json({"ts": stamp, "timestamp": stamp, "version": __version__, "pid": os.getpid(),
                      "open_flags": status["open_flags"], "paused": paused}, "health.json")
    store.remove("dashboard.html")              # 3.0.0: the browser page of 2.0.0 gave way to the desktop app


@contextlib.contextmanager
def state_lock(store: HomeStore, wait_s: float = 20.0):
    """One writer of Smith's memory at a time, across programs. Yields True when the lock is held.

    A look reads data\\state.json when it starts and writes it back 4 to 17 seconds later. Before 3.14.0 an
    approval made in the app or by a .bat file during that time was silently overwritten when the look finished.
    The lock is a locked byte in data\\state.lock: Windows releases it by itself if the program dies, so a crash
    can never leave Smith locked out. After wait_s without the lock this yields False and the caller decides."""
    try:
        import msvcrt
    except ImportError:                              # not Windows: nothing else runs beside the look there
        yield True
        return
    handle = None
    held = False
    try:
        path = store.path("data", "state.lock")
        path.parent.mkdir(parents=True, exist_ok=True)
        handle = os.open(str(path), os.O_RDWR | os.O_CREAT)
        deadline = time.monotonic() + max(0.0, wait_s)
        while True:
            try:
                os.lseek(handle, 0, os.SEEK_SET)
                msvcrt.locking(handle, msvcrt.LK_NBLCK, 1)
                held = True
                break
            except OSError:
                if time.monotonic() >= deadline:
                    break
                time.sleep(0.1)
    except OSError:
        held = True                                  # the lock file itself cannot be made: work as before 3.14.0
        if handle is not None:
            with contextlib.suppress(OSError):
                os.close(handle)
        handle = None
    try:
        yield held
    finally:
        if handle is not None:
            if held:
                with contextlib.suppress(OSError):
                    os.lseek(handle, 0, os.SEEK_SET)
                    msvcrt.locking(handle, msvcrt.LK_UNLCK, 1)
            with contextlib.suppress(OSError):
                os.close(handle)


def load_accepted(store: HomeStore) -> dict:
    data = util.read_json(store.path("data", "triage.json"))
    acc = data.get("accepted") if util.is_dict(data) else None
    return acc if isinstance(acc, dict) else {}


def save_accepted(store: HomeStore, accepted: dict) -> None:
    store.write_json({"accepted": accepted}, "data", "triage.json")


def write_state(store: HomeStore, state: dict) -> None:
    """The memory, written small (2.0.0: no indenting; it is rewritten at every look)."""
    import json
    store.write_text(json.dumps(state, separators=(",", ":"), default=str), "data", "state.json")


def tick(home, root=None, now: float | None = None, notifier: notify.Notifier | None = None,
         checks=None, quiet: bool = False) -> dict:
    """One full look. Safe to call every couple of minutes."""
    store = HomeStore(home)
    if not quiet:
        setup_logging(store)
    with state_lock(store, 20.0) as held:
        if not held:                                 # never skip a look because of the lock
            log.info("Another Smith program held the memory for 20 seconds; looking anyway.")
        return _tick(store, root, now, notifier, checks)


def _tick(store: HomeStore, root, now, notifier, checks) -> dict:
    cfg, cfg_problem = config.load(store.home)
    root = Path(root) if root else Path(cfg["fleet_folder"])
    now = time.time() if now is None else now
    began = time.perf_counter()
    state, first_run = load_state(store)
    notifier = notifier or notify.Notifier(config.load_env(store.home))
    if state.get("schema", 1) < 3:                # older memory: fold per-item flags into their groups, once, silently
        folded = 0 if first_run else triage.migrate_open(state.setdefault("open", {}), now)
        state["schema"] = 3                       # 2 = the groups of 2.0.0, 3 = plus "add-ons without a fixed version"
        if folded:
            log.info("Smith %s took over: %d open flags were folded into their groups.", __version__, folded)

    paused = store.exists("PAUSED")
    last = state.get("last_tick")
    record_away(state, last, now)
    tick_s = max(60.0, float(cfg.get("tick_minutes", 2)) * 60)
    woke = last is not None and now - last > max(600.0, 4 * tick_s)
    if woke:
        state["grace_until"] = now + 360
        gap = util.age_words(now - last)
        state.setdefault("notes", []).append(f"Smith was not looking for {gap} (PC off or asleep, or Smith paused) until {time.strftime('%a %H:%M', time.localtime(now))}.")
        log.info("Back after %s without a look; ignoring 'gone quiet' findings for 6 minutes.", gap)
    grace = now < state.get("grace_until", 0)
    ctx = Context(root, store, cfg, state, now, first_run, grace)
    ctx.accepted = load_accepted(store)
    accepted_before = copy.deepcopy(ctx.accepted)

    if paused:
        ctx.agents = {}
        state["last_tick"] = now
        write_state(store, state)
        write_status(ctx, notifier, True, None)
        log.info("Paused (a file named PAUSED is in the Smith folder). Nothing was checked.")
        return {"paused": True, "items": [], "delivery": None}

    if not root.exists():
        ctx.flag("smith.root", "Smith", "critical", "I cannot find the fleet folder",
                 f"The folder {root} does not exist, so I cannot watch anything. Check fleet_folder in config.toml.")
    else:
        run_checks(ctx, checks)
    if cfg_problem:
        ctx.flag("smith.config", "Smith", "warning", "My settings file has a mistake in it", cfg_problem)

    items = decide(ctx)
    state["looks_total"] = state.get("looks_total", 0) + 1
    state["looks_since_summary"] = state.get("looks_since_summary", 0) + 1
    telemetry.day_set(state, now, "score", triage.score(state.get("open", {}))["value"])
    delivery = deliver(ctx, items, notifier)
    state["last_tick"] = now
    if ctx.accepted_dirty:                        # keep what the owner accepted or took back while this look ran
        save_accepted(store, triage.merge_accepted(accepted_before, ctx.accepted, load_accepted(store)))
    took = time.perf_counter() - began
    telemetry.day_count(state, now, "looks")
    telemetry.day_count(state, now, "look_s", took)
    telemetry.day_max(state, now, "look_max_s", took)
    hourly = now - state.get("brief_at", 0) >= 3600
    if hourly:
        state["brief_at"] = now
    write_state(store, state)
    write_status(ctx, notifier, False, delivery)
    n_open = len(state.get("open", {}))
    if hourly or items:                           # 2.0.0: a line when something happened or once an hour, not every look
        live = [r for r in state.get("open", {}).values() if not r.get("accepted") and r.get("level") != "info"]
        store.append_jsonl({"ts": util.iso(now), "metric": "open_flags", "value": n_open, "look_s": round(took, 3),
                            "score": triage.score(state.get("open", {}))["value"], "need": len(live)},
                           "logs", "metrics.jsonl")
        store.trim_lines(1_000_000, "logs", "metrics.jsonl")
        store.trim_lines(2_000_000, "data", "flags.jsonl")
    if hourly:
        try:
            store.write_json(telemetry.brief(state, now, __version__), "data", "iteration_brief.json")
        except Exception as exc:
            log.error("iteration brief could not be written: %s", exc)
    for item in items:
        log.info("%s %s", "CLEARED" if item.get("cleared") else item["level"].upper(), util.redact(item["text"]).replace("\n", " | "))
    if hourly or items or delivery["outcome"] not in ("nothing to send", "sent", "off"):
        log.info("Look %d done in %.1f s: %d finding(s), %d new item(s), delivery: %s, waiting: %d.", state["looks_total"],
                 took, len(ctx.findings), len(items), delivery["outcome"], delivery["held"])
    return {"paused": False, "items": items, "delivery": delivery, "findings": ctx.findings, "first_run": first_run}


def look_once(home, root=None, now: float | None = None) -> tuple[Context, list[Finding]]:
    """Run the checks and return what they see right now, without posting and without remembering.

    Used by "check now". It works on a throw-away copy of the memory, so
    nothing Smith knows is changed. Findings that need history (new log
    lines since the last look) only show up in the real looks.
    """
    import copy
    store = HomeStore(home)
    cfg, cfg_problem = config.load(store.home)
    root = Path(root) if root else Path(cfg["fleet_folder"])
    now = time.time() if now is None else now
    state, first_run = load_state(store)
    scratch = copy.deepcopy(state)
    record_away(scratch, scratch.get("last_tick"), now)

    class ReadOnlyStore(HomeStore):
        """Lets checks copy databases into data/tmp but writes nothing else."""
    ctx = Context(root, ReadOnlyStore(store.home), cfg, scratch, now, first_run, False)
    ctx.can_act = False
    ctx.accepted = load_accepted(store)
    run_checks(ctx)
    if cfg_problem:
        ctx.flag("smith.config", "Smith", "warning", "My settings file has a mistake in it", cfg_problem)
    return ctx, ctx.findings
