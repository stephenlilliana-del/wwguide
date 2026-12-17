"""Original interface artwork and scalable, font-independent icons."""

from pathlib import Path
import sys
import tkinter as tk

import cv2
import numpy as np

from wwguide.ui import theme


def _bitmap(name):
    root = (Path(sys._MEIPASS) / "art" if hasattr(sys, "_MEIPASS")
            else Path(__file__).resolve().parents[2] / "assets")
    try:
        return cv2.imdecode(np.fromfile(root / name, np.uint8), cv2.IMREAD_UNCHANGED)
    except (OSError, cv2.error):
        return None


def _photo(parent, pixels):
    h, w = pixels.shape[:2]
    header = f"P6\n{w} {h}\n255\n".encode("ascii")
    return tk.PhotoImage(master=parent, format="PPM",
                         data=header + cv2.cvtColor(pixels, cv2.COLOR_BGR2RGB).tobytes())


def emblem(parent, size=44):
    mark = _bitmap("wwguide.png")
    if mark is None:
        return Glyph(parent, "wave", bg=theme.SIDEBAR, fg=theme.ACCENT, size=size)
    mark = cv2.resize(mark, (size, size), interpolation=cv2.INTER_AREA)
    if mark.shape[2] == 4:
        alpha = mark[:, :, 3:] / 255.0
        base = tuple(bytes.fromhex(theme.SIDEBAR[1:]))[::-1]
        mark = (mark[:, :, :3] * alpha + base * (1 - alpha)).astype(np.uint8)
    photo = _photo(parent, mark)
    label = tk.Label(parent, bg=theme.SIDEBAR, image=photo, bd=0)
    label.image = photo
    return label


class Panorama(tk.Canvas):
    """Anchor the eclipse on the right and fade to a solid reading area."""

    INK = "#0b1d27"

    def __init__(self, parent, *, height=238):
        super().__init__(parent, width=1, height=height, bg=self.INK,
                         highlightthickness=0, bd=0, takefocus=False)
        self._source = _bitmap("tide.png")
        self._pic = self.create_image(0, 0, anchor="nw")
        self._job = None
        self._size = None
        self.bind("<Configure>", self._queue)
        self.bind("<Destroy>", self._cancel)

    def _cancel(self, _event=None):
        if self._job is not None:
            self.after_cancel(self._job)
            self._job = None

    def _queue(self, _event):
        self._cancel()
        self._job = self.after(32, self._redraw)

    def _redraw(self):
        self._job = None
        w, h = self.winfo_width(), self.winfo_height()
        if min(w, h) < 2 or self._source is None or self._size == (w, h):
            return
        self._size = (w, h)
        src = self._source
        # Fit the complete ring vertically, with just a little sky cropped.
        ratio = max(h * 1.1 / src.shape[0], w * .65 / src.shape[1])
        width, height = round(src.shape[1] * ratio), round(src.shape[0] * ratio)
        scene = cv2.resize(src[:, :, :3], (width, height), interpolation=cv2.INTER_AREA)
        top = (height - h) // 2
        scene = scene[top:top + h, -w:]
        pixels = np.empty((h, w, 3), dtype=np.uint8)
        pixels[:] = tuple(bytes.fromhex(self.INK[1:]))[::-1]
        region = pixels[:, -scene.shape[1]:]
        x = np.arange(w - scene.shape[1], w, dtype=np.float32)
        opacity = np.clip((x / w - .47) / .20, 0, 1)[None, :, None]
        region[:] = scene * opacity + region * (1 - opacity)
        self.photo = _photo(self, pixels)
        self.itemconfigure(self._pic, image=self.photo)


class Glyph(tk.Canvas):
    """Small line icons on a 24-unit grid, independent of system symbol fonts."""

    def __init__(self, parent, name, *, bg, fg, size=22):
        super().__init__(parent, width=size, height=size, bd=0, highlightthickness=0,
                         takefocus=0, bg=bg)
        scale = size / 24

        def stroke(*coords):
            self.create_line(*(v * scale for v in coords), fill=fg, width=1.7 * scale,
                             capstyle="round", joinstyle="round")

        def circle(x, y, r, fill=""):
            self.create_oval((x-r)*scale, (y-r)*scale, (x+r)*scale, (y+r)*scale,
                             outline=fg, fill=fill, width=1.6*scale)

        if name == "overview":
            stroke(2, 11, 12, 3, 22, 11)
            stroke(5, 10, 5, 21, 19, 21, 19, 10)
            stroke(10, 21, 10, 14, 14, 14, 14, 21)
        elif name == "team":
            circle(10, 8, 4)
            stroke(2, 20, 3, 17, 7, 15, 13, 15, 17, 17, 18, 20)
            stroke(17, 5, 19, 7, 19, 10, 17, 12)
            stroke(19, 15, 22, 17, 23, 20)
        elif name == "axis":
            circle(5, 6, 2.5)
            circle(19, 18, 2.5)
            stroke(8, 6, 18, 6, 21, 9, 18, 12, 6, 12, 3, 15, 6, 18, 16, 18)
        elif name == "training":
            for x, y in ((4, 14), (9, 8), (14, 11), (19, 4)):
                stroke(x, y, x, 20)
        elif name == "settings":
            for y, x in ((5, 9), (12, 16), (19, 7)):
                stroke(3, y, x-3, y)
                stroke(x+3, y, 21, y)
                circle(x, y, 2.4)
        elif name == "clock":
            circle(12, 12, 9)
            stroke(12, 6, 12, 12, 16, 14)
        elif name == "search":
            circle(10, 10, 7)
            stroke(15, 15, 21, 21)
        else:
            stroke(1, 12, 5, 12, 8, 6, 11, 19, 14, 4, 17, 15, 20, 12, 23, 12)

    def tint(self, color):
        for item in self.find_all():
            option = "outline" if self.type(item) == "oval" else "fill"
            self.itemconfigure(item, **{option: color})
