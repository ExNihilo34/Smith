"""Tests for the shared-folder check (C:\\AI Agent\\fleet). All fleet files here are made up."""

from __future__ import annotations

import json
import unittest

from smith import util
from smith.checks import shared
from tests.helpers import FleetCase

BUDGET = "fleet/chat_budget.json"
SETTINGS = "fleet/partners/settings.json"
CHANGES = "fleet/partners/changes.jsonl"
FAKE_CHANNEL = "123456789012345678"


class SharedCase(FleetCase):
    def setUp(self):
        super().setUp()
        # 1.1.2 waits 10 minutes after an agent comes alive before judging its desk. These older tests
        # are about the desk rules themselves, so the warm-up is switched off here (0); the warm-up has
        # its own tests in test_schedule_smith.py.
        self.cfg["shared"]["desk_warmup_s"] = 0
        self.today = util.local_day(self.now)
        self.budget(0.07, {"Meowth": 0.045, "Zapp": 0.025})
        self.settings()
        for agent in ("Zapp", "Meowth"):
            self.state_file(agent)
            self.desk(agent)
            self.health(agent)
        self.put("fleet/partners/overrides_Zapp.json", {"values": {"size_scale": 0.8}, "history": []})
        self.put(CHANGES, self.change_line("Zapp", {"size_scale": 0.8}, {"size_scale": 1.0}, self.now - 5 * 86400))
        # stale by design: must never be looked at
        self.put("fleet/allocation_state.json", {"agents": {"Zapp": {"capital_usd": 1.0, "ts": 1.0, "mode": "weird"}}, "revision": 2},
                 mtime=self.now - 30 * 86400)

    # ---- builders ----------------------------------------------------------
    def budget(self, spent, by=None, day=None, damaged=False):
        by = by or {}
        self.put(BUDGET, {"by_agent": {k: {"calls": 3, "usd": v} for k, v in by.items()}, "damaged": damaged,
                          "day": day or self.today, "peer_usd": spent, "revision": 1, "spent_usd": spent,
                          "updated": "2026-11-26T00:10:07"})

    def settings(self, **over):
        body = {"autonomy": "strategy", "talk": True, "share_data": True, "max_turns_per_day": 10,
                "min_minutes_between_turns": 5, "open_every_hours": 3, "max_changes_per_day": 4,
                "meeting_channel_id": FAKE_CHANNEL, "note": "autonomy: off | propose | strategy | limits"}
        body.update(over)
        self.put(SETTINGS, body)

    def state_file(self, agent, **over):
        body = {"day": self.today, "turns": 2, "changes": 1, "last_turn": self.now - 600, "seen": self.now - 700,
                "fails": 0, "retry_after": 0.0}
        body.update(over)
        self.put(f"fleet/partners/state_{agent}.json", body)

    def desk(self, agent, age=40.0, now=None, **desk):
        now = self.now if now is None else now
        body = {"what": "made up", "mode": "live", "buying_blocked_because": None, "not_trading_because": None}
        body.update(desk)
        self.put(f"fleet/partners/desk_{agent}.json", {"agent": agent, "time": now - age, "desk": body}, mtime=now - age)

    def health(self, agent, age=30.0, now=None):
        now = self.now if now is None else now
        stamp = util.iso(now - age)
        self.put(f"{agent}/health.json", {"ts": stamp, "timestamp": stamp, "version": "1.0.0", "pid": 1}, mtime=now - age)

    @staticmethod
    def change_line(agent, changes, before, when, why="made-up reason"):
        return json.dumps({"time": when, "agent": agent, "changes": changes, "before": before, "why": why}) + "\n"

    def run_s(self, now=None, first_run=False):
        return self.look(shared.run, now=now, first_run=first_run)

    def two_looks(self):
        """A first look to set baselines, returned so tests can check it was quiet."""
        first = self.run_s(first_run=True)
        self.assertEqual(self.keys(first), set())
        return first


