import json
import unittest

from smith import __version__, engine, notify, util
from tests.helpers import NOW, FleetCase

HOOK = "https://discord.com/api/webhooks/123456789012345678/abcDEF_ghi-JKL"


class Recorder(notify.Notifier):
    """A notifier that records instead of posting."""

    def __init__(self, outcome="sent"):
        super().__init__({"SMITH_DISCORD_WEBHOOK": HOOK})
        self.outcome = outcome
        self.messages = []

    def send(self, text):
        if self.outcome == "sent":
            self.messages.append(notify.safe_text(text))
        else:
            self.last_problem = "test problem"
        return self.outcome


def checks_from(fn):
    return [("test", None, fn)]


class EngineTests(FleetCase):
    def tick(self, fn, now, notifier=None):
        return engine.tick(self.home, root=self.root, now=now, notifier=notifier or self.rec, checks=checks_from(fn), quiet=True)

    def setUp(self):
        super().setUp()
        self.rec = Recorder()

    def test_first_look_says_hello_once(self):
        self.tick(lambda ctx: None, NOW)
        self.tick(lambda ctx: None, NOW + 120)
        hellos = [m for m in self.rec.messages if "On watch" in m]
        self.assertEqual(len(hellos), 1)
        self.assertIn("watch-only", hellos[0])

    def test_hello_waits_until_discord_is_set_up(self):
        off = notify.Notifier({})                       # no web hook yet: everything is "off"
        self.tick(lambda ctx: None, NOW, notifier=off)
        self.tick(lambda ctx: None, NOW + 120)          # now Discord works
        self.assertEqual(len([m for m in self.rec.messages if "On watch" in m]), 1)
        self.tick(lambda ctx: None, NOW + 240)
        self.assertEqual(len([m for m in self.rec.messages if "On watch" in m]), 1)

    def test_alerts_open_in_smith_manner_but_stay_plain(self):
        self.tick(lambda ctx: None, NOW)
        self.tick(lambda ctx: ctx.flag("t.k", "Smith", "critical", "A COPY of the token is lying around", "Delete it."),
                  NOW + 120)
        alert = [m for m in self.rec.messages if "lying around" in m][0]
        self.assertTrue(alert.startswith("🕶️ *"))
        self.assertIn("Delete it.", alert)

    def test_flag_opens_once_then_clears(self):
        on = {"v": True}

        def check(ctx):
            if on["v"]:
                ctx.flag("t.halt", "Zapp", "critical", "Zapp has stopped itself", "detail")

        for i in range(4):
            self.tick(check, NOW + 120 * i)
        opened = [m for m in self.rec.messages if "Zapp has stopped itself" in m and "cleared" not in m and "On watch" not in m]
        self.assertEqual(len(opened), 1)
        on["v"] = False
        self.tick(check, NOW + 600)
        self.assertFalse(any("cleared" in m for m in self.rec.messages))  # one missing look is not enough
        self.tick(check, NOW + 720)
        self.assertTrue(any("cleared" in m and "Zapp has stopped itself" in m for m in self.rec.messages))

    def test_confirm_needs_looks_in_a_row(self):
        seq = iter([True, False, True, True])

        def check(ctx):
            if next(seq):
                ctx.flag("t.blip", "Meowth", "warning", "Blip", confirm=2)

        for i in range(3):
            self.tick(check, NOW + 120 * i)
            self.assertFalse(any("Blip" in m for m in self.rec.messages))
        self.tick(check, NOW + 360)
        self.assertTrue(any("Blip" in m for m in self.rec.messages))

    def test_critical_repeats_after_six_hours_warning_does_not(self):
        def check(ctx):
            ctx.flag("t.c", "Zapp", "critical", "Crit")
            ctx.flag("t.w", "Zapp", "warning", "Warn")

        self.tick(check, NOW)
        self.tick(check, NOW + 3 * 3600 + 1)   # grace after a long gap does not hide non-stale flags
        self.tick(check, NOW + 6 * 3600 + 5)
        self.assertEqual(sum("STILL OPEN" in m and "Crit" in m for m in self.rec.messages), 1)
        self.assertEqual(sum("Warn" in m for m in self.rec.messages if "Open flags" not in m), 1)

    def test_event_posts_once(self):
        def check(ctx):
            ctx.event("t.order.1", "Meowth", "critical", "An order was above your limit")

        for i in range(3):
            self.tick(check, NOW + 120 * i)
        self.assertEqual(sum("above your limit" in m for m in self.rec.messages), 1)

    def test_info_waits_for_daily_summary(self):
        def check(ctx):
            ctx.event("t.info.1", "Key", "info", "Key was restarted")

        self.tick(lambda ctx: None, NOW - 120)   # the hello look
        self.tick(check, NOW)
        self.tick(check, NOW + 120)
        self.assertFalse(any("Key was restarted" in m for m in self.rec.messages))
        self.tick(lambda ctx: None, NOW + 86400 + 3600 * 9)   # a later day; one of these two looks is
        self.tick(lambda ctx: None, NOW + 86400 + 3600 * 21)  # after 08:00 whatever the PC's time zone
        self.assertTrue(any("Daily report" in m and "Key was restarted" in m for m in self.rec.messages))

    def test_stale_flags_ignored_just_after_waking(self):
        def check(ctx):
            ctx.flag("t.stale", "Zapp", "critical", "Zapp has gone quiet", stale=True)
            ctx.flag("t.real", "Zapp", "critical", "Zapp is halted")

        self.tick(lambda ctx: None, NOW)
        self.tick(check, NOW + 8 * 3600)           # PC was asleep 8 hours
        self.assertFalse(any("gone quiet" in m for m in self.rec.messages))
        self.assertTrue(any("is halted" in m for m in self.rec.messages))
        self.tick(check, NOW + 8 * 3600 + 400)     # grace over
        self.assertTrue(any("gone quiet" in m for m in self.rec.messages))

    def test_broken_check_does_not_silence_others(self):
        def bad(ctx):
            raise RuntimeError("boom token=abcdef123456")

        def good(ctx):
            ctx.flag("t.good", "Zapp", "critical", "Real problem")

        engine.tick(self.home, root=self.root, now=NOW, notifier=self.rec,
                    checks=[("bad", None, bad), ("good", None, good)], quiet=True)
        self.assertTrue(any("Real problem" in m for m in self.rec.messages))
        self.assertFalse(any("abcdef123456" in m for m in self.rec.messages))

    def test_caps_and_outbox(self):
        self.cfg_write({"alerts": {"max_messages_per_tick": 1, "max_messages_per_day": 3}})
        n = [0]

        def check(ctx):
            n[0] += 1
            ctx.event(f"t.e.{n[0]}", "Zapp", "warning", f"Event {n[0]}")

        for i in range(8):
            self.tick(check, NOW + 120 * i)
        self.assertEqual(len(self.rec.messages), 3)   # the daily cap holds
        state = json.loads((self.home / "data" / "state.json").read_text())
        self.assertGreater(len(state["outbox"]), 0)   # the rest wait, they are not lost

    def cfg_write(self, cfg):
        lines = []
        for section, values in cfg.items():
            lines.append(f"[{section}]")
            for key, value in values.items():
                lines.append(f"{key} = {json.dumps(value)}")
        (self.home / "config.toml").write_text("\n".join(lines) + "\n")

    def test_unsent_messages_kept_when_discord_is_down(self):
        down = Recorder("retry")

        def check(ctx):
            ctx.flag("t.x", "Zapp", "critical", "Halted")

        self.tick(check, NOW, notifier=down)
        self.assertEqual(self.rec.messages, [])
        self.tick(check, NOW + 120)
        self.assertTrue(any("Halted" in m for m in self.rec.messages))

    def test_broken_hook_leaves_a_note_file(self):
        self.tick(lambda ctx: ctx.flag("t.x", "Zapp", "critical", "Halted"), NOW, notifier=Recorder("broken"))
        self.assertTrue((self.home / "DISCORD_NEEDS_ATTENTION.txt").exists())
        self.tick(lambda ctx: None, NOW + 120)
        self.assertFalse((self.home / "DISCORD_NEEDS_ATTENTION.txt").exists())

    def test_same_problem_is_not_said_twice(self):
        def check(ctx):
            ctx.flag("heartbeat.Zapp.stale", "Zapp", "critical", "Zapp looks like it has stopped running")
            ctx.flag("zapp.down", "Zapp", "critical", "Zapp is not running")

        result = self.tick(check, NOW)
        self.assertEqual({f.key for f in result["findings"]}, {"zapp.down"})

    def test_paused_checks_nothing_but_keeps_heartbeat(self):
        (self.home / "PAUSED").write_text("")
        called = []
        self.tick(lambda ctx: called.append(1), NOW)
        self.assertEqual(called, [])
        health = json.loads((self.home / "health.json").read_text())
        self.assertTrue(health["paused"])
        self.assertEqual(util.parse_iso(health["ts"]), NOW)

    def test_health_and_status_written(self):
        self.tick(lambda ctx: ctx.flag("t.x", "Zapp", "critical", "Halted"), NOW)
        health = json.loads((self.home / "health.json").read_text())
        self.assertEqual(health["version"], __version__)
        status = json.loads((self.home / "data" / "status.json").read_text())
        self.assertEqual(status["open_critical"], 1)

    def test_missing_fleet_folder_is_reported(self):
        engine.tick(self.home, root=self.root / "nope", now=NOW, notifier=self.rec, checks=checks_from(lambda c: None), quiet=True)
        self.assertTrue(any("cannot find the fleet folder" in m for m in self.rec.messages))

    def test_damaged_memory_starts_fresh(self):
        (self.home / "data").mkdir()
        (self.home / "data" / "state.json").write_text("{not json")
        self.tick(lambda ctx: None, NOW)
        self.assertTrue(any(p.name.startswith("state.damaged-") for p in (self.home / "data").iterdir()))

    def test_no_webhook_means_log_only_and_no_crash(self):
        result = engine.tick(self.home, root=self.root, now=NOW, notifier=notify.Notifier({}),
                             checks=checks_from(lambda ctx: ctx.flag("t.x", "Zapp", "critical", "Halted")), quiet=True)
        self.assertEqual(result["delivery"]["sent"], 0)
        self.assertIn("Halted", (self.home / "data" / "flags.jsonl").read_text())

    def test_new_lines_starts_at_end_and_follows(self):
        log = self.put("Zapp/agent_log.txt", "old line\n")
        ctx = self.ctx()
        self.assertEqual(ctx.new_lines("z", log), [])
        self.append("Zapp/agent_log.txt", "new one\nhalf")
        self.assertEqual(self.ctx().new_lines("z", log), ["new one"])
        self.append("Zapp/agent_log.txt", " done\n")
        self.assertEqual(self.ctx().new_lines("z", log), ["half done"])
        log.write_text("fresh\n")  # the file was restarted
        self.assertEqual(self.ctx().new_lines("z", log), ["fresh"])


if __name__ == "__main__":
    unittest.main()
