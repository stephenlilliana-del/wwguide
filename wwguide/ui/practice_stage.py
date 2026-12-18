"""The local practice pad. Draw once per cue, update just the clock on ticks."""
from __future__ import annotations

import math
import tkinter as tk
from tkinter import font as tkfont

from wwguide.practice import COUNTDOWN, Mode, Phase, Practice
from wwguide.ui import theme


def shorten(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


class PracticeStage(tk.Canvas):
    INK = "#0d222e"

    def __init__(self, parent):
        super().__init__(parent, bg=self.INK, width=1, height=1, takefocus=True,
                         cursor="hand2", highlightthickness=1,
                         highlightbackground=theme.BORDER_LIGHT, highlightcolor=theme.CYAN)
        self._state = None
        self._fonts = {}
        self._player = None
        self.bind("<Configure>", self._resize)

    def _resize(self, _event):
        if self._player:
            self.render(self._player, force=True)

    def _line(self, x, y, text, width, *, size=10, color=theme.FG, bold=False,
              anchor="w", mono=False):
        font = (theme.mono if mono else theme.font)(size, "bold" if bold else "normal")
        if font not in self._fonts:
            self._fonts[font] = tkfont.Font(root=self, font=font)
        face = self._fonts[font]
        text = shorten(text, 100)
        if face.measure(text) > width:
            # Ellipsize by pixel width, including mixed Chinese and Latin labels.
            low, high = 0, len(text)
            while low < high:
                mid = (low + high + 1) // 2
                if face.measure(text[:mid] + "…") <= width:
                    low = mid
                else:
                    high = mid - 1
            text = text[:low] + "…"
        return self.create_text(x, y, text=text, anchor=anchor, font=face, fill=color)

    def _water(self, w, h):
        for line in range(8):
            points = []
            for x in range(0, w + 6, 5):
                p = x / w
                wave = math.sin(p * 8.1 + line * .23) * (7 + p * 7)
                y = h - 21 + line * 2 + wave + math.cos(p * 15 + .2 * line) * 4
                points.extend((x, y))
            self.create_line(*points, fill=("#143744" if line % 3 else "#1d4852"), smooth=True)

    def _ring(self, cx, cy, radius, color):
        r = radius
        self.create_oval(cx-r-13, cy-r-13, cx+r+13, cy+r+13, fill="#0c1d27", outline="#20404d")
        for tick in range(48):
            angle = tick * math.pi / 24
            a, b = math.cos(angle), math.sin(angle)
            rad = r + (10 if tick % 4 == 0 else 7)
            self.create_line(cx + (r+4)*a, cy + (r+4)*b, cx + rad*a, cy + rad*b,
                             fill=color if tick % 4 == 0 else "#345563", width=1)
        box = (cx-r, cy-r, cx+r, cy+r)
        self.create_oval(*box, fill="#102b36", outline="#244852", width=4)
        self._arc = self.create_arc(*box, start=90, extent=0, style="arc",
                                    width=4, outline=color)

    def render(self, player: Practice, *, force=False):
        self._player = player
        w, h = self.winfo_width(), self.winfo_height()
        if w < 120 or h < 80:
            return
        p = player
        state = (id(p), p.index, p.beat, p.phase, math.ceil(p.countdown),
                 p.holding, p.holding and p.progress >= 1, p.feedback)
        if force or self._state != state:
            self._state = state
            self.delete("all")
            self._draw(p, w, h)
        progress = p.progress
        if p.countdown:
            progress = 1 - p.countdown / COUNTDOWN
        elif p.mode == Mode.LEARN and p.cue.key and not p.holding:
            progress = 1 if p.phase == Phase.FINISHED else (p.beat + 1) / p.cue.count
        # GDI collapses an arc with coincident start/end pixels on Windows.
        self.itemconfigure(self._arc, extent=-358 * progress)

    def _draw(self, p, w, h):
        self._water(w, h)
        cue = p.cue
        r = min(87, max(34, h // 2 - 29), int(w * .155))
        cx, cy = r + 38, h // 2 - 3
        x, width = cx + r + 42, w - (cx + r + 42) - 20
        compact = h < 206
        key, key_note = cue.key_name, "按下"
        actor = f"{cue.slot} 号位    {cue.actor}" if cue.slot else "过渡"
        action = cue.label
        note = f"预计 {cue.duration:.2f} 秒"
        if cue.condition:
            note += "   ·   " + cue.condition
        hint = p.feedback
        color = theme.ACCENT if cue.key else theme.CYAN
        if p.mode == Mode.WATCH:
            key_note = "演示"
            hint = "按轴中估算时长播放"
        elif not cue.key:
            key_note = "自动推进"
            hint = "不用按键，留意下一步"
        elif cue.hold and p.mode == Mode.LEARN:
            key_note = "长按 0.3 秒"
            if p.holding and p.progress >= 1:
                key_note, hint = "现在松开", "长按完成，松开继续"
                color = theme.GREEN
        elif cue.count > 1:
            key_note = f"第 {p.beat+1} / {cue.count} 次"
        elif p.mode == Mode.RHYTHM:
            key_note = "按一次"
        if p.phase == Phase.READY:
            hint = "按 Enter 或点击下方按钮开始"
        if p.phase == Phase.PAUSED:
            color, key_note, hint = theme.MUTED, "已暂停", "按 Enter 继续本轮"
        elif p.countdown:
            key, key_note, hint = str(math.ceil(p.countdown)), "准备", f"第一步   {cue.prompt}"
        elif p.phase == Phase.FINISHED:
            result = p.summary
            color = theme.GREEN
            if p.total:
                key = f"{round(100 * result.first_try / p.total)}%"
                key_note = "首次正确"
                actor = "本轮复盘"
                action = f"首次正确  {result.first_try} / {p.total}"
                note = f"错按 {result.wrong} 次 · 漏按 {result.missed} 次 · 最长连对 {p.best_streak}"
                segment = p.review_range()
                hint = (f"建议重练第 {segment[0]+1}–{segment[1]+1} 步" if segment
                        else "全程一次按对，试试节奏挑战")
            else:
                key, key_note = "完成", "不计分"
                actor, action, note = "本轮结束", "演示播放完毕", "本段没有计分操作"
                hint = "可以切换模式或重新选段"
        self._ring(cx, cy, r, color)
        self._line(cx, cy-10, key, 2*r-8, size=min(32, int(r * .45)), bold=True,
                   color=color, anchor="center")
        self._line(cx, cy+int(r*.4), key_note, 2*r-8, size=9, color=theme.FG_SOFT, anchor="center")
        distance = min(36, max(22, int(h * .157)))
        self._line(x, cy-distance*1.55, actor, width, size=11, color=theme.CYAN, bold=True)
        self._line(x, cy-distance*.4, action, width, size=15 if compact else 17, bold=True)
        self._line(x, cy+distance*.65, note, width, size=9, color=theme.MUTED)
        self._line(x, cy+distance*1.65, hint or "跟随圆环提示按键", width, size=10, bold=True,
                   color=theme.ORANGE if hint.startswith(("再试", "松开太早", "漏按")) else color)