class TestQuiet(SharedCase):
    def test_quiet_when_healthy(self):
        self.two_looks()
        self.assertEqual(self.keys(self.run_s(now=self.now + 120)), set())

    def test_no_shared_folder_no_noise(self):
        import shutil
        shutil.rmtree(self.root / "fleet")
        self.assertEqual(self.keys(self.run_s(first_run=True)), set())

    def test_no_partners_folder_no_noise(self):
        import shutil
        shutil.rmtree(self.root / "fleet" / "partners")
        self.assertEqual(self.keys(self.run_s(first_run=True)), set())

    def test_stale_allocation_file_is_ignored(self):
        self.put("fleet/allocation_state.json", "{ not json", mtime=self.now - 90 * 86400)
        self.two_looks()
        self.assertEqual(self.keys(self.run_s(now=self.now + 120)), set())

    def test_nothing_outside_home_is_touched(self):
        self.budget(1.9, {"Zapp": 1.9}, damaged=True)
        self.state_file("Zapp", turns=50, changes=9, fails=5)
        self.desk("Zapp", age=4000, buying_blocked_because="x")
        self.put("fleet/chat_budget.json.bad", "junk")
        before = self.snapshot_outside_home()
        self.run_s(first_run=True)
        self.append(CHANGES, self.change_line("Zapp", {"size_scale": 0.5}, {"size_scale": 0.8}, self.now))
        before = self.snapshot_outside_home()
        ctx = self.run_s(now=self.now + 120)
        self.assertTrue(self.keys(ctx))
        self.assertEqual(self.snapshot_outside_home(), before)


class TestChatBudget(SharedCase):
    def test_warning_names_top_spender(self):
        self.budget(1.2, {"Meowth": 0.9, "Zapp": 0.3})
        f = self.find(self.run_s(first_run=True), "shared.chat.spend")
        self.assertEqual(f.level, "warning")
        self.assertIn("$1.20", f.detail)
        self.assertIn("Meowth spent the most: $0.90", f.detail)
        self.assertIn("$2.00", f.detail)

    def test_critical_near_cap(self):
        self.budget(1.85, {"Zapp": 1.85})
        self.assertEqual(self.find(self.run_s(), "shared.chat.spend").level, "critical")

    def test_thresholds_come_from_config(self):
        self.cfg["shared"]["chat_day_warn_usd"] = 0.05
        self.assertEqual(self.find(self.run_s(), "shared.chat.spend").level, "warning")

    def test_yesterdays_file_is_not_todays_spend(self):
        self.budget(1.95, {"Zapp": 1.95}, day="2026-11-25", damaged=True)
        self.assertEqual(self.keys(self.run_s()), set())

    def test_owner_lowered_cap_is_quoted(self):
        self.put("fleet/chat_budget_settings.json", {"daily_cap_usd": 1.0})
        self.budget(1.0, {"Zapp": 1.0})
        f = self.find(self.run_s(), "shared.chat.spend")
        self.assertIn("cap is $1.00", f.detail)
        self.assertIn("used up", f.title)

    def test_jump_between_two_looks(self):
        self.two_looks()
        self.budget(0.75, {"Meowth": 0.05, "Zapp": 0.70})
        ctx = self.run_s(now=self.now + 120)
        jumps = [f for f in ctx.findings if f.key.startswith("shared.chat.jump.")]
        self.assertEqual(len(jumps), 1)
        self.assertEqual((jumps[0].kind, jumps[0].level), ("event", "warning"))
        self.assertIn("$0.68", jumps[0].detail)
        self.assertIn("Zapp", jumps[0].detail)
        # same file on the next look: no second jump
        again = self.run_s(now=self.now + 240)
        self.assertFalse([f for f in again.findings if f.key.startswith("shared.chat.jump.")])

    def test_small_rise_is_not_a_jump(self):
        self.two_looks()
        self.budget(0.30, {"Zapp": 0.30})
        self.assertEqual(self.keys(self.run_s(now=self.now + 120)), set())

    def test_rise_over_a_long_gap_is_not_a_jump(self):
        self.two_looks()
        self.budget(0.80, {"Zapp": 0.80})
        self.assertEqual(self.keys(self.run_s(now=self.now + 4 * 3600)), set())

    def test_damaged_flag(self):
        self.budget(2.0, {}, damaged=True)
        ctx = self.run_s()
        f = self.find(ctx, "shared.chat.damaged")
        self.assertEqual((f.level, f.confirm), ("warning", 2))

    def test_bad_file_from_today(self):
        self.put("fleet/chat_budget.json.bad", "junk", mtime=self.now - 600)
        self.assertIn("shared.chat.damaged", self.keys(self.run_s()))

    def test_old_bad_file_is_history(self):
        self.put("fleet/chat_budget.json.bad", "junk", mtime=self.now - 5 * 86400)
        self.assertEqual(self.keys(self.run_s(first_run=True)), set())

    def test_unreadable_budget_needs_three_looks(self):
        self.put(BUDGET, "{ half written")
        f = self.find(self.run_s(), "shared.chat.unreadable")
        self.assertEqual(f.confirm, 3)

    def test_garbage_shapes(self):
        for junk in ([1, 2], {"day": self.today, "spent_usd": "lots", "by_agent": [1]},
                     {"day": self.today, "spent_usd": float("nan")}, {"day": 5, "spent_usd": -4, "by_agent": {"Zapp": 3}},
                     {"day": self.today, "spent_usd": 1.5, "by_agent": {"Zapp": {"usd": None}, "": {"usd": 3}, "a b": {"usd": 9}}}):
            self.put(BUDGET, junk if not isinstance(junk, dict) else json.dumps(junk).replace("NaN", "null"))
            self.run_s()
        self.put(BUDGET, b"\xff\xfe\x00garbage")
        self.run_s()
        self.put(BUDGET, "")
        self.run_s()


