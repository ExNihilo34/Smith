"""The look of Smith's desktop app: colours, type, smooth-edged shapes and the few custom controls.

Native Tk only (standard library). Tk draws jagged curves on Windows, so the round shapes here (the score
ring, card corners, dots) are computed pixel by pixel with soft edges and shown as small images.
"""

from __future__ import annotations

import math
import sys
import tkinter as tk
import tkinter.font as tkfont

# ---------------------------------------------------------------------------- theme (Smith's green on near-black)
BG = "#0b0f0c"
SIDE = "#0e1410"
CARD = "#121814"
CARD_HI = "#18211b"
FIELD = "#0d120f"
LINE = "#1f2a22"
LINE_HI = "#2c3b30"
TEXT = "#d7e3d8"
STRONG = "#ffffff"
MUTED = "#7f9884"
FAINT = "#4f6354"
ACCENT = "#7dff9a"
ACCENT_HI = "#a4ffb8"
ACCENT_DIM = "#1d3a26"
LEVEL = {"critical": "#ff5c5c", "warning": "#ffb347", "info": "#6cb6ff", "ok": ACCENT, "off": "#5d7262"}
LEVEL_DIM = {"critical": "#3a1a1a", "warning": "#3a2a14", "info": "#16283a", "ok": ACCENT_DIM, "off": "#1a221c"}

# Segoe Fluent Icons / Segoe MDL2 Assets code points (the icon fonts that ship with Windows)
GLYPH = {"home": "\uE80F", "flag": "\uE7C1", "fleet": "\uE9D9", "pulse": "\uE9D9", "people": "\uE716", "tools": "\uE90F",
         "info": "\uE946", "refresh": "\uE72C", "ok": "\uE73E", "undo": "\uE7A7", "play": "\uE768", "pause": "\uE769",
         "shield": "\uEA18", "warn": "\uE7BA", "error": "\uEA39", "folder": "\uE8B7", "doc": "\uE8A5", "bulb": "\uEA80",
         "clock": "\uE823", "send": "\uE724", "search": "\uE721", "chev": "\uE76C", "down": "\uE70D", "up": "\uE70E",
         "heart": "\uEB52", "list": "\uE8FD", "lock": "\uE72E", "close": "\uE711", "activity": "\uE9D2", "robot": "\uE99A",
         "copy": "\uE8C8", "eye": "\uE7B3", "wrench": "\uE90F", "health": "\uE95E", "history": "\uE81C"}

S = 1.0                     # pixel scale for this screen (1.0 at 96 dpi), set by init()
F: dict = {}                # named fonts, set by init()
_IMG: dict = {}             # image cache, lives as long as the window


def px(n: float) -> int:
    return max(1, int(round(n * S)))


def dpi_aware() -> None:
    """Ask Windows for sharp text on high-resolution screens. Must run before the window exists."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


def init(root: tk.Misc, zoom: float = 1.0) -> None:
    """zoom (3.36.0) is the owner's text size: 1.0 is normal; everything, not only the letters, grows with it."""
    global S
    _IMG.clear()                    # images belong to one window; a new window starts clean
    zoom = max(1.0, min(1.5, float(zoom)))
    try:
        S = max(1.0, min(3.0, root.winfo_fpixels("1i") / 96.0)) * zoom
    except tk.TclError:
        S = zoom
    have = set(tkfont.families(root))

    def pick(*names):
        return next((n for n in names if n in have), "TkDefaultFont")

    text = pick("Segoe UI Variable Text", "Segoe UI")
    disp = pick("Segoe UI Variable Display", "Segoe UI")
    semi = pick("Segoe UI Variable Display Semib", "Segoe UI Semibold", "Segoe UI")
    num = pick("Bahnschrift SemiBold", "Bahnschrift", "Segoe UI Semibold", "Segoe UI")
    mono = pick("Cascadia Mono", "Cascadia Code", "Consolas", "Courier New")
    icon = pick("Segoe Fluent Icons", "Segoe MDL2 Assets")
    F.clear()
    F.update({
        "body": (text, 10), "small": (text, 9), "tiny": (text, 8), "bold": (semi, 10), "h1": (semi, 20), "h2": (semi, 13),
        "h3": (semi, 11), "cap": (semi, 8), "num": (num, 40), "stat": (num, 20), "mono": (mono, 9), "brand": (num, 15),
        "icon": (icon, 12), "icon_s": (icon, 10), "icon_l": (icon, 16), "nav": (text, 10), "nav_on": (semi, 10),
    })
    for name, (family, size) in list(F.items()):
        F[name] = (family, max(size, int(round(size * zoom))))
    F["has_icons"] = icon != "TkDefaultFont"


