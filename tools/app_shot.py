"""Takes pictures of Smith's desktop app, one PNG per screen, for checking the look after a change.

    python -B tools\\app_shot.py <Smith home> <output folder> [screen ...]

Standard library only: the window is copied with the Windows call PrintWindow and written as PNG by hand.
It only reads the Smith home; nothing is clicked.
"""

from __future__ import annotations

import ctypes
import struct
import sys
import zlib
from ctypes import wintypes
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def grab(hwnd: int) -> tuple[int, int, bytes]:
    user32, gdi32 = ctypes.windll.user32, ctypes.windll.gdi32
    for fn in (user32.GetWindowDC, gdi32.CreateCompatibleDC, gdi32.CreateCompatibleBitmap, gdi32.SelectObject):
        fn.restype = ctypes.c_void_p
    rect = wintypes.RECT()
    user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(rect))
    w, h = rect.right - rect.left, rect.bottom - rect.top
    wdc = user32.GetWindowDC(wintypes.HWND(hwnd))
    mdc = gdi32.CreateCompatibleDC(ctypes.c_void_p(wdc))
    bmp = gdi32.CreateCompatibleBitmap(ctypes.c_void_p(wdc), w, h)
    gdi32.SelectObject(ctypes.c_void_p(mdc), ctypes.c_void_p(bmp))
    user32.PrintWindow(wintypes.HWND(hwnd), ctypes.c_void_p(mdc), 2)          # 2 = PW_RENDERFULLCONTENT

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                    ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                    ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG), ("biYPelsPerMeter", wintypes.LONG),
                    ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD)]

    info = BITMAPINFOHEADER(ctypes.sizeof(BITMAPINFOHEADER), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
    buf = ctypes.create_string_buffer(w * h * 4)
    gdi32.GetDIBits(ctypes.c_void_p(mdc), ctypes.c_void_p(bmp), 0, h, buf, ctypes.byref(info), 0)
    gdi32.DeleteObject(ctypes.c_void_p(bmp))
    gdi32.DeleteDC(ctypes.c_void_p(mdc))
    user32.ReleaseDC(wintypes.HWND(hwnd), ctypes.c_void_p(wdc))
    return w, h, buf.raw


def png(path: Path, w: int, h: int, bgra: bytes) -> None:
    rows = bytearray()
    for y in range(h):
        line = bytearray(bgra[y * w * 4:(y + 1) * w * 4])
        line[0::4], line[2::4] = line[2::4], line[0::4]
        del line[3::4]
        rows += b"\x00" + line

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(bytes(rows), 6)) + chunk(b"IEND", b""))


def main(argv) -> int:
    if len(argv) < 3:
        print(__doc__)
        return 2
    from smith.app import window
    home, out = Path(argv[1]), Path(argv[2])
    out.mkdir(parents=True, exist_ok=True)
    screens = argv[3:] or [s[0] for s in window.SCREENS]
    app = window.App(home)
    app.root.attributes("-topmost", True)
    app._ring_from = None                      # pictures show the finished ring, not the opening sweep
    for name in screens:
        extra = None
        if ":" in name:
            name, extra = name.split(":", 1)
        if extra == "open" and app.snap["flags"]:
            app.expanded.add(app.snap["flags"][0]["key"])
        if extra == "bottom":
            app.show(name)
            app.root.update()
            app.scroll.canvas.yview_moveto(1.0)
        else:
            app._ring_from = None
            app.show(name)
        if extra == "toast":
            app.toast("Accepted until it grows or gets more serious.", "ok")
            app.move_cursor(1)
        for _ in range(3):
            app.root.update_idletasks()
            app.root.update()
        hwnd = ctypes.windll.user32.GetParent(app.root.winfo_id()) or app.root.winfo_id()
        w, h, data = grab(hwnd)
        target = out / f"smith_{name}{'_' + extra if extra else ''}.png"
        png(target, w, h, data)
        print(target)
    app.root.destroy()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
