"""Tests for the Meowth (real-money stocks and funds) check. Every fleet file here is made up."""

from __future__ import annotations

import json
import os
import sqlite3
import unittest
from unittest import mock

from smith import util
from smith.checks import meowth
from tests.helpers import FleetCase

H = "Meowth/"
LOG = H + "logs/meowth.log"
LEDGER = H + "data/ledger_live.db"
APPROVALS = H + "data/approvals_live.db"
REF_A = "11111111-2222-5333-8444-555555555555"
REF_B = "aaaaaaaa-bbbb-5ccc-8ddd-eeeeeeeeeeee"
HEX32 = "0123456789abcdef0123456789abcdef"

CONFIG = """# made-up settings
mode = "{mode}"
max_order_usd = {cap}
max_orders_per_day = {per_day}
approval_threshold_usd = {ask}
allowlist = ["SPY", "QQQ"]
"""

SCHEMA = """
CREATE TABLE entries (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, kind TEXT NOT NULL, external_id TEXT NOT NULL,
  dry_run INTEGER NOT NULL DEFAULT 0, symbol TEXT, side TEXT, quantity TEXT, price_micro INTEGER, amount_micro INTEGER NOT NULL,
  fee_micro INTEGER NOT NULL DEFAULT 0, realized_micro INTEGER NOT NULL DEFAULT 0);
CREATE TABLE activity (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, kind TEXT NOT NULL, message TEXT NOT NULL, data TEXT NOT NULL);
CREATE TABLE snapshots (day TEXT PRIMARY KEY, ts TEXT NOT NULL, equity_micro INTEGER NOT NULL, income_micro INTEGER NOT NULL, benchmark_micro INTEGER NOT NULL);
CREATE TABLE order_events (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, ref_id TEXT NOT NULL, status TEXT NOT NULL, data TEXT NOT NULL);
"""
APPROVALS_SCHEMA = """
CREATE TABLE approvals (id TEXT PRIMARY KEY, created_at TEXT NOT NULL, order_json TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
  decided_at TEXT, decided_by TEXT, consumed INTEGER NOT NULL DEFAULT 0, consumed_at TEXT);
"""


class MeowthCase(FleetCase):
    def setUp(self):
        super().setUp()
        self.put(H + "CURRENT", "Meowth_v1.9.2")
        self.put(H + "LIVE_OK", "")
        self.config()
        self.health(20)
        self.put(H + "data/doctor_ok.json", {"at": util.iso(self.now - 30000), "passed": True, "version": "1.9.2"})
        self.quotes(40)
        self.put(H + "data/chat_usage.json", {"calls": 6, "damaged_month": None, "day": "2026-11-26", "month": "2026-11", "spent_usd": 0.58})
        self.put(LOG, "2026-11-25 17:43:25,952 INFO meowth.runner: Meowth 1.9.2 starting for C:\\AI Agent\\Meowth\n")
        self.db().close()                               # empty books, as on a fresh install

    # ---- building blocks ----
    def config(self, mode="live", cap=250.0, per_day=30, ask=250.01):
        self.put(H + "config.toml", CONFIG.format(mode=mode, cap=cap, per_day=per_day, ask=ask))

    def health(self, age_s, now=None, version="1.9.2"):
        ts = (self.now if now is None else now) - age_s
        stamp = util.iso(ts)
        self.put(H + "health.json", {"ts": stamp, "timestamp": stamp, "version": version, "pid": 4242}, mtime=ts)

    def quotes(self, age_s, now=None):
        ts = (self.now if now is None else now) - age_s
        self.put(H + "data/quotes.json", {"prices": {"SPY": 716.75, "QQQ": 633.95}, "ts": util.iso(ts)}, mtime=ts)

    def db(self, rel=LEDGER, schema=SCHEMA):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        new = not path.exists()
        conn = sqlite3.connect(path)
        if new:
            conn.executescript(schema)
        return conn

    def order(self, ref, status, age_s=5.0, now=None, **data):
        body = {"kind": "rebalance", "live": True, "side": "buy", "symbol": "SPY", "notional_usd": 31.25,
                "order_id": "9f8e7d6c-1111-4222-8333-444444444444", "client_ref": ref}
        body.update(data)
        with self.db() as conn:
            conn.execute("INSERT INTO order_events (ts, ref_id, status, data) VALUES (?, ?, ?, ?)",
                         (util.iso((self.now if now is None else now) - age_s), ref, status, json.dumps(body)))
        conn.close()

    def activity(self, kind, message, data=None, age_s=5.0):
        with self.db() as conn:
            conn.execute("INSERT INTO activity (ts, kind, message, data) VALUES (?, ?, ?, ?)",
                         (util.iso(self.now - age_s), kind, message, json.dumps(data or {})))
        conn.close()

    def snapshot(self, day, ts, equity):
        with self.db() as conn:
            conn.execute("INSERT INTO snapshots VALUES (?, ?, ?, 0, 0)", (day, ts, int(round(equity * 1e6))))
        conn.close()

    def entry(self, ts, kind, amount, ext):
        with self.db() as conn:
            conn.execute("INSERT INTO entries (ts, kind, external_id, amount_micro) VALUES (?, ?, ?, ?)",
                         (ts, kind, ext, int(round(amount * 1e6))))
        conn.close()

    def approval(self, age_s, status="pending", consumed=0, row_id=HEX32, symbol="DBC"):
        order = {"mode": "live", "notional_usd": 300.0, "ref_id": REF_A, "side": "buy", "symbol": symbol}
        with self.db(APPROVALS, APPROVALS_SCHEMA) as conn:
            conn.execute("INSERT INTO approvals (id, created_at, order_json, status, consumed) VALUES (?, ?, ?, ?, ?)",
                         (row_id, util.iso(self.now - age_s), json.dumps(order), status, consumed))
        conn.close()

    def run_m(self, now=None, first_run=False, agent=None):
        ctx = self.ctx(now, first_run)
        if agent is not None:
            ctx.agents["Meowth"] = agent
        meowth.run(ctx)
        return ctx

    def texts(self, ctx) -> str:
        return " ".join(f"{f.title} {f.detail} {f.where}" for f in ctx.findings)

    def tmp_files(self):
        tmp = self.home / "data" / "tmp"
        return sorted(p.name for p in tmp.iterdir()) if tmp.exists() else []