def dark_window(win: tk.Misc) -> None:
    """Dark title bar in Smith's colours (Windows 11; quietly does nothing elsewhere)."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        from ctypes import wintypes
        win.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(win.winfo_id()) or win.winfo_id()
        dwm = ctypes.windll.dwmapi.DwmSetWindowAttribute

        def put(attr, value):
            v = wintypes.DWORD(value)
            dwm(wintypes.HWND(hwnd), wintypes.DWORD(attr), ctypes.byref(v), ctypes.sizeof(v))

        def colorref(hex_color):
            r, g, b = rgb(hex_color)
            return r | (g << 8) | (b << 16)

        put(20, 1)                     # DWMWA_USE_IMMERSIVE_DARK_MODE
        put(35, colorref(BG))          # DWMWA_CAPTION_COLOR
        put(34, colorref(LINE))        # DWMWA_BORDER_COLOR
        put(36, colorref(MUTED))       # DWMWA_TEXT_COLOR
    except Exception:
        pass


# ---------------------------------------------------------------------------- soft-edged shapes
def rgb(color: str) -> tuple[int, int, int]:
    color = color.lstrip("#")
    return int(color[0:2], 16), int(color[2:4], 16), int(color[4:6], 16)


def mix(a: str, b: str, t: float) -> str:
    """Colour a blended toward b by t (0..1)."""
    t = 0.0 if t < 0 else 1.0 if t > 1 else t
    ar, ag, ab = rgb(a)
    br, bg_, bb = rgb(b)
    return f"#{int(ar + (br - ar) * t + .5):02x}{int(ag + (bg_ - ag) * t + .5):02x}{int(ab + (bb - ab) * t + .5):02x}"


def _clamp(v: float) -> float:
    return 0.0 if v < 0 else 1.0 if v > 1 else v


def ring_rows(size: int, thick: float, frac: float, fg: str, track: str, bg: str, glow: float = 0.0) -> list[list[str]]:
    """Pixel rows of a progress ring that starts at the top and runs clockwise, with round ends.

    glow (0..1) adds a soft light around the lit part; the ring then leaves a margin of 1.6 x thick for it."""
    frac = _clamp(frac)
    c = size / 2.0
    reach = thick * 1.6 if glow else 0.0
    rmid = c - thick / 2.0 - 1.0 - reach
    half = thick / 2.0
    sweep = frac * 2 * math.pi
    ex, ey = c + rmid * math.sin(sweep), c - rmid * math.cos(sweep)
    sx, sy = c, c - rmid
    full = frac >= 0.999
    rows = []
    for y in range(size):
        dy = y + 0.5 - c
        row = []
        for x in range(size):
            dx = x + 0.5 - c
            d = math.hypot(dx, dy)
            ann = _clamp(half - abs(d - rmid) + 0.5)
            base = bg
            if glow and frac > 0:
                away = abs(d - rmid) - half
                if away < reach:
                    near = 1.0
                    if not full:
                        t = math.atan2(dx, -dy)
                        if t < 0:
                            t += 2 * math.pi
                        if t > sweep:                             # past the end of the arc: fade with the distance
                            beyond = min(t - sweep, 2 * math.pi - t) * rmid
                            near = max(0.0, 1.0 - beyond / reach)
                    fall = (1.0 - max(0.0, away) / reach) * near
                    if fall > 0:
                        base = mix(bg, fg, glow * fall * fall)
            if ann <= 0:
                row.append(base)
                continue
            col = mix(base, track, ann)
            if frac > 0:
                if full:
                    cov = ann
                else:
                    t = math.atan2(dx, -dy)
                    if t < 0:
                        t += 2 * math.pi
                    cov = ann if t <= sweep else 0.0
                    if cov < 1:
                        cap = max(_clamp(half - math.hypot(x + 0.5 - sx, y + 0.5 - sy) + 0.5),
                                  _clamp(half - math.hypot(x + 0.5 - ex, y + 0.5 - ey) + 0.5))
                        cov = max(cov, cap)
                if cov > 0:
                    col = mix(col, fg, cov)
            row.append(col)
        rows.append(row)
    return rows


def corner_rows(r: int, fill: str, border: str, bg: str, quad: str) -> list[list[str]]:
    """One rounded corner (r x r pixels) of a filled box with a 1-pixel border. quad: nw, ne, sw, se."""
    rows = []
    for y in range(r):
        row = []
        for x in range(r):
            d = math.hypot(x + 0.5 - r, y + 0.5 - r)
            outer = _clamp(r - d + 0.5)
            inner = _clamp(r - 1.0 - d + 0.5)
            row.append(mix(mix(bg, border, outer), fill, inner))
        rows.append(row)
    if quad in ("ne", "se"):
        rows = [list(reversed(row)) for row in rows]
    if quad in ("sw", "se"):
        rows = list(reversed(rows))
    return rows


def dot_rows(size: int, color: str, bg: str, halo: str | None = None) -> list[list[str]]:
    c = size / 2.0
    r = c * (0.55 if halo else 0.92)
    rows = []
    for y in range(size):
        row = []
        for x in range(size):
            d = math.hypot(x + 0.5 - c, y + 0.5 - c)
            col = bg
            if halo:
                col = mix(col, halo, _clamp(c - d + 0.5))
            row.append(mix(col, color, _clamp(r - d + 0.5)))
        rows.append(row)
    return rows


def image(master: tk.Misc, key: tuple, make) -> tk.PhotoImage:
    """A cached image built from pixel rows."""
    img = _IMG.get(key)
    if img is None:
        rows = make()
        img = tk.PhotoImage(master=master, width=len(rows[0]), height=len(rows))
        img.put(" ".join("{" + " ".join(row) + "}" for row in rows))
        _IMG[key] = img
    return img


def ring_image(master, size, thick, frac, fg, track=LINE, bg=CARD, glow=0.0):
    frac = round(_clamp(frac), 2)
    return image(master, ("ring", size, thick, frac, fg, track, bg, glow),
                 lambda: ring_rows(size, thick, frac, fg, track, bg, glow))


def flash_taskbar(root, times: int = 4) -> bool:
    """Blink the window's taskbar button a few times (Windows only). Never steals the keyboard."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        from ctypes import wintypes

        class FLASHWINFO(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.UINT), ("hwnd", wintypes.HWND), ("dwFlags", wintypes.DWORD),
                        ("uCount", wintypes.UINT), ("dwTimeout", wintypes.DWORD)]

        hwnd = ctypes.windll.user32.GetParent(root.winfo_id()) or root.winfo_id()
        info = FLASHWINFO(ctypes.sizeof(FLASHWINFO), hwnd, 0x00000002 | 0x0000000C, times, 0)   # tray button, until in front
        ctypes.windll.user32.FlashWindowEx(ctypes.byref(info))
        return True
    except Exception:
        return False


