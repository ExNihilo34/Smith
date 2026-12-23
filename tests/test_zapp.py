"""Tests for the Zapp check. Every fixture here is made up; nothing comes from the real fleet."""

from __future__ import annotations

import json
import unittest

from smith.checks import zapp
from tests.helpers import NOW, FleetCase

HEADER = "time_utc,mode,event,symbol,qty,price,usd,pnl_usd,pnl_pct,reason,order_id\n"
FAKE_ID = "11111111-2222-3333-4444-555555555555"
T_RECENT = "2026-11-26T09:59:00+00:00"


def buy(symbol="AAA-USD", usd=50.0, when=T_RECENT):
    return f"{when},live,BUY,{symbol},10,5,{usd},,,\"Breakout: a, b\",{FAKE_ID}\n"


def sell(symbol="AAA-USD", pnl=-2.0, when=T_RECENT):
    return f"{when},live,SELL,{symbol},10,5,48.0,{pnl},-4.0,Exchange stop order filled,{FAKE_ID}\n"


def position(coin="AAA", on_rh=True, status="open", **extra):
    row = {"coin": coin, "status": status, "qty": 10.0, "entry": 5.0, "stop": 4.0, "plan": "breakout",
           "on_rh": on_rh, "yours": False, "selling": False, "opened": NOW - 9000, "yours_qty": 0.0,
           "bid": 5.1, "mid": 5.15, "pnl": 1.0, "pnl_pct": 2.0}
    row.update(extra)
    return row


class ZappCase(FleetCase):
    def setUp(self):
        super().setUp()
        self.healthy()

    # ---- a healthy pretend Zapp ---------------------------------------------
    def supervisor(self, now=None, **changes):
        now = self.now if now is None else now
        data = {"mode": "live", "since": NOW - 5000, "restarts": 0, "last_exit": None, "background": True,
                "child_pid": 111, "code_root": "C:\\AI Agent\\Zapp\\releases\\Zapp_v6.0.0", "state": "running",
                "message": "", "heartbeat": now - 3, "pid": 222}
        data.update(changes)
        self.put("Zapp/data/supervisor.json", data)

    def status(self, now=None, **changes):
        now = self.now if now is None else now
        data = {"version": "6.0.0", "running": True, "time": now - 20, "pid": 111, "mode": "live",
                "strategy": "breakout", "account": "9876", "last_cycle": now - 20.2, "errors": 0,
                "buying_power": 500.0, "exposure": 1400.0, "budget": 3000.0, "budget_now": 1950.0,
                "day_realized": 0.0, "day_buys": 1, "max_buys": 30, "week_realized": 0, "halt": None,
                "strategy_lines": [], "positions": [position("AAA"), position("BBB")]}
        data.update(changes)
        self.put("Zapp/data/status.json", data)

    def healthy(self):
        self.put("Zapp/CURRENT", "C:\\AI Agent\\Zapp\\releases\\Zapp_v6.0.0")
        self.put("Zapp/releases/Zapp_v6.0.0/zapp/__init__.py", "")
        self.supervisor()
        self.status()
        self.put("Zapp/data/last_fatal.json", {"time": NOW - 30 * 86400, "message": "LIVE PREFLIGHT FAILED: old"})
        self.put("Zapp/data/agent_errors.txt", "")
        self.put("Zapp/data/supervisor_console.txt", "")
        self.put("Zapp/data/quotes/2026-11-26.csv.gz", b"x" * 50, mtime=NOW - 30)
        self.put("Zapp/agent_log.txt", "2026-11-26 01:00:00,100 [INFO] Zapp v6.0.0 starting (live, breakout strategy).\n")
        self.put("Zapp/trades_live.csv", HEADER + "".join(buy(usd=48 + i % 5) for i in range(14))
                 + "".join(sell(pnl=-2.0 - (i % 3) * 0.2) for i in range(14)))
        self.put("Zapp/coin_settings.json", {"version": 2, "limits": {"max_order_usd": 250.0, "max_agent_exposure_usd": 3000.0,
                                                                     "max_buys_per_day": 30}, "coins": {}})
        self.put("Zapp/zapp_settings.json", {"allowed_account": "ACC123456789", "discord_owner_id": "123456789012345678",
                                             "record_quotes": True})

    def run_look(self, now=None, first_run=False):
        ctx = self.ctx(now, first_run)
        ctx.agents["Zapp"] = {"state": "ok", "version": "6.0.0", "age_s": 10.0, "words": "running"}
        zapp.run(ctx)
        return ctx

    def later(self, seconds=120, refresh=True):
        """Move the clock on and (unless told not to) let the pretend Zapp rewrite its usual files."""
        self.now += seconds
        if refresh:
            self.supervisor()
            self.status()
            self.put(f"Zapp/data/quotes/2026-11-26.csv.gz", b"x" * 50, mtime=self.now - 30)
        return self.now

    def text(self, ctx) -> str:
        return " ".join(f"{f.title} {f.detail} {f.where}" for f in ctx.findings)

    def loud(self, ctx) -> set:
        return self.keys(ctx, "critical") | self.keys(ctx, "warning")