class TestSettings(SharedCase):
    def events(self, ctx):
        return [f for f in ctx.findings if f.key.startswith("shared.settings.changed.")]

    def test_autonomy_raised_is_a_warning(self):
        self.two_looks()
        self.settings(autonomy="limits")
        ev = self.events(self.run_s(now=self.now + 120))
        self.assertEqual(len(ev), 1)
        self.assertEqual((ev[0].kind, ev[0].level), ("event", "warning"))
        self.assertIn("strategy", ev[0].detail)
        self.assertIn("limits", ev[0].detail)
        self.assertFalse(self.events(self.run_s(now=self.now + 240)))

    def test_limit_raised_is_a_warning(self):
        self.two_looks()
        self.settings(max_changes_per_day=12, max_turns_per_day=40)
        ev = self.events(self.run_s(now=self.now + 120))
        self.assertEqual(ev[0].level, "warning")
        self.assertIn("max_changes_per_day went from 4 to 12", ev[0].detail)
        self.assertIn("max_turns_per_day went from 10 to 40", ev[0].detail.lower())

    def test_lowered_is_info(self):
        self.two_looks()
        self.settings(autonomy="off", max_turns_per_day=5)
        ev = self.events(self.run_s(now=self.now + 120))
        self.assertEqual(ev[0].level, "info")

    def test_mixed_change_with_one_raise_is_a_warning(self):
        self.two_looks()
        self.settings(autonomy="propose", max_changes_per_day=5)
        self.assertEqual(self.events(self.run_s(now=self.now + 120))[0].level, "warning")

    def test_unknown_autonomy_counts_as_off(self):
        self.two_looks()
        self.settings(autonomy="everything")
        ev = self.events(self.run_s(now=self.now + 120))
        self.assertEqual(ev[0].level, "info")
        self.assertNotIn("everything", ev[0].detail)

    def test_other_keys_do_not_matter_and_channel_id_never_shown(self):
        self.two_looks()
        self.settings(meeting_channel_id="987654321098765432", open_every_hours=1, autonomy="limits")
        ctx = self.run_s(now=self.now + 120)
        for f in ctx.findings:
            for text in (f.title, f.detail, f.where, f.key):
                self.assertNotIn("987654321098765432", text)
                self.assertNotIn(FAKE_CHANNEL, text)
        self.settings(meeting_channel_id="", open_every_hours=2, autonomy="limits")
        self.assertFalse(self.events(self.run_s(now=self.now + 240)))

    def test_first_look_is_quiet(self):
        self.settings(autonomy="limits", max_changes_per_day=50)
        self.assertFalse(self.events(self.run_s(first_run=True)))

    def test_unreadable_settings(self):
        self.put(SETTINGS, "[1, 2")
        ctx = self.run_s()
        self.assertEqual(self.find(ctx, "shared.settings.unreadable").confirm, 3)
        self.put(SETTINGS, [1, 2])
        self.assertIn("shared.settings.unreadable", self.keys(self.run_s()))


