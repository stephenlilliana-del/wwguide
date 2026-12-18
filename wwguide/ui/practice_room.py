"""Modal keyboard practice for an immutable plan, independent of live sessions."""
from __future__ import annotations

import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from typing import Callable

from wwguide.practice import KEY_NAMES, SPEEDS, Mode, Phase, Practice, Track
from wwguide.ui import theme
from wwguide.ui.art import Glyph
from wwguide.ui.practice_stage import PracticeStage, shorten
from wwguide.ui.widgets import Card, Pill, button, label


KEY_ALIASES = {"shift_l": "shift", "shift_r": "shift", "f": "lmb", "g": "rmb",
               "kp_1": "1", "kp_2": "2", "kp_3": "3"}
MODE_HINTS = {
    Mode.LEARN: "按对再走。0.3 秒仅用于识别长按手势，实战请看画面。",
    Mode.RHYTHM: "倒数 2 秒后，每拍按一次。长按只判起手，错按可补救。",
    Mode.WATCH: "按预计时长播放一遍。可随时暂停查看动作。",
}


def local_key(keysym: str) -> str:
    key = keysym.lower()
    return KEY_ALIASES.get(key, key if key in KEY_NAMES else "")


class PracticeRoom(tk.Toplevel):
    """All key handlers belong to this window and cease to exist on close."""

    def __init__(self, parent, track: Track, *, on_close: Callable[[], None],
                 on_finish: Callable[[Practice], None], clock=time.monotonic):
        super().__init__(parent, name="practice_room", bg=theme.BG)
        self.withdraw()
        self.title("离线练习室 · WWGuide")
        self.transient(parent)
        self.on_close = on_close
        self.on_finish = on_finish
        self.clock = clock
        self.track = track
        self.player = Practice(track)
        self._pressed = set()
        self._timer = None
        self._rendered = None
        self._closed = False
        self._rows = {}
        self._build()
        self._bind_controls()
        self._load_rows()
        self._refresh()
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.update_idletasks()
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        w, h = min(1100, sw - 40), min(694, sh - 90)
        self.minsize(min(930, w), min(594, h))
        x = min(sw - w, max(0, parent.winfo_rootx() + (parent.winfo_width() - w) // 2))
        y = min(sh - h - 45, max(32, parent.winfo_rooty() + (parent.winfo_height() - h) // 2))
        self.geometry(f"{w}x{h}+{x}+{y}")
        self.deiconify()
        self.grab_set()
        self.stage.focus_set()

    def _build(self):
        heading = tk.Frame(self, bg=theme.BG)
        heading.pack(fill="x", padx=22, pady=(16, 12))
        Glyph(heading, "wave", size=29, bg=theme.BG, fg=theme.ACCENT).pack(side="left")
        label(heading, "离线练习室", size=16, weight="bold").pack(side="left", padx=(10, 16))
        Pill(heading, self.track.source, fg=theme.CYAN, bg=theme.INFO_BG).pack(side="left")
        self.close_button = button(heading, "返回工作台   Esc", self.close, kind="ghost", padx=10)
        self.close_button.pack(side="right")
        self.export_button = button(heading, "导出练习卡", self._export, kind="cyan", padx=12)
        self.export_button.pack(side="right", padx=(0, 8))
        if self.track.reference:
            button(heading, "查看依据", self._source, kind="ghost", padx=10).pack(side="right", padx=8)
        title = "  /  ".join(self.track.team)
        if self.track.lesson:
            title += " · " + self.track.lesson
        label(heading, shorten(title, 21), size=10,
              fg=theme.FG_SOFT).pack(side="left", padx=12)

        footer = tk.Frame(self, bg=theme.BG_DEEP, padx=23, pady=9)
        footer.pack(side="bottom", fill="x")
        label(footer, "本地模拟  ·  不截屏、不发键  ·  时长为估算", size=9,
              bg=theme.BG_DEEP, fg=theme.CYAN).pack(side="left")
        label(footer, "Enter 开始 / 暂停     左键 / 右键点击练习区，或按 F / G", size=9,
              bg=theme.BG_DEEP, fg=theme.MUTED).pack(side="right")

        tools = tk.Frame(self, bg=theme.BG)
        tools.pack(fill="x", padx=22, pady=(0, 12))
        self.mode_buttons = {}
        for mode in Mode:
            choice = button(tools, mode.value, lambda m=mode: self._change_mode(m),
                            kind="ghost", padx=15, pady=6)
            choice.pack(side="left", padx=(0, 4))
            self.mode_buttons[mode] = choice
        self.speed_buttons = {}
        speed_box = tk.Frame(tools, bg=theme.BG)
        speed_box.pack(side="right")
        label(speed_box, "速度", fg=theme.MUTED, size=9).pack(side="left", padx=(0, 8))
        for speed in SPEEDS:
            choice = button(speed_box, f"{speed:g}×", lambda s=speed: self._change_speed(s),
                            kind="ghost", padx=11, pady=6)
            choice.pack(side="left", padx=(4, 0))
            self.speed_buttons[speed] = choice

        body = tk.Frame(self, bg=theme.BG)
        body.pack(fill="both", expand=True, padx=22, pady=(0, 14))
        body.columnconfigure(0, weight=5, uniform="split")
        body.columnconfigure(1, weight=3, uniform="split")
        body.rowconfigure(0, weight=1)
        left = tk.Frame(body, bg=theme.BG)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 14))
        self._build_pad(left)
        self._build_timeline(body)

    def _build_pad(self, left):
        left.columnconfigure(0, weight=1)
        left.rowconfigure(1, weight=1)
        info = tk.Frame(left, bg=theme.PANEL, padx=14, pady=9)
        info.grid(row=0, column=0, sticky="ew")
        self.counter = label(info, size=10, weight="bold", bg=theme.PANEL)
        self.counter.pack(side="left")
        self.score = label(info, size=9, fg=theme.ACCENT, bg=theme.PANEL)
        self.score.pack(side="right")
        self.stage = PracticeStage(left)
        self.stage.grid(row=1, column=0, sticky="nsew")

        instructions = tk.Frame(left, bg=theme.PANEL, padx=14, pady=10)
        instructions.grid(row=2, column=0, sticky="ew")
        self.tip = label(instructions, size=9, fg=theme.FG_SOFT, bg=theme.PANEL,
                         height=2, wraplength=470, anchor="nw")
        self.tip.pack(fill="x")
        self.tip.bind("<Configure>", lambda e: self.tip.configure(wraplength=max(10, e.width-4)))
        self.next_row = tk.Frame(left, bg=theme.BG)
        self.next_row.grid(row=3, column=0, sticky="ew", pady=(10, 12))
        self.upcoming = []
        for i in range(3):
            self.next_row.columnconfigure(i, weight=1, uniform="next")
            block = tk.Frame(self.next_row, bg=theme.PANEL, padx=10, pady=8)
            block.grid(row=0, column=i, sticky="nsew", padx=(0 if i == 0 else 4, 0 if i == 2 else 4))
            top = label(block, size=8, fg=theme.MUTED, bg=theme.PANEL)
            top.pack(fill="x")
            prompt = label(block, size=11, weight="bold", bg=theme.PANEL)
            prompt.pack(fill="x", pady=(2, 0))
            self.upcoming.append((top, prompt))
        controls = tk.Frame(left, bg=theme.BG)
        controls.grid(row=4, column=0, sticky="ew")
        self.toggle_button = button(controls, "开始跟练   Enter", self.toggle, kind="primary",
                                    font_size=10, padx=18, pady=8)
        self.toggle_button.pack(side="left")
        self.reset_button = button(controls, "重置本轮", self.reset, padx=12, pady=8)
        self.reset_button.pack(side="left", padx=8)
        self.review_button = button(controls, "重练易错段", self._review, kind="cyan", pady=8)
        self.state_label = Pill(controls, "", fg=theme.CYAN, bg=theme.INFO_BG)
        self.state_label.pack(side="right")

    def _build_timeline(self, parent):
        panel = Card(parent, padding=12)
        panel.grid(row=0, column=1, sticky="nsew")
        head = tk.Frame(panel.body, bg=theme.PANEL)
        head.pack(fill="x", pady=(0, 10))
        label(head, "跟练顺序", bg=theme.PANEL, weight="bold", size=11).pack(side="left")
        self.range_label = label(head, size=9, bg=theme.PANEL, fg=theme.CYAN)
        self.range_label.pack(side="right")
        table = tk.Frame(panel.body, bg=theme.PANEL)
        table.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(table, columns=("step", "actor", "key", "action"),
                                 show="headings", selectmode="browse", height=4,
                                 style="Workbench.Treeview")
        for name, text, width, stretch in (("step", "步", 38, False), ("actor", "角色", 66, False),
                                          ("key", "操作", 83, False), ("action", "动作", 90, True)):
            self.tree.heading(name, text=text)
            self.tree.column(name, stretch=stretch, width=width, minwidth=28,
                             anchor="w" if stretch else "center")
        for name, color in (("outside", theme.SUBTLE), ("normal", theme.FG_SOFT),
                            ("correct", theme.GREEN), ("errors", theme.ORANGE),
                            ("now", theme.ACCENT)):
            self.tree.tag_configure(name, foreground=color)
        scroll = ttk.Scrollbar(table, orient="vertical", command=self.tree.yview,
                               style="Workbench.Vertical.TScrollbar")
        scroll.pack(side="right", fill="y")
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        self.range_hint = label(panel.body, "选择一行设置范围，双击从该步练起。",
                                size=8, fg=theme.MUTED, bg=theme.PANEL)
        self.range_hint.pack(fill="x", pady=(8, 6))
        limits = tk.Frame(panel.body, bg=theme.PANEL)
        limits.pack(fill="x")
        for i, (text, action) in enumerate((("设为起点", self._set_first), ("设为终点", self._set_last),
                                            ("全部步骤", self._full_range))):
            limits.columnconfigure(i, weight=1, uniform="range")
            button(limits, text, action, padx=5, pady=5).grid(
                row=0, column=i, sticky="ew", padx=(0 if i == 0 else 3, 0 if i == 2 else 3))

    def _load_rows(self):
        for i, cue in enumerate(self.track.cues):
            self.tree.insert("", "end", iid=str(i), values=(
                f"{i+1:02}", shorten(cue.actor, 6), cue.prompt, shorten(cue.label, 70)))
        self.tree.selection_set(str(self.player.index))

    def _bind_controls(self):
        self.bind("<Escape>", lambda _e: self.close())
        self.bind("<Return>", self._return)
        self.bind("<KeyRelease-Return>", lambda _e: self._pressed.discard("return"))
        self.stage.bind("<KeyPress>", self._key_down)
        self.stage.bind("<KeyRelease>", self._key_up)
        self.stage.bind("<ButtonPress-1>", lambda _e: self._press("lmb"))
        self.stage.bind("<ButtonPress-3>", lambda _e: self._press("rmb"))
        self.stage.bind("<ButtonRelease-1>", lambda _e: self._release("lmb"))
        self.stage.bind("<ButtonRelease-3>", lambda _e: self._release("rmb"))
        self.stage.bind("<FocusOut>", self._blur)
        self.tree.bind("<ButtonPress-1>", self._blur)
        self.tree.bind("<Double-Button-1>", self._double_click)
        self.bind("<Unmap>", lambda e: self._blur(e) if e.widget is self else None)

    def _return(self, _event):
        if "return" not in self._pressed:
            self._pressed.add("return")
            self.toggle()
        return "break"

    def _key_down(self, event):
        if event.state & 0x04:  # do not grade Ctrl shortcuts
            return "break"
        key = local_key(event.keysym)
        if key:
            return self._press(key)

    def _key_up(self, event):
        key = local_key(event.keysym)
        if key:
            return self._release(key)

    def _press(self, key):
        self.stage.focus_set()
        if key not in self._pressed:
            self._pressed.add(key)
            self.player.press(key, self.clock())
            self._refresh()
        return "break"

    def _release(self, key):
        self._pressed.discard(key)
        self.player.release(key, self.clock())
        self._refresh()
        return "break"

    def _blur(self, _event=None):
        self._pressed.clear()
        if not self._closed and self.player.phase == Phase.RUNNING:
            self.player.pause(self.clock())
            self._refresh()

    def toggle(self):
        p = self.player
        if p.phase == Phase.RUNNING:
            p.pause(self.clock())
        else:
            if p.phase == Phase.FINISHED:
                self.reset()
            self.stage.focus_set()
            self.player.start(self.clock())
        self._refresh()

    def reset(self):
        self._select_range(self.player.first, self.player.last)

    def _select_range(self, first, last, *, mode=None, speed=None):
        old = self.player
        self.player = Practice(self.track, mode or old.mode, speed or old.speed, first=first, last=last)
        self._pressed.intersection_update({"return"})
        self._rendered = None
        self._rows.clear()
        self.tree.selection_set(str(first))
        self.tree.focus(str(first))
        self.tree.see(str(first))
        self.stage.focus_set()
        self._refresh()

    def _change_mode(self, mode):
        if mode != self.player.mode:
            self._select_range(self.player.first, self.player.last, mode=mode)

    def _change_speed(self, speed):
        if speed != self.player.speed:
            self._select_range(self.player.first, self.player.last, speed=speed)

    def _selected(self):
        selected = self.tree.selection()
        return int(selected[0]) if selected else self.player.index

    def _set_first(self):
        i = self._selected()
        self._select_range(i, self.player.last if i <= self.player.last else len(self.track.cues)-1)

    def _set_last(self):
        i = self._selected()
        self._select_range(self.player.first if i >= self.player.first else 0, i)

    def _full_range(self):
        self._select_range(0, len(self.track.cues)-1)

    def _double_click(self, event):
        item = self.tree.identify_row(event.y)
        if item:
            self._select_range(int(item), len(self.track.cues)-1)
            self.toggle()
        return "break"

    def _review(self):
        segment = self.player.review_range()
        if segment:
            self._select_range(*segment, mode=Mode.LEARN)
            self.toggle()

    def _source(self):
        self._blur()
        messagebox.showinfo(
            "分解练习依据", f"{self.track.lesson}\n\n{self.track.guidance}\n\n"
            f"机制参考 · Wuthering.gg\n{self.track.reference}\n\n"
            "步骤节奏取自本地角色配置，仅用于练习。没有验证实际技能是否命中或生效。",
            parent=self)

    def _export(self):
        from wwguide.practice_card import save_card

        self._blur()
        path = filedialog.asksaveasfilename(
            parent=self, title="导出本段练习卡 · 含角色与动作名，不含备注或成绩",
            defaultextension=".html", initialfile="WWGuide-练习卡.html",
            filetypes=[("离线练习卡", "*.html")], confirmoverwrite=False)
        if not path:
            return
        try:
            save_card(self.track, path, first=self.player.first, last=self.player.last)
        except FileExistsError:
            messagebox.showwarning("请换一个文件名", "同名文件已经存在。请选择新的文件名，原文件已保留。",
                                   parent=self)
        except (OSError, ValueError) as exc:
            messagebox.showerror("未能导出练习卡", str(exc), parent=self)
        else:
            messagebox.showinfo("练习卡已保存", "用浏览器打开这个 HTML 文件即可离线练习。"
                                "分享前请核对角色和动作名。\n\n" + path, parent=self)

    def _tick(self):
        self._timer = None
        self.player.tick(self.clock())
        self._refresh()

    def _refresh(self):
        p = self.player
        if p.phase == Phase.RUNNING:
            if self._timer is None:
                self._timer = self.after(24, self._tick)
        elif self._timer is not None:
            self.after_cancel(self._timer)
            self._timer = None
        self.stage.render(p)
        state = (p.index, p.beat, p.phase, p.feedback, p.holding, p.results[p.index].wrong)
        if state == self._rendered:
            return
        previous = self._rendered
        self._rendered = state
        if previous is None:
            self._draw_choices()
        finished = p.phase == Phase.FINISHED
        if finished and (previous is None or previous[2] != Phase.FINISHED):
            self.on_finish(p)
        caption = {Phase.READY: "开始练习", Phase.RUNNING: "暂停", Phase.PAUSED: "继续练习",
                   Phase.FINISHED: "再练一轮"}[p.phase]
        self.toggle_button.configure(text=f"{caption}   Enter")
        if finished and p.review_range():
            self.review_button.pack(side="left")
        else:
            self.review_button.pack_forget()
        self.state_label.configure(text=p.phase.value)
        self.counter.configure(text=f"第 {p.index+1:02} 步   /   {p.last+1:02}")
        summary = p.summary
        if p.total:
            stats = f"首次正确 {summary.first_try} / {p.total}     连对 {p.streak}     错按 {summary.wrong}"
            if p.mode == Mode.RHYTHM:
                stats += f"     漏按 {summary.missed}"
        else:
            stats = "本轮不计分"
        self.score.configure(text=stats)
        self.tip.configure(text=self._tip())
        self._draw_upcoming()
        self._draw_rows(previous)

    def _tip(self):
        p = self.player
        if p.phase == Phase.FINISHED:
            if p.review_range():
                return "橙色标记错按或漏按。点「重练易错段」练习失误最多的步骤和它的前后衔接。"
            return "本轮已结束。可以更换模式或速度，再练一轮。成绩仅保留在这次打开的工作台中。"
        if p.phase == Phase.READY:
            if p.track.guidance:
                return p.track.guidance if p.mode == Mode.LEARN else MODE_HINTS[p.mode] + "\n前置条件见「查看依据」。"
            return MODE_HINTS[p.mode] + "\n切换模式、速度或范围会重置本轮。"
        if p.phase == Phase.PAUSED:
            return "已暂停。按 Enter 继续，或在右侧选择要练的范围。切换设置会重置本轮。"
        return shorten(p.cue.note, 62) or MODE_HINTS[p.mode]

    def _draw_choices(self):
        p = self.player
        for group, active in ((self.mode_buttons, p.mode), (self.speed_buttons, p.speed)):
            for value, item in group.items():
                chosen = value == active
                item.configure(bg=theme.ACCENT_DARK if chosen else theme.PANEL_2,
                               fg=theme.ACCENT if chosen else theme.FG_SOFT,
                               activebackground="#574c39" if chosen else theme.PANEL_3)
        duration = sum(c.duration for c in self.track.cues[p.first:p.last+1]) / p.speed
        self.range_label.configure(text=f"{p.first+1}–{p.last+1} 步   ·   约 {duration:.1f}s")

    def _draw_upcoming(self):
        p = self.player
        if p.phase == Phase.FINISHED:
            result = p.summary
            metrics = (("正确击键", f"{result.correct} / {p.total}"),
                       ("最长连对", f"{p.best_streak} 次"),
                       ("需要复习", f"{sum(bool(r.errors) for r in p.results)} 步"))
            if not p.total:
                metrics = (("已看完", f"{p.last-p.first+1} 步"),
                           ("速度", f"{p.speed:g}×"), ("练习范围", f"{p.first+1}–{p.last+1} 步"))
            for (top, prompt), (title, text) in zip(self.upcoming, metrics):
                top.configure(text=title)
                prompt.configure(text=text, fg=theme.CYAN)
            return
        for offset, (top, prompt) in enumerate(self.upcoming, 1):
            i = p.index + offset
            if i <= p.last:
                cue = self.track.cues[i]
                top.configure(text=f"{'下一步' if offset == 1 else f'{i+1:02}'}   ·   {shorten(cue.actor, 7)}")
                prompt.configure(text=cue.prompt, fg=theme.CYAN if offset == 1 else theme.FG_SOFT)
            else:
                top.configure(text="练习结束" if i == p.last+1 else " ")
                prompt.configure(text="—", fg=theme.SUBTLE)

    def _draw_rows(self, previous):
        p = self.player
        start = 0 if previous is None else previous[0]
        stop = len(self.track.cues) if previous is None else p.index+1
        for i in range(start, stop):
            result = p.results[i]
            tag = "normal"
            if not p.first <= i <= p.last:
                tag = "outside"
            elif result.errors:
                tag = "errors"
            elif i == p.index and p.phase != Phase.FINISHED:
                tag = "now"
            elif result.correct:
                tag = "correct"
            if self._rows.get(i) != tag:
                self._rows[i] = tag
                self.tree.item(str(i), tags=(tag,))
                if tag == "errors" or previous is None:
                    self.tree.set(str(i), "step", f"{'!' if tag == 'errors' else ''}{i+1:02}")
        if p.phase in (Phase.RUNNING, Phase.FINISHED):
            self.tree.selection_set(str(p.index))
            self.tree.see(str(p.index))

    def close(self):
        if self._closed:
            return
        self._closed = True
        if self._timer is not None:
            self.after_cancel(self._timer)
            self._timer = None
        self.grab_release()
        self.destroy()
        self.on_close()
        return "break"
