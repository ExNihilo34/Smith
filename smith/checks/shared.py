"""The shared folder C:\\AI Agent\\fleet: things more than one agent reads and writes.

Watched here:
  - chat_budget.json: what the whole fleet spent on chat models today (the fleet's own
    cap is $2 a day), sudden jumps, and a damaged file (which switches all chat off);
  - partners\\settings.json: the owner's switches for the agents' talks (how much they
    may change on their own, how many turns and changes a day);
  - partners\\state_<Agent>.json: today's turns and changes against those limits, and
    chat answers that keep coming back unusable;
  - partners\\changes.jsonl: settings the agents changed on themselves;
  - partners\\overrides_<Agent>.json: the working values those changes produced;
  - partners\\desk_<Agent>.json: the notes each agent shares about itself (gone stale
    while the agent is alive, or a "not buying because ..." text appearing).

allocation_state.json is old BY DESIGN (it is only rewritten at a rebalance) and is
never looked at. talk.jsonl holds the agents' conversation and is not read either.
Only small files are read; nothing is ever written outside the Smith home.
"""

from __future__ import annotations

import json
import re

from smith import fleetmap, plans, util

WHO = "Fleet"                      # the name used for findings that belong to no single agent
FLEET_CAP_USD = 2.0                 # fleet_budget.DAILY_CAP_USD: no file can raise it
AUTONOMY_RANK = {"off": 0, "propose": 1, "strategy": 2, "limits": 3}
AUTONOMY_WORDS = {
    "off": "off (no talks, no changes)",
    "propose": "propose (they may only suggest changes)",
    "strategy": "strategy (they may adjust their own strategy settings)",
    "limits": "limits (they may also adjust their own working money limits)",
}
SETTING_LIMITS = (("max_turns_per_day", 10, 0, 200), ("max_changes_per_day", 4, 0, 50))
JUMP_WINDOW_S = 900.0               # a jump only counts between looks this close together
FAILS_FRESH_S = 6 * 3600.0          # a fail count only matters while the agent is still trying
HEARTBEAT_FRESH_S = {"Morpheus": 1500.0}
HEARTBEAT_FRESH_DEFAULT_S = 300.0
ROOMS_FRESH_S = 300.0               # Smith's own desk: the rooms program reports every 30 seconds while it runs
DESK_WARMUP_S = 600.0               # a desk lags its agent's start by a few minutes (1.1.2)
LOOK_GAP_S = 300.0                  # a longer gap between looks breaks the "alive since" run
TAIL_BYTES = 400_000
BLOCK_FIELDS = (("buying_blocked_because", "is not buying"), ("not_trading_because", "is not trading"))
_NAME_OK = re.compile(r"^[A-Za-z][A-Za-z0-9]{0,19}$")
_KNOB_OK = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,39}$")


def _n(section, key: str, default: float) -> float:
    """A positive number from the settings, or the default if the setting is rubbish."""
    value = util.num(section.get(key)) if util.is_dict(section) else None
    return value if value is not None and value > 0 else float(default)


def _usd(value) -> float | None:
    v = util.num(value)
    return v if v is not None and v >= 0 else None


def _count(value) -> int | None:
    v = util.num(value)
    return int(v) if v is not None and v >= 0 else None


def _agent_files(folder, prefix: str) -> list:
    """[(agent name, path)] for files named <prefix><Agent>.json. Odd names are skipped."""
    out = []
    try:
        paths = sorted(folder.glob(prefix + "*.json"))
    except OSError:
        return out
    for path in paths:
        name = path.name[len(prefix):-len(".json")]
        if _NAME_OK.match(name):
            out.append((name, path))
    return out[:12]


def _show(value) -> str:
    """A setting's value made short and safe to print."""
    if isinstance(value, bool):
        return "on" if value else "off"
    v = util.num(value)
    if v is not None:
        return f"{v:g}"
    if value is None:
        return "nothing"
    return util.quote_line(value, 24)


# ---------------------------------------------------------------- chat budget

def _top_spender(by_agent) -> tuple[str | None, float]:
    best, best_usd = None, 0.0
    if util.is_dict(by_agent):
        for name, entry in by_agent.items():
            usd = _usd(entry.get("usd")) if util.is_dict(entry) else None
            if usd is not None and usd > best_usd and isinstance(name, str) and _NAME_OK.match(name):
                best, best_usd = name, usd
    return best, best_usd


