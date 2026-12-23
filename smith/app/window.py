"""Smith's desktop app (new in 3.0.0): a native window instead of the old browser page.

Start it with open_smith.bat, or: pythonw run_smith.py app --home <Smith folder>.
It shows what the last look found and lets the owner act on it. All reading and changing goes through smith.api.
"""

from __future__ import annotations

import os
import queue
import sys
import threading
import time
import tkinter as tk
from pathlib import Path

from smith import __version__, api
from smith.app import ui
from smith.app.ui import F, px

TITLE = "Smith"
SCREENS = (("overview", "Overview", "home"), ("flags", "Flags", "flag"), ("fleet", "Fleet", "people"),
           ("activity", "Activity", "activity"), ("controls", "Controls", "tools"), ("about", "About", "info"))
FILTERS = (("open", "Open"), ("critical", "Look now"), ("warning", "Worth a look"), ("info", "For your information"),
           ("accepted", "Accepted"))
STATE_WORD = {"ok": "Running", "off": "Off by schedule", "missed": "Missed its run", "quiet": "Gone quiet",
              "down": "Not running", "stale": "Gone quiet", "unknown": "Unknown"}
STATE_HINT = {"Watching": "Smith's Windows task looks at the fleet every 2 minutes. All is as it should be.",
              "Paused": "You paused Smith. It checks nothing and posts nothing until you resume it on Controls.",
              "Not looking": "No finished look for a while. Smith's Windows task may be off or the PC was asleep.",
              "Waiting": "Smith has not finished a first look yet. Press Look now to see what it sees."}
STATE_LEVEL = {"ok": "ok", "off": "off", "missed": "warning", "quiet": "warning", "stale": "warning", "down": "critical"}


def already_open() -> bool:
    """True when another Smith window exists; that window is brought to the front."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        ctypes.windll.kernel32.CreateMutexW(None, False, "Local\\SmithDesktopApp")
        if ctypes.windll.kernel32.GetLastError() != 183:          # ERROR_ALREADY_EXISTS
            return False
        hwnd = ctypes.windll.user32.FindWindowW(None, TITLE)
        if hwnd:
            ctypes.windll.user32.ShowWindow(hwnd, 9)              # SW_RESTORE
            ctypes.windll.user32.SetForegroundWindow(hwnd)
        return True
    except Exception:
        return False


def own_taskbar_button() -> None:
    """Give Smith its own button and icon on the taskbar instead of sharing Python's."""
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Smith.SecurityAgent.Desktop")
        except Exception:
            pass