class TestCounters(SharedCase):
    def test_turns_at_the_limit_is_info(self):
        self.state_file("Zapp", turns=10)
        f = self.find(self.run_s(), "shared.partner.turns.Zapp")
        self.assertEqual((f.level, f.agent), ("info", "Zapp"))

    def test_turns_above_the_limit_is_warning(self):
        self.state_file("Meowth", turns=14)
        f = self.find(self.run_s(), "shared.partner.turns.Meowth")
        self.assertEqual(f.level, "warning")
        self.assertIn("14", f.detail)
        self.assertIn("10", f.detail)

    def test_yesterdays_counters_do_not_count(self):
        self.state_file("Zapp", day="2026-11-25", turns=99, changes=99)
        self.assertEqual(self.keys(self.run_s()), set())

    def test_changes_at_and_above_limit(self):
        self.state_file("Zapp", changes=4)
        self.assertEqual(self.find(self.run_s(), "shared.partner.changes.Zapp").level, "info")
        self.state_file("Zapp", changes=6)
        self.assertEqual(self.find(self.run_s(), "shared.partner.changes.Zapp").level, "warning")

    def test_limits_follow_settings(self):
        self.settings(max_turns_per_day=2, max_changes_per_day=1)
        ctx = self.run_s()
        self.assertEqual(self.find(ctx, "shared.partner.turns.Zapp").level, "info")
        self.assertEqual(self.find(ctx, "shared.partner.changes.Zapp").level, "info")

    def test_zero_limit_and_zero_count_is_quiet(self):
        self.settings(max_turns_per_day=0, max_changes_per_day=0)
        for agent in ("Zapp", "Meowth"):
            self.state_file(agent, turns=0, changes=0)
        self.assertEqual(self.keys(self.run_s()), set())

    def test_change_lines_today_above_limit(self):
        for i in range(6):
            self.append(CHANGES, self.change_line("Meowth", {"top_n": 1 + i % 5}, {"top_n": 5}, self.now - 60 * i))
        self.append(CHANGES, json.dumps({"time": self.now, "agent": "Meowth", "undo": "last", "now": {}}) + "\n")
        f = self.find(self.run_s(first_run=True), "shared.partner.changes.Meowth")
        self.assertEqual(f.level, "warning")
        self.assertIn("6 changes", f.detail)

    def test_fails_flag_while_still_trying(self):
        self.state_file("Zapp", fails=3, last_turn=self.now - 1800)
        f = self.find(self.run_s(), "shared.partner.fails.Zapp")
        self.assertEqual((f.level, f.confirm), ("warning", 2))
        self.state_file("Zapp", fails=5, last_turn=self.now)
        f = self.find(self.run_s(now=self.now + 120), "shared.partner.fails.Zapp")
        self.assertIn("5 unusable", f.detail)
        self.assertIn("it was 3", f.detail)
        self.state_file("Zapp", fails=0)
        self.assertEqual(self.keys(self.run_s(now=self.now + 240)), set())

    def test_old_fail_count_is_not_news(self):
        self.state_file("Zapp", fails=7, last_turn=self.now - 3 * 86400)
        self.assertEqual(self.keys(self.run_s()), set())

    def test_two_fails_is_quiet(self):
        self.state_file("Zapp", fails=2)
        self.assertEqual(self.keys(self.run_s()), set())

    def test_garbage_state_files(self):
        self.put("fleet/partners/state_Zapp.json", "{")
        self.put("fleet/partners/state_Meowth.json", {"day": self.today, "turns": "many", "changes": [], "fails": {}, "last_turn": "x"})
        self.put("fleet/partners/state_..json", "{}")
        self.put("fleet/partners/state_bad name!.json", {"day": self.today, "turns": 500})
        self.put(CHANGES, "not json\n[1]\n{\"time\": \"x\", \"agent\": 5, \"changes\": {}}\n\x00\xff\n")
        self.assertEqual(self.keys(self.run_s()), set())