class TestHealthy(ZappCase):
    def test_quiet_when_healthy_and_words(self):
        ctx = self.run_look(first_run=True)
        self.assertEqual(ctx.findings, [])
        self.assertEqual(ctx.agents["Zapp"]["words"], "running with real money, 2 coins held, 1 buy today")
        self.later()
        self.supervisor(); self.status()
        ctx = self.run_look()
        self.assertEqual(ctx.findings, [])

    def test_nothing_outside_home_is_touched(self):
        before = self.snapshot_outside_home()
        self.run_look(first_run=True)
        self.later()
        self.append("Zapp/trades_live.csv", buy(usd=900))
        self.append("Zapp/agent_log.txt", "2026-11-26 02:00:00,100 [ERROR] LIVE PREFLIGHT FAILED: x\n")
        self.put("Zapp/data/agent_errors.txt", "Traceback\nValueError: boom\n")
        before = self.snapshot_outside_home()
        ctx = self.run_look()
        self.assertTrue(ctx.findings)
        self.assertEqual(before, self.snapshot_outside_home())

    def test_missing_folder_and_missing_agents_entry(self):
        import shutil
        shutil.rmtree(self.root / "Zapp")
        ctx = self.look(zapp.run)
        self.assertEqual(ctx.findings, [])
        self.healthy()
        ctx = self.look(zapp.run)          # ctx.agents is empty here
        self.assertEqual(ctx.findings, [])

    def test_garbage_everywhere_never_raises(self):
        junk = ["", "{", "[]", "[1, 2]", "null", '"text"', "12", '{"state": 5, "heartbeat": "x", "restarts": "many"}',
                '{"positions": {"a": 1}, "errors": "lots", "time": "now", "halt": 7, "budget": "big", "day_buys": 2.5}',
                '{"positions": [1, null, {"coin": 5}, {"coin": "AAA", "status": "open", "on_rh": false, "qty": "x"}], "mode": "live", "running": true}',
                '{"limits": [1], "coins": 3}', '{"limits": {"max_order_usd": "x"}}', "\x00\xff\x00"]
        files = ["Zapp/data/supervisor.json", "Zapp/data/status.json", "Zapp/data/last_fatal.json",
                 "Zapp/coin_settings.json", "Zapp/zapp_settings.json"]
        for text in junk:
            for rel in files:
                self.healthy()
                self.put(rel, text)
                self.run_look()
            for rel in files:
                self.put(rel, text)
            self.put("Zapp/trades_live.csv", text + "\n,,,\n" + "a,b\n" + 'x,"unterminated\n')
            self.put("Zapp/agent_log.txt", text + "\n")
            self.run_look()
            self.append("Zapp/trades_live.csv", "junk,live,BUY,???,x,y,z,,,,\n,,,,,,,,,,\n" + "\x00" * 20 + "\n")
            self.append("Zapp/agent_log.txt", "\x00\x01 [ERROR] \n")
            self.run_look(self.later(refresh=False))
        self.state.clear()
        self.state["mem"] = {"zapp": {"no_stop": 5, "recent_buys": [1], "sizes": "x", "limits": 3, "restarts": "x"}}
        self.state["offsets"] = "bad"
        self.healthy()
        try:
            self.run_look()
        except Exception:      # engine helpers may refuse a damaged memory; the check itself must not be the cause
            pass

    def test_unreadable_files_need_three_looks(self):
        self.put("Zapp/data/supervisor.json", "{")
        ctx = self.run_look()
        self.assertEqual(self.find(ctx, "zapp.supervisor.unreadable").confirm, 3)
        self.supervisor()
        self.put("Zapp/data/status.json", "{")
        ctx = self.run_look()
        self.assertEqual(self.find(ctx, "zapp.status.unreadable").confirm, 3)