class TestQuiet(MeowthCase):
    def test_quiet_when_healthy_and_words_improve(self):
        self.order(REF_A, "sending", 90000)
        self.order(REF_A, "filled", 89990)
        self.activity("start", "Meowth 1.9.2 started in live mode")
        self.approval(90000, status="approved", consumed=1)
        self.assertEqual(self.keys(self.run_m(first_run=True)), set())
        ctx = self.run_m(now=self.now + 120, agent={"state": "ok", "version": "1.9.2", "age_s": 20, "words": "running"})
        self.assertEqual(self.keys(ctx), set())
        self.assertEqual(ctx.agents["Meowth"]["words"], "running, real-money trading on, no orders today")
        self.assertEqual(self.tmp_files(), [])       # the database copies are deleted again

    def test_no_folder_no_noise(self):
        import shutil
        shutil.rmtree(self.root / "Meowth")
        ctx = self.run_m()
        self.assertEqual(self.keys(ctx), set())
        self.assertNotIn("Meowth", ctx.agents)

    def test_garbage_everywhere_never_raises(self):
        for rel in ("config.toml", "data/doctor_ok.json", "data/quotes.json", "data/chat_usage.json",
                    "data/ledger_live.db", "data/approvals_live.db", "logs/meowth.log", "logs/watchdog.log", "NEEDS_ATTENTION"):
            self.put(H + rel, b"\x00\xff[[[ not a real file {{{\n\x00")
        for i in range(4):
            ctx = self.run_m(now=self.now + 120 * i, first_run=(i == 0))
            self.assertFalse(any(f.agent == "Smith" for f in ctx.findings), self.keys(ctx))
        for rel, body in (("data/doctor_ok.json", [1, 2]), ("data/quotes.json", "x"), ("data/chat_usage.json", [None])):
            self.put(H + rel, json.dumps(body))
        ctx = self.run_m(now=self.now + 600)
        self.assertFalse(any(f.agent == "Smith" for f in ctx.findings), self.keys(ctx))

    def test_wrong_types_in_rows_never_raise(self):
        with self.db() as conn:
            conn.execute("INSERT INTO order_events (ts, ref_id, status, data) VALUES ('x', 'r', 'sending', '[1]')")
        conn.close()
        self.run_m(first_run=True)
        with self.db() as conn:
            conn.execute("INSERT INTO order_events (ts, ref_id, status, data) VALUES (5, 7, 'uncertain', 'not json')")
            conn.execute("INSERT INTO order_events (ts, ref_id, status, data) VALUES (?, 'q', 'sending', ?)",
                         (util.iso(self.now), json.dumps({"notional_usd": "lots", "side": 3, "symbol": ["x"]})))
            conn.execute("INSERT INTO activity (ts, kind, message, data) VALUES ('?', 'error', 'x', 'null')")
            conn.execute("INSERT INTO snapshots VALUES ('2026-11-25', 'nope', 'abc', 0, 0)")
            conn.execute("INSERT INTO snapshots VALUES ('2026-11-26', 'nope', 12, 0, 0)")
        conn.close()
        ctx = self.run_m(now=self.now + 120)
        self.assertFalse(any(f.agent == "Smith" for f in ctx.findings), self.texts(ctx))

    def test_nothing_outside_the_smith_home_is_touched(self):
        self.order(REF_A, "uncertain", 4000)
        self.approval(4000)
        self.put(H + "NEEDS_ATTENTION", "SPY: books differ\n")
        self.put(H + "logs/watchdog.log", "2026-11-26T09:00:00  looks stuck\n")
        before = self.snapshot_outside_home()
        for i in range(3):
            self.run_m(now=self.now + 120 * i, first_run=(i == 0))
        self.assertEqual(self.snapshot_outside_home(), before)