def ease_out(t: float) -> float:
    """0..1 to 0..1, fast first and gently to rest."""
    t = _clamp(t)
    return 1 - (1 - t) ** 3


# ---------------------------------------------------------------------------- hints
def tip(widget, text, delay_ms: int = 500):
    """A small dark hint that appears when the mouse rests on widget. `text` may be a function, asked when shown.

    Only for widgets without children (a chip, a label, a dot): on a frame the hint would flicker."""
    state = {"after": None}

    def cancel(_event=None):
        if state["after"] is not None:
            try:
                widget.after_cancel(state["after"])
            except tk.TclError:
                pass
            state["after"] = None
        hide_tip(widget)

    def due():
        state["after"] = None
        try:
            if not widget.winfo_exists() or not widget.winfo_viewable():
                return
            x, y = widget.winfo_pointerxy()
            if widget.winfo_containing(x, y) is not widget:
                return                                 # the mouse has moved on
        except tk.TclError:
            return
        show_tip(widget, text() if callable(text) else text)

    def arm(_event=None):
        cancel()
        state["after"] = widget.after(delay_ms, due)

    widget.bind("<Enter>", arm, add="+")
    for event in ("<Leave>", "<ButtonPress>", "<Destroy>"):
        widget.bind(event, cancel, add="+")
    return widget


def show_tip(widget, text: str):
    """Put the hint window under widget (above it when there is no room below). One hint per window at a time."""
    hide_tip(widget)
    if not text:
        return None
    top = widget.winfo_toplevel()
    win = tk.Toplevel(top, bg=LINE_HI)
    win.wm_overrideredirect(True)
    try:
        win.attributes("-topmost", True)
    except tk.TclError:
        pass
    tk.Label(win, text=text, font=F["small"], fg=TEXT, bg=FIELD, justify="left", wraplength=px(300), padx=px(10),
             pady=px(7), bd=0).pack(padx=1, pady=1)
    win.update_idletasks()
    w, h = win.winfo_reqwidth(), win.winfo_reqheight()
    x = min(max(px(4), widget.winfo_rootx()), max(px(4), widget.winfo_screenwidth() - w - px(4)))
    y = widget.winfo_rooty() + widget.winfo_height() + px(6)
    if y + h > widget.winfo_screenheight() - px(4):
        y = widget.winfo_rooty() - h - px(6)
    win.geometry(f"+{x}+{y}")
    top._smith_tip = win

    def fade(step=0):                                  # a hint eases in; it is solid within a tenth of a second
        try:
            if win.winfo_exists():
                win.attributes("-alpha", (0.4, 0.75, 1.0)[step])
                if step < 2:
                    win.after(25, lambda: fade(step + 1))
        except tk.TclError:
            pass
    fade()
    return win