class TestSupervisor(ZappCase):
    def test_stale_supervisor_is_one_critical_finding(self):
        self.run_look(first_run=True)
        self.later(600, refresh=False)     # nothing was rewritten: supervisor, status and quotes are all old
        self.put("Zapp/data/quotes/2026-11-26.csv.gz", b"x", mtime=NOW - 5000)
        ctx = self.run_look()
        self.assertEqual(self.keys(ctx), {"zapp.down"})
        f = self.find(ctx, "zapp.down")
        self.assertEqual((f.level, f.confirm, f.stale), ("critical", 2, True))
        self.assertEqual(ctx.agents["Zapp"]["words"], "not running")

    def test_stopped_on_purpose_is_silent(self):
        self.supervisor(state="stopped", heartbeat=NOW - 5000)
        self.status(running=False, time=NOW - 5000, last_cycle=NOW - 5000, errors=9,
                    positions=[position("AAA", on_rh=False)])
        self.put("Zapp/data/quotes/2026-11-26.csv.gz", b"x", mtime=NOW - 5000)
        ctx = self.run_look()
        for _ in range(4):
            ctx = self.run_look(self.later(refresh=False))
            self.assertEqual(ctx.findings, [])
        self.assertEqual(ctx.agents["Zapp"]["words"], "running")     # left for heartbeat.py to word

    def test_failed_and_needs_confirmation(self):
        self.supervisor(state="failed", message="crashed 13 times in 6 hours and was NOT restarted; account 12345678")
        self.status(time=NOW - 5000, last_cycle=NOW - 5000)
        ctx = self.run_look()
        self.assertEqual(self.keys(ctx), {"zapp.failed"})
        f = self.find(ctx, "zapp.failed")
        self.assertEqual(f.level, "critical")
        self.assertIn("crashed 13 times", f.detail)
        self.assertNotIn("12345678", f.detail)
        self.supervisor(state="needs_confirmation")
        ctx = self.run_look()
        self.assertEqual(self.keys(ctx), {"zapp.needs_confirmation"})
        self.assertEqual(self.find(ctx, "zapp.needs_confirmation").level, "critical")

    def test_waiting_too_long(self):
        self.supervisor(state="waiting")
        ctx = self.run_look()
        self.assertEqual(self.keys(ctx), set())
        self.later(240)
        self.supervisor(state="waiting")
        ctx = self.run_look()
        self.assertEqual(self.keys(ctx), {"zapp.restarting"})
        self.assertEqual(self.find(ctx, "zapp.restarting").level, "warning")
        self.later()
        self.supervisor(); self.status()
        self.assertEqual(self.run_look().findings, [])

    def test_crash_restarts_use_rate(self):
        self.run_look(first_run=True)
        self.later()
        self.supervisor(restarts=1, last_exit=1); self.status()
        ctx = self.run_look()
        self.assertEqual(self.find(ctx, "zapp.crashes").level, "warning")
        self.later()
        self.supervisor(restarts=3, last_exit=1); self.status()
        ctx = self.run_look()
        f = self.find(ctx, "zapp.crashes")
        self.assertEqual(f.level, "critical")
        self.assertIn("3 times", f.title)
        self.later(4000)                   # an hour on with no new crash: it clears
        self.supervisor(restarts=3, last_exit=1); self.status()
        self.assertIsNone(self.find(self.run_look(), "zapp.crashes"))

    def test_requested_restarts_and_new_supervisor_are_not_crashes(self):
        self.supervisor(restarts=4, last_exit=1)       # first sight of a non-zero count is history
        self.assertEqual(self.run_look(first_run=True).findings, [])
        self.later()
        self.supervisor(restarts=5, last_exit=5); self.status()
        self.assertEqual(self.run_look().findings, [])
        self.later()
        self.supervisor(restarts=6, last_exit=0); self.status()
        self.assertEqual(self.run_look().findings, [])
        self.later()
        self.supervisor(restarts=0, since=self.now - 5); self.status()
        self.assertEqual(self.run_look().findings, [])
        self.later()
        self.supervisor(restarts=1, since=self.now - 5, last_exit=1); self.status()   # "since" moved again: a new run
        self.assertEqual(self.run_look().findings, [])

    def test_fallback_code(self):
        self.supervisor(code_root="C:\\AI Agent\\Zapp")
        ctx = self.run_look()
        f = self.find(ctx, "zapp.fallback")
        self.assertEqual((f.level, f.confirm), ("warning", 3))
        self.supervisor(code_root="c:/ai agent/zapp/releases/Zapp_v6.0.0/")
        self.assertEqual(self.run_look().findings, [])


class TestLoop(ZappCase):
    def test_loop_stale_while_supervisor_runs(self):
        self.status(time=NOW - 500, last_cycle=NOW - 500, errors=9, positions=[position("AAA", on_rh=False)])
        self.put("Zapp/data/quotes/2026-11-26.csv.gz", b"x", mtime=NOW - 5000)
        ctx = self.run_look()
        self.assertEqual(self.keys(ctx), {"zapp.loop"})       # one finding, not a pile
        f = self.find(ctx, "zapp.loop")
        self.assertEqual((f.level, f.confirm, f.stale), ("critical", 2, True))

    def test_status_just_under_the_line_is_quiet(self):
        self.status(time=NOW - 400, last_cycle=NOW - 400)
        self.assertEqual(self.run_look().findings, [])

    def test_cycles_failing(self):
        self.status(last_cycle=NOW - 900, errors=2)
        ctx = self.run_look()
        self.assertEqual(self.keys(ctx), {"zapp.loop"})
        self.assertIn("keep failing", self.find(ctx, "zapp.loop").title)

    def test_missing_status_while_running(self):
        (self.root / "Zapp/data/status.json").unlink()
        ctx = self.run_look()
        self.assertEqual(self.keys(ctx), {"zapp.loop"})
        self.assertEqual(self.find(ctx, "zapp.loop").confirm, 3)

    def test_errors_warn_and_critical(self):
        self.status(errors=2)
        self.assertEqual(self.run_look().findings, [])
        self.status(errors=3)
        self.assertEqual(self.find(self.run_look(), "zapp.errors").level, "warning")
        self.status(errors=5)
        self.assertEqual(self.find(self.run_look(), "zapp.errors").level, "critical")
        self.cfg["zapp"]["errors_critical"] = 8
        self.assertEqual(self.find(self.run_look(), "zapp.errors").level, "warning")

    def test_running_false_disagrees(self):
        self.status(running=False)
        f = self.find(self.run_look(), "zapp.shutdown")
        self.assertEqual((f.level, f.confirm), ("warning", 3))

    def test_no_supervisor_file_trusts_fresh_status_only(self):
        (self.root / "Zapp/data/supervisor.json").unlink()
        self.status(errors=6)
        self.assertEqual(self.keys(self.run_look()), {"zapp.errors"})
        self.status(errors=6, time=NOW - 9000, last_cycle=NOW - 9000)
        self.assertEqual(self.run_look().findings, [])