class TestMarkers(MeowthCase):
    def test_needs_attention_warns_then_goes_critical_and_is_redacted(self):
        self.put(H + "NEEDS_ATTENTION", f"ACHP: Meowth's ledger has 0.0000 shares, Robinhood reports 6.0000 ref {REF_A} {HEX32}\nBAI: more\n",
                 mtime=self.now - 60)
        ctx = self.run_m()
        f = self.find(ctx, "meowth.needs_attention")
        self.assertEqual(f.level, "warning")
        self.assertIn("ACHP", f.detail)
        self.assertIn("1 more line", f.detail)
        self.assertNotIn(REF_A, f.detail)
        self.assertNotIn(HEX32, f.detail)
        ctx = self.run_m(now=self.now + 3000)
        self.assertEqual(self.find(ctx, "meowth.needs_attention").level, "warning")
        ctx = self.run_m(now=self.now + 3700)
        self.assertEqual(self.find(ctx, "meowth.needs_attention").level, "critical")
        os.remove(self.root / "Meowth" / "NEEDS_ATTENTION")
        self.assertNotIn("meowth.needs_attention", self.keys(self.run_m(now=self.now + 3820)))
        # a new one starts its own clock
        self.put(H + "NEEDS_ATTENTION", "SPY: differs\n", mtime=self.now + 3900)
        self.assertEqual(self.find(self.run_m(now=self.now + 3940), "meowth.needs_attention").level, "warning")

    def test_needs_attention_timed_from_memory_when_file_is_rewritten(self):
        self.put(H + "NEEDS_ATTENTION", "SPY: differs\n", mtime=self.now)
        self.run_m()
        self.put(H + "NEEDS_ATTENTION", "SPY: differs\nQQQ: differs\n", mtime=self.now + 3690)
        self.assertEqual(self.find(self.run_m(now=self.now + 3700), "meowth.needs_attention").level, "critical")

    def test_halt_is_critical_and_stop_is_info(self):
        self.put(H + "HALT", "")
        self.put(H + "STOP", "")
        ctx = self.run_m(first_run=True)
        self.assertEqual(self.find(ctx, "meowth.halt").level, "critical")
        self.assertEqual(self.find(ctx, "meowth.stop").level, "info")

    def test_polite_stop_notes_are_info_and_not_repeated_after_heartbeat(self):
        self.put(H + "SHUTDOWN", "")
        self.put(H + "data/stopped_on_purpose", "")
        ctx = self.run_m()
        self.assertEqual(self.find(ctx, "meowth.shutdown").level, "info")
        self.assertEqual(self.find(ctx, "meowth.stopped_on_purpose").level, "info")
        ctx = self.run_m(agent={"state": "stopped", "version": "1.9.2", "age_s": 5000, "words": "stopped on purpose"})
        self.assertEqual(self.keys(ctx), set())
        self.assertEqual(ctx.agents["Meowth"]["words"], "stopped on purpose")

    def test_live_switch_off_and_on_are_info_events_after_two_looks(self):
        self.run_m(first_run=True)
        os.remove(self.root / "Meowth" / "LIVE_OK")
        self.assertEqual(self.keys(self.run_m(now=self.now + 120)), set())
        ctx = self.run_m(now=self.now + 240)
        off = [f for f in ctx.findings if f.key.startswith("meowth.live_ok.off.")]
        self.assertEqual(len(off), 1)
        self.assertEqual((off[0].kind, off[0].level), ("event", "info"))
        self.assertIn("turned off", off[0].title)
        self.assertEqual(self.keys(self.run_m(now=self.now + 360)), set())
        self.put(H + "LIVE_OK", "")
        self.run_m(now=self.now + 480)
        ctx = self.run_m(now=self.now + 600)
        on = [f for f in ctx.findings if f.key.startswith("meowth.live_ok.on.")]
        self.assertEqual(len(on), 1)
        self.assertIn("turned on", on[0].title)
        self.assertTrue((self.root / "Meowth" / "LIVE_OK").exists())

    def test_live_switch_blip_is_ignored_and_switch_is_never_created(self):
        os.remove(self.root / "Meowth" / "LIVE_OK")
        self.run_m(first_run=True)
        self.put(H + "LIVE_OK", "")
        self.run_m(now=self.now + 120)
        os.remove(self.root / "Meowth" / "LIVE_OK")
        for i in (2, 3, 4):
            self.assertEqual(self.keys(self.run_m(now=self.now + 120 * i)), set())
        self.assertFalse((self.root / "Meowth" / "LIVE_OK").exists())


class TestSettings(MeowthCase):
    def events(self, ctx):
        return [f for f in ctx.findings if f.key.startswith("meowth.config.")]

    def test_first_sight_is_silent_and_same_values_stay_silent(self):
        self.assertEqual(self.keys(self.run_m(first_run=True)), set())
        self.put(H + "config.toml", (self.root / "Meowth" / "config.toml").read_text() + "\n# a comment\n")
        self.assertEqual(self.keys(self.run_m(now=self.now + 120)), set())

    def test_raised_limit_is_a_warning_with_old_and_new_numbers(self):
        self.run_m(first_run=True)
        self.config(cap=900.0, per_day=10)
        ev = self.events(self.run_m(now=self.now + 120))
        self.assertEqual(len(ev), 1)
        self.assertEqual((ev[0].kind, ev[0].level), ("event", "warning"))
        self.assertIn("$250.00 to $900.00", ev[0].detail)
        self.assertIn("30 to 10", ev[0].detail)
        self.assertEqual(self.events(self.run_m(now=self.now + 240)), [])

    def test_lowered_limit_is_info(self):
        self.run_m(first_run=True)
        self.config(cap=100.0)
        ev = self.events(self.run_m(now=self.now + 120))
        self.assertEqual([e.level for e in ev], ["info"])
        self.assertIn("$250.00 to $100.00", ev[0].detail)

    def test_mode_to_live_is_warning_and_to_practice_is_info(self):
        self.config(mode="practice")
        self.run_m(first_run=True)
        self.config(mode="live")
        ev = self.events(self.run_m(now=self.now + 120))
        self.assertEqual([e.level for e in ev], ["warning"])
        self.assertIn("practice to live", ev[0].detail)
        self.config(mode="practice")
        ev = self.events(self.run_m(now=self.now + 240))
        self.assertEqual([e.level for e in ev], ["info"])

    def test_raised_approval_threshold_and_removed_limit_are_warnings(self):
        self.run_m(first_run=True)
        self.config(ask=5000.0)
        self.assertEqual([e.level for e in self.events(self.run_m(now=self.now + 120))], ["warning"])
        self.put(H + "config.toml", 'mode = "live"\nmax_orders_per_day = 30\napproval_threshold_usd = 5000.0\n')
        ev = self.events(self.run_m(now=self.now + 240))
        self.assertEqual([e.level for e in ev], ["warning"])
        self.assertIn("not set", ev[0].detail)

    def test_half_written_file_is_not_a_change_and_flags_only_with_confirm_3(self):
        self.run_m(first_run=True)
        self.put(H + "config.toml", 'mode = "live\nmax_order_usd = ')
        ctx = self.run_m(now=self.now + 120)
        self.assertEqual(self.events(ctx), [])
        self.assertEqual(self.find(ctx, "meowth.config_unreadable").confirm, 3)
        self.config()
        self.assertEqual(self.keys(self.run_m(now=self.now + 240)), set())


