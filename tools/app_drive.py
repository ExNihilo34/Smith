"""Uses Smith's desktop app the way a person would, step by step, and says what worked.

    python -B tools\\app_drive.py <Smith home> [--show] [--no-jobs]

For the check after an update ("launch it, use every feature"). It opens the real app on the real Smith home and
walks through it: every screen, every filter, search, opening every flag, copy, show in folder, accept and take back,
pause and resume, Look now and the self-check, the charts, the hints, What's new.

What it changes, and puts back before it ends:
  * one flag is accepted for 7 days and taken back at once (data\\triage.json is compared before and after);
  * Smith is paused and resumed at once.
What it never does on the real home, because it would not be yours to undo or would reach outside the PC:
  * send the Discord test message;
  * switch fixing on, approve startup items, undo a fix. Those three are used on a throwaway copy of Smith's
    memory instead (no key file is copied: only data\\status.json, state.json and triage.json).

--show      let the window be seen while it is driven (default: it stays hidden)
--no-jobs   skip Look now and the self-check (each starts a real Smith command and takes some seconds)
Exit code 0 when every step worked, 1 otherwise.
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import time
import tkinter as tk
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from smith import api  # noqa: E402
from smith.app import ui, window  # noqa: E402


def _walk(widget):
    for child in widget.winfo_children():
        yield child
        yield from _walk(child)


def _texts(widget) -> list[str]:
    return [str(w.cget("text")) for w in _walk(widget) if isinstance(w, tk.Label) and w.cget("text")]


def _read(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


class Drive:
    def __init__(self, home, say=print):
        self.home, self.say, self.rows = Path(home), say, []

    def step(self, name: str, fn):
        try:
            words = fn()
            ok = words is not False
        except Exception as exc:                       # a step must never stop the ones after it
            ok, words = False, f"{type(exc).__name__}: {exc}"
        self.rows.append((name, ok, "" if words in (None, True, False) else str(words)))
        self.say(f"{'ok  ' if ok else 'FAIL'}  {name}" + (f"  ({self.rows[-1][2]})" if self.rows[-1][2] else ""))
        return ok

    # ------------------------------------------------------------------ the real home: only what can be put back
    def real_home(self, show: bool, jobs: tuple):
        home = self.home
        errors_before = (home / "logs" / "app_error.log").stat().st_size if (home / "logs" / "app_error.log").exists() else 0
        app = window.App(home, visible=show)
        app.confirm = lambda *_a, **_k: True            # the yes/no windows: answer yes, like a person who means it
        copied = []
        app.root.clipboard_clear = lambda: copied.clear()
        app.root.clipboard_append = copied.append       # the owner's clipboard is not touched
        pump = lambda: (app.root.update_idletasks(), app.root.update())     # noqa: E731
        try:
            app.refresh(force=True)
            snap = app.snap
            self.step("the app opens and has read a finished look", lambda: snap["ok"] or False)

            def screens():
                for name, _title, _glyph in window.SCREENS:
                    app.show(name)
                    pump()
                    if not app.scroll.body.winfo_children():
                        raise AssertionError(f"{name} is empty")
                return f"{len(window.SCREENS)} screens"
            self.step("every screen draws", screens)

            def filters():
                seen = []
                for key, _label in window.FILTERS:
                    app.flag_filter = key
                    app.show("flags")
                    pump()
                    seen.append(f"{key} {len(api.filter_flags(app.snap['flags'], key))}")
                app.flag_filter = "open"
                return ", ".join(seen)
            self.step("every filter on Flags works", filters)

            def open_all():
                app.expanded = {f["key"] for f in app.snap["flags"]}
                for key in ("open", "info", "accepted"):
                    app.flag_filter = key
                    app.show("flags")
                    pump()
                texts = _texts(app.scroll.body)
                app.expanded = set()
                app.flag_filter = "open"
                app.show("flags")
                return f"{len(app.snap['flags'])} flags opened" if texts else False
            self.step("every flag opens and shows its details", open_all)

            live = [f for f in app.snap["flags"] if not f["accepted"]]
            if live:
                word = next((w for w in live[0]["title"].split() if len(w) > 4), live[0]["title"].split()[0])

                def search():
                    app.show("flags")
                    app.set_search(word)
                    pump()
                    found = api.search_flags(api.filter_flags(app.snap["flags"], app.flag_filter), word)
                    app.set_search("")
                    pump()
                    return f"'{word}' finds {len(found)}" if found else False
                self.step("search finds a flag by a word of its title", search)

                def copy():
                    app.copy(api.flag_text(live[0]))
                    return f"{len(''.join(copied))} characters" if "".join(copied).strip() else False
                self.step("copy puts the flag's words on the clipboard", copy)

                with_path = next((f for f in app.snap["flags"] if api.flag_paths(f)), None)
                if with_path:
                    self.step("show in folder finds the place a flag names",
                              lambda: (lambda t: f"{t[0]}: {t[1]}" if t else False)(api.reveal_target(api.flag_paths(with_path)[0])))

                target = next((f for f in live if f["level"] != "critical"), None)
                if target:
                    triage_file = home / "data" / "triage.json"
                    before = _read(triage_file)

                    def accept():
                        app.accept(target["key"], 7)
                        now = next(f for f in app.snap["flags"] if f["key"] == target["key"])
                        return "accepted for 7 days" if now["accepted"] else False

                    def take_back():
                        api.take_back(home, target["key"])   # first without the window, so a window fault cannot keep it
                        app.accept(target["key"], 7)
                        app.take_back(target["key"])
                        now = next(f for f in app.snap["flags"] if f["key"] == target["key"])
                        same = (_read(triage_file) or {}).get("accepted", {}) == (before or {}).get("accepted", {})
                        return "the accepted list is as it was" if not now["accepted"] and same else False
                    self.step(f"accept a flag ({target['key']})", accept)
                    self.step("take it back again", take_back)

                def agent_button():
                    agent = next((a for a in app.snap["agents"] if a.get("flags")), None)
                    if agent is None:
                        return "no agent has open flags right now"
                    app.flags_of(agent["name"])
                    pump()
                    ok = app.screen == "flags" and app.search == agent["name"]
                    app.set_search("")
                    return f"{agent['name']}: {agent['flags']}" if ok else False
                self.step("an agent's flag button on Fleet opens its flags", agent_button)

            def points():
                app.show("overview")
                pump()
                parts = app.snap["score_parts"]
                lost = sum(p["points"] for p in parts)
                app.toggle_points()
                app.toggle_points()
                return f"100 - {lost} = {app.snap['score']['value']}" if max(0, 100 - lost) == app.snap["score"]["value"] else False
            self.step("the points on Overview add up to the score", points)

            def charts():
                app.show("activity")
                pump()
                found = [w for w in _walk(app.scroll.body) if isinstance(w, ui.Columns)]
                for chart in found:
                    chart.paint(max(200, chart.winfo_width()))
                    chart.light(0)
                    chart.light(None)
                return f"{len(found)} charts" if found or api.history(home)["points"] < 2 else False
            self.step("the Activity charts answer the mouse", charts)

            def news():
                app.show("about")
                pump()
                app.toggle_news()
                app.toggle_news()
                rows = api.whats_new(home, 3)
                return f"newest: {rows[0]['version']}" if rows else False
            self.step("About tells what is new", news)

            def hints():
                app.show("overview")
                pump()
                tip = ui.show_tip(app._foot_state, window.STATE_HINT.get(app._foot_state.cget("text"), "hint"))
                shown = tip is not None and tip.winfo_exists()
                ui.hide_tip(app._foot_state)
                return shown
            self.step("a hint shows and goes away", hints)

            def pause():
                try:
                    app.set_paused(True)
                    paused = (home / "PAUSED").exists() and app.snap["paused"]
                finally:
                    api.set_paused(home, False)          # whatever happens above, Smith is never left paused
                    app.refresh(force=True)
                return "paused, then watching again" if paused and not (home / "PAUSED").exists() and not app.snap["paused"] else False
            self.step("pause and resume", pause)

            for job, name in (("check", "Look now"), ("doctor", "the self-check")):
                if job not in jobs:
                    continue

                def run(job=job):
                    app.run_job(job)
                    deadline = time.time() + 240
                    while app.busy and time.time() < deadline:
                        app._drain_jobs()
                        pump()
                        time.sleep(0.05)
                    if app.busy:
                        raise AssertionError("did not finish in 4 minutes")
                    text = app.output[1] if app.output else ""
                    if "Traceback" in text or not text.strip():
                        raise AssertionError(text[-300:] or "no words came back")
                    return text.strip().splitlines()[-1][:110]
                self.step(f"{name} runs and answers", run)

            def no_errors():
                path = home / "logs" / "app_error.log"
                size = path.stat().st_size if path.exists() else 0
                return "nothing was written to app_error.log" if size == errors_before else False
            self.step("no problem was hidden along the way", no_errors)
        finally:
            app.destroy()

    # ------------------------------------------------------------------ a throwaway copy: the switches
    def scratch_home(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            copy = Path(tmp) / "Smith"
            (copy / "data").mkdir(parents=True)
            for name in ("status.json", "state.json", "triage.json"):      # Smith's memory only: never a key file
                if (self.home / "data" / name).exists():
                    shutil.copy2(self.home / "data" / name, copy / "data" / name)
            (copy / "config.toml").write_text("[fixing]\nwatch_only = true\n", encoding="utf-8")   # a plain one, not yours

            def mode():
                from smith import config
                reads = lambda: config.watch_only(config.load(copy)[0])     # noqa: E731  what the engine will obey
                api.set_watch_only(copy, False)
                off = reads()
                api.set_watch_only(copy, True)
                return "fixing on, then watch-only again" if off is False and reads() is True else False
            self.step("the fixing switch flips both ways (on a throwaway copy)", mode)
            self.step("approve startup items answers (on a throwaway copy)",
                      lambda: api.approve_startup(copy, wait_s=5)[:110] or False)

            def undo():
                ok, words = api.undo_fix(copy, "no-such-fix")
                return words[:110] if not ok and words else False
            self.step("undo refuses a fix that does not exist (on a throwaway copy)", undo)

            def text_size():
                small = window.App(copy, visible=False)
                was = ui.S
                small.set_text_size(1.3)
                if not small.again or api.text_size(api.load_prefs(copy)) != 1.3:
                    return False
                large = window.App(copy, visible=False)
                try:
                    grew = ui.S / was
                    for name, _title, _glyph in window.SCREENS:
                        large.show(name)
                        large.root.update_idletasks()
                finally:
                    large.destroy()
                return f"reopened {grew:.2f} times as large, every screen built" if abs(grew - 1.3) < 0.01 else False
            self.step("text size: Larger is remembered and the window comes back in it (on a throwaway copy)", text_size)


def drive(home, show: bool = False, jobs: tuple = ("check", "doctor"), say=print) -> list[tuple[str, bool, str]]:
    run = Drive(home, say)
    run.real_home(show, jobs)
    run.scratch_home()
    bad = [r for r in run.rows if not r[1]]
    say(f"\n{len(run.rows) - len(bad)} of {len(run.rows)} steps worked." + ("" if not bad else "  FAILED: " + "; ".join(r[0] for r in bad)))
    return run.rows


def main(argv) -> int:
    args = [a for a in argv[1:] if not a.startswith("--")]
    if len(args) != 1 or not (Path(args[0]) / "CURRENT").is_file():
        print(__doc__)
        return 2
    rows = drive(args[0], show="--show" in argv, jobs=() if "--no-jobs" in argv else ("check", "doctor"))
    return 0 if all(ok for _n, ok, _w in rows) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