def _cap(folder) -> float:
    """The cap in force: $2, or the owner's lower number in chat_budget_settings.json."""
    data = util.read_json(folder / "chat_budget_settings.json")
    wanted = _usd(data.get("daily_cap_usd")) if util.is_dict(data) else None
    return FLEET_CAP_USD if wanted is None else min(FLEET_CAP_USD, wanted)


def _chat_budget(ctx, folder, cfg) -> None:
    path = folder / "chat_budget.json"
    where = ctx.rel(path)
    mem = ctx.mem("shared.chat")
    today = util.local_day(ctx.now)

    # The agents move a file they cannot understand aside as chat_budget.json.bad.
    bad_path = folder / "chat_budget.json.bad"
    bad_mtime = util.mtime(bad_path)
    bad_today = bad_mtime is not None and util.local_day(bad_mtime) == today
    if "bad_mtime" not in mem:
        mem["bad_mtime"] = bad_mtime or 0
    elif bad_mtime and bad_mtime != mem.get("bad_mtime"):
        mem["bad_mtime"] = bad_mtime

    data = util.read_json(path)
    if data is None:
        if bad_today:
            _damaged(ctx, where)
        return
    if not util.is_dict(data):
        ctx.flag("shared.chat.unreadable", WHO, "warning", "I cannot read the fleet's shared chat budget",
                 "The small file where the agents count today's chat spending will not open as it should. "
                 "When the agents cannot read it either they stop chatting, to be safe. Trading is not affected. "
                 "Tell Claude if this stays.", where, confirm=3)
        return

    same_day = data.get("day") == today
    if (data.get("damaged") is True and same_day) or bad_today:
        _damaged(ctx, where)

    spent = _usd(data.get("spent_usd"))
    if spent is None or not same_day:
        # Yesterday's figure stays in the file until the first chat of the new day.
        mem.pop("spent", None)
        return

    cap = _cap(folder)
    warn = _n(cfg, "chat_day_warn_usd", 1.0)
    critical = max(_n(cfg, "chat_day_critical_usd", 1.8), warn)
    top, top_usd = _top_spender(data.get("by_agent"))
    most = f" {top} spent the most: {util.money(top_usd)}." if top else ""

    if spent >= warn:
        level = "critical" if spent >= critical else "warning"
        if spent >= cap:
            title = "The fleet has used up today's chat budget"
            tail = ("The agents stop using their chat models until midnight. Trading does not depend on this. "
                    "If you did not expect so much talking, type !partner off in #zapp to stop the agents talking to each other.")
        elif level == "critical":
            title = "The fleet has almost used up today's chat budget"
            tail = ("When it is used up the agents stop answering with their chat models until midnight. "
                    "Trading does not depend on this. Type !partner off in #zapp if you want the agents to stop talking to each other.")
        else:
            title = "The fleet is spending more than usual on chat today"
            tail = ("A normal day is a few cents. Nothing breaks: at the cap the agents simply stop chatting until midnight. "
                    "Type !partner off in #zapp if you want the agents to stop talking to each other.")
        ctx.flag("shared.chat.spend", WHO, level, title,
                 f"The agents have spent {util.money(spent)} on chat models today; the fleet's cap is {util.money(cap)} a day.{most} {tail}",
                 where)

    # A jump between two looks that are close together.
    prev, prev_at = _usd(mem.get("spent")), util.num(mem.get("at"))
    prev_by = mem.get("by") if util.is_dict(mem.get("by")) else {}
    now_by = {}
    if util.is_dict(data.get("by_agent")):
        for name, entry in list(data["by_agent"].items())[:12]:
            usd = _usd(entry.get("usd")) if util.is_dict(entry) else None
            if usd is not None and isinstance(name, str) and _NAME_OK.match(name):
                now_by[name] = usd
    jump_usd = _n(cfg, "chat_jump_usd", 0.5)
    if (prev is not None and prev_at is not None and mem.get("day") == today
            and 0 <= ctx.now - prev_at <= JUMP_WINDOW_S and spent - prev > jump_usd):
        rise = spent - prev
        gains = {name: usd - (_usd(prev_by.get(name)) or 0.0) for name, usd in now_by.items()}
        who = max(gains, key=gains.get) if gains else None
        blame = f" Most of it was {who} ({util.money(gains[who])})." if who and gains[who] > 0 else ""
        ctx.event(f"shared.chat.jump.{today}.{util.sha(f'{prev:.6f}>{spent:.6f}')}", WHO, "warning",
                  "Chat spending jumped suddenly",
                  f"The fleet's chat spending went up by {util.money(rise)} in {util.age_words(ctx.now - prev_at)}, "
                  f"to {util.money(spent)} today. One reply normally costs a cent or two.{blame} "
                  "The fleet's own cap stops it at "
                  f"{util.money(cap)} a day, so the loss is small, but something is talking far more than usual.",
                  where)
    mem.update(day=today, spent=spent, at=ctx.now, by=now_by)