class TestDoctorQuotesChat(MeowthCase):
    def test_doctor_not_passed(self):
        self.put(H + "data/doctor_ok.json", {"passed": False, "version": "1.9.2"})
        f = self.find(self.run_m(), "meowth.doctor")
        self.assertEqual((f.level, f.confirm), ("warning", 3))
        self.assertIn("did not pass", f.title)

    def test_doctor_for_another_version(self):
        self.put(H + "data/doctor_ok.json", {"passed": True, "version": "1.9.1"})
        f = self.find(self.run_m(), "meowth.doctor")
        self.assertIn("different version", f.title)
        self.assertIn("1.9.1", f.detail)

    def test_doctor_missing_while_live_and_running(self):
        os.remove(self.root / "Meowth" / "data" / "doctor_ok.json")
        self.assertIn("meowth.doctor", self.keys(self.run_m()))

    def test_doctor_ignored_in_practice_mode(self):
        self.config(mode="practice")
        self.put(H + "data/doctor_ok.json", {"passed": False, "version": "1.0.0"})
        self.assertEqual(self.keys(self.run_m()), set())

    def test_stale_quotes_flag_is_a_stale_finding_with_confirm_2(self):
        self.quotes(1500)
        f = self.find(self.run_m(), "meowth.quotes_stale")
        self.assertEqual((f.level, f.confirm, f.stale), ("warning", 2, True))
        self.assertIn("25 minutes", f.detail)
        self.quotes(30)
        self.assertEqual(self.keys(self.run_m()), set())

    def test_quotes_file_gone_counts_from_when_it_was_last_fresh(self):
        self.run_m(first_run=True)
        os.remove(self.root / "Meowth" / "data" / "quotes.json")
        self.health(20, now=self.now + 120)
        self.assertEqual(self.keys(self.run_m(now=self.now + 120)), set())
        self.health(20, now=self.now + 1200)
        self.assertIn("meowth.quotes_stale", self.keys(self.run_m(now=self.now + 1200)))

    def test_stale_quotes_ignored_when_they_need_not_be_fresh(self):
        self.quotes(5000)
        self.health(4000)                               # Meowth is not running: heartbeat.py owns that
        self.assertEqual(self.keys(self.run_m()), set())
        self.health(20)
        self.config(mode="practice")
        self.assertNotIn("meowth.quotes_stale", self.keys(self.run_m()))
        self.config()
        os.remove(self.root / "Meowth" / "LIVE_OK")
        self.assertNotIn("meowth.quotes_stale", self.keys(self.run_m()))
        self.put(H + "LIVE_OK", "")
        self.assertIn("meowth.quotes_stale", self.keys(self.run_m()))

    def test_chat_spend_and_damaged_month(self):
        self.put(H + "data/chat_usage.json", {"calls": 50, "damaged_month": "2026-11", "month": "2026-11", "spent_usd": 4.6})
        ctx = self.run_m()
        self.assertEqual(self.find(ctx, "meowth.chat_spend").level, "warning")
        self.assertIn("$4.60", self.find(ctx, "meowth.chat_spend").detail)
        self.assertEqual(self.find(ctx, "meowth.chat_damaged").level, "warning")

    def test_chat_spend_of_an_old_month_is_ignored(self):
        self.put(H + "data/chat_usage.json", {"calls": 0, "damaged_month": None, "month": "2026-10", "spent_usd": 4.9})
        self.assertEqual(self.keys(self.run_m()), set())