class App:
    def __init__(self, home, start: str = "overview", visible: bool = True, fade: bool = False):
        self.home = Path(home)
        ui.dpi_aware()
        own_taskbar_button()
        self.prefs = api.load_prefs(self.home)
        self.root = tk.Tk()
        if not visible:
            self.root.withdraw()
        self._fading = False
        if fade and visible:                   # 3.30.0: the window arrives softly instead of popping in half-drawn
            try:
                self.root.attributes("-alpha", 0.0)
                self._fading = True
            except tk.TclError:
                pass
        self.root.title(TITLE)
        self.again = False                     # True when the window closed only to reopen (a new text size)
        ui.init(self.root, api.text_size(self.prefs))
        self.root.configure(bg=ui.BG)
        w, h = px(1120), px(740)
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        w, h = min(w, sw - px(80)), min(h, sh - px(120))
        self.root.geometry(f"{w}x{h}+{max(0, (sw - w) // 2)}+{max(0, (sh - h) // 2 - px(20))}")
        self.root.minsize(min(px(860), sw - px(40)), min(px(560), sh - px(80)))
        self._restore_place(sw, sh)
        try:
            self.root.iconphoto(True, ui.app_icon(self.root, 64), ui.app_icon(self.root, 32))
        except tk.TclError:
            pass
        ui.dark_window(self.root)

        self.snap = api.snapshot(self.home)
        self.fresh = api.new_since(self.snap["flags"], self.prefs.get("seen_ts"))
        names = {s[0] for s in SCREENS}
        self.screen = start if start in names and start != "overview" else \
            self.prefs.get("screen") if self.prefs.get("screen") in names else "overview"
        self.flag_filter = "open"
        self.search = ""
        self._drawn_key, self._drawn_at = None, 0.0
        self.all_news = False
        self.all_points = False
        self._ring_from = 0                 # the score ring sweeps up from zero when the app opens
        self._last_score = None
        self.cursor = None                  # the flag the arrow keys are on
        self._cards: dict = {}
        self.visible = visible
        self.expanded: set = set()
        self.full: set = set()                 # flags whose whole list is shown, not just the first few
        self.output = ("", "Nothing has been run yet. Choose an action above and its words appear here.")
        self.busy = ""
        self.jobs: queue.Queue = queue.Queue()
        self._toast_after = None
        self._nav: dict = {}

        self._last_error = ("", 0.0)
        self.root.report_callback_exception = self._callback_error
        self._build_frame()
        self.show(self.screen)
        self.root.bind_all("<MouseWheel>", self._wheel)
        self.root.bind("<F5>", lambda _e: self.refresh(force=True))
        self.root.bind("<Down>", lambda e: None if isinstance(e.widget, (tk.Entry, tk.Text)) else self.move_cursor(1))
        self.root.bind("<Up>", lambda e: None if isinstance(e.widget, (tk.Entry, tk.Text)) else self.move_cursor(-1))
        self.root.bind("<Return>", lambda e: None if isinstance(e.widget, (tk.Entry, tk.Text, ui.Button)) else self.key_enter())
        self.root.bind("<Control-f>", lambda _e: self.focus_search())
        for keys, step in (("plus", 1), ("equal", 1), ("KP_Add", 1), ("minus", -1), ("KP_Subtract", -1), ("Key-0", 0)):
            self.root.bind(f"<Control-{keys}>", lambda _e, s=step: self.step_text_size(s))     # as in a browser
        for i, (name, _t, _g) in enumerate(SCREENS, 1):
            self.root.bind(f"<Control-Key-{i}>", lambda _e, n=name: self.show(n))
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.root.after(1500, self._poll)
        self.root.after(150, self._drain)
        self.root.after(300, self._clock)
        self.said = ""

    def _restore_place(self, sw, sh):
        """Open where and as large as the owner left it, if that still fits on the screen."""
        place = self.prefs.get("window")
        try:
            w, h, x, y = (int(place[k]) for k in ("w", "h", "x", "y"))
        except (TypeError, KeyError, ValueError):
            return
        if w >= px(860) and h >= px(560) and -8 <= x <= sw - 200 and -8 <= y <= sh - 120 and w <= sw + 16 and h <= sh + 16:
            self.root.geometry(f"{w}x{h}+{x}+{y}")
        if self.prefs.get("zoomed"):
            try:
                self.root.state("zoomed")
            except tk.TclError:
                pass

    def step_text_size(self, step: int):
        """Ctrl and + or -: one size up or down; Ctrl and 0: back to normal. At either end nothing happens."""
        sizes = [zoom for _name, zoom in api.TEXT_SIZES]
        at = sizes.index(api.text_size(self.prefs))
        self.set_text_size(sizes[0] if step == 0 else sizes[max(0, min(len(sizes) - 1, at + step))])

    def set_text_size(self, zoom: float):
        """Remember the size and reopen the window in it (every measure in the window depends on it)."""
        if zoom == api.text_size(self.prefs) or self.busy:
            return
        self.prefs = dict(self.prefs, zoom=zoom)
        self.prefs.pop("window", None)         # the old window measure belongs to the old size
        api.save_prefs(self.home, dict(self.prefs, screen=self.screen))
        self.again = True
        self.visible = False                   # close() must not write the old measure back
        self.close()

    def close(self):
        if self.visible:
            zoomed = self.root.state() == "zoomed"
            prefs = dict(self.prefs, screen=self.screen, zoomed=zoomed, seen_ts=time.time())
            if not zoomed and self.root.state() == "normal":
                prefs["window"] = {"w": self.root.winfo_width(), "h": self.root.winfo_height(),
                                   "x": self.root.winfo_x(), "y": self.root.winfo_y()}
            api.save_prefs(self.home, prefs)
        self.destroy()

    def destroy(self):
        """Take the window down without leaving timers behind (they would fire into nothing and complain)."""
        if getattr(self, "_gone", False):
            return                              # taken down already (a text-size change, then a close)
        self._gone = True
        try:
            for ident in self.root.tk.splitlist(self.root.tk.call("after", "info")):
                self.root.after_cancel(ident)
        except tk.TclError:
            pass
        ui.hide_tip(self.root)
        self.root.destroy()

    # ------------------------------------------------------------------ frame: sidebar, header, content, toast
    def _build_frame(self):
        side = tk.Frame(self.root, bg=ui.SIDE, width=px(216))
        side.pack(side="left", fill="y")
        side.pack_propagate(False)
        tk.Frame(self.root, bg=ui.LINE, width=1).pack(side="left", fill="y")
        brand = tk.Frame(side, bg=ui.SIDE)
        brand.pack(fill="x", padx=px(20), pady=(px(22), px(26)))
        tk.Label(brand, image=ui.image(brand, ("brand", px(30)), lambda: ui.ring_rows(px(30), px(5), 0.78, ui.ACCENT, "#1f3a28", ui.SIDE)),
                 bg=ui.SIDE, bd=0).pack(side="left")
        names = tk.Frame(brand, bg=ui.SIDE)
        names.pack(side="left", padx=(px(11), 0))
        ui.label(names, "SMITH", "brand", ui.STRONG).pack(anchor="w")
        ui.label(names, "security agent", "tiny", ui.MUTED).pack(anchor="w")
        for name, title, glyph in SCREENS:
            self._nav[name] = self._nav_item(side, name, title, glyph)
        foot = tk.Frame(side, bg=ui.SIDE)
        foot.pack(side="bottom", fill="x", padx=px(20), pady=px(18))
        row = tk.Frame(foot, bg=ui.SIDE)
        row.pack(fill="x")
        self._foot_dot = tk.Label(row, bg=ui.SIDE, bd=0)
        self._foot_dot.pack(side="left")
        self._foot_state = ui.label(row, "", "bold", ui.TEXT)
        self._foot_state.pack(side="left", padx=(px(6), 0))
        for wdg in (self._foot_dot, self._foot_state):
            ui.tip(wdg, lambda: STATE_HINT.get(self._foot_state.cget("text"), ""))
        self._foot_when = ui.label(foot, "", "tiny", ui.MUTED)
        self._foot_when.pack(anchor="w", pady=(px(3), 0))

        main = tk.Frame(self.root, bg=ui.BG)
        main.pack(side="left", fill="both", expand=True)
        head = tk.Frame(main, bg=ui.BG)
        head.pack(fill="x", padx=px(30), pady=(px(24), px(6)))
        titles = tk.Frame(head, bg=ui.BG)
        titles.pack(side="left", fill="x", expand=True)
        self._title = ui.label(titles, "", "h1", ui.STRONG)
        self._title.pack(anchor="w")
        self._subtitle = ui.label(titles, "", "body", ui.MUTED)
        self._subtitle.pack(anchor="w", pady=(px(2), 0))
        self._actions = tk.Frame(head, bg=ui.BG)
        self._actions.pack(side="right", anchor="n", pady=(px(4), 0))
        self._main = main
        self._toast = tk.Frame(main, bg=ui.BG)          # floats over the bottom edge only while it has something to say
        self._toast_pill = None
        self._beat = tk.Canvas(main, bg=ui.BG, height=px(2), highlightthickness=0, bd=0)
        ui.tip(self._beat, "This line fills until Smith's next look is due (every 2 minutes).")
        self._beat.pack(side="bottom", fill="x", padx=px(30), pady=(px(6), px(14)))
        self.scroll = ui.Scroll(main)
        self.scroll.pack(fill="both", expand=True, padx=(px(30), px(12)), pady=(px(10), 0))

    def _nav_item(self, side, name, title, glyph):
        row = tk.Frame(side, bg=ui.SIDE, cursor="hand2")
        row.pack(fill="x", padx=px(10), pady=px(1))
        bar = tk.Frame(row, bg=ui.SIDE, width=px(3))
        bar.pack(side="left", fill="y", pady=px(8))
        icon = ui.glyph(row, glyph, ui.MUTED, "icon")
        icon.pack(side="left", padx=(px(10), px(11)), pady=px(9))
        text = ui.label(row, title, "nav", ui.TEXT)
        text.pack(side="left")
        badge = ui.label(row, "", "cap", ui.MUTED)
        badge.pack(side="right", padx=px(10))
        parts = (row, icon, text, badge)

        def paint(hover=False):
            on = self.screen == name
            bg = ui.CARD_HI if on else (ui.CARD if hover else ui.SIDE)
            for wdg in parts:
                wdg.configure(bg=bg)
            bar.configure(bg=ui.ACCENT if on else bg)
            icon.configure(fg=ui.ACCENT if on else ui.MUTED)
            text.configure(fg=ui.STRONG if on else ui.TEXT, font=F["nav_on" if on else "nav"])

        for wdg in parts:
            wdg.bind("<Button-1>", lambda _e: self.show(name))
            wdg.bind("<Enter>", lambda _e: paint(True))
            wdg.bind("<Leave>", lambda _e: paint(False))
        return {"paint": paint, "badge": badge}

    # ------------------------------------------------------------------ navigation and refresh
    def show(self, name: str, keep_scroll: bool = False):
        self.screen = name
        for item in self._nav.values():
            item["paint"]()
        self._render(keep_scroll)

    def refresh(self, force: bool = False):
        snap = api.snapshot(self.home)
        changed = snap["fingerprint"] != self.snap["fingerprint"]
        old, new = self.snap["score"].get("value"), snap["score"].get("value")
        if changed and old != new and self.snap["ok"]:
            self._ring_from = int(old or 0)
        arrived = api.arrived(self.snap, snap) if changed else []
        self.snap = snap
        self.fresh = api.new_since(snap["flags"], self.prefs.get("seen_ts"))
        if arrived:
            self.announce(arrived)
        # Redraw only when what this screen shows really changed (not at every look), and let the "open 3 hours"
        # words catch up every 10 minutes unless the owner is typing.
        key = api.view_key(snap, self.screen)
        aged = time.time() - self._drawn_at > 600 and not self._typing()
        if force or key != self._drawn_key or aged:
            self._render(keep_scroll=True)
        else:
            self._chrome()

    def _typing(self) -> bool:
        try:
            return isinstance(self.root.focus_get(), tk.Entry)
        except (KeyError, tk.TclError):
            return False

    def _callback_error(self, exc, value, trace):
        """A click or a timer inside the app failed. Without this Tk prints to a console the app does not have,
        so the button would simply seem dead: write it down and tell the owner where."""
        import traceback
        text = "".join(traceback.format_exception(exc, value, trace))
        last, when = self._last_error
        if text != last or time.time() - when > 300:          # the same problem every 2 seconds is written once
            self._last_error = (text, time.time())
            try:
                api.note_app_error(self.home, text)
            except Exception:
                pass
            try:
                self.toast("Something in the app did not work. The details are in the Log folder (app_error.log).", "warning")
            except Exception:
                pass

    def announce(self, arrived: list):
        """A flag opened while the app was open: say so, and flash the taskbar button if the window is not in front."""
        worst = arrived[0]
        more = f" (and {len(arrived) - 1} more)" if len(arrived) > 1 else ""
        self.toast(f"New: {worst['title']}{more}", worst["level"])
        if self.visible and self.root.focus_displayof() is None:
            ui.flash_taskbar(self.root)

    def _poll(self):
        try:
            self.refresh()
        finally:
            self.root.after(2000, self._poll)

    def _chrome(self):
        """The parts outside the screen: sidebar badges and the state at the bottom left."""
        s = self.snap
        crit, opened = s["open_critical"], s["open_flags"]
        badge = self._nav["flags"]["badge"]
        badge.configure(text=str(opened) if opened else "", fg=ui.LEVEL["critical"] if crit else ui.LEVEL["warning"])
        if not s["ok"]:
            word, color = "Waiting", ui.LEVEL["off"]
        elif s["paused"]:
            word, color = "Paused", ui.LEVEL["warning"]
        elif s["stale"]:
            word, color = "Not looking", ui.LEVEL["critical"]
        else:
            word, color = "Watching", ui.ACCENT
        self._foot_dot.configure(image=ui.dot_image(self.root, px(16), color, ui.SIDE, ui.mix(ui.SIDE, color, 0.25)))
        self._foot_state.configure(text=word)
        self._foot_when.configure(text=f"Last look {s['looked_words']}\nSmith {s['version']}")

    def _render(self, keep_scroll: bool = False):
        pos = self.scroll.canvas.yview()[0] if keep_scroll else 0.0
        typing = keep_scroll and self.screen == "flags" and self._typing()
        self._drawn_key, self._drawn_at = api.view_key(self.snap, self.screen), time.time()
        for child in self.scroll.body.winfo_children():
            child.destroy()
        for child in self._actions.winfo_children():
            child.destroy()
        self._chrome()
        title = next(t for n, t, _g in SCREENS if n == self.screen)
        self._title.configure(text=title)
        getattr(self, "_screen_" + self.screen)(self.scroll.body)
        tk.Frame(self.scroll.body, bg=ui.BG, height=px(20)).pack()
        self.root.update_idletasks()
        self.scroll.canvas.yview_moveto(pos)
        if typing:                                   # the search box was rebuilt under the owner's fingers: give it back
            self._search_box.entry.focus_set()
            self._search_box.entry.icursor("end")

    def _wheel(self, event):
        if isinstance(event.widget, tk.Text):
            return
        self.scroll.wheel(event.delta)

    def toast(self, text: str, level: str = "ok"):
        """A short answer to a click, shown as a pill at the bottom for a few seconds."""
        self.said = text
        self._clear_toast()
        color = ui.LEVEL.get(level, ui.MUTED)
        pill = ui.Card(self._toast, fill=ui.CARD_HI, border=ui.mix(ui.CARD_HI, color, 0.45), radius=10, pad=9)
        ui.dot(pill.body, color, 8, bg=ui.CARD_HI).pack(side="left")
        ui.label(pill.body, text, "small", ui.TEXT, bg=ui.CARD_HI, wrap=True).pack(side="left", fill="x", expand=True, padx=(px(8), 0))
        pill.pack(fill="x")
        self._toast.place(in_=self._main, relx=0, rely=1.0, x=px(30), y=-px(26), anchor="sw", relwidth=1.0, width=-px(72))
        self._toast.lift()
        self._toast_pill = pill
        self._toast_after = self.root.after(8000, self._clear_toast)
        if self.visible:                       # it rises into place instead of blinking on
            self._toast_rise(pill, 0)

    def _toast_rise(self, pill, step: int, steps: int = 6):
        if pill is not self._toast_pill or not self._toast.winfo_exists():
            return
        low = px(26) - int(px(14) * (1 - ui.ease_out((step + 1) / steps)))
        self._toast.place_configure(y=-low)
        if step < steps - 1:
            self.root.after(16, lambda: self._toast_rise(pill, step + 1, steps))

    def _clear_toast(self):
        if self._toast_after:
            self.root.after_cancel(self._toast_after)
            self._toast_after = None
        if self._toast_pill is not None and self._toast_pill.winfo_exists():
            self._toast_pill.destroy()
        self._toast_pill = None
        self._toast.place_forget()

    def _clock(self):
        """Once a second: the thin line above the bottom edge fills until Smith's next look is due."""
        try:
            s = self.snap
            w, h = self._beat.winfo_width(), self._beat.winfo_height()
            self._beat.delete("all")
            self._beat.create_rectangle(0, 0, w, h, fill=ui.LINE, outline="")
            if s["ok"] and not s["paused"] and s["looked_ts"]:
                age = time.time() - s["looked_ts"]
                share = min(1.0, max(0.0, age / api.LOOK_EVERY_S))
                late = age > api.LOOK_EVERY_S + 45
                self._beat.create_rectangle(0, 0, int(w * share), h, outline="",
                                            fill=ui.LEVEL["warning"] if late else ui.mix(ui.ACCENT_DIM, ui.ACCENT, share))
                self._foot_when.configure(text=f"Last look {api.util.age_words(age)} ago\nSmith {s['version']}")
        finally:
            self.root.after(1000, self._clock)

    # ------------------------------------------------------------------ small builders
    def _section(self, parent, text, note=""):
        row = tk.Frame(parent, bg=ui.BG)
        row.pack(fill="x", pady=(px(22), px(8)))
        ui.label(row, text.upper(), "cap", ui.MUTED).pack(side="left")
        if note:
            ui.label(row, note, "tiny", ui.FAINT).pack(side="right")

    def _card(self, parent, accent=None, pady=5, **kw):
        card = ui.Card(parent, accent=accent, **kw)
        card.pack(fill="x", pady=(0, px(pady * 2)))
        return card

    def history(self, keep_s: float = 120.0) -> dict:
        """Smith's numbers of the last 7 days. Read from the log at most every two minutes, not on every redraw."""
        at, hist = getattr(self, "_hist", (0.0, None))
        if hist is None or time.time() - at > keep_s:
            hist = api.history(self.home)
            self._hist = (time.time(), hist)
        return hist

    def _tiles(self, parent, items):
        grid = tk.Frame(parent, bg=ui.BG)
        grid.pack(fill="x")
        for i, item in enumerate(items):
            name, value, color = item[:3]
            grid.columnconfigure(i, weight=1, uniform="tiles")
            card = ui.Card(grid, pad=14)
            card.grid(row=0, column=i, sticky="ew", padx=(0 if i == 0 else px(5), 0 if i == len(items) - 1 else px(5)))
            top = tk.Frame(card.body, bg=ui.CARD)
            top.pack(fill="x")
            ui.label(top, str(value), "stat", color).pack(side="left")
            if len(item) > 4 and item[4]:              # a small trend line takes the mark's place
                values, hint = item[4]
                ui.tip(ui.Spark(top, values, ui.ACCENT if color == ui.STRONG else color), hint).pack(side="right", pady=(px(4), 0))
            elif len(item) > 3:
                ui.glyph(top, item[3], ui.FAINT if color == ui.STRONG else color, "icon").pack(side="right", anchor="n", pady=(px(4), 0))
            ui.label(card.body, name, "small", ui.MUTED).pack(anchor="w", pady=(px(2), 0))

    def _empty(self, parent, title, text, glyph="ok"):
        card = self._card(parent, pad=26)
        ui.glyph(card.body, glyph, ui.ACCENT, "icon_l").pack(anchor="w")
        ui.label(card.body, title, "h2", ui.STRONG).pack(anchor="w", pady=(px(8), px(2)))
        ui.label(card.body, text, "body", ui.MUTED, wrap=True).pack(fill="x")

    # ------------------------------------------------------------------ overview
    def _screen_overview(self, body):
        s = self.snap
        verdict, sentence = api.headline(s)
        self._subtitle.configure(text=time.strftime("%A, %B %d").replace(" 0", " "))
        ui.Button(self._actions, "Look now", lambda: self.run_job("check"), "primary", "refresh", bg=ui.BG).pack(side="right")

        hero = self._card(body, pad=22)
        value = int(s["score"].get("value") or 0)
        color = ui.score_color(value) if s["ok"] else ui.LEVEL["off"]
        size = px(168)
        ring = tk.Canvas(hero.body, width=size, height=size, bg=ui.CARD, highlightthickness=0)
        ring.pack(side="left")
        ui.tip(ring, "The security score: 100 minus points for every open security flag you have not accepted. "
                     "'Where the points went' below lists them.")
        shown = value if s["ok"] else 0
        start = self._ring_from if self._ring_from is not None and self.visible else shown
        pic = ring.create_image(0, 0, anchor="nw", image=ui.ring_image(ring, size, px(11), start / 100, color, glow=0.14))
        num = ring.create_text(size // 2, size // 2 - px(5), text=str(start) if s["ok"] else "\u2013", font=F["num"], fill=ui.STRONG)
        ring.create_text(size // 2, size // 2 + px(27), text="OF 100", font=F["cap"], fill=ui.MUTED)
        if start != shown:
            self._animate_ring(ring, pic, num, start, shown, color, size)
        self._ring_from = None
        words = tk.Frame(hero.body, bg=ui.CARD)
        words.pack(side="left", fill="both", expand=True, padx=(px(26), 0))
        ui.label(words, "SECURITY SCORE  ·  " + str(s["score"].get("grade", "")).upper(), "cap", color).pack(anchor="w", pady=(px(8), 0))
        ui.label(words, verdict, "h1", ui.STRONG).pack(anchor="w", pady=(px(4), px(2)))
        ui.label(words, sentence, "body", ui.TEXT, wrap=True).pack(fill="x")
        chips = ui.Flow(words, bg=ui.CARD)
        chips.pack(fill="x", pady=(px(12), 0))
        mode_color = ui.ACCENT if s["watch_only"] else ui.LEVEL["warning"]
        discord_on = "set up" in s["discord"].lower()
        for text, col, hint in (
                (("Watch-only" if s["watch_only"] else "Fixing on"), mode_color,
                 "Smith only watches and tells you. It changes nothing on this PC." if s["watch_only"] else
                 "Smith puts a short list of things right by itself. Every fix can be undone on the Controls screen."),
                ("Discord connected" if discord_on else "Discord off", ui.LEVEL["info"],
                 "Smith posts what is new to your Discord channel." if discord_on else
                 "No Discord address is set up, so Smith can only tell you here. setup_discord_smith.bat sets it up.")):
            chips.add(ui.tip(ui.Chip(chips, text, col), hint))
        moved = api.score_change(self.home, value) if s["ok"] else None
        if moved:                                     # which way the score is heading
            arrow = "\u25b2" if moved["delta"] > 0 else "\u25bc"
            chips.add(ui.tip(ui.Chip(chips, f"{arrow} {moved['words'][0].upper()}{moved['words'][1:]}",
                                     ui.ACCENT if moved["delta"] > 0 else ui.LEVEL["critical"]),
                             "The security score now, compared with what Smith wrote down about a day ago."))
        if self.fresh:
            chips.add(ui.tip(ui.Chip(chips, f"{len(self.fresh)} new since your last visit", ui.ACCENT),
                             "Flags that opened since you last closed this window. They carry a 'New' mark on the Flags screen."))
        if s["ok"] and s["flags"]:
            self._split(words)

        tk.Frame(body, bg=ui.BG, height=px(2)).pack()
        self._tiles(body, [("Open flags", s["open_flags"], ui.STRONG, "flag", api.trend(self.history()["need"], "open flags")),
                           ("Need you now", s["open_critical"], ui.LEVEL["critical"] if s["open_critical"] else ui.STRONG, "warn"),
                           ("Accepted by you", s["accepted_flags"], ui.STRONG, "ok"),
                           ("Messages today", s["messages_today"], ui.STRONG, "send")])

        self._section(body, "Do next", "most serious and oldest first")
        if not s["ok"]:
            self._empty(body, "Nothing to show yet", "Your to-do list appears here after Smith's first finished look. "
                        "Press Look now to see what Smith sees right away.", "clock")
        elif not s["do_next"]:
            self._empty(body, "Nothing to do", "No open flag needs you right now. Smith keeps watching and tells you in Discord when that changes.")
        for i, step in enumerate(s["do_next"][:3], 1):
            col = ui.LEVEL[step["level"]]
            card = self._card(body, accent=col)
            top = tk.Frame(card.body, bg=ui.CARD)
            top.pack(fill="x")
            ui.Chip(top, api.LEVEL_WORD[step["level"]], col).pack(side="left")
            ui.label(top, step.get("agent", ""), "small", ui.MUTED).pack(side="left", padx=px(10))
            if step.get("minutes"):
                ui.label(top, f"takes about {int(step['minutes'])} min", "small", ui.MUTED).pack(side="right")
            ui.label(card.body, f"{i}.  {api.plain(step['title'])}", "h2", ui.STRONG, wrap=True).pack(fill="x", pady=(px(9), px(3)))
            if step.get("why"):
                ui.label(card.body, step["why"], "body", ui.MUTED, wrap=True).pack(fill="x")
            if step.get("do"):
                ui.label(card.body, step["do"], "body", ui.TEXT, wrap=True).pack(fill="x", pady=(px(6), 0))
            row = tk.Frame(card.body, bg=ui.CARD)
            row.pack(fill="x", pady=(px(12), 0))
            ui.Button(row, "Show details", lambda k=step["key"]: self.open_flag(k), "ghost", "chev", small=True).pack(side="left")
            ui.Button(row, "I know, stop reminding me", lambda k=step["key"]: self.accept(k), "quiet", "ok", small=True).pack(side="left", padx=px(8))

        self._points(body)
        self._section(body, "Fleet", f"{len(s['agents'])} agents watched")
        if s["agents"]:
            card = self._card(body, pad=10)
            cols = 3
            for i in range(cols):
                card.body.columnconfigure(i, weight=1, uniform="fleet")
            for i, agent in enumerate(s["agents"]):
                cell = tk.Frame(card.body, bg=ui.CARD)
                cell.grid(row=i // cols, column=i % cols, sticky="ew", padx=px(6), pady=px(6))
                ui.dot(cell, ui.LEVEL[STATE_LEVEL.get(agent["state"], "off")], 8).pack(side="left")
                ui.label(cell, agent["name"], "bold", ui.STRONG).pack(side="left", padx=(px(6), px(8)))
                ui.label(cell, STATE_WORD.get(agent["state"], agent["state"]), "small", ui.MUTED).pack(side="left")
        elif s["paused"]:
            self._empty(body, "Paused", "Smith is not watching the fleet while it is paused.", "pause")

    def _points(self, body):
        """Where the points went: every flag that lowers the score, with what fixing it gives back."""
        s = self.snap
        parts = s["score_parts"]
        if not s["ok"] or not parts:
            return
        lost = sum(p["points"] for p in parts)
        value = int(s["score"].get("value") or 0)
        self._section(body, "Where the points went", f"100 - {lost} = {value}" if lost <= 100 else f"{lost} points lost")
        card = self._card(body, pad=6)
        shown = parts if self.all_points else parts[:5]
        top = max(p["points"] for p in parts)
        for i, part in enumerate(shown):
            if i:
                tk.Frame(card.body, bg=ui.LINE, height=1).pack(fill="x", padx=px(8))
            col = ui.LEVEL[part["level"]]
            row = tk.Frame(card.body, bg=ui.CARD, cursor="hand2")
            row.pack(fill="x", padx=px(8), pady=px(7))
            slot = tk.Frame(row, bg=ui.CARD, width=px(46), height=px(22))      # one width, so the bars line up
            slot.pack(side="right")
            slot.pack_propagate(False)
            gain = ui.tip(ui.Chip(slot, f"+{part['gain']}", ui.ACCENT),
                          f"The score rises by {part['gain']} when this flag is fixed or accepted.")
            gain.pack(side="right")
            bar = ui.Bar(row, part["points"] / top, col, height=5)
            bar.configure(width=px(90))
            bar.pack(side="right", padx=px(12))
            dot = ui.dot(row, col, 8)
            dot.pack(side="left")
            title = ui.label(row, api.plain(part["title"]), "body", ui.TEXT, cursor="hand2")
            title.pack(side="left", padx=(px(8), 0))
            for wdg in (row, gain, bar, dot, title):
                wdg.bind("<Button-1>", lambda _e, k=part["key"]: self.open_flag(k))
            ui.hover(row, lambda t=title: t.winfo_exists() and t.configure(fg=ui.STRONG),
                     lambda t=title: t.winfo_exists() and t.configure(fg=ui.TEXT))
        foot = tk.Frame(body, bg=ui.BG)
        foot.pack(fill="x", pady=(px(8), 0))
        ui.label(foot, "The green number is what the score gains when that flag is fixed or accepted. Click a line to open it.",
                 "tiny", ui.MUTED, wrap=True).pack(side="left", fill="x", expand=True)
        if len(parts) > 5:
            ui.Button(foot, "Show fewer" if self.all_points else f"Show all {len(parts)}", self.toggle_points, "quiet",
                      "up" if self.all_points else "down", small=True, bg=ui.BG).pack(side="right")

    def toggle_points(self):
        self.all_points = not self.all_points
        self._render(keep_scroll=True)

    def _split(self, parent):
        """How the open flags split up by how serious they are: one bar, and a legend you can click."""
        s = self.snap
        live = [f for f in s["flags"] if not f["accepted"]]
        parts = [("critical", "look now", sum(1 for f in live if f["level"] == "critical"), ui.LEVEL["critical"]),
                 ("warning", "worth a look", sum(1 for f in live if f["level"] == "warning"), ui.LEVEL["warning"]),
                 ("info", "for your information", s["open_info"], ui.LEVEL["info"]),
                 ("accepted", "accepted", s["accepted_flags"], ui.FAINT)]
        ui.Stack(parent, [(n, color) for _k, _w, n, color in parts], height=6).pack(fill="x", pady=(px(16), px(7)))
        legend = ui.Flow(parent, bg=ui.CARD, gap=16, row_gap=4)
        legend.pack(fill="x")
        for key, word, n, color in parts:
            item = legend.add(tk.Frame(legend, bg=ui.CARD, cursor="hand2"))
            dot = ui.dot(item, color if n else ui.LINE_HI, 7)
            dot.pack(side="left")
            text = ui.label(item, f"{n} {word}", "small", ui.MUTED if n else ui.FAINT, cursor="hand2")
            text.pack(side="left", padx=(px(6), 0))
            for wdg in (item, dot, text):
                wdg.bind("<Button-1>", lambda _e, k=key: self.open_filter(k))

    def open_filter(self, key):
        self.flag_filter = key
        self.show("flags")

    def _animate_ring(self, ring, pic, num, start, end, color, size, step=0, steps=9):
        """Sweep the score ring from where it was to where it is (about two thirds of a second)."""
        if not ring.winfo_exists():
            return
        step += 1
        value = start + (end - start) * ui.ease_out(step / steps)
        ring.itemconfigure(pic, image=ui.ring_image(ring, size, px(11), value / 100, color, glow=0.14))
        ring.itemconfigure(num, text=str(int(round(value))))
        if step < steps:
            self.root.after(28, lambda: self._animate_ring(ring, pic, num, start, end, color, size, step, steps))

    # ------------------------------------------------------------------ flags
    def _screen_flags(self, body):
        s = self.snap
        self._subtitle.configure(text="Everything Smith has open, most serious first. Click a flag to read more.")
        bar = tk.Frame(body, bg=ui.BG)
        bar.pack(fill="x", pady=(0, px(12)))
        box = ui.Search(bar, self.search, "Search flags", self.set_search)
        box.pack(side="right", anchor="n")
        self._search_box = box
        ui.tip(ui.Button(bar, "Copy all", self.copy_listed, "quiet", "copy", bg=ui.BG, small=True),
               "Puts every flag listed below on the clipboard as plain text, ready to paste to Claude or into a note."
               ).pack(side="right", anchor="n", padx=(0, px(8)), pady=(px(4), 0))
        filters = ui.Flow(bar, bg=ui.BG)
        filters.pack(side="left", fill="x", expand=True, padx=(0, px(8)))
        for key, text in FILTERS:
            n = len(api.filter_flags(s["flags"], key))
            filters.add(ui.Button(filters, f"{text}  {n}", lambda k=key: self.set_filter(k),
                                  "primary" if key == self.flag_filter else "ghost", bg=ui.BG, small=True))
        self._flag_list = tk.Frame(body, bg=ui.BG)
        self._flag_list.pack(fill="x")
        self._fill_flags()

    def _fill_flags(self):
        body = self._flag_list
        self._cards = {}
        for child in body.winfo_children():
            child.destroy()
        rows = api.search_flags(api.filter_flags(self.snap["flags"], self.flag_filter), self.search)
        if not rows and self.search:
            self._empty(body, "No flag matches", f"Nothing under this heading holds \u201c{self.search}\u201d. "
                        "Try fewer words or another heading.", "search")
        elif not rows:
            what = {"open": "No open flags", "accepted": "Nothing accepted"}.get(self.flag_filter, "Nothing here")
            self._empty(body, what, "Flags appear here as soon as Smith opens them." if self.flag_filter != "accepted"
                        else "Flags you accept are kept here, so you can take that back at any time.")
        for f in rows:
            self._flag_card(body, f)

    def move_cursor(self, step: int):
        """Arrow keys on the Flags screen: walk through the list; Enter opens or closes the flag."""
        if self.screen != "flags" or not self._cards:
            return
        keys = list(self._cards)
        at = keys.index(self.cursor) if self.cursor in keys else (-1 if step > 0 else len(keys))
        new = keys[max(0, min(len(keys) - 1, at + step))]
        old, self.cursor = self.cursor, new
        if old in self._cards and self._cards[old].winfo_exists():
            self._cards[old].recolor(border=ui.LINE)
        card = self._cards[new]
        card.recolor(border=ui.ACCENT)
        self.root.update_idletasks()
        total = max(1, self.scroll.body.winfo_height())
        top = card.winfo_rooty() - self.scroll.body.winfo_rooty()
        first, last = self.scroll.canvas.yview()
        if top / total < first or (top + card.winfo_height()) / total > last:
            self.scroll.canvas.yview_moveto(max(0.0, (top - px(12)) / total))

    def key_enter(self):
        if self.screen == "flags" and self.cursor in self._cards:
            self.toggle(self.cursor)

    def set_search(self, text):
        text = text.strip()
        if text != self.search:
            self.search = text
            self._fill_flags()
            self.scroll.top()

    def _flag_card(self, body, f):
        col = ui.LEVEL[f["level"]] if not f["accepted"] else ui.LEVEL["off"]
        is_open = f["key"] in self.expanded
        card = self._card(body, accent=col, pady=4, pad=14)
        self._cards[f["key"]] = card
        if f["key"] == self.cursor:
            card.border = ui.ACCENT
        ui.hover(card, lambda c=card, k=f["key"]: c.winfo_exists() and c.recolor(border=ui.ACCENT if k == self.cursor else ui.LINE_HI),
                 lambda c=card, k=f["key"]: c.winfo_exists() and c.recolor(border=ui.ACCENT if k == self.cursor else ui.LINE))
        top = tk.Frame(card.body, bg=ui.CARD, cursor="hand2")
        top.pack(fill="x")
        chip = ui.Chip(top, "Accepted" if f["accepted"] else api.LEVEL_WORD[f["level"]], col)
        chip.pack(side="left")
        agent = ui.label(top, f.get("agent", ""), "small", ui.MUTED)
        agent.pack(side="left", padx=px(10))
        arrow = ui.glyph(top, "up" if is_open else "down", ui.MUTED, "icon_s")
        arrow.pack(side="right")
        opened = f.get("age_short") or f["age"]
        age = ui.label(top, "opened just now" if opened == "just now" else f"open {opened}", "small", ui.MUTED)
        age.pack(side="right", padx=px(10))
        if f["key"] in self.fresh:
            ui.Chip(top, "New", ui.ACCENT).pack(side="right")
        title = ui.label(card.body, f["title"], "h3", ui.STRONG if not f["accepted"] else ui.TEXT, wrap=True, cursor="hand2")
        title.pack(fill="x", pady=(px(8), 0))
        clickable = [top, chip, agent, arrow, age, title]
        if not is_open and f.get("why"):               # the gist without opening the flag
            gist = ui.label(card.body, f["why"], "small", ui.MUTED, wrap=True, cursor="hand2")
            gist.pack(fill="x", pady=(px(3), 0))
            clickable.append(gist)
        for wdg in clickable:
            wdg.bind("<Button-1>", lambda _e, k=f["key"]: self.toggle(k))
        if not is_open:
            return
        if f.get("accepted_words"):
            ui.label(card.body, f["accepted_words"].capitalize() + ".", "small", ui.MUTED).pack(anchor="w", pady=(px(6), 0))
        if f.get("why"):
            ui.label(card.body, "WHY IT MATTERS", "cap", ui.MUTED).pack(anchor="w", pady=(px(12), px(2)))
            ui.label(card.body, f["why"], "body", ui.TEXT, wrap=True).pack(fill="x")
        if f.get("do"):
            ui.label(card.body, "WHAT TO DO", "cap", ui.MUTED).pack(anchor="w", pady=(px(12), px(2)))
            mins = f"  (about {int(f['minutes'])} minutes)" if f.get("minutes") else ""
            ui.label(card.body, f["do"] + mins, "body", ui.TEXT, wrap=True).pack(fill="x")
        if f.get("detail") or f.get("where"):
            ui.label(card.body, "WHAT SMITH SAW", "cap", ui.MUTED).pack(anchor="w", pady=(px(12), px(4)))
            whole = f["key"] in self.full
            text = (api.full_detail(f) if whole else f.get("detail") or "") + (
                ("\nSeen in: " + api.plain(f["where"])) if f.get("where") else "")
            box = ui.Card(card.body, fill=ui.FIELD, border=ui.LINE, bg=ui.CARD, radius=8, pad=10)
            box.pack(fill="x")
            ui.label(box.body, text.strip(), "mono", "#a9c4ad", wrap=True).pack(fill="x")
            if f.get("items"):                 # Discord got the first few; here is the rest
                ui.Button(card.body, "Show only the first few" if whole else f"Show all {len(f['items'])}",
                          lambda k=f["key"]: self.toggle_full(k), "quiet", "up" if whole else "down", small=True
                          ).pack(anchor="w", pady=(px(6), 0))
        row = ui.Flow(card.body, bg=ui.CARD, row_gap=8)
        row.pack(fill="x", pady=(px(14), px(2)))
        if f["accepted"]:
            row.add(ui.Button(row, "Take back", lambda k=f["key"]: self.take_back(k), "ghost", "undo", small=True))
        else:
            row.add(ui.Button(row, "I know, stop reminding me", lambda k=f["key"]: self.accept(k), "primary", "ok", small=True))
            row.add(ui.Button(row, "Quiet for 30 days", lambda k=f["key"]: self.accept(k, 30), "ghost", "clock", small=True))
            row.add(ui.Button(row, "Quiet for 7 days", lambda k=f["key"]: self.accept(k, 7), "ghost", "clock", small=True))
            if f.get("approvable"):
                row.add(ui.Button(row, "These are fine", self.approve, "ghost", "ok", small=True))
            if f.get("fixable") and self.snap["watch_only"]:
                row.add(ui.Button(row, "Let Smith fix this", lambda: self.set_mode(False), "ghost", "tools", small=True))
        paths = api.flag_paths(f)
        if paths:
            row.add(ui.Button(row, "Show in folder", lambda p=paths[0]: self.reveal(p), "quiet", "folder", small=True))
        row.add(ui.Button(row, "Copy", lambda flag=f: self.copy(api.flag_text(flag), "The flag is on the clipboard, ready to paste."),
                          "quiet", "copy", small=True))

    def reveal(self, path):
        ok, words = api.reveal(path)
        self.toast(words, "ok" if ok else "warning")

    def focus_search(self):
        if self.screen != "flags":
            self.show("flags")
        self._search_box.entry.focus_set()

    def copy(self, text, said="Copied."):
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self.toast(said, "ok")

    def copy_listed(self):
        rows = api.search_flags(api.filter_flags(self.snap["flags"], self.flag_filter), self.search)
        if not rows:
            self.toast("Nothing is listed, so nothing was copied.", "warning")
            return
        self.copy(api.report_text(self.snap, rows),
                  api.count_words(len(rows), "flag is", "flags are") + " on the clipboard, ready to paste.")

    def set_filter(self, key):
        self.flag_filter = key
        self._render()

    def toggle(self, key):
        self.expanded.symmetric_difference_update({key})
        self._render(keep_scroll=True)

    def toggle_full(self, key):
        self.full.symmetric_difference_update({key})
        self._render(keep_scroll=True)

    def open_flag(self, key):
        self.expanded.add(key)
        flag = next((f for f in self.snap["flags"] if f["key"] == key), None)
        self.flag_filter = "accepted" if flag and flag["accepted"] else "open" if flag and flag["level"] != "info" else "info"
        self.show("flags")

    def accept(self, key, days=None):
        flag = next((f for f in self.snap["flags"] if f["key"] == key), None)
        if flag and flag["level"] == "critical" and not self.confirm(
                "Accept a critical flag?", "Smith marked this one critical. Accepting it only stops the reminders; "
                "the risk itself stays until it is fixed.", "Accept anyway"):
            return
        ok, words = api.accept(self.home, key, days)
        self.toast(words, "ok" if ok else "warning")
        self.refresh(force=True)

    def take_back(self, key):
        ok, words = api.take_back(self.home, key)
        self.toast(words, "ok" if ok else "warning")
        self.refresh(force=True)

    # ------------------------------------------------------------------ fleet
    def _screen_fleet(self, body):
        s = self.snap
        self._subtitle.configure(text="The agents Smith watches and this PC's own protection, as of the last look.")
        if not s["agents"] and not s["pc"]["facts"]:
            self._empty(body, "No agents to show", "Smith lists the fleet here after its first finished look."
                        if not s["paused"] else "Smith is paused, so it is not watching the fleet.", "people")
            return
        counts = {}
        for a in s["agents"]:
            counts[STATE_LEVEL.get(a["state"], "off")] = counts.get(STATE_LEVEL.get(a["state"], "off"), 0) + 1
        self._tiles(body, [("Running", counts.get("ok", 0), ui.ACCENT), ("Off by schedule", counts.get("off", 0), ui.STRONG),
                           ("Need a look", counts.get("warning", 0) + counts.get("critical", 0),
                            ui.LEVEL["warning"] if counts.get("warning", 0) + counts.get("critical", 0) else ui.STRONG)])
        tk.Frame(body, bg=ui.BG, height=px(12)).pack()
        for a in s["agents"]:
            level = STATE_LEVEL.get(a["state"], "off")
            card = self._card(body, pady=4, pad=14)
            top = tk.Frame(card.body, bg=ui.CARD)
            top.pack(fill="x")
            ui.dot(top, ui.LEVEL[level], 9).pack(side="left")
            ui.label(top, a["name"], "h2", ui.STRONG).pack(side="left", padx=(px(8), px(10)))
            if a["version"]:
                ui.tip(ui.Chip(top, "v" + a["version"], ui.MUTED), "The version this agent is running now.").pack(side="left")
            word = STATE_WORD.get(a["state"], a["state"])
            ui.label(top, word, "bold", ui.LEVEL[level] if level != "off" else ui.MUTED).pack(side="right")
            if a.get("flags"):                        # straight to this agent's open flags
                n = a["flags"]
                ui.Button(top, f"{n} open flag{'s' if n != 1 else ''}", lambda name=a["name"]: self.flags_of(name), "quiet",
                          "flag", small=True).pack(side="right", padx=px(10))
            seen = a.get("age_short") or a["age"]
            parts = [] if a["words"].strip().lower() == word.lower() else [a["words"]]      # not "Running / Running"
            if seen and level != "ok" and "last sign of life" not in a["words"]:
                parts.append("last sign of life just now" if seen == "just now" else f"last sign of life {seen} ago")
            line = "  ·  ".join(p for p in parts if p)
            if line:
                ui.label(card.body, line[:1].upper() + line[1:], "body", ui.MUTED, wrap=True).pack(fill="x", pady=(px(6), 0))
        self._pc_card(body)

    def flags_of(self, agent: str):
        """Open the Flags screen showing only this agent's flags (its name goes in the search box)."""
        self.flag_filter = "open"
        self.search = agent
        self.show("flags")

    def _pc_card(self, body):
        """This PC: the Windows protection settings Smith asks about a few times a day, each as one line."""
        pc = self.snap["pc"]
        if not pc["facts"]:
            return
        bad = pc["bad"]
        self._section(body, "This PC", f"asked {pc['age']} ago" if pc["age"] else "")
        card = self._card(body, accent=ui.LEVEL["warning"] if bad else None, pady=4, pad=14)
        top = tk.Frame(card.body, bg=ui.CARD)
        top.pack(fill="x", pady=(0, px(8)))
        ui.glyph(top, "shield", ui.LEVEL["warning"] if bad else ui.ACCENT, "icon").pack(side="left")
        ui.label(top, "Windows protection", "h2", ui.STRONG).pack(side="left", padx=(px(8), 0))
        ui.label(top, f"{api.count_words(bad, 'setting', 'settings')} to look at" if bad else "All in order", "bold",
                 ui.LEVEL["warning"] if bad else ui.ACCENT).pack(side="right")
        grid = tk.Frame(card.body, bg=ui.CARD)
        grid.pack(fill="x")
        grid.columnconfigure(0, weight=1, uniform="pc")
        grid.columnconfigure(1, weight=1, uniform="pc")
        colors = {"ok": ui.ACCENT, "bad": ui.LEVEL["warning"], "unknown": ui.FAINT}
        for i, fact in enumerate(pc["facts"]):
            cell = tk.Frame(grid, bg=ui.CARD)
            cell.grid(row=i // 2, column=i % 2, sticky="ew", pady=px(3), padx=(0, px(12)))
            ui.dot(cell, colors[fact["state"]], 8).pack(side="left")
            ui.label(cell, fact["name"], "bold", ui.TEXT).pack(side="left", padx=(px(8), px(8)))
            ui.label(cell, fact["words"], "small", ui.MUTED if fact["state"] != "bad" else ui.LEVEL["warning"]).pack(side="left")

    # ------------------------------------------------------------------ activity
    def _screen_activity(self, body):
        s = self.snap
        self._subtitle.configure(text="What Smith has been doing: this week's numbers, its checks and its own log.")
        week = api.week_words(s)
        self._tiles(body, [(name, value, ui.STRONG) for name, value in week[:4]])
        hist = self.history()
        if hist["points"] >= 2:
            self._section(body, "Last 7 days", "oldest on the left, now on the right")
            grid = tk.Frame(body, bg=ui.BG)
            grid.pack(fill="x")
            charts = [("Open flags of every kind", hist["open"], ui.LEVEL["info"], None, lambda v: f"{int(v)}"),
                      ("Slowest look", hist["look_s"], ui.ACCENT, None, lambda v: f"{v:.1f} s")]
            if len(hist["score"]) >= 2:
                charts.insert(0, ("Security score", hist["score"], ui.score_color, 100, lambda v: f"{int(v)}"))
            for i, (name, values, color, top, words) in enumerate(charts):
                grid.columnconfigure(i, weight=1, uniform="charts")
                card = ui.Card(grid, pad=14)
                card.grid(row=0, column=i, sticky="ew", padx=(0 if i == 0 else px(5), 0 if i == len(charts) - 1 else px(5)))
                head = tk.Frame(card.body, bg=ui.CARD)
                head.pack(fill="x", pady=(0, px(10)))
                ui.label(head, name, "small", ui.MUTED).pack(side="left")
                value = ui.label(head, f"{words(values[-1])} now" if values else "", "small", ui.TEXT)
                value.pack(side="right")

                def point(index, value=value, values=values, words=words):
                    """The mouse is over one column: show that moment's number instead of the newest."""
                    if not value.winfo_exists() or not values:
                        return
                    at = len(values) - 1 if index is None else index
                    value.configure(text=f"{words(values[at])}  ·  {api.history_when(hist, len(values), at)}"
                                    if index is not None else f"{words(values[-1])} now",
                                    fg=ui.STRONG if index is not None else ui.TEXT)
                ui.Columns(card.body, values, color, top=top, on_hover=point).pack(fill="x")
        self._section(body, "Checks", "average time per look")
        if s["checks"]:
            card = self._card(body, pad=16)
            longest = max(c["avg_s"] for c in s["checks"]) or 1.0
            for c in sorted(s["checks"], key=lambda c: -c["avg_s"]):
                row = tk.Frame(card.body, bg=ui.CARD)
                row.pack(fill="x", pady=px(3))
                ui.label(row, c.get("label") or c["name"], "body", ui.TEXT, width=30).pack(side="left")
                ui.label(row, (f"{c['fails']} failed  " if c["fails"] else "") + f"{c['avg_s'] * 1000:,.0f} ms", "small",
                         ui.LEVEL["warning"] if c["fails"] else ui.MUTED, width=16, anchor="e").pack(side="right")
                ui.Bar(row, max(0.012, c["avg_s"] / longest), ui.LEVEL["warning"] if c["fails"] else ui.ACCENT).pack(
                    side="left", fill="x", expand=True, padx=px(10))
        else:
            self._empty(body, "No numbers yet", "Check timings appear after Smith's first finished look.", "clock")
        self._timeline(body)

    def _timeline(self, body):
        """Smith's log as a list a person can read: what happened and when, newest first."""
        story = api.timeline(self.home, 40)
        looks = f"{story['looks']:,} routine looks in between are not listed" if story["looks"] else ""
        self._section(body, "What happened", "newest first" + (f"  \u00b7  {looks}" if looks else ""))
        if not story["items"]:
            self._empty(body, "Nothing has happened yet", "Smith's news appears here: flags that opened or cleared, "
                        "changes in the fleet, and what you did in this app.", "list")
            return
        card = self._card(body, pad=6)
        colors = {"critical": ui.LEVEL["critical"], "warning": ui.LEVEL["warning"], "info": ui.LEVEL["info"],
                  "cleared": ui.ACCENT, "note": ui.FAINT}
        words = {"critical": "Look now", "warning": "Worth a look", "info": "For your information", "cleared": "Cleared",
                 "note": "Note"}
        for i, item in enumerate(story["items"]):
            if i:
                tk.Frame(card.body, bg=ui.LINE, height=1).pack(fill="x", padx=px(8))
            row = tk.Frame(card.body, bg=ui.CARD)
            row.pack(fill="x", padx=px(8), pady=px(7))
            ui.label(row, item["when"], "small", ui.MUTED, width=18).pack(side="left", anchor="n")
            ui.dot(row, colors[item["level"]], 8).pack(side="left", anchor="n", pady=(px(5), 0))
            text = tk.Frame(row, bg=ui.CARD)
            text.pack(side="left", fill="x", expand=True, padx=(px(10), 0))
            head = tk.Frame(text, bg=ui.CARD)
            head.pack(fill="x")
            ui.label(head, item["who"], "bold", ui.STRONG if item["level"] != "note" else ui.MUTED).pack(side="left")
            ui.label(head, words[item["level"]], "small", colors[item["level"]] if item["level"] != "note" else ui.FAINT
                     ).pack(side="left", padx=(px(8), 0))
            ui.label(text, item["title"], "body", ui.TEXT if item["level"] != "note" else ui.MUTED, wrap=True).pack(fill="x")
            if item["detail"]:
                detail = item["detail"] if len(item["detail"]) <= 220 else item["detail"][:217].rstrip() + "..."
                ui.label(text, detail, "small", ui.MUTED, wrap=True).pack(fill="x", pady=(px(1), 0))
        foot = tk.Frame(body, bg=ui.BG)
        foot.pack(fill="x", pady=(px(8), 0))
        ui.Button(foot, "Open the full log", lambda: self.open_path(self.home / "logs" / "smith.log"), "quiet", "doc",
                  small=True, bg=ui.BG).pack(side="right")

    # ------------------------------------------------------------------ controls
    def _screen_controls(self, body):
        s = self.snap
        self._subtitle.configure(text="Run a look, pause Smith or change how much it may do. Nothing here touches another agent.")

        def action(title, text, button, command, kind="ghost", glyph=None, accent=None):
            card = self._card(body, accent=accent, pady=4)
            side = tk.Frame(card.body, bg=ui.CARD)
            side.pack(side="right", padx=(px(16), 0))
            btn = ui.Button(side, button, command, kind, glyph)
            btn.pack()
            if self.busy:
                btn.set_enabled(False)
            ui.label(card.body, title, "h3", ui.STRONG).pack(anchor="w")
            ui.label(card.body, text, "body", ui.MUTED, wrap=True).pack(fill="x", pady=(px(3), 0))

        action("Look now", "Runs every check and shows what Smith sees right now. Posts nothing and changes nothing.",
               "Look now", lambda: self.run_job("check"), "primary", "refresh")
        if s["paused"]:
            action("Smith is paused", "It checks and posts nothing until you resume it.", "Resume",
                   lambda: self.set_paused(False), "primary", "play", accent=ui.LEVEL["warning"])
        else:
            action("Pause Smith", "Stops all checking and posting until you resume. Use it while you rebuild the fleet.",
                   "Pause", lambda: self.set_paused(True), "ghost", "pause")
        if s["watch_only"]:
            action("Mode: watch-only", "Smith only watches and tells you. Switching fixing on lets it put a short list of things "
                   "right by itself (each with an undo); it can still never trade or touch a login.",
                   "Switch fixing on", lambda: self.set_mode(False), "ghost", "wrench")
        else:
            action("Mode: fixing on", "Smith may put a short list of things right by itself, each with an undo.",
                   "Back to watch-only", lambda: self.set_mode(True), "primary", "eye", accent=ui.LEVEL["warning"])
        action("Approve startup items", "Tells Smith that the startup scripts and self-starting programs are fine as they are now. "
               "Do this after you (or Claude) changed them on purpose.", "Approve", self.approve, "ghost", "ok")
        action("Self-check", "Smith tests its own setup: settings, folders, Discord and the Windows task.",
               "Run self-check", lambda: self.run_job("doctor"), "ghost", "health")
        action("Send a test message", "Posts one test line to your #smith Discord channel to prove the connection works.",
               "Send test", lambda: self.run_job("test-alert", confirm=("Send a test message?",
                                                                       "One short test line is posted to your Discord channel.", "Send")),
               "ghost", "send")

        now = api.text_size(self.prefs)
        card = self._card(body, pady=4)
        side = tk.Frame(card.body, bg=ui.CARD)
        side.pack(side="right", padx=(px(16), 0))
        for name, zoom in reversed(api.TEXT_SIZES):
            ui.Button(side, name, lambda z=zoom: self.set_text_size(z), "primary" if zoom == now else "ghost"
                      ).pack(side="right", padx=(px(6), 0))
        ui.label(card.body, "Text size", "h3", ui.STRONG).pack(anchor="w")
        ui.label(card.body, "Makes everything in this window larger. The window closes and comes straight back in the new size. "
                 "Ctrl with + or - does the same.",
                 "body", ui.MUTED, wrap=True).pack(fill="x", pady=(px(3), 0))

        self._fixes_section(body)
        self._section(body, "Result", self.output[0])
        card = self._card(body, fill=ui.FIELD, pad=12)
        lines = self.output[1].splitlines() or [""]
        text = tk.Text(card.body, height=max(4, min(22, len(lines) + 1)), bg=ui.FIELD, fg="#a9c4ad", font=F["mono"], bd=0,
                       highlightthickness=0, wrap="word", selectbackground=ui.ACCENT_DIM, selectforeground=ui.STRONG, padx=0, pady=0)
        text.pack(fill="x")
        text.insert("end", ("Working" if self.busy else self.output[1]))
        text.configure(state="disabled")
        if self.busy:
            self._working(text, 0)

    def _fixes_section(self, body):
        """What Smith changed by itself, each with its undo. Empty for as long as Smith is watch-only."""
        try:
            rows = api.fixes(self.home)
        except Exception:
            rows = []
        self._section(body, "What Smith fixed", "newest first" if rows else "")
        if not rows:
            card = self._card(body, pady=4, pad=14)
            ui.label(card.body, "Smith has not changed anything on this PC."
                     + (" In watch-only mode it never does." if self.snap["watch_only"] else ""), "body", ui.MUTED,
                     wrap=True).pack(fill="x")
            return
        colors = {"done": ui.ACCENT, "undone": ui.MUTED, "failed": ui.LEVEL["warning"]}
        for fix in rows[:12]:
            card = self._card(body, pady=4, pad=14)
            if fix["can_undo"]:
                side = tk.Frame(card.body, bg=ui.CARD)
                side.pack(side="right", padx=(px(16), 0))
                ui.Button(side, "Undo", lambda f=fix: self.undo_fix(f), "ghost", "undo", small=True).pack()
            top = tk.Frame(card.body, bg=ui.CARD)
            top.pack(fill="x")
            ui.Chip(top, fix["status_words"], colors.get(fix["status"], ui.MUTED)).pack(side="left")
            ui.label(top, f"fix {fix['id']}" + (f"  \u00b7  {fix['age']} ago" if fix["age"] else ""), "small",
                     ui.MUTED).pack(side="left", padx=px(10))
            ui.label(card.body, fix["title"], "h3", ui.STRONG, wrap=True).pack(fill="x", pady=(px(6), 0))
            if fix["paths"]:
                ui.label(card.body, "\n".join(fix["paths"]), "mono", "#a9c4ad", wrap=True).pack(fill="x", pady=(px(4), 0))

    def undo_fix(self, fix):
        if not self.confirm(f"Undo fix {fix['id']}?", "Smith puts the files back exactly as they were before this fix: "
                            + fix["title"], "Undo"):
            return
        try:
            ok, words = api.undo_fix(self.home, fix["id"])
        except Exception as exc:
            ok, words = False, f"Nothing was undone: {type(exc).__name__}"
        self.output = (f"Undo fix {fix['id']}  \u00b7  {time.strftime('%H:%M:%S')}", words)
        self.toast(words, "ok" if ok else "warning")
        self._render(keep_scroll=True)

    def _working(self, text, n):
        """Three dots that come and go while a job runs, so the window never looks frozen."""
        if not self.busy or not text.winfo_exists():
            return
        text.configure(state="normal")
        text.delete("1.0", "end")
        text.insert("end", "Working" + " ." * (n % 4) + "\n\nThis takes a few seconds. You can keep using the app.")
        text.configure(state="disabled")
        self.root.after(400, lambda: self._working(text, n + 1))

    def run_job(self, job: str, confirm=None):
        if self.busy:
            self.toast("One thing at a time: wait for the current job to finish.", "warning")
            return
        if confirm and not self.confirm(*confirm):
            return
        names = {"check": "Look now", "doctor": "Self-check", "test-alert": "Test message"}
        self.busy = job
        self.toast(f"{names.get(job, job)} is running ...", "info")
        self.show("controls")

        def work():
            try:
                code, words = api.run_job(self.home, job)
            except Exception as exc:                 # whatever happens, the app must get its answer back
                code, words = 1, f"This could not be run: {type(exc).__name__}"
            self.jobs.put((job, code, words))

        threading.Thread(target=work, daemon=True).start()

    def _drain(self):
        try:
            self._drain_jobs()
        finally:                                     # a problem with one answer must not stop the next ones
            self.root.after(200, self._drain)

    def _drain_jobs(self):
        """Take the answers of finished jobs from the worker threads and show them."""
        try:
            while True:
                job, code, words = self.jobs.get_nowait()
                names = {"check": "Look now", "doctor": "Self-check", "test-alert": "Test message",
                         "approve": "Approve startup items"}
                self.busy = ""
                self.output = (f"{names.get(job, job)}  ·  {time.strftime('%H:%M:%S')}", words)
                if job == "approve":
                    self.toast(words, "ok" if "Nothing was approved" not in words else "warning")
                else:
                    self.toast(f"{names.get(job, job)} finished." if code == 0 else f"{names.get(job, job)} reported a problem.",
                               "ok" if code == 0 else "warning")
                self.snap = api.snapshot(self.home)
                self.fresh = api.new_since(self.snap["flags"], self.prefs.get("seen_ts"))
                if self.screen == "controls":
                    self._render()
                    self.scroll.canvas.yview_moveto(1.0)
        except queue.Empty:
            pass

    def set_paused(self, paused: bool):
        if paused and not self.confirm("Pause Smith?", "While paused, Smith checks nothing and posts nothing. "
                                       "You can resume here at any time.", "Pause"):
            return
        self.toast(api.set_paused(self.home, paused), "warning" if paused else "ok")
        self.refresh(force=True)

    def set_mode(self, watch_only: bool):
        if not watch_only and not self.confirm(
                "Switch fixing on?", "Smith will then put a short list of things right by itself, such as moving stray key "
                "copies into its quarantine. Every fix can be undone. It can never trade or touch a login.", "Switch fixing on"):
            return
        try:
            self.toast(api.set_watch_only(self.home, watch_only), "ok")
        except Exception as exc:
            self.toast(f"The mode was not changed: {exc}", "warning")
        self.refresh(force=True)

    def approve(self):
        if not self.confirm("Approve startup items?", "Smith will treat every startup script and self-starting program as fine "
                            "the way it is right now. Only do this if you know why they changed.", "Approve"):
            return
        if self.busy:
            self.toast("One thing at a time: wait for the current job to finish.", "warning")
            return
        self.busy = "approve"                        # off the window's thread: it may wait for a look to finish
        self.show("controls")

        def work():
            try:
                words = api.approve_startup(self.home)
            except Exception as exc:
                words = f"Nothing was approved: {type(exc).__name__}"
            self.jobs.put(("approve", 0, words))

        threading.Thread(target=work, daemon=True).start()

    # ------------------------------------------------------------------ about
    def _screen_about(self, body):
        s = self.snap
        self._subtitle.configure(text="Where things are and how to get help.")
        card = self._card(body)
        ui.label(card.body, f"Smith {__version__}", "h2", ui.STRONG).pack(anchor="w")
        ui.label(card.body, "Your personal security agent. It watches the agent fleet on this PC, tells you in plain words what "
                 "needs you, and never trades, approves or opens a key.", "body", ui.MUTED, wrap=True).pack(fill="x", pady=(px(4), px(12)))
        row = ui.Flow(card.body, bg=ui.CARD, row_gap=8)
        row.pack(fill="x")
        code = Path(__file__).resolve().parents[2]
        row.add(ui.Button(row, "User guide", lambda: self.open_path(code / "USER_GUIDE.txt"), "primary", "doc"))
        row.add(ui.Button(row, "Smith folder", lambda: self.open_path(self.home), "ghost", "folder"))
        row.add(ui.Button(row, "Log folder", lambda: self.open_path(self.home / "logs"), "ghost", "folder"))
        row.add(ui.Button(row, "Put Smith on the desktop", self.shortcut, "ghost", "home"))
        self._whats_new(body)
        self._section(body, "Details")
        card = self._card(body)
        for name, value in (("Version running the looks", s["version"]), ("Smith folder", s["home"]),
                            ("Looks so far", f"{s['looks_total']:,}"), ("Discord", s["discord"] or "not set up"),
                            ("Mode", s["mode"]), ("Messages waiting", str(s["messages_waiting"]))):
            row = tk.Frame(card.body, bg=ui.CARD)
            row.pack(fill="x", pady=px(3))
            ui.label(row, name, "body", ui.MUTED, width=26).pack(side="left")
            ui.label(row, value, "body", ui.TEXT, wrap=True).pack(side="left", fill="x", expand=True)
        self._section(body, "Keyboard")
        card = self._card(body)
        for keys, what in (("Ctrl + 1 to 6", "Switch between the screens"), ("F5", "Read Smith's newest look again"),
                           ("Ctrl + F", "Search the flags"), ("Esc in the search box", "Clear the search"),
                           ("Ctrl and + or -", "Larger or smaller text (Ctrl + 0: normal)"),
                           ("Up and Down, then Enter", "Walk through the flags and open one"), ("Mouse wheel", "Scroll")):
            row = tk.Frame(card.body, bg=ui.CARD)
            row.pack(fill="x", pady=px(3))
            ui.label(row, keys, "bold", ui.TEXT, width=26).pack(side="left")
            ui.label(row, what, "body", ui.MUTED).pack(side="left")

    def shortcut(self):
        ok, words = api.desktop_shortcut(self.home)
        self.toast(words, "ok" if ok else "warning")

    def _whats_new(self, body):
        """The last few versions in plain words, so a weekly update never arrives unexplained."""
        news = api.whats_new(self.home, 12)
        if not news:
            return
        shown = news if self.all_news else news[:3]
        self._section(body, "What's new", f"the last {len(shown)} of {len(news)} versions" if len(news) > len(shown) else "")
        card = self._card(body, pad=6)
        for i, entry in enumerate(shown):
            if i:
                tk.Frame(card.body, bg=ui.LINE, height=1).pack(fill="x", padx=px(8))
            row = tk.Frame(card.body, bg=ui.CARD)
            row.pack(fill="x", padx=px(8), pady=px(9))
            left = tk.Frame(row, bg=ui.CARD, width=px(92))
            left.pack(side="left", anchor="n")
            left.pack_propagate(False)
            left.configure(height=px(44))
            ui.Chip(left, entry["version"], ui.ACCENT if entry["version"] == __version__ else ui.MUTED).pack(anchor="w")
            ui.label(left, entry["date"], "tiny", ui.MUTED).pack(anchor="w", pady=(px(4), 0))
            text = tk.Frame(row, bg=ui.CARD)
            text.pack(side="left", fill="x", expand=True)
            ui.label(text, entry["headline"], "bold", ui.STRONG, wrap=True).pack(fill="x")
            if entry["text"]:
                ui.label(text, entry["text"], "small", ui.MUTED, wrap=True).pack(fill="x", pady=(px(2), 0))
        if len(news) > 3:
            foot = tk.Frame(body, bg=ui.BG)
            foot.pack(fill="x", pady=(px(8), 0))
            ui.Button(foot, "Show fewer" if self.all_news else "Show older versions", self.toggle_news, "quiet",
                      "up" if self.all_news else "down", small=True, bg=ui.BG).pack(side="right")

    def toggle_news(self):
        self.all_news = not self.all_news
        self._render(keep_scroll=True)

    def open_path(self, path):
        try:
            os.startfile(str(path))              # Explorer for a folder, Notepad for the guide
        except (OSError, AttributeError) as exc:
            self.toast(f"Could not open {path}: {type(exc).__name__}", "warning")

    # ------------------------------------------------------------------ a small dark yes/no window
    def confirm(self, title: str, text: str, yes: str = "Yes") -> bool:
        if not self.root.winfo_viewable():
            return False
        answer = {"yes": False}
        win = tk.Toplevel(self.root, bg=ui.BG)
        win.title(title)
        win.transient(self.root)
        win.resizable(False, False)
        frame = tk.Frame(win, bg=ui.BG)
        frame.pack(padx=px(24), pady=px(22))
        ui.label(frame, title, "h2", ui.STRONG).pack(anchor="w")
        tk.Label(frame, text=text, font=F["body"], fg=ui.TEXT, bg=ui.BG, justify="left", anchor="w",
                 wraplength=px(400)).pack(anchor="w", pady=(px(8), px(18)))
        row = tk.Frame(frame, bg=ui.BG)
        row.pack(fill="x")

        def close(value):
            answer["yes"] = value
            win.destroy()

        ui.Button(row, yes, lambda: close(True), "primary", bg=ui.BG).pack(side="right")
        cancel = ui.Button(row, "Cancel", lambda: close(False), "ghost", bg=ui.BG)
        cancel.pack(side="right", padx=px(8))
        win.bind("<Escape>", lambda _e: close(False))
        win.update_idletasks()
        x = self.root.winfo_rootx() + (self.root.winfo_width() - win.winfo_width()) // 2
        y = self.root.winfo_rooty() + (self.root.winfo_height() - win.winfo_height()) // 3
        win.geometry(f"+{max(0, x)}+{max(0, y)}")
        ui.dark_window(win)
        win.grab_set()
        cancel.focus_set()
        self.root.wait_window(win)
        return answer["yes"]

    def fade_in(self, step: int = 0, steps: int = 9):
        """Bring the window from clear to solid in about a sixth of a second. It can never be left clear."""
        try:
            last = step >= steps - 1
            self.root.attributes("-alpha", 1.0 if last else ui.ease_out((step + 1) / steps))
        except tk.TclError:
            return
        if last:
            self._fading = False
        else:
            self.root.after(16, lambda: self.fade_in(step + 1, steps))

    def run(self):
        if self._fading:
            self.root.after(10, self.fade_in)
            self.root.after(1500, lambda: self._fading and self.fade_in(10**6))     # belt and braces
        self.root.mainloop()


def main(home, start: str = "overview") -> int:
    if already_open():
        return 0
    try:
        while True:
            app = App(home, start, fade=True)
            app.run()
            if not app.again:
                break
            start = app.screen
    except Exception:
        # Started without a console (pythonw), so a problem would be invisible: keep it and say where it is.
        import traceback
        from smith.store import HomeStore
        from smith.util import redact
        path = HomeStore(home).append_line(time.strftime("%Y-%m-%d %H:%M:%S ") + redact(traceback.format_exc()),
                                           "logs", "app_error.log")
        try:
            from tkinter import messagebox
            messagebox.showerror(TITLE, f"The Smith app ran into a problem and closed.\n\nThe details are in:\n{path}")
        except Exception:
            pass
        return 1
    return 0