def _damaged(ctx, where: str) -> None:
    ctx.flag("shared.chat.damaged", WHO, "warning", "The fleet's shared chat budget file is damaged",
             "The agents found the file that counts today's chat spending damaged, so to be safe they treat today's "
             "budget as used up and stop using their chat models until midnight. Trading is not affected. "
             "It normally mends itself tomorrow. Tell Claude if it happens again.",
             where, confirm=2)


# ---------------------------------------------------------------- the owner's switches

def _settings(ctx, partners) -> dict | None:
    """Reports changes to partners\\settings.json. Returns the limits in force, or None if unknown."""
    path = partners / "settings.json"
    where = ctx.rel(path)
    data = util.read_json(path)
    if data is None:
        # The agents create the file with their defaults when it is missing.
        return {"autonomy": "strategy", "max_turns_per_day": 10, "max_changes_per_day": 4, "share_data": True}
    if not util.is_dict(data):
        ctx.flag("shared.settings.unreadable", WHO, "warning", "I cannot read the switches for the agents' talks",
                 "The file with your !partner settings will not open as it should. When the agents cannot read it they "
                 "act as if it says off: no talks and no changes of their own. Trading is not affected. "
                 "Tell Claude if this stays.", where, confirm=3)
        return None

    raw = data.get("autonomy")
    autonomy = raw if isinstance(raw, str) and raw in AUTONOMY_RANK else "off"   # the agents treat anything else as off
    view = {"autonomy": autonomy}
    for key, default, low, high in SETTING_LIMITS:
        value = util.num(data.get(key))
        view[key] = int(min(high, max(low, value))) if value is not None else default

    mem = ctx.mem("shared.settings")
    old = mem.get("view")
    mem["view"] = dict(view)
    if util.is_dict(old) and old != view:
        bits, raised = [], False
        old_auto = old.get("autonomy") if old.get("autonomy") in AUTONOMY_RANK else "off"
        if old_auto != autonomy:
            bits.append(f"what the agents may do on their own went from {AUTONOMY_WORDS[old_auto]} to {AUTONOMY_WORDS[autonomy]}")
            raised = raised or AUTONOMY_RANK[autonomy] > AUTONOMY_RANK[old_auto]
        for key, _default, _low, _high in SETTING_LIMITS:
            before, after = util.num(old.get(key)), view[key]
            if before is None or before == after:
                continue
            bits.append(f"{key} went from {before:g} to {after:g}")
            raised = raised or after > before
        if bits:
            stamp = int(util.mtime(path) or ctx.now)
            key = f"shared.settings.changed.{util.sha(json.dumps([old, view], sort_keys=True))}.{stamp}"
            text = "; ".join(bits)
            text = text[0].upper() + text[1:] + "."
            if raised:
                ctx.event(key, WHO, "warning", "The agents were given more freedom to change their own settings",
                          f"{text} Only your !partner command in #zapp is meant to change this. "
                          "If you did not do it, type !partner off in #zapp and tell Claude.", where)
            else:
                ctx.event(key, WHO, "info", "The switches for the agents' talks were changed",
                          f"{text} This gives the agents less room, not more. Nothing to do if you did it.", where)

    view["share_data"] = data.get("share_data") is not False
    return view


# ---------------------------------------------------------------- daily counters