class TestBrakes(ZappCase):
    def test_halt_file_is_critical_and_one_finding(self):
        self.run_look(first_run=True)
        self.later()
        self.supervisor()
        self.status(halt="halt file 'C:\\AI Agent\\Zapp\\AGENT_HALTED.txt' present (an order or holding could not be verified)")
        self.put("Zapp/AGENT_HALTED.txt", "halted\n")
        self.append("Zapp/agent_log.txt", "2026-11-26 02:00:00,100 [INFO] [ALERT] 🛑 AGENT HALTED: no new buys: AAA-USD stop order "
                    f"{FAKE_ID} could not be cancelled; cancel it in the Robinhood app | Check the Robinhood app\n")
        ctx = self.run_look()
        self.assertEqual(self.keys(ctx), {"zapp.halted"})
        f = self.find(ctx, "zapp.halted")
        self.assertEqual(f.level, "critical")
        self.assertIn("AAA-USD stop order", f.detail)
        self.assertNotIn(FAKE_ID, self.text(ctx))
        self.assertIn("HALTED", ctx.agents["Zapp"]["words"])
        ctx = self.run_look(self.later(10))            # still said on the next look, with the reason kept
        self.assertIn("AAA-USD stop order", self.find(ctx, "zapp.halted").detail)

    def test_halt_file_on_first_look_flags(self):
        self.put("Zapp/AGENT_HALTED.txt", "halted\n")
        ctx = self.run_look(first_run=True)
        self.assertEqual(self.keys(ctx, "critical"), {"zapp.halted"})

    def test_halted_log_line_without_file_is_an_event(self):
        self.run_look(first_run=True)
        self.later()
        self.supervisor(); self.status()
        self.append("Zapp/agent_log.txt", "2026-11-26 02:00:00,100 [INFO] [ALERT] 🛑 AGENT HALTED: no new buys: something\n")
        ctx = self.run_look()
        self.assertEqual(len(self.keys(ctx, "critical")), 1)
        self.assertTrue(next(iter(self.keys(ctx))).startswith("zapp.log.halted."))

    def test_manual_review_is_critical(self):
        self.status(halt="AAA-USD need manual review (unreadable order)")
        self.assertEqual(self.keys(self.run_look(), "critical"), {"zapp.halted"})

    def test_own_safety_rule_is_a_warning(self):
        self.status(halt="daily loss limit hit (day PnL -29.68 <= -16.87)")
        ctx = self.run_look()
        f = self.find(ctx, "zapp.halt")
        self.assertEqual((f.level, f.confirm), ("warning", 2))
        self.assertIn("daily loss limit", f.detail)
        self.assertIn("not buying", ctx.agents["Zapp"]["words"])

    def test_owner_switches_are_only_noted(self):
        self.put("Zapp/KILL_SWITCH", "")
        self.put("Zapp/AGENT_PAUSED.txt", "")
        self.status(halt="kill switch file 'C:\\AI Agent\\Zapp\\KILL_SWITCH' present")
        ctx = self.run_look()
        self.assertEqual(self.keys(ctx), {"zapp.killswitch", "zapp.paused"})
        self.assertEqual(self.loud(ctx), set())
        self.assertIn("kill switch on", ctx.agents["Zapp"]["words"])
        (self.root / "Zapp/KILL_SWITCH").unlink()
        self.status(halt="paused from Discord (send !resume)")
        ctx = self.run_look()
        self.assertEqual(self.keys(ctx), {"zapp.paused"})