class TestBooks(MeowthCase):
    def test_first_look_is_quiet_about_old_orders_over_the_limit(self):
        self.order(REF_A, "filled", 90000, notional_usd=999.0)
        self.activity("error", "Rebalance skipped, no order placed", age_s=90000)
        self.assertEqual(self.keys(self.run_m(first_run=True)), set())
        self.assertEqual(self.keys(self.run_m(now=self.now + 120)), set())

    def test_new_order_over_the_limit_is_critical_once_and_leaks_no_ids(self):
        self.run_m(first_run=True)
        self.order(REF_A, "sending", 3, notional_usd=612.5, symbol="QQQ")
        self.order(REF_A, "filled", 1, notional_usd=612.5, filled_usd=612.4, symbol="QQQ")
        ctx = self.run_m(now=self.now + 120)
        over = [f for f in ctx.findings if f.key.startswith("meowth.order_over.")]
        self.assertEqual(len(over), 1)
        self.assertEqual((over[0].kind, over[0].level), ("event", "critical"))
        self.assertIn("$612.50", over[0].detail)
        self.assertIn("$250.00", over[0].detail)
        self.assertIn("QQQ", over[0].detail)
        everything = self.texts(ctx) + " ".join(self.keys(ctx))
        self.assertNotIn(REF_A, everything)
        self.assertNotIn("9f8e7d6c", everything)
        key = over[0].key
        self.order(REF_A, "filled", 0, now=self.now + 240, notional_usd=612.5, note="again")
        again = [f.key for f in self.run_m(now=self.now + 240).findings if f.key.startswith("meowth.order_over.")]
        self.assertEqual(again, [key])                  # same key, so the engine posts it only once

    def test_orders_at_the_limit_sells_and_practice_rows_are_fine(self):
        self.run_m(first_run=True)
        self.order(REF_A, "filled", 2, notional_usd=250.0, filled_usd=250.9)
        self.order(REF_B, "filled", 2, notional_usd=4000.0, side="sell")
        self.order("c", "dry_run", 2, notional_usd=4000.0)
        self.order("d", "filled", 2, notional_usd=4000.0, live=False)
        self.assertEqual(self.keys(self.run_m(now=self.now + 120)), set())

    def test_many_orders_in_a_utc_day_warn_and_over_the_limit_is_critical(self):
        self.run_m(first_run=True)
        for i in range(21):
            self.order(f"ref-{i}", "sending", 10)
            self.order(f"ref-{i}", "filled", 5)
        for i in range(30):
            self.order(f"old-{i}", "sending", 86400 + 40000)       # yesterday does not count
            self.order(f"old-{i}", "filled", 86400 + 39000)
        ctx = self.run_m(now=self.now + 120)
        f = self.find(ctx, "meowth.orders_many.2026-11-26")
        self.assertEqual((f.kind, f.level), ("event", "warning"))
        self.assertIn("21 orders", f.detail)
        for i in range(21, 31):
            self.order(f"ref-{i}", "sending", 10)
            self.order(f"ref-{i}", "filled", 5)
        ctx = self.run_m(now=self.now + 240)
        self.assertEqual(self.find(ctx, "meowth.orders_over_limit.2026-11-26").level, "critical")

    def test_twenty_orders_is_still_quiet(self):
        for i in range(20):
            self.order(f"ref-{i}", "sending", 10)
            self.order(f"ref-{i}", "filled", 5)
        self.assertEqual(self.keys(self.run_m()), set())

    def test_stuck_order_flags_after_the_wait(self):
        self.order(REF_A, "sending", 1000)
        self.order(REF_A, "uncertain", 900, symbol="IWM", notional_usd=70.3)
        self.assertEqual(self.keys(self.run_m(first_run=True)), set())
        ctx = self.run_m(now=self.now + 1200)
        f = self.find(ctx, "meowth.order_stuck")
        self.assertEqual((f.kind, f.level, f.confirm), ("flag", "warning", 2))
        self.assertIn("IWM", f.detail)
        self.assertIn("outcome unknown", f.detail)
        self.assertNotIn(REF_A, self.texts(ctx))
        self.order(REF_A, "filled", 0, now=self.now + 1300)
        self.assertEqual(self.keys(self.run_m(now=self.now + 1320)), set())

    def test_submitted_order_may_wait_for_the_market_but_not_for_ever(self):
        self.order(REF_A, "submitted", 7200)
        self.assertEqual(self.keys(self.run_m()), set())
        self.assertIn("meowth.order_stuck", self.keys(self.run_m(now=self.now + 9000)))

    def test_order_waiting_in_the_robinhood_app_is_said_plainly(self):
        self.order(REF_A, "submitted", 2400, waiting_in_app=True)
        f = self.find(self.run_m(), "meowth.order_stuck")
        self.assertIn("waiting for your OK in the Robinhood app", f.detail)

    def test_new_error_rows_make_one_event_with_a_redacted_example(self):
        self.activity("refused", "Order refused: buy SPY", age_s=50)
        self.run_m(first_run=True)
        self.activity("error", "Order skipped: buy SPY (first)")
        self.activity("error", f"Order skipped: buy QQQ (broker said no for {REF_B} token=abcdef123456789)")
        self.activity("refused", "Order refused: buy SPY for $12.00")
        self.activity("pot", "This rebalance's pot is $540.81")
        ctx = self.run_m(now=self.now + 120)
        ev = [f for f in ctx.findings if f.key.startswith("meowth.activity.error.")]
        self.assertEqual(len(ev), 1)
        self.assertEqual((ev[0].kind, ev[0].level), ("event", "warning"))
        self.assertIn("2 errors", ev[0].title)
        self.assertIn("buy QQQ", ev[0].detail)
        self.assertNotIn(REF_B, ev[0].detail)
        self.assertNotIn("abcdef123456789", ev[0].detail)
        self.assertEqual(self.keys(ctx), {ev[0].key})
        self.assertEqual(self.keys(self.run_m(now=self.now + 240)), set())

    def test_stalled_loop_and_not_trading_rows(self):
        self.run_m(first_run=True)
        self.activity("attention", "The main loop has stopped making progress", {"stalled": True})
        self.activity("mode", "Not trading: live trading is not active: the broker check has not passed")
        ctx = self.run_m(now=self.now + 120)
        titles = {f.title for f in ctx.findings}
        self.assertIn("Meowth's main loop stopped making progress", titles)
        self.assertIn("Meowth says it is not trading", titles)
        self.assertTrue(all(f.level == "warning" for f in ctx.findings))

    def test_restart_loop(self):
        self.run_m(first_run=True)
        for i in range(2):
            self.activity("start", "Meowth 1.9.2 started in live mode")
        self.assertEqual(self.keys(self.run_m(now=self.now + 120)), set())
        for i in range(3):
            self.activity("start", "Meowth 1.9.2 started in live mode")
        ctx = self.run_m(now=self.now + 240)
        self.assertEqual([f.title for f in ctx.findings], ["Meowth keeps restarting"])

    def test_books_swapped_for_a_shorter_copy_start_over_quietly(self):
        for i in range(5):
            self.order(f"r{i}", "filled", 5000)
        self.run_m(first_run=True)
        os.remove(self.root / LEDGER)
        self.order(REF_A, "filled", 5000, notional_usd=900.0)
        self.assertEqual(self.keys(self.run_m(now=self.now + 120)), set())