def _read_tail(path) -> list[str]:
    """The last part of a small growing text file, as lines. Never raises."""
    size = util.size(path)
    if not size:
        return []
    try:
        with open(path, "rb") as handle:
            if size > TAIL_BYTES:
                handle.seek(size - TAIL_BYTES)
                handle.readline()
            chunk = handle.read()
    except OSError:
        return []
    return [ln for ln in chunk.decode("utf-8", errors="replace").splitlines() if ln.strip()]


def _changes_today(path, today: str) -> dict:
    """{agent: how many change lines carry today's local date}. Undo lines do not count."""
    counts: dict = {}
    for line in _read_tail(path):
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not util.is_dict(row) or not util.is_dict(row.get("changes")):
            continue
        when, agent = util.num(row.get("time")), row.get("agent")
        if when is None or not isinstance(agent, str) or not _NAME_OK.match(agent):
            continue
        try:
            if util.local_day(when) != today:
                continue
        except (OverflowError, OSError, ValueError):
            continue
        counts[agent] = counts.get(agent, 0) + 1
    return counts


def _counters(ctx, partners, limits) -> None:
    today = util.local_day(ctx.now)
    max_turns = limits.get("max_turns_per_day") if limits else None
    max_changes = limits.get("max_changes_per_day") if limits else None
    changes_path = partners / "changes.jsonl"
    logged = _changes_today(changes_path, today)

    seen_changes: dict = {}
    for agent, path in _agent_files(partners, "state_"):
        state = util.read_json(path)
        if not util.is_dict(state):
            continue                    # rewritten on every turn; a bad read is not news
        where = ctx.rel(path)
        if state.get("day") == today:
            turns, changes = _count(state.get("turns")), _count(state.get("changes"))
            if turns is not None and max_turns is not None and turns > 0 and turns >= max_turns:
                if turns > max_turns:
                    ctx.flag(f"shared.partner.turns.{agent}", agent, "warning",
                             f"{agent} has talked more today than your limit allows",
                             f"{agent} has taken {turns} turns in the agents' talks today; your limit is {max_turns} a day. "
                             "The limit should have stopped it, so something is not being counted properly. "
                             "Type !partner off in #zapp to stop the talks, and tell Claude.", where, confirm=2)
                else:
                    ctx.flag(f"shared.partner.turns.{agent}", agent, "info",
                             f"{agent} has used all its turns in the agents' talks for today",
                             f"{agent} has taken {turns} of the {max_turns} turns a day you allow. It stays out of the talks until midnight. Nothing to do.",
                             where, confirm=2)
            if changes is not None:
                seen_changes[agent] = (changes, where)

        fails, last_turn = _count(state.get("fails")), util.num(state.get("last_turn"))
        fails_warn = 3
        if (fails is not None and fails >= fails_warn and last_turn is not None
                and 0 <= ctx.now - last_turn <= FAILS_FRESH_S):
            mem = ctx.mem("shared.fails")
            first = _count(mem.get(agent))
            if first is None or fails < first:
                first = mem[agent] = fails
            rising = f" (it was {first} when I first noticed)" if fails > first else ""
            ctx.flag(f"shared.partner.fails.{agent}", agent, "warning",
                     f"{agent}'s chat model keeps giving answers it cannot use",
                     f"{agent} has had {fails} unusable answers in a row in the agents' talks{rising}. It waits longer after each one, "
                     "so little money is wasted, but it has dropped out of the talks. Trading is not affected. Tell Claude if it stays.",
                     where, confirm=2)
        else:
            ctx.mem("shared.fails").pop(agent, None)

    # Changes today: the agent's own counter, and the lines actually written to the change list.
    for agent in sorted(set(seen_changes) | set(logged)):
        counted, where = seen_changes.get(agent, (0, ctx.rel(changes_path)))
        written = logged.get(agent, 0)
        most = max(counted, written)
        if max_changes is None or most <= 0 or most < max_changes:
            continue
        if most > max_changes:
            ctx.flag(f"shared.partner.changes.{agent}", agent, "warning",
                     f"{agent} has changed its own settings more often today than your limit allows",
                     f"{agent} has made {most} changes to its own settings today; your limit is {max_changes} a day. "
                     "The limit should have stopped it. Type !partner off in #zapp to stop the agents changing anything, and tell Claude.",
                     where if written <= counted else ctx.rel(changes_path), confirm=2)
        else:
            ctx.flag(f"shared.partner.changes.{agent}", agent, "info",
                     f"{agent} has used all its allowed setting changes for today",
                     f"{agent} has changed its own settings {most} times today, which is the {max_changes} a day you allow. "
                     "It cannot change more until midnight. Type !changes in #claudia to see what it changed.", where, confirm=2)