class TestPositions(ZappCase):
    def test_no_stop_needs_three_fresh_looks(self):
        bare = [position("AAA", on_rh=False), position("BBB")]
        self.status(positions=bare)
        self.assertEqual(self.run_look().findings, [])
        self.assertEqual(self.run_look().findings, [])           # same status file read again does not count
        self.later(); self.supervisor(); self.status(positions=bare)
        self.assertEqual(self.run_look().findings, [])
        self.later(); self.supervisor(); self.status(positions=bare)
        ctx = self.run_look()
        f = self.find(ctx, "zapp.nostop")
        self.assertEqual(f.level, "critical")
        self.assertIn("AAA", f.title)
        self.assertNotIn("BBB", f.title)
        self.later(); self.supervisor(); self.status()          # the stop is back
        self.assertEqual(self.run_look().findings, [])
        self.later(); self.supervisor(); self.status(positions=bare)
        self.assertEqual(self.run_look().findings, [])           # the count starts again

    def test_a_blip_between_stop_moves_is_quiet(self):
        for on_rh in (False, True, False, False, True, False):
            self.later(); self.supervisor(); self.status(positions=[position("AAA", on_rh=on_rh)])
            self.assertEqual(self.run_look().findings, [])

    def test_not_held_or_selling_or_paper_is_quiet(self):
        rows = [position("AAA", on_rh=False, status="pending_buy"), position("BBB", on_rh=False, selling=True),
                position("CCC", on_rh=False, qty=0), position("DDD", on_rh=None), {"coin": "EEE", "status": "open"}]
        for _ in range(5):
            self.later(); self.supervisor(); self.status(positions=rows)
            self.assertEqual(self.run_look().findings, [])
        for _ in range(5):
            self.later(); self.supervisor(mode="paper"); self.status(mode="paper", positions=[position("AAA", on_rh=False)])
            ctx = self.run_look()
            self.assertIsNone(self.find(ctx, "zapp.nostop"))

    def test_budget_and_exposure(self):
        self.status(exposure=3050.0, budget_now=3059.0)
        self.assertEqual(self.run_look().findings, [])           # inside the 2% tolerance
        self.status(exposure=3100.0, budget_now=3200.0)
        ctx = self.run_look()
        self.assertEqual(self.keys(ctx), {"zapp.exposure", "zapp.budget"})
        self.assertEqual(self.find(ctx, "zapp.exposure").confirm, 2)
        self.assertIn("$3,100.00", self.find(ctx, "zapp.exposure").detail)

    def test_day_buys(self):
        self.status(day_buys=19)
        self.assertEqual(self.run_look().findings, [])
        self.status(day_buys=20)
        self.assertEqual(self.find(self.run_look(), "zapp.buys").level, "warning")
        self.status(day_buys=30)
        self.assertEqual(self.find(self.run_look(), "zapp.buys").level, "warning")
        self.status(day_buys=31)
        self.assertEqual(self.find(self.run_look(), "zapp.buys").level, "critical")
        self.status(day_buys=8, max_buys=8)                     # a low limit of his own: at the limit is a warning
        self.assertEqual(self.find(self.run_look(), "zapp.buys").level, "warning")


class TestTrades(ZappCase):
    def start(self):
        self.assertEqual(self.run_look(first_run=True).findings, [])
        self.later(); self.supervisor(); self.status()

    def test_history_is_never_replayed(self):
        self.put("Zapp/trades_live.csv", HEADER + buy(usd=5000) + sell(pnl=-900) + buy(usd=40) * 12)
        self.start()
        self.assertEqual(self.run_look().findings, [])

    def test_ordinary_trades_are_quiet(self):
        self.start()
        self.append("Zapp/trades_live.csv", buy(usd=51.5) + buy("BBB-USD", usd=24.3) + sell(pnl=-2.9) + sell(pnl=0.4)
                    + f"{T_RECENT},live,STOP_PLACED,AAA-USD,10,5,2499.0,,,,{FAKE_ID}\n"
                    + f"{T_RECENT},live,MANAGE_START,XRP-USD,1900,1.3,2566.44,,,,\n")
        self.assertEqual(self.run_look().findings, [])

    def test_buy_above_the_order_limit_is_critical_once(self):
        self.start()
        self.append("Zapp/trades_live.csv", buy(usd=254.0))      # inside the 2% tolerance, but large: warning only
        ctx = self.run_look()
        self.assertEqual(len(self.keys(ctx, "critical")), 0)
        self.later()
        self.append("Zapp/trades_live.csv", buy(usd=400.0, when="2026-11-26T10:03:00+00:00"))
        ctx = self.run_look()
        crit = [f for f in ctx.findings if f.level == "critical"]
        self.assertEqual(len(crit), 1)
        self.assertEqual(crit[0].kind, "event")
        self.assertIn("$400.00", crit[0].title)
        self.assertIn("$250.00", crit[0].detail)
        self.assertNotIn(FAKE_ID, self.text(ctx))
        self.assertNotIn("1111", self.text(ctx))
        self.assertEqual(len([f for f in ctx.findings if f.key.startswith("zapp.buy.")]), 1)   # not also "unusually large"
        self.assertEqual(self.run_look(self.later()).findings, [])

    def test_unusually_large_buy_versus_history(self):
        self.start()
        self.append("Zapp/trades_live.csv", buy(usd=74.0))       # +50% is not enough (k = 5 yardsticks)
        self.assertEqual(self.run_look().findings, [])
        self.later()
        self.append("Zapp/trades_live.csv", buy("BBB-USD", usd=240.0))
        ctx = self.run_look()
        big = [f for f in ctx.findings if f.key.startswith("zapp.buy.big.")]
        self.assertEqual(len(big), 1)
        self.assertEqual((big[0].level, big[0].kind), ("warning", "event"))
        self.assertIn("BBB", big[0].title)

    def test_small_buys_are_never_unusual(self):
        self.put("Zapp/trades_live.csv", HEADER + buy(usd=2.0) * 20)
        self.start()
        self.append("Zapp/trades_live.csv", buy(usd=9.0))        # 4.5x the median but under the absolute floor
        self.assertEqual(self.run_look().findings, [])

    def test_seed_uses_only_real_buys(self):
        self.put("Zapp/trades_live.csv", HEADER + buy(usd=50.0) * 12
                 + f"{T_RECENT},live,MANAGE_START,XRP-USD,1900,1.3,2566.44,,,,\n" * 30
                 + f"{T_RECENT},paper,BUY,AAA-USD,10,5,2000,,,,\n" * 30)
        self.start()
        self.assertEqual(self.state["series"]["zapp.buy_usd"], [50.0] * 12)
        self.append("Zapp/trades_live.csv", buy(usd=230.0))
        self.assertEqual(len(self.loud(self.run_look())), 1)

    def test_same_coin_bought_too_often(self):
        self.start()
        self.append("Zapp/trades_live.csv", buy(usd=50) * 4)
        self.assertEqual(self.run_look().findings, [])
        self.later()
        self.append("Zapp/trades_live.csv", buy(usd=50) + buy("BBB-USD", usd=50))
        ctx = self.run_look()
        self.assertEqual(self.keys(ctx), {"zapp.samecoin.AAA-USD"})
        f = self.find(ctx, "zapp.samecoin.AAA-USD")
        self.assertEqual((f.level, f.kind), ("warning", "flag"))
        self.assertIn("5 times", f.title)
        self.assertEqual(self.keys(self.run_look(self.later())), {"zapp.samecoin.AAA-USD"})    # held while true
        self.later(3700); self.supervisor(); self.status()
        self.put("Zapp/data/quotes/2026-11-26.csv.gz", b"x", mtime=self.now - 30)
        self.assertEqual(self.run_look().findings, [])

    def test_large_loss(self):
        self.start()
        self.append("Zapp/trades_live.csv", sell(pnl=-12.0))     # under 5 x $3 away from the usual -2
        self.assertEqual(self.run_look().findings, [])
        self.later()
        self.append("Zapp/trades_live.csv", sell(pnl=-45.0) + sell("BBB-USD", pnl=30.0))
        ctx = self.run_look()
        self.assertEqual(len(ctx.findings), 1)
        self.assertEqual(ctx.findings[0].level, "warning")
        self.assertIn("-$45.00", ctx.findings[0].title)

    def test_journal_shrinking_is_said_once_and_not_replayed(self):
        self.start()
        self.put("Zapp/trades_live.csv", HEADER + buy(usd=4000.0))
        ctx = self.run_look()
        self.assertEqual(len(ctx.findings), 1)
        self.assertTrue(ctx.findings[0].key.startswith("zapp.trades.shrunk."))
        self.assertEqual(self.run_look(self.later()).findings, [])

    def test_old_rows_are_not_news(self):
        self.start()
        self.append("Zapp/trades_live.csv", buy(usd=4000.0, when="2026-11-01T00:00:00+00:00"))
        self.assertEqual(self.run_look().findings, [])

    def test_own_brake_rows_are_info(self):
        self.start()
        self.append("Zapp/trades_live.csv", f"{T_RECENT},live,STREAK_PAUSE,,,,,,,6 losses in a row,\n")
        ctx = self.run_look()
        self.assertEqual([f.level for f in ctx.findings], ["info"])