class TestChangeList(SharedCase):
    def events(self, ctx):
        return [f for f in ctx.findings if f.key.startswith("shared.changes.")]

    def test_history_is_not_replayed(self):
        self.assertFalse(self.events(self.run_s(first_run=True)))
        self.assertFalse(self.events(self.run_s(now=self.now + 120)))

    def test_one_event_per_look(self):
        self.two_looks()
        self.append(CHANGES, self.change_line("Zapp", {"repeat_mode": 3}, {"repeat_mode": 2}, self.now + 60,
                                              why="Order 123456789012345 on account 5QX12345 looked bad"))
        self.append(CHANGES, self.change_line("Meowth", {"top_n": 5}, {"top_n": 8}, self.now + 61))
        ctx = self.run_s(now=self.now + 120)
        ev = self.events(ctx)
        self.assertEqual(len(ev), 1)
        self.assertEqual((ev[0].kind, ev[0].level), ("event", "info"))
        self.assertEqual(ev[0].title, "The partner agents changed 2 settings")
        self.assertIn("Zapp: repeat_mode 2 -> 3", ev[0].detail)
        self.assertIn("Meowth: top_n 8 -> 5", ev[0].detail)
        self.assertNotIn("123456789012345", ev[0].detail)
        self.assertNotIn("5QX12345", ev[0].detail)
        self.assertFalse(self.events(self.run_s(now=self.now + 240)))

    def test_single_change_and_undo_wording(self):
        self.two_looks()
        self.append(CHANGES, json.dumps({"time": self.now, "agent": "Zapp", "undo": "last", "now": {}}) + "\n")
        ev = self.events(self.run_s(now=self.now + 120))
        self.assertEqual(ev[0].title, "The partner agents changed 1 setting")
        self.assertIn("Zapp undid its last change", ev[0].detail)

    def test_junk_lines_make_no_event(self):
        self.two_looks()
        self.append(CHANGES, "garbage\n[]\n{\"agent\": \"Zapp\"}\n")
        self.assertFalse(self.events(self.run_s(now=self.now + 120)))

    def test_odd_knob_names_and_values_are_not_echoed(self):
        self.two_looks()
        self.append(CHANGES, self.change_line("Zapp", {"token=abcdef123456": 1, "size_scale": "9" * 30}, {}, self.now))
        ev = self.events(self.run_s(now=self.now + 120))
        self.assertEqual(len(ev), 1)
        self.assertNotIn("abcdef123456", ev[0].detail)
        self.assertNotIn("9" * 30, ev[0].detail)


class TestOverrides(SharedCase):
    def events(self, ctx):
        return [f for f in ctx.findings if f.key.startswith("shared.overrides.")]

    def test_change_without_a_change_line(self):
        self.two_looks()
        self.put("fleet/partners/overrides_Zapp.json", {"values": {"size_scale": 0.5, "repeat_mode": 3}, "history": []})
        ev = self.events(self.run_s(now=self.now + 120))
        self.assertEqual(len(ev), 1)
        self.assertEqual((ev[0].kind, ev[0].level, ev[0].agent), ("event", "info", "Zapp"))
        self.assertIn("size_scale 0.8 -> 0.5", ev[0].detail)
        self.assertIn("repeat_mode set to 3", ev[0].detail)
        self.assertFalse(self.events(self.run_s(now=self.now + 240)))

    def test_change_already_told_by_change_list_is_not_repeated(self):
        self.two_looks()
        self.put("fleet/partners/overrides_Zapp.json", {"values": {"size_scale": 0.5}, "history": []})
        self.append(CHANGES, self.change_line("Zapp", {"size_scale": 0.5}, {"size_scale": 0.8}, self.now))
        ctx = self.run_s(now=self.now + 120)
        self.assertFalse(self.events(ctx))
        self.assertTrue([f for f in ctx.findings if f.key.startswith("shared.changes.")])

    def test_new_overrides_file_after_first_look(self):
        self.two_looks()
        self.put("fleet/partners/overrides_Morpheus.json", {"values": {"delta": 0.2}, "history": []})
        ev = self.events(self.run_s(now=self.now + 120))
        self.assertEqual(ev[0].agent, "Morpheus")

    def test_garbage_overrides(self):
        self.put("fleet/partners/overrides_Zapp.json", {"values": [1, 2]})
        self.put("fleet/partners/overrides_Meowth.json", "{{{")
        self.assertEqual(self.keys(self.run_s()), set())