# ---------------------------------------------------------------- the change list

def _describe_change(row: dict) -> str | None:
    agent = row.get("agent")
    who = agent if isinstance(agent, str) and _NAME_OK.match(agent) else "An agent"
    if "undo" in row:
        return f"{who} undid {'all its changes' if row.get('undo') == 'all' else 'its last change'}"
    changes, before = row.get("changes"), row.get("before")
    if not util.is_dict(changes) or not changes:
        return None
    before = before if util.is_dict(before) else {}
    bits = []
    for knob, new in list(changes.items())[:4]:
        if not isinstance(knob, str) or not _KNOB_OK.match(knob):
            continue
        if knob in before:
            bits.append(f"{knob} {_show(before[knob])} -> {_show(new)}")
        else:
            bits.append(f"{knob} set to {_show(new)}")
    if not bits:
        return None
    return f"{who}: {', '.join(bits)}"


def _change_list(ctx, partners) -> set:
    """One info note per look for new lines in changes.jsonl. Returns the agents named in them."""
    path = partners / "changes.jsonl"
    lines = ctx.new_lines("shared.changes", path)
    named: set = set()
    if not lines:
        return named
    parts, why = [], ""
    count = 0
    for line in lines[-50:]:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not util.is_dict(row):
            continue
        text = _describe_change(row)
        if text is None:
            continue
        count += 1
        if isinstance(row.get("agent"), str):
            named.add(row["agent"])
        if len(parts) < 4:
            parts.append(text)
        if not why and isinstance(row.get("why"), str) and row["why"].strip():
            why = util.quote_line(row["why"], 140)
    if not count:
        return named
    more = f" and {count - len(parts)} more" if count > len(parts) else ""
    reason = f' The reason given: "{why}"' if why else ""
    ctx.event(f"shared.changes.{util.sha(chr(10).join(lines))}", WHO, "info",
              f"The partner agents changed {count} setting{'' if count == 1 else 's'}",
              util.quote_line("; ".join(parts), 300) + more + "." + reason
              + " They may only adjust their own settings inside the ranges you allow. Type !changes in #claudia to see more.",
              ctx.rel(path))
    return named


def _overrides(ctx, partners, named: set) -> None:
    mem = ctx.mem("shared.overrides")
    known = mem.get("files")
    files = _agent_files(partners, "overrides_")
    names = sorted(agent for agent, _path in files)
    for agent, path in files:
        data = util.read_json(path)
        if not util.is_dict(data) or not util.is_dict(data.get("values")):
            continue
        values = {}
        for knob, value in list(data["values"].items())[:20]:
            if isinstance(knob, str) and _KNOB_OK.match(knob):
                values[knob] = value if util.num(value) is not None or isinstance(value, bool) else _show(value)
        changed, old = ctx.changed(f"shared.overrides.{agent}", values)
        brand_new = isinstance(known, list) and agent not in known and old is None and bool(values)
        if not (changed or brand_new):
            continue
        if agent in named:
            continue                    # already told through the change list on this look
        old = old if util.is_dict(old) else {}
        bits = []
        for knob in sorted(set(old) | set(values)):
            if old.get(knob) == values.get(knob) and knob in old and knob in values:
                continue
            if knob not in values:
                bits.append(f"{knob} is no longer overridden (was {_show(old[knob])})")
            elif knob not in old:
                bits.append(f"{knob} set to {_show(values[knob])}")
            else:
                bits.append(f"{knob} {_show(old[knob])} -> {_show(values[knob])}")
        if not bits:
            continue
        stamp = int(util.mtime(path) or ctx.now)
        ctx.event(f"shared.overrides.{agent}.{util.sha(json.dumps([old, values], sort_keys=True, default=str))}.{stamp}",
                  agent, "info", f"{agent}'s own working settings changed",
                  util.quote_line("; ".join(bits[:5]), 300) + ". These are the values the agent set for itself in the agents' talks "
                  "(or that you reset or undid). No matching line was added to the change list on this look.",
                  ctx.rel(path))
    mem["files"] = names