class TestLogAndFiles(ZappCase):
    def start(self):
        self.assertEqual(self.run_look(first_run=True).findings, [])
        self.later(); self.supervisor(); self.status()

    def log(self, *lines):
        self.append("Zapp/agent_log.txt", "".join(line + "\n" for line in lines))

    def test_old_log_is_not_replayed(self):
        self.put("Zapp/agent_log.txt", "2026-10-22 19:07:42,128 [ERROR] RH API GET /x/ -> 401: Signature is invalid\n" * 50)
        self.start()
        self.assertEqual(self.run_look().findings, [])

    def test_critical_phrases(self):
        cases = {
            "nostop": "2026-11-26 02:00:00,100 [WARNING] Stopped. 2 open position(s) left open. NOT protected by an exchange stop: AAA-USD",
            "failing": "2026-11-26 02:00:00,100 [INFO] [ALERT] 🛑 Zapp is repeatedly failing: Exits are NOT being checked",
            "preflight": "2026-11-26 02:00:00,100 [ERROR] LIVE PREFLIGHT FAILED: no account is locked in yet.",
            "keys": "2026-11-26 02:00:00,100 [ERROR] RH API GET /api/v1/crypto/trading/trading_pairs/ -> 401: Signature is invalid: x",
        }
        for slug, line in cases.items():
            self.state.clear(); self.state["state_version"] = 1
            self.start()
            self.log(line)
            ctx = self.run_look()
            self.assertEqual([f.level for f in ctx.findings], ["critical"], slug)
            self.assertTrue(ctx.findings[0].key.startswith(f"zapp.log.{slug}."), slug)
            self.assertEqual(ctx.findings[0].kind, "event")
            self.assertNotIn("02:00:00", ctx.findings[0].detail)

    def test_discord_off_and_429_are_warnings(self):
        self.start()
        self.log("2026-11-26 02:00:00,100 [ERROR] Discord commands turned OFF: the bot token was rejected (HTTP 401). Trading is unaffected.",
                 "2026-11-26 02:00:01,100 [ERROR] RH API GET /api/v1/x/ -> 429: Too Many Requests")
        ctx = self.run_look()
        self.assertEqual(sorted(f.key.split(".")[2] for f in ctx.findings), ["discord", "ratelimit"])
        self.assertEqual(self.keys(ctx, "critical"), set())

    def test_bare_429_in_the_clock_and_cancel_pairs_are_benign(self):
        self.start()
        pair = [f"2026-11-26 02:00:0{i},429 [ERROR] RH API POST /api/v2/crypto/trading/orders/{FAKE_ID}/cancel/ -> 400: "
                '{"type":"validation_error","errors":[{"detail":"This order cannot be canceled"}]}' for i in range(9)]
        pair += [f"2026-11-26 02:00:1{i},429 [ERROR] RH API POST /api/v1/crypto/trading/orders/{FAKE_ID}/cancel/ -> 404: Not found." for i in range(9)]
        pair += ["2026-11-26 02:00:30,429 [INFO] Bought 429 units; total 401 coins"]
        self.log(*pair)
        self.assertEqual(self.run_look().findings, [])

    def test_one_alert_per_phrase_per_hour_and_no_ids(self):
        self.start()
        self.log(*[f"2026-11-26 02:00:0{i},100 [ERROR] RH API GET /x/{FAKE_ID}/ -> 401: Signature is invalid token=abcdef123456789" for i in range(6)])
        ctx = self.run_look()
        self.assertEqual(len(ctx.findings), 1)
        self.assertIn("5 more", ctx.findings[0].detail)
        self.assertNotIn(FAKE_ID, self.text(ctx))
        self.assertNotIn("abcdef123456789", self.text(ctx))
        key = ctx.findings[0].key
        self.later(60)
        self.log("2026-11-26 02:01:00,100 [ERROR] RH API GET /x/ -> 401: Signature is invalid")
        self.assertEqual(self.run_look().findings[0].key, key)       # same hour, same key: the engine posts it once

    def test_error_rate(self):
        self.start()
        self.log(*[f"2026-11-26 02:00:{i:02d},100 [ERROR] Something odd {i}" for i in range(10)])
        self.assertEqual(self.run_look().findings, [])
        self.later()
        self.log("2026-11-26 02:03:00,100 [ERROR] Something odd again")
        ctx = self.run_look()
        self.assertEqual(self.keys(ctx), {"zapp.log.errors"})
        self.assertEqual(self.find(ctx, "zapp.log.errors").level, "warning")
        self.later(3700); self.supervisor(); self.status()
        self.put("Zapp/data/quotes/2026-11-26.csv.gz", b"x", mtime=self.now - 30)
        self.assertEqual(self.run_look().findings, [])

    def test_log_rotation_does_not_crash_or_replay_much(self):
        self.start()
        self.put("Zapp/agent_log.txt", "2026-11-26 02:00:00,100 [INFO] fresh file after rotation\n")
        self.assertEqual(self.run_look().findings, [])

    def test_duplicate_log_alerts_are_dropped_when_a_flag_says_it(self):
        self.start()
        self.status(errors=6)
        self.log("2026-11-26 02:00:00,100 [INFO] [ALERT] 🛑 Zapp is repeatedly failing: Exits are NOT being checked")
        self.assertEqual(self.keys(self.run_look()), {"zapp.errors"})

    def test_crash_files_growing(self):
        self.start()
        self.put("Zapp/data/agent_errors.txt", "Traceback (most recent call last):\n  File x\n"
                 f"ValueError: bad order {FAKE_ID} account=12345678\n\n")
        ctx = self.run_look()
        self.assertEqual(len(ctx.findings), 1)
        f = ctx.findings[0]
        self.assertEqual((f.level, f.kind), ("warning", "event"))
        self.assertIn("ValueError: bad order", f.detail)
        self.assertNotIn(FAKE_ID, f.detail)
        self.assertNotIn("12345678", f.detail)
        self.assertEqual(self.run_look(self.later()).findings, [])
        self.put("Zapp/data/supervisor_console.txt", "oops\n")
        ctx = self.run_look(self.later())
        self.assertEqual(len(ctx.findings), 1)
        self.assertIn("supervisor", ctx.findings[0].title)

    def test_crash_file_already_full_on_first_look_is_history(self):
        self.put("Zapp/data/agent_errors.txt", "old trace\n")
        self.start()
        self.assertEqual(self.run_look().findings, [])

    def test_new_last_fatal(self):
        self.start()
        self.put("Zapp/data/last_fatal.json", {"time": self.now - 40, "message": "LIVE PREFLIGHT FAILED: no account is locked in yet.\nNo orders were placed. account 12345678"})
        self.log("2026-11-26 02:00:00,100 [ERROR] LIVE PREFLIGHT FAILED: no account is locked in yet.")
        ctx = self.run_look()
        self.assertEqual(len(ctx.findings), 1)                    # the log line is not reported a second time
        f = ctx.findings[0]
        self.assertEqual((f.level, f.kind), ("critical", "event"))
        self.assertIn("LIVE PREFLIGHT FAILED", f.detail)
        self.assertNotIn("12345678", f.detail)
        self.assertEqual(self.run_look(self.later()).findings, [])

    def test_last_fatal_appearing_for_the_first_time(self):
        (self.root / "Zapp/data/last_fatal.json").unlink()
        self.start()
        self.put("Zapp/data/last_fatal.json", {"time": self.now - 40, "message": "x"})
        self.assertEqual(self.keys(self.run_look(), "critical").__len__(), 1)

    def test_quotes_stale(self):
        self.put("Zapp/data/quotes/2026-11-26.csv.gz", b"x", mtime=NOW - 1000)
        ctx = self.run_look()
        f = self.find(ctx, "zapp.quotes")
        self.assertEqual((f.level, f.confirm, f.stale), ("warning", 2, True))
        self.put("Zapp/zapp_settings.json", {"record_quotes": False})
        self.assertIsNone(self.find(self.run_look(), "zapp.quotes"))

    def test_quotes_just_after_utc_midnight_and_never_recorded(self):
        (self.root / "Zapp/data/quotes/2026-11-26.csv.gz").unlink()
        self.assertEqual(self.run_look().findings, [])           # no quotes at all: nothing to compare
        self.put("Zapp/data/quotes/2026-11-25.csv.gz", b"x", mtime=NOW - 40)
        self.assertEqual(self.run_look().findings, [])           # yesterday's file is still fresh