class TestDesks(SharedCase):
    def test_stale_desk_with_fresh_heartbeat(self):
        self.desk("Zapp", age=2400)
        f = self.find(self.run_s(), "shared.desk.stale.Zapp")
        self.assertEqual((f.level, f.confirm, f.stale, f.agent), ("warning", 2, True, "Zapp"))
        self.assertIn("40 minutes", f.detail)

    def test_stale_desk_uses_heartbeat_check_result(self):
        self.desk("Zapp", age=2400)
        ctx = self.ctx()
        ctx.agents["Zapp"] = {"state": "ok", "version": "1", "age_s": 20, "words": "running"}
        shared.run(ctx)
        self.assertIn("shared.desk.stale.Zapp", self.keys(ctx))
        ctx = self.ctx()
        ctx.agents["Zapp"] = {"state": "quiet", "version": "1", "age_s": 2000, "words": "quiet"}
        shared.run(ctx)
        self.assertNotIn("shared.desk.stale.Zapp", self.keys(ctx))

    def test_stale_desk_but_agent_down_is_heartbeats_business(self):
        self.desk("Zapp", age=2400)
        self.health("Zapp", age=2400)
        self.assertEqual(self.keys(self.run_s()), set())

    def test_stale_desk_is_expected_when_sharing_is_off(self):
        self.desk("Zapp", age=5000)
        self.settings(autonomy="off")
        self.assertEqual(self.keys(self.run_s()), set())
        self.settings(share_data=False)
        keys = {k for k in self.keys(self.run_s()) if not k.startswith("shared.settings.changed.")}
        self.assertEqual(keys, set())

    def test_desk_time_missing_falls_back_to_file_time(self):
        self.put("fleet/partners/desk_Zapp.json", {"agent": "Zapp", "desk": {}}, mtime=self.now - 3000)
        self.assertIn("shared.desk.stale.Zapp", self.keys(self.run_s()))

    def test_blocked_text_appears_changes_and_goes(self):
        self.two_looks()
        self.desk("Zapp", now=self.now + 120,
                  buying_blocked_because="daily loss limit reached: lost $151.20 on account 5QX12345, order 998877665544332211")
        ctx = self.run_s(now=self.now + 120)
        ev = [f for f in ctx.findings if f.key.startswith("shared.desk.blocked.Zapp.")]
        self.assertEqual(len(ev), 1)
        self.assertEqual((ev[0].kind, ev[0].level), ("event", "info"))
        self.assertIn("daily loss limit reached", ev[0].detail)
        self.assertNotIn("5QX12345", ev[0].detail)
        self.assertNotIn("998877665544332211", ev[0].detail)
        # only the number moves: not a new happening
        self.desk("Zapp", now=self.now + 240, buying_blocked_because="daily loss limit reached: lost $163.75 on account 5QX12345, order 1")
        self.assertEqual(self.keys(self.run_s(now=self.now + 240)), set())
        # wording changes: told again
        self.desk("Zapp", now=self.now + 360, buying_blocked_because="you pressed stop")
        self.assertTrue(self.keys(self.run_s(now=self.now + 360)))
        # reason goes away
        self.desk("Zapp", now=self.now + 480)
        ctx = self.run_s(now=self.now + 480)
        self.assertTrue([f for f in ctx.findings if f.key.startswith("shared.desk.unblocked.Zapp.")])
        self.desk("Zapp", now=self.now + 600)
        self.assertEqual(self.keys(self.run_s(now=self.now + 600)), set())

    def test_meowth_not_trading_text(self):
        self.two_looks()
        self.desk("Meowth", now=self.now + 120, not_trading_because="paused by the owner")
        ctx = self.run_s(now=self.now + 120)
        ev = [f for f in ctx.findings if f.key.startswith("shared.desk.blocked.Meowth.not_trading_because.")]
        self.assertEqual(ev[0].title, "Meowth says it is not trading right now")

    def test_garbage_desks(self):
        self.put("fleet/partners/desk_Zapp.json", "{", mtime=self.now - 30)
        self.put("fleet/partners/desk_Meowth.json", {"agent": "Meowth", "time": "soon", "desk": [1]}, mtime=self.now - 30)
        self.put("fleet/partners/desk_Key.json", {"agent": "Key", "time": self.now + 9e9, "desk": {"buying_blocked_because": 7}}, mtime=self.now - 30)
        self.assertEqual(self.keys(self.run_s()), set())


class TestWording(SharedCase):
    def test_no_dashes_or_raw_ids(self):
        self.budget(1.9, {"Zapp": 1.9}, damaged=True)
        self.state_file("Zapp", turns=50, changes=9, fails=5)
        self.desk("Meowth", age=4000)
        self.run_s(first_run=True)
        self.settings(autonomy="limits", max_turns_per_day=99)
        self.budget(2.6, {"Zapp": 2.6}, damaged=True)
        ctx = self.run_s(now=self.now + 120)
        self.assertGreaterEqual(len(ctx.findings), 6)
        for f in ctx.findings:
            self.assertIn(f.level, ("critical", "warning", "info"))
            for text in (f.title, f.detail):
                self.assertNotIn("\u2014", text)
                self.assertNotIn(FAKE_CHANNEL, text)
            self.assertNotIn(".json", f.title)
            self.assertTrue(f.where.startswith("C:\\AI Agent\\fleet"))


if __name__ == "__main__":
    unittest.main()