def hide_tip(widget):
    try:
        top = widget.winfo_toplevel()
    except tk.TclError:
        return
    win = getattr(top, "_smith_tip", None)
    top._smith_tip = None
    if win is not None:
        try:
            win.destroy()
        except tk.TclError:
            pass


def hover(widget, enter, leave) -> None:
    """Call enter() when the mouse comes over widget or anything inside it, leave() when it is really gone."""
    def is_inside(event):
        under = widget.winfo_containing(event.x_root, event.y_root)
        while under is not None:
            if under is widget:
                return True
            under = getattr(under, "master", None)
        return False

    widget.bind("<Enter>", lambda _e: enter(), add="+")
    widget.bind("<Leave>", lambda e: None if is_inside(e) else leave(), add="+")


def dot_image(master, size, color, bg, halo=None):
    return image(master, ("dot", size, color, bg, halo), lambda: dot_rows(size, color, bg, halo))


def app_icon(master, size=64):
    return image(master, ("icon", size), lambda: ring_rows(size, size * 0.17, 0.78, ACCENT, "#1f3a28", BG))


def score_color(value: int) -> str:
    return ACCENT if value >= 90 else "#c8f07a" if value >= 70 else LEVEL["warning"] if value >= 50 else LEVEL["critical"]


def png_bytes(rows: list, alpha: list | None = None) -> bytes:
    """A PNG file from pixel rows of '#rrggbb' (and, if given, rows of 0..255 alpha). Standard library only."""
    import struct
    import zlib
    h, w = len(rows), len(rows[0])
    raw = bytearray()
    for y, row in enumerate(rows):
        raw.append(0)
        for x, color in enumerate(row):
            raw += bytes.fromhex(color[1:])
            if alpha is not None:
                raw.append(alpha[y][x])

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    head = struct.pack(">IIBBBBB", w, h, 8, 6 if alpha is not None else 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", head) + chunk(b"IDAT", zlib.compress(bytes(raw), 9)) + chunk(b"IEND", b"")


def icon_rows(size: int) -> tuple[list, list]:
    """Smith's mark (the green ring on a dark rounded tile) as colour rows and alpha rows."""
    pad = size * 0.2
    inner = max(4, int(round(size - 2 * pad)))
    ring = ring_rows(inner, max(2.0, inner * 0.19), 0.78, ACCENT, "#24402e", BG)
    off = (size - inner) // 2
    r = size * 0.23
    rows, alpha = [], []
    for y in range(size):
        row, arow = [], []
        for x in range(size):
            cx = min(max(x + 0.5, r), size - r)
            cy = min(max(y + 0.5, r), size - r)
            arow.append(int(255 * _clamp(r - math.hypot(x + 0.5 - cx, y + 0.5 - cy) + 0.5)))
            inside = off <= x < off + inner and off <= y < off + inner
            row.append(ring[y - off][x - off] if inside else BG)
        rows.append(row)
        alpha.append(arow)
    return rows, alpha


def ico_bytes(sizes=(16, 24, 32, 48, 64, 256)) -> bytes:
    """A Windows .ico holding Smith's mark at several sizes (each stored as PNG)."""
    import struct
    images = [png_bytes(*icon_rows(s)) for s in sizes]
    out = struct.pack("<HHH", 0, 1, len(images))
    offset = 6 + 16 * len(images)
    for s, data in zip(sizes, images):
        out += struct.pack("<BBBBHHII", s % 256, s % 256, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
    return out + b"".join(images)


def draw_round(canvas, x, y, w, h, radius, fill, border, bg, tag, bg_right=None):
    """A soft-cornered box on a canvas. bg is what lies outside it (bg_right: outside its right-hand corners)."""
    r = max(1, min(int(radius), w // 2, h // 2))
    canvas.create_rectangle(x + r, y, x + w - r, y + h, fill=fill, outline="", tags=tag)
    canvas.create_rectangle(x, y + r, x + w, y + h - r, fill=fill, outline="", tags=tag)
    for quad, cx, cy in (("nw", x, y), ("ne", x + w - r, y), ("sw", x, y + h - r), ("se", x + w - r, y + h - r)):
        outside = bg_right if (bg_right and quad in ("ne", "se")) else bg
        img = image(canvas, ("corner", r, fill, border, outside, quad),
                    lambda q=quad, o=outside: corner_rows(r, fill, border, o, q))
        canvas.create_image(cx, cy, image=img, anchor="nw", tags=tag)
    if border != fill:
        canvas.create_line(x + r, y, x + w - r, y, fill=border, tags=tag)
        canvas.create_line(x + r, y + h - 1, x + w - r, y + h - 1, fill=border, tags=tag)
        canvas.create_line(x, y + r, x, y + h - r, fill=border, tags=tag)
        canvas.create_line(x + w - 1, y + r, x + w - 1, y + h - r, fill=border, tags=tag)


class Bar(tk.Canvas):
    """A smooth horizontal bar: share (0..1) of the track is filled."""

    def __init__(self, master, share, color=ACCENT, bg=CARD, height=8):
        super().__init__(master, height=px(height), bg=bg, highlightthickness=0, bd=0)
        self.share, self.color, self.outer = max(0.0, min(1.0, share)), color, bg
        self.bind("<Configure>", lambda e: self.paint(e.width))

    def paint(self, w):
        self.delete("all")
        h = int(self.cget("height"))
        if w < h * 2:
            return
        draw_round(self, 0, 0, w, h, h // 2, LINE, LINE, self.outer, "bar")
        fill_w = max(h, int(w * self.share))
        draw_round(self, 0, 0, fill_w, h, h // 2, self.color, self.color, self.outer, "bar", bg_right=LINE if fill_w < w - 1 else None)


class Stack(tk.Canvas):
    """One bar cut into rounded pieces, one per (value, color): how a total splits up."""

    def __init__(self, master, parts, bg=CARD, height=8):
        super().__init__(master, height=px(height), bg=bg, highlightthickness=0, bd=0)
        self.parts, self.outer = [(float(v), c) for v, c in parts if v and v > 0], bg
        self.bind("<Configure>", lambda e: self.paint(e.width))

    def widths(self, w: int) -> list[int]:
        """The width of each piece: its share of w, but never thinner than the bar is high."""
        h, gap = int(self.cget("height")), px(3)
        room = w - gap * (len(self.parts) - 1)
        total = sum(v for v, _c in self.parts)
        if not self.parts or room < h * len(self.parts):
            return []
        out = [max(h, int(room * v / total)) for v, _c in self.parts]
        while sum(out) > room:                           # the thin ones were widened: take it from the widest
            out[out.index(max(out))] -= 1
        out[out.index(max(out))] += room - sum(out)
        return out

    def paint(self, w):
        self.delete("all")
        h, x = int(self.cget("height")), 0
        if not self.parts:
            if w >= h * 2:
                draw_round(self, 0, 0, w, h, h // 2, LINE, LINE, self.outer, "bar")
            return
        for (_v, color), width in zip(self.parts, self.widths(w)):
            draw_round(self, x, 0, width, h, h // 2, color, color, self.outer, "bar")
            x += width + px(3)


def spark_points(values, width: int, height: int, pad: int) -> list[float]:
    """Canvas coordinates of a small trend line: oldest on the left, newest on the right, the highest value at the
    top. A line that never moves runs through the middle."""
    values = [float(v) for v in values]
    if len(values) < 2:
        return []
    low, high = min(values), max(values)
    out = []
    for i, v in enumerate(values):
        x = pad + (width - 2 * pad) * i / (len(values) - 1)
        y = height / 2 if high == low else pad + (height - 2 * pad) * (1 - (v - low) / (high - low))
        out += [round(x, 1), round(y, 1)]
    return out


class Spark(tk.Canvas):
    """A trend at a glance: one thin line with a dot on 'now'. 3.34.0."""

    def __init__(self, master, values, color=ACCENT, bg=CARD, width=92, height=30):
        super().__init__(master, width=px(width), height=px(height), bg=bg, highlightthickness=0, bd=0)
        w, h, pad = px(width), px(height), px(4)
        self.points = spark_points(values, w, h, pad)
        if self.points:
            self.create_line(*self.points, fill=mix(bg, color, 0.62), width=max(1, px(2)), joinstyle="round", capstyle="round")
            x, y = self.points[-2:]
            r = px(3)
            self.create_oval(x - r, y - r, x + r, y + r, fill=color, outline=bg, width=max(1, px(1)))


class Columns(tk.Canvas):
    """A crisp little column chart: one column per value, the newest on the right."""

    def __init__(self, master, values, color=ACCENT, bg=CARD, height=64, top=None, on_hover=None):
        """on_hover(index) is called as the mouse moves over a column, on_hover(None) when it leaves."""
        super().__init__(master, height=px(height), bg=bg, highlightthickness=0, bd=0)
        self.values, self.color, self.top, self.on_hover = list(values), color, top, on_hover
        self._bars, self._lit = [], None
        self.bind("<Configure>", lambda e: self.paint(e.width))
        if on_hover:
            self.bind("<Motion>", lambda e: self.light(self.index_at(e.x)))
            self.bind("<Leave>", lambda _e: self.light(None))

    def index_at(self, x) -> int | None:
        n = len(self._bars)
        w = self.winfo_width()
        if not n or w <= 0:
            return None
        return max(0, min(n - 1, int(x * n / w)))

    def light(self, index):
        """Brighten one column (or none) and tell the owner of the chart."""
        if index == self._lit:
            return
        if self._lit is not None and self._lit < len(self._bars):
            item, col = self._bars[self._lit]
            self.itemconfigure(item, fill=col)
        self._lit = index
        if index is not None and index < len(self._bars):
            item, col = self._bars[index]
            self.itemconfigure(item, fill=mix(col, "#ffffff", 0.45))
        if self.on_hover:
            self.on_hover(index)

    def paint(self, w):
        self.delete("all")
        h = int(self.cget("height"))
        n = len(self.values)
        if not n or w < 20:
            return
        top = self.top or max(max(self.values), 1)
        gap = px(2) if w / n >= px(5) else 0
        step = w / n
        self._bars, self._lit = [], None
        for i, v in enumerate(self.values):
            x0 = int(i * step)
            x1 = max(x0 + 1, int((i + 1) * step) - gap)
            y = h - max(px(2), int((h - px(2)) * min(1.0, v / top)))
            col = self.color(v) if callable(self.color) else self.color
            self._bars.append((self.create_rectangle(x0, y, x1, h, fill=col, outline=""), col))


# ---------------------------------------------------------------------------- controls
class RoundBox(tk.Canvas):
    """A rounded, bordered box drawn on a canvas. Cards and buttons are built from it."""

    def __init__(self, master, fill=CARD, border=LINE, bg=BG, radius=12, **kw):
        super().__init__(master, bg=bg, highlightthickness=0, bd=0, **kw)
        self.fill, self.border, self.outer, self.radius = fill, border, bg, px(radius)
        self._size = (0, 0)
        self.bind("<Configure>", self._on_size, add="+")

    def _on_size(self, event):
        if (event.width, event.height) != self._size:
            self._size = (event.width, event.height)
            self.paint()

    def recolor(self, fill=None, border=None):
        self.fill = fill or self.fill
        self.border = border or self.border
        self.paint()

    def paint(self):
        w, h = self._size
        self.delete("box")
        if w < 2 or h < 2:
            return
        draw_round(self, 0, 0, w, h, self.radius, self.fill, self.border, self.outer, "box")
        self.tag_lower("box")


class Search(RoundBox):
    """A rounded text box with a magnifier. on_change(text) is called as the owner types."""

    def __init__(self, master, text="", hint="Search", on_change=None, bg=BG, width=220):
        super().__init__(master, fill=FIELD, border=LINE_HI, bg=bg, radius=8, width=px(width), height=px(30))
        self.hint, self.on_change, self._hinting = hint, on_change, False
        self.entry = tk.Entry(self, bg=FIELD, fg=TEXT, insertbackground=ACCENT, bd=0, highlightthickness=0, font=F["body"],
                              selectbackground=ACCENT_DIM, selectforeground=STRONG)
        x = px(30) if F.get("has_icons") else px(10)
        if F.get("has_icons"):
            self.create_text(px(11), px(16), text=GLYPH["search"], font=F["icon_s"], fill=MUTED, anchor="w", tags="label")
        self.create_window(x, px(15), window=self.entry, anchor="w", width=px(width) - x - px(10))
        if text:
            self.entry.insert(0, text)
        else:
            self._show_hint()
        self.entry.bind("<FocusIn>", self._focus_in)
        self.entry.bind("<FocusOut>", self._focus_out)
        self.entry.bind("<KeyRelease>", self._typed)
        self.entry.bind("<Escape>", lambda _e: (self.entry.delete(0, "end"), self._typed()))

    def paint(self):
        super().paint()
        self.tag_raise("label")

    def value(self) -> str:
        return "" if self._hinting else self.entry.get()

    def _show_hint(self):
        self._hinting = True
        self.entry.insert(0, self.hint)
        self.entry.configure(fg=FAINT)

    def _focus_in(self, _event=None):
        self.recolor(border=ACCENT)
        if self._hinting:
            self._hinting = False
            self.entry.delete(0, "end")
            self.entry.configure(fg=TEXT)

    def _focus_out(self, _event=None):
        self.recolor(border=LINE_HI)
        if not self.entry.get():
            self._show_hint()

    def _typed(self, _event=None):
        if self.on_change and not self._hinting:
            self.on_change(self.entry.get())


class Card(RoundBox):
    """A rounded panel. Put content into .body (an ordinary frame). Its height follows the content."""

    def __init__(self, master, fill=CARD, border=LINE, bg=BG, radius=12, pad=16, accent=None, **kw):
        super().__init__(master, fill=fill, border=border, bg=bg, radius=radius, height=px(40), **kw)
        self.pad = px(pad)
        self.accent = accent
        self.body = tk.Frame(self, bg=fill)
        self._win = self.create_window(self.pad, self.pad, window=self.body, anchor="nw")
        self.body.bind("<Configure>", self._fit, add="+")
        self.bind("<Configure>", self._stretch, add="+")

    def _fit(self, _event=None):
        want = self.body.winfo_reqheight() + 2 * self.pad
        if int(self.cget("height")) != want:
            self.configure(height=want)

    def _stretch(self, event):
        self.itemconfigure(self._win, width=max(10, event.width - 2 * self.pad))

    def paint(self):
        super().paint()
        self.delete("accent")
        if self.accent:
            w, h = self._size
            r = self.radius
            self.create_line(px(3), r, px(3), h - r, fill=self.accent, width=px(3), capstyle="round", tags="accent")


class Button(RoundBox):
    """A rounded button with an optional icon. kind: primary, ghost, quiet, danger."""

    KINDS = {
        "primary": (ACCENT, ACCENT, BG, ACCENT_HI, ACCENT_HI),
        "ghost": (CARD_HI, LINE_HI, TEXT, "#1f2b23", "#3a4e40"),
        "quiet": (None, None, MUTED, CARD_HI, LINE_HI),
        "danger": (LEVEL_DIM["critical"], "#5a2626", "#ffb0b0", "#4a1f1f", LEVEL["critical"]),
    }

    def __init__(self, master, text, command=None, kind="ghost", glyph=None, bg=CARD, small=False):
        fill, border, fg, hover, hover_border = self.KINDS[kind]
        fill, border = fill or bg, border or bg
        font = F["small"] if small else F["bold"]
        tf = tkfont.Font(font=font)
        gf = tkfont.Font(font=F["icon_s"])
        show_glyph = bool(glyph and F.get("has_icons"))
        tw = tf.measure(text) if text else 0
        gw = gf.measure(GLYPH.get(glyph, "")) + (px(7) if text else 0) if show_glyph else 0
        hpad, height = px(11 if small else 15), px(27 if small else 34)
        super().__init__(master, fill=fill, border=border, bg=bg, radius=7 if small else 9,
                         width=tw + gw + 2 * hpad, height=height, cursor="hand2", takefocus=1)
        self.text = text
        self._colors = (fill, border, hover, hover_border)
        self.command, self.enabled = command, True
        x = hpad
        if show_glyph:
            self.create_text(x, height // 2 + px(1), text=GLYPH[glyph], font=F["icon_s"], fill=fg, anchor="w", tags="label")
            x += gw
        if text:
            self.create_text(x, height // 2, text=text, font=font, fill=fg, anchor="w", tags="label")
        self._fg = fg
        self.bind("<Enter>", lambda _e: self.enabled and self.recolor(self._colors[2], self._colors[3]))
        self.bind("<Leave>", lambda _e: self.recolor(self._colors[0], self._colors[1]))
        self.bind("<ButtonPress-1>", lambda _e: self.enabled and self.recolor(mix(self._colors[2], BG, 0.28), self._colors[3]))
        self.bind("<ButtonRelease-1>", self._release)
        self.bind("<Return>", self._click)
        self.bind("<space>", self._click)
        self.bind("<FocusIn>", lambda _e: self.recolor(border=ACCENT))
        self.bind("<FocusOut>", lambda _e: self.recolor(self._colors[0], self._colors[1]))

    def paint(self):
        super().paint()
        self.tag_raise("label")

    def set_enabled(self, on: bool):
        self.enabled = on
        self.configure(cursor="hand2" if on else "arrow")
        self.itemconfigure("label", fill=self._fg if on else FAINT)

    def _release(self, event):
        inside = 0 <= event.x <= self.winfo_width() and 0 <= event.y <= self.winfo_height()
        if self.winfo_exists():
            self.recolor(self._colors[2] if inside and self.enabled else self._colors[0],
                         self._colors[3] if inside and self.enabled else self._colors[1])
        self._click(event)

    def _click(self, event):
        if not self.enabled or not self.command:
            return
        if event.type == tk.EventType.ButtonRelease and not (0 <= event.x <= self.winfo_width() and 0 <= event.y <= self.winfo_height()):
            return
        self.command()


class Flow(tk.Frame):
    """A row of small things that wraps onto the next line when the window is too narrow for one line.

    Make each child with the Flow as its master, then hand it to add()."""

    def __init__(self, master, bg=None, gap=8, row_gap=6):
        super().__init__(master, bg=bg or master.cget("bg"), height=1)
        self.items, self.gap, self.row_gap = [], px(gap), px(row_gap)
        self.bind("<Configure>", lambda e: self.arrange(e.width))

    def add(self, widget):
        self.items.append(widget)
        return widget

    @staticmethod
    def layout(sizes: list, width: int, gap: int, row_gap: int) -> tuple[list, int]:
        """Where each (w, h) goes in a strip `width` wide: ([(x, y)], total height). Rows are centred on their tallest."""
        spots, rows, x, y = [], [], 0, 0
        row: list = []
        for w, h in sizes:
            if row and x + w > width:
                rows.append(row)
                row, x = [], 0
            row.append((x, w, h))
            x += w + gap
        if row:
            rows.append(row)
        for row in rows:
            tall = max(h for _x, _w, h in row)
            spots += [(x0, y + (tall - h) // 2) for x0, _w, h in row]
            y += tall + row_gap
        return spots, max(1, y - row_gap) if rows else 1

    def arrange(self, width=None):
        width = self.winfo_width() if width is None else width
        if width <= 1:
            return
        spots, height = self.layout([(w.winfo_reqwidth(), w.winfo_reqheight()) for w in self.items], width, self.gap, self.row_gap)
        for widget, (x, y) in zip(self.items, spots):
            widget.place(x=x, y=y)
        if int(self.cget("height")) != height:
            self.configure(height=height)


class Chip(RoundBox):
    """A small coloured tag such as 'Look now'."""

    def __init__(self, master, text, color, bg=CARD, dim=None):
        tf = tkfont.Font(font=F["cap"])
        w, h = tf.measure(text) + px(18), px(20)
        fill = dim or mix(bg, color, 0.16)
        super().__init__(master, fill=fill, border=mix(bg, color, 0.38), bg=bg, radius=10, width=w, height=h)
        self.create_text(w // 2, h // 2, text=text, font=F["cap"], fill=color, tags="label")

    def paint(self):
        super().paint()
        self.tag_raise("label")


def label(master, text="", font="body", fg=TEXT, bg=None, wrap=False, **kw) -> tk.Label:
    """A text label. wrap=True makes it re-flow to the width it is given."""
    kw.setdefault("anchor", "w")
    lab = tk.Label(master, text=text, font=F[font], fg=fg, bg=bg or master.cget("bg"), justify="left",
                   bd=0, padx=0, pady=0, **kw)
    if wrap:
        lab.bind("<Configure>", lambda e, w=lab: w.winfo_width() > 20 and int(w.cget("wraplength")) != e.width
                 and w.configure(wraplength=e.width), add="+")
    return lab


def glyph(master, name, color=MUTED, size="icon", bg=None) -> tk.Label:
    text = GLYPH.get(name, "") if F.get("has_icons") else ""
    return tk.Label(master, text=text, font=F[size], fg=color, bg=bg or master.cget("bg"), bd=0, padx=0, pady=0)


def dot(master, color, size=10, bg=None, halo=True) -> tk.Label:
    bg = bg or master.cget("bg")
    img = dot_image(master, px(size + (8 if halo else 0)), color, bg, mix(bg, color, 0.22) if halo else None)
    return tk.Label(master, image=img, bg=bg, bd=0)


class Scroll(tk.Frame):
    """A vertically scrolling area with a slim scrollbar in Smith's colours. Put content into .body."""

    def __init__(self, master, bg=BG):
        super().__init__(master, bg=bg)
        self.canvas = tk.Canvas(self, bg=bg, highlightthickness=0, bd=0)
        self.bar = tk.Canvas(self, bg=bg, highlightthickness=0, bd=0, width=px(10))
        self.bar.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.body = tk.Frame(self.canvas, bg=bg)
        self._win = self.canvas.create_window(0, 0, window=self.body, anchor="nw")
        self.body.bind("<Configure>", self._changed)
        self.canvas.bind("<Configure>", self._resized)
        self.canvas.configure(yscrollcommand=self._thumb)
        self.bar.bind("<B1-Motion>", self._drag)
        self.bar.bind("<Button-1>", self._drag)
        self._span = (0.0, 1.0)

    def _changed(self, _event=None):
        self.canvas.configure(scrollregion=(0, 0, self.body.winfo_reqwidth(), self.body.winfo_reqheight()))

    def _resized(self, event):
        self.canvas.itemconfigure(self._win, width=event.width)

    def _thumb(self, first, last):
        first, last = float(first), float(last)
        self._span = (first, last)
        self.bar.delete("all")
        if last - first >= 0.999:
            return
        h = self.bar.winfo_height()
        w = self.bar.winfo_width()
        y0, y1 = int(first * h) + px(2), max(int(last * h) - px(2), int(first * h) + px(24))
        self.bar.create_line(w // 2, y0 + px(2), w // 2, y1 - px(2), fill=LINE_HI, width=px(4), capstyle="round")

    def _drag(self, event):
        first, last = self._span
        h = max(1, self.bar.winfo_height())
        self.canvas.yview_moveto(max(0.0, event.y / h - (last - first) / 2))

    def wheel(self, delta: int):
        first, last = self._span
        if last - first < 0.999:
            self.canvas.yview_scroll(-1 if delta > 0 else 1, "units")

    def top(self):
        self.canvas.yview_moveto(0)