class TestSettings(ZappCase):
    def test_settings_change_is_info_with_no_values(self):
        self.assertEqual(self.run_look(first_run=True).findings, [])
        self.later(); self.supervisor(); self.status()
        self.put("Zapp/zapp_settings.json", {"allowed_account": "ACC999999999", "discord_owner_id": "999999999999999999",
                                             "strategy": "secretplan", "record_quotes": True})
        ctx = self.run_look()
        self.assertEqual(len(ctx.findings), 1)
        f = ctx.findings[0]
        self.assertEqual((f.level, f.kind, f.title), ("info", "event", "Zapp's settings file was changed"))
        for private in ("ACC999999999", "999999999999999999", "secretplan"):
            self.assertNotIn(private, self.text(ctx))
            self.assertNotIn(private, json.dumps(self.state))
        self.assertEqual(self.run_look(self.later()).findings, [])

    def test_half_written_settings_are_ignored(self):
        self.run_look(first_run=True)
        self.put("Zapp/zapp_settings.json", '{"allowed_')
        self.put("Zapp/coin_settings.json", "")
        self.assertEqual(self.run_look(self.later(10, refresh=False)).findings, [])

    def test_limit_raised_is_a_warning_and_lowered_is_info(self):
        self.run_look(first_run=True)
        self.later(); self.supervisor(); self.status()
        self.put("Zapp/coin_settings.json", {"limits": {"max_order_usd": 100.0, "max_agent_exposure_usd": 3000.0, "max_buys_per_day": 30}})
        ctx = self.run_look()
        self.assertEqual([f.level for f in ctx.findings], ["info"])
        self.later(); self.supervisor(); self.status()
        self.put("Zapp/coin_settings.json", {"limits": {"max_order_usd": 400.0, "max_agent_exposure_usd": 3000.0, "max_buys_per_day": 30}})
        ctx = self.run_look()
        self.assertEqual(sorted(f.level for f in ctx.findings), ["info", "warning"])
        warn = [f for f in ctx.findings if f.level == "warning"][0]
        self.assertIn("$100.00 to $400.00", warn.detail)

    def test_mode_change(self):
        self.supervisor(mode="paper"); self.status(mode="paper")
        ctx = self.run_look(first_run=True)
        self.assertEqual(ctx.findings, [])
        self.assertIn("practice mode", ctx.agents["Zapp"]["words"])
        self.later(); self.supervisor(); self.status()
        ctx = self.run_look()
        self.assertEqual([(f.level, f.kind) for f in ctx.findings], [("warning", "event")])
        self.assertIn("real-money", ctx.findings[0].title)
        self.later(); self.supervisor(mode="paper"); self.status(mode="paper")
        ctx = self.run_look()
        self.assertEqual([(f.level, f.kind) for f in ctx.findings], [("info", "event")])