class TestEquity(MeowthCase):
    def base(self):
        self.snapshot("2026-11-25", "2026-11-25T06:30:09+00:00", 544.01)
        self.snapshot("2026-11-26", "2026-11-26T00:00:00+00:00", 544.29)

    def test_first_look_does_not_judge_history(self):
        self.snapshot("2026-11-25", "2026-11-25T00:00:00+00:00", 500.0)
        self.snapshot("2026-11-26", "2026-11-26T00:00:00+00:00", 5000.0)
        self.assertEqual(self.keys(self.run_m(first_run=True)), set())
        self.assertEqual(self.keys(self.run_m(now=self.now + 120)), set())

    def test_funded_jump_is_explained_by_deposits_and_transfers(self):
        self.base()
        self.run_m(first_run=True)
        # shares moved in: each is written as a deposit, a fill and a tiny withdrawal
        t = "2026-11-26T01:43:28.828311+00:00"
        self.entry(t, "deposit", 2887.55, "transfer-AAA-value")
        self.entry(t, "fill", 2887.372434, "transfer-AAA")
        self.entry(t, "withdrawal", 0.177566, "transfer-AAA-rounding")
        self.snapshot("2026-11-27", "2026-11-27T00:00:00+00:00", 3431.66)
        self.assertEqual(self.keys(self.run_m(now=self.now + 86400)), set())

    def test_unexplained_jump_is_a_warning_keyed_by_day(self):
        self.base()
        self.run_m(first_run=True)
        self.snapshot("2026-11-27", "2026-11-27T00:00:00+00:00", 3431.66)
        ctx = self.run_m(now=self.now + 86400)
        f = self.find(ctx, "meowth.equity.2026-11-27")
        self.assertEqual((f.kind, f.level), ("event", "warning"))
        self.assertIn("$544.29 to $3,431.66", f.detail)
        self.assertEqual(self.keys(self.run_m(now=self.now + 86520)), set())

    def test_withdrawal_explains_a_drop_and_a_missing_one_does_not(self):
        self.base()
        self.run_m(first_run=True)
        self.entry("2026-11-26T15:45:48+00:00", "withdrawal", 300.0, "broker-cash-sync-1")
        self.snapshot("2026-11-27", "2026-11-27T00:00:03+00:00", 240.0)
        self.assertEqual(self.keys(self.run_m(now=self.now + 86400)), set())
        self.snapshot("2026-11-28", "2026-11-28T00:00:03+00:00", 120.0)
        ctx = self.run_m(now=self.now + 2 * 86400)
        self.assertIn("less than expected", self.find(ctx, "meowth.equity.2026-11-28").detail)

    def test_needs_both_dollars_and_percent(self):
        self.snapshot("2026-11-25", "2026-11-25T00:00:00+00:00", 3000.0)
        self.snapshot("2026-11-26", "2026-11-26T00:00:00+00:00", 3000.0)
        self.run_m(first_run=True)
        self.snapshot("2026-11-27", "2026-11-27T00:00:00+00:00", 3150.0)      # $150 but only 5%
        self.assertEqual(self.keys(self.run_m(now=self.now + 86400)), set())
        with self.db() as conn:
            conn.execute("DELETE FROM snapshots")
        conn.close()
        self.state.clear()
        self.snapshot("2026-11-25", "2026-11-25T00:00:00+00:00", 100.0)
        self.snapshot("2026-11-26", "2026-11-26T00:00:00+00:00", 100.0)
        self.run_m(first_run=True)
        self.snapshot("2026-11-27", "2026-11-27T00:00:00+00:00", 120.0)       # 20% but only $20
        self.assertEqual(self.keys(self.run_m(now=self.now + 86400)), set())

    def test_deposit_written_at_the_moment_of_the_count_is_not_a_false_alarm(self):
        self.base()
        self.run_m(first_run=True)
        self.entry("2026-11-27T00:00:04+00:00", "deposit", 1000.0, "broker-cash-sync-2")
        self.snapshot("2026-11-27", "2026-11-27T00:00:00+00:00", 1544.0)
        self.assertEqual(self.keys(self.run_m(now=self.now + 86400)), set())