# ---------------------------------------------------------------- desks

def _alive(ctx, agent: str) -> bool:
    """Is this agent's heartbeat fresh right now?"""
    limit = HEARTBEAT_FRESH_S.get(agent, HEARTBEAT_FRESH_DEFAULT_S)
    info = ctx.agents.get(agent) if util.is_dict(ctx.agents) else None
    if util.is_dict(info):
        age = util.num(info.get("age_s"))
        return info.get("state") == "ok" and age is not None and age <= limit
    if agent not in fleetmap.AGENTS:
        return False
    hb = fleetmap.heartbeat(ctx.root, agent, ctx.now)
    age = util.num(hb.get("age_s")) if hb.get("found") else None
    return age is not None and -120 <= age <= limit


def _rooms_report(ctx) -> float | None:
    """When Smith's rooms program last wrote data\\rooms_status.json (in the Smith home), or None."""
    path = ctx.store.home / "data" / "rooms_status.json"
    data = util.read_json(path)
    when = util.parse_iso(data.get("time")) if util.is_dict(data) else None
    if when is None or when > ctx.now + 120:
        when = util.mtime(path)
    return when


def _desk_alive(ctx, agent: str) -> tuple[bool, float | None]:
    """(alive, last sign of life) for the program that writes desk_<agent>.json.

    Smith's desk is written by the rooms program ("Smith Rooms", 9:00 to 9:30 AM and PM), not by the
    2-minute look, so Smith counts as alive only while rooms_status.json is fresh (never from health.json).
    Every other agent: its heartbeat, as before.
    """
    if agent == "Smith":
        when = _rooms_report(ctx)
        age = ctx.now - when if when is not None else None
        return (age is not None and -120 <= age <= ROOMS_FRESH_S), when
    info = ctx.agents.get(agent) if util.is_dict(ctx.agents) else None
    if util.is_dict(info) and util.num(info.get("age_s")) is not None:
        last = ctx.now - util.num(info.get("age_s"))
    elif agent in fleetmap.AGENTS:
        hb = fleetmap.heartbeat(ctx.root, agent, ctx.now)
        last = hb.get("ts") if hb.get("found") else None
    else:
        last = None
    return _alive(ctx, agent), last


def _warmup_s(cfg) -> float:
    """desk_warmup_s from [shared]; 0 switches the warm-up off."""
    value = util.num(cfg.get("desk_warmup_s")) if util.is_dict(cfg) else None
    return value if value is not None and value >= 0 else DESK_WARMUP_S


def _alive_since(ctx, agent: str, alive: bool, mem: dict) -> float | None:
    """When Smith first saw this agent alive in the current unbroken run of looks."""
    since = mem.setdefault("since", {})
    if not util.is_dict(since):
        since = mem["since"] = {}
    if not alive:
        since.pop(agent, None)
        return None
    seen = util.num(since.get(agent))
    if seen is None or seen > ctx.now:
        seen = since[agent] = ctx.now
    return seen


def _off_by_plan(ctx, agent: str, last) -> bool:
    """True when the agent (Smith: its chat seat) has an on-window or one-off plan and is not meant to be on now."""
    name = plans.ROOMS if agent == "Smith" else agent
    plan = plans.plan_for(ctx, name)
    if not plans.windowed(plan):
        return False
    exp = plans.expect(ctx, name, last)
    return exp is not None and not exp.expected_now


def _plain(text: str) -> str:
    """The wording without its numbers, so a figure that moves every minute is not 'a change'."""
    return re.sub(r"[-+]?\$?\d[\d,.]*%?", "#", " ".join(text.split())).lower()