class TestWording(ZappCase):
    def test_no_private_text_or_dashes_anywhere(self):
        """Drive many findings at once and check none leaks ids, the account suffix or an em-dash."""
        self.run_look(first_run=True)
        self.later()
        self.supervisor(restarts=2, last_exit=1, message="note 123456789012")
        self.status(errors=4, exposure=4000.0, budget_now=4000.0, day_buys=31,
                    halt="daily loss limit hit (day PnL -29.68 <= -16.87)")
        self.put("Zapp/KILL_SWITCH", "")
        self.append("Zapp/trades_live.csv", buy(usd=999.0) + sell(pnl=-80.0))
        self.append("Zapp/agent_log.txt", f"2026-11-26 02:00:00,100 [ERROR] RH API GET /o/{FAKE_ID}/ -> 401: Signature is invalid\n")
        self.put("Zapp/data/agent_errors.txt", f"KeyError: {FAKE_ID}\n")
        ctx = self.run_look()
        self.assertGreaterEqual(len(ctx.findings), 8)
        text = self.text(ctx)
        for private in (FAKE_ID, "9876", "123456789012", "ACC123456789", "123456789012345678", "\u2014"):
            self.assertNotIn(private, text)
        for f in ctx.findings:
            self.assertEqual(f.agent, "Zapp")
            self.assertIn(f.level, ("critical", "warning", "info"))
            self.assertTrue(f.title and f.detail and f.where)
            self.assertNotIn(".json", f.title)
            self.assertTrue(f.where.startswith("C:\\AI Agent\\Zapp"), f.where)


if __name__ == "__main__":
    unittest.main()