class TestDatabaseCopy(MeowthCase):
    def test_rows_still_in_the_wal_are_read_and_missing_wal_is_fine(self):
        self.order(REF_A, "filled", 5000)                       # plain file, no -wal at all
        self.assertEqual(self.keys(self.run_m(first_run=True)), set())
        writer = sqlite3.connect(self.root / LEDGER)
        try:
            writer.execute("PRAGMA journal_mode=WAL")
            writer.execute("PRAGMA wal_autocheckpoint=0")
            writer.execute("INSERT INTO order_events (ts, ref_id, status, data) VALUES (?, ?, 'filled', ?)",
                           (util.iso(self.now), REF_B, json.dumps({"side": "buy", "symbol": "SPY", "live": True, "notional_usd": 700.0})))
            writer.commit()
            self.assertGreater(os.path.getsize(str(self.root / LEDGER) + "-wal"), 0)
            before = self.snapshot_outside_home()
            ctx = self.run_m(now=self.now + 120)
            self.assertEqual(self.snapshot_outside_home(), before)
        finally:
            writer.close()
        self.assertTrue(any(k.startswith("meowth.order_over.") for k in self.keys(ctx)), self.keys(ctx))
        self.assertEqual(self.tmp_files(), [])

    def test_half_copied_file_is_silent_twice_then_flagged_then_recovers(self):
        self.order(REF_A, "filled", 5000)
        self.run_m(first_run=True)
        good = (self.root / LEDGER).read_bytes()
        self.put(LEDGER, good[: len(good) // 2 + 100])
        self.assertEqual(self.keys(self.run_m(now=self.now + 120)), set())
        self.assertEqual(self.keys(self.run_m(now=self.now + 240)), set())
        ctx = self.run_m(now=self.now + 360)
        f = self.find(ctx, "meowth.unreadable.ledger_fail")
        self.assertEqual(f.level, "warning")
        self.assertEqual(self.tmp_files(), [])
        self.put(LEDGER, good)
        self.assertEqual(self.keys(self.run_m(now=self.now + 480)), set())
        self.put(LEDGER, b"junk")
        self.assertEqual(self.keys(self.run_m(now=self.now + 600)), set())      # the count started again

    def test_locked_source_is_silent(self):
        self.order(REF_A, "filled", 5000)
        self.run_m(first_run=True)
        from smith.store import HomeStore
        with mock.patch.object(HomeStore, "copy_in", side_effect=PermissionError("locked")):
            for i in (1, 2):
                self.assertEqual(self.keys(self.run_m(now=self.now + 120 * i)), set())
            self.assertIn("meowth.unreadable.ledger_fail", self.keys(self.run_m(now=self.now + 360)))
        self.assertEqual(self.keys(self.run_m(now=self.now + 480)), set())

    def test_file_written_while_copying_is_taken_again(self):
        self.order(REF_A, "filled", 5000)
        self.run_m(first_run=True)
        real_sig, calls = meowth._sig, {"n": 0}

        def moving(path):
            calls["n"] += 1
            sig = real_sig(path)
            return (sig[0], sig[1] + calls["n"]) if sig and calls["n"] <= 3 else sig
        with mock.patch.object(meowth, "_sig", side_effect=moving):
            self.assertEqual(self.keys(self.run_m(now=self.now + 120)), set())
        self.assertEqual(self.state["mem"]["meowth"]["ledger_fail"], 0)

    def test_missing_databases_are_normal(self):
        os.remove(self.root / LEDGER)
        self.assertEqual(self.keys(self.run_m(first_run=True)), set())
        self.assertEqual(self.keys(self.run_m(now=self.now + 120)), set())


class TestApprovals(MeowthCase):
    def test_pending_request_is_info_then_warning_then_ignored_when_run_out(self):
        self.approval(600)
        self.assertEqual(self.keys(self.run_m(first_run=True)), set())          # only just asked
        ctx = self.run_m(now=self.now + 3000)
        f = self.find(ctx, "meowth.approval_waiting")
        self.assertEqual((f.level, f.confirm), ("info", 2))
        self.assertEqual(f.title, "Meowth is waiting for your yes/no on a trade")
        self.assertIn("buy DBC", f.detail)
        self.assertNotIn(HEX32, self.texts(ctx))
        self.assertNotIn(REF_A, self.texts(ctx))
        f = self.find(self.run_m(now=self.now + 70000), "meowth.approval_waiting")
        self.assertEqual(f.level, "warning")
        self.assertIn("runs out", f.detail)
        self.assertEqual(self.keys(self.run_m(now=self.now + 90000)), set())

    def test_decided_requests_are_ignored_and_nothing_is_approved(self):
        self.approval(5000, status="approved", consumed=1, row_id="a" * 32)
        self.approval(5000, status="denied", row_id="b" * 32)
        self.approval(5000, row_id="c" * 32, symbol="IWM")
        before = (self.root / APPROVALS).read_bytes()
        ctx = self.run_m()
        self.assertIn("buy IWM", self.find(ctx, "meowth.approval_waiting").detail)
        self.assertEqual((self.root / APPROVALS).read_bytes(), before)

    def test_ignored_in_practice_mode(self):
        self.config(mode="practice")
        self.approval(5000)
        self.assertEqual(self.keys(self.run_m()), set())


class TestLogs(MeowthCase):
    def errs(self, ctx):
        return [f for f in ctx.findings if f.key.startswith("meowth.log_errors.")]

    def test_history_is_not_replayed_on_first_look(self):
        self.append(LOG, "2026-11-25 18:00:00,000 ERROR meowth.runner: Step failed: quotes\n")
        self.assertEqual(self.keys(self.run_m(first_run=True)), set())
        self.assertEqual(self.keys(self.run_m(now=self.now + 120)), set())

    def test_new_errors_make_one_event_with_count_and_redacted_example(self):
        self.run_m(first_run=True)
        self.append(LOG, "2026-11-26 02:00:00,100 INFO meowth.runner: fine\n"
                         "2026-11-26 02:00:01,100 ERROR meowth.runner: Step failed: reconcile\n"
                         "Traceback (most recent call last):\n"
                         "  File \"runner.py\", line 1, in tick\n"
                         "ValueError: bad\n"
                         f"2026-11-26 02:00:02,100 CRITICAL meowth.runner: Meowth could not start: order {REF_A} token=abcdefgh12345678\n")
        ev = self.errs(self.run_m(now=self.now + 120))
        self.assertEqual(len(ev), 1)
        self.assertEqual((ev[0].kind, ev[0].level), ("event", "warning"))
        self.assertIn("2 errors", ev[0].title)
        self.assertIn("could not start", ev[0].detail)
        self.assertNotIn(REF_A, ev[0].detail)
        self.assertNotIn("abcdefgh12345678", ev[0].detail)

    def test_errors_every_look_are_told_at_most_once_an_hour(self):
        self.run_m(first_run=True)
        posted = []
        for i in range(1, 32):
            self.append(LOG, f"2026-11-26 02:{i:02d}:00,100 ERROR meowth.runner: Step failed: quotes\n")
            ev = self.errs(self.run_m(now=self.now + 120 * i))
            if ev:
                posted.append((i, ev[0].title))
        self.assertEqual(posted, [(1, "Meowth logged an error"), (31, "Meowth logged 30 errors")])

    def test_discord_start_up_noise_is_ignored(self):
        self.run_m(first_run=True)
        for i in range(1, 8):
            self.append(LOG, "2026-11-26 02:00:00,812 WARNING discord.client: PyNaCl is not installed, voice will NOT be supported\n"
                             "2026-11-26 02:00:00,812 WARNING discord.client: davey is not installed, voice will NOT be supported\n"
                             "2026-11-26 02:00:00,900 WARNING discord.state: Guilds intent seems to be disabled. This may cause state related issues.\n")
            self.assertEqual(self.keys(self.run_m(now=self.now + 120 * i)), set())

    def test_many_real_warnings_in_an_hour_flag(self):
        self.run_m(first_run=True)
        self.append(LOG, "2026-11-26 02:00:00,812 WARNING meowth.app: Quotes could not be read from the broker: timeout\n" * 4)
        self.assertEqual(self.keys(self.run_m(now=self.now + 120)), set())
        self.append(LOG, "2026-11-26 02:02:00,812 WARNING meowth.app: The broker returned no usable quotes\n")
        f = self.find(self.run_m(now=self.now + 240), "meowth.log_warnings")
        self.assertEqual((f.kind, f.level), ("flag", "warning"))
        self.assertIn("no usable quotes", f.detail)
        self.assertEqual(self.keys(self.run_m(now=self.now + 240 + 3700)), set())

    def test_3350_a_slow_discord_link_is_one_calm_note_not_a_warning(self):
        self.run_m(first_run=True)
        line = "2026-11-26 02:0{i}:00,812 WARNING discord.gateway: Can't keep up, shard ID None websocket is {s}s behind.\n"
        for i, s in enumerate(("12.0", "41.4", "18.3", "11.1")):
            self.append(LOG, line.format(i=i, s=s))
        self.assertEqual(self.keys(self.run_m(now=self.now + 120)), set(), "four are under the hourly limit")
        self.append(LOG, line.format(i=5, s="15.2") * 3)
        ctx = self.run_m(now=self.now + 240)
        self.assertEqual(self.keys(ctx), {"meowth.lagging"}, "and never the 'a lot of warnings' flag")
        f = self.find(ctx, "meowth.lagging")
        self.assertEqual((f.kind, f.level), ("flag", "info"))
        self.assertIn("7 times in the last hour", f.detail)
        self.assertIn("the worst: 41 seconds", f.detail)
        self.assertNotIn("shard", f.detail)
        self.assertEqual(self.find(self.run_m(now=self.now + 360), "meowth.lagging").detail, f.detail, "steady words")
        self.assertEqual(self.keys(self.run_m(now=self.now + 240 + 3700)), set(), "gone an hour after the last one")
        # real warnings beside it still count by themselves
        self.append(LOG, "2026-11-26 04:00:00,812 WARNING meowth.app: The broker returned no usable quotes\n" * 5
                    + line.format(i=1, s="12.0"))
        self.assertEqual(self.keys(self.run_m(now=self.now + 8000)), {"meowth.log_warnings"})

    def test_live_not_active_line_is_an_info_event(self):
        self.run_m(first_run=True)
        self.append(LOG, "2026-11-26 02:00:00,812 WARNING meowth.engine: Live trading is not allowed right now: no live broker connection\n")
        ctx = self.run_m(now=self.now + 120)
        self.assertEqual([(f.kind, f.level) for f in ctx.findings], [("event", "info")])

    def test_watchdog_file_already_there_is_only_remembered(self):
        self.put(H + "logs/watchdog.log", "2026-11-20T09:00:00  Meowth looks stuck. It was NOT restarted\n")
        self.assertEqual(self.keys(self.run_m(first_run=True)), set())
        self.assertEqual(self.keys(self.run_m(now=self.now + 120)), set())

    def test_watchdog_file_appearing_and_growing_are_warning_events(self):
        self.run_m(first_run=True)
        self.put(H + "logs/watchdog.log", "2026-11-26T10:01:00  Meowth was not running (crash, closed window or power cut). The watchdog started it.\n")
        ctx = self.run_m(now=self.now + 120)
        ev = [f for f in ctx.findings if f.key.startswith("meowth.watchdog.")]
        self.assertEqual([(f.kind, f.level) for f in ev], [("event", "warning")])
        self.assertIn("The watchdog started it", ev[0].detail)
        self.assertEqual(self.keys(self.run_m(now=self.now + 240)), set())
        self.append(H + "logs/watchdog.log", "2026-11-26T10:09:00  Meowth looks stuck. It was NOT restarted\n")
        ctx = self.run_m(now=self.now + 360)
        ev2 = [f for f in ctx.findings if f.key.startswith("meowth.watchdog.")]
        self.assertEqual(len(ev2), 1)
        self.assertNotEqual(ev2[0].key, ev[0].key)
        self.assertIn("looks stuck", ev2[0].detail)
        self.assertNotIn("started it", ev2[0].detail)


class TestWords(MeowthCase):
    def test_words_cover_the_states(self):
        agent = {"state": "ok", "version": "1.9.2", "age_s": 20, "words": "running"}
        self.put(H + "NEEDS_ATTENTION", "SPY: differs\n")
        self.order(REF_A, "sending", 30)
        self.order(REF_A, "filled", 20)
        self.approval(4000)
        ctx = self.run_m(agent=dict(agent))
        self.assertEqual(ctx.agents["Meowth"]["words"],
                         "running, real-money trading on, needs attention, not buying, 1 order today, waiting for your yes/no")
        self.config(mode="practice")
        ctx = self.run_m(agent=dict(agent))
        self.assertTrue(ctx.agents["Meowth"]["words"].startswith("running, practice mode"))
        ctx = self.run_m(agent={"state": "down", "version": "1.9.2", "age_s": 9000, "words": "no sign of life for 2.5 hours"})
        self.assertEqual(ctx.agents["Meowth"]["words"], "no sign of life for 2.5 hours")

    def test_wording_rules(self):
        self.put(H + "NEEDS_ATTENTION", "SPY: differs\n")
        self.put(H + "HALT", "")
        self.quotes(5000)
        self.order(REF_A, "uncertain", 5000)
        ctx = self.run_m()
        self.assertGreaterEqual(len(ctx.findings), 4)
        for f in ctx.findings:
            self.assertEqual(f.agent, "Meowth")
            self.assertNotIn("\u2014", f.title + f.detail)
            self.assertNotIn(".json", f.title)
            self.assertNotIn(".db", f.title)
            self.assertTrue(f.where.startswith("C:\\AI Agent\\Meowth"), f.where)


if __name__ == "__main__":
    unittest.main()