def _desks(ctx, partners, cfg, limits) -> None:
    stale_s = _n(cfg, "desk_stale_s", 1800)
    warmup_s = _warmup_s(cfg)
    sharing = bool(limits) and limits.get("autonomy") != "off" and limits.get("share_data") is not False
    mem = ctx.mem("shared.desk")
    alive_mem = ctx.mem("shared.desk.alive")
    last_look = util.num(alive_mem.get("last_look"))
    if last_look is None or ctx.now - last_look > LOOK_GAP_S or last_look > ctx.now:
        alive_mem["since"] = {}         # the run of looks was broken (PC off or asleep): start counting again
    alive_mem["last_look"] = ctx.now
    for agent, path in _agent_files(partners, "desk_"):
        data = util.read_json(path)
        where = ctx.rel(path)
        alive, last = _desk_alive(ctx, agent)
        since = _alive_since(ctx, agent, alive, alive_mem)
        # Fix round 1 (S2): the warm-up only delays a NEW flag. A flag that is already open stays raised while the
        # agent is alive, even when the run of looks was just broken (PC asleep) or one look found it not alive.
        already = f"shared.desk.stale.{agent}" in (ctx.state.get("open") or {})
        warm = already or (since is not None and ctx.now - since >= warmup_s)
        when = util.num(data.get("time")) if util.is_dict(data) else None
        if when is None or when > ctx.now + 120:
            when = util.mtime(path)
        if when is None:
            continue
        age = ctx.now - when
        if sharing and age > stale_s and alive and warm and not _off_by_plan(ctx, agent, last):
            if agent == "Smith":
                advice = ("My chat seat (the 'Smith Rooms' program) is running, so it may be stuck. "
                          "Tell Claude if this stays.")
            else:
                advice = f"Open the {agent} app to see if it still answers, and tell Claude if this stays."
            ctx.flag(f"shared.desk.stale.{agent}", agent, "warning",
                     f"{agent} is alive but has stopped updating its shared notes",
                     f"{agent} normally refreshes the notes it shares with the other agents about every minute. The last refresh was "
                     f"{util.age_words(age)} ago, although its 'I am alive' signal is fresh. Its main work loop may be stuck. "
                     f"{advice}",
                     where, confirm=2, stale=True)
        if age > stale_s or not util.is_dict(data) or not util.is_dict(data.get("desk")):
            continue                    # old notes say nothing about right now
        desk = data["desk"]
        for field, doing in BLOCK_FIELDS:
            if field not in desk:
                continue
            raw = desk.get(field)
            text = " ".join(raw.split()) if isinstance(raw, str) else ""
            tag = f"{agent}.{field}"
            plain = _plain(text)
            had = mem.get(tag)
            if had == plain:
                continue
            mem[tag] = plain
            if text:
                ctx.event(f"shared.desk.blocked.{agent}.{field}.{util.sha(plain)}.{int(ctx.now)}", agent, "info",
                          f"{agent} says it {doing} right now",
                          f"Its shared notes give this reason: \"{util.quote_line(text, 180)}\". "
                          f"This is {agent}'s own safety rule at work, not a fault. Open the {agent} app if you want to know more.",
                          where)
            elif had:
                ctx.event(f"shared.desk.unblocked.{agent}.{field}.{int(ctx.now)}", agent, "info",
                          f"{agent} no longer says it {doing}",
                          "The reason it gave in its shared notes is gone, so it is back to normal.", where)


# ---------------------------------------------------------------- run

def run(ctx) -> None:
    cfg = ctx.cfg.get("shared", {}) if util.is_dict(ctx.cfg) else {}
    if not util.is_dict(cfg):
        cfg = {}
    folder = ctx.root / "fleet"
    if not folder.is_dir():
        return                          # no shared folder: nothing to watch, and nothing wrong
    partners = folder / "partners"
    steps = [("chat", lambda: _chat_budget(ctx, folder, cfg))]
    if partners.is_dir():
        box: dict = {}

        def settings_step():
            box["limits"] = _settings(ctx, partners)

        def changes_step():
            box["named"] = _change_list(ctx, partners)

        steps += [
            ("settings", settings_step),
            ("counters", lambda: _counters(ctx, partners, box.get("limits"))),
            ("changes", changes_step),
            ("overrides", lambda: _overrides(ctx, partners, box.get("named") or set())),
            ("desks", lambda: _desks(ctx, partners, cfg, box.get("limits"))),
        ]
    failed = []
    for name, step in steps:
        try:
            step()
        except Exception as exc:        # one odd file must not hide the other shared checks
            failed.append(f"{name} ({type(exc).__name__})")
    if failed:
        ctx.flag("shared.check", "Smith", "warning", "I could not check part of the fleet's shared folder",
                 f"Something in the shared files confused me: {', '.join(failed)}. The other checks still ran. Tell Claude.",
                 ctx.rel(folder), confirm=3)
