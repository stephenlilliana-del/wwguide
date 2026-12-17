"""屏幕叠加层。

一个半透明、置顶、可拖动的提示条，显示当前这一步该按什么。
纯显示组件：不读取游戏画面，不发送任何输入。
"""

from __future__ import annotations

import tkinter as tk
import time

from wwguide.planner.rotation import StepKind
from wwguide.ui import theme

# 配色
BG = theme.BG_DEEP
FG = theme.FG
ACCENT = theme.ACCENT
MUTED = theme.MUTED
WARN = theme.WARN
OK = theme.GREEN


class Overlay:
    """置顶提示条。"""

    def __init__(self, root: tk.Tk, on_skip=None, on_prev=None,
                 on_restart=None, on_close=None):
        self.root = root
        self.on_skip = on_skip
        self.on_prev = on_prev
        self.on_restart = on_restart
        self.on_close = on_close
        self._shown: dict[str, str] = {}
        self._hint_color: str | None = None
        self._note_visible = False
        self._demo_visible = False
        self._party_shown = ("", ("", "", ""))
        self._destroyed = False
        self._progress_ratio = 0.0
        self._progress_after_id = None
        self._pulse_after_id = None

        self.win = tk.Toplevel(root)
        self.win.title("wwguide")
        self.win.overrideredirect(True)
        self.win.attributes("-topmost", True)
        self.win.attributes("-alpha", 0.97)
        self.win.configure(bg=BG)

        # 初始位置：屏幕上方居中，避开技能栏。只定位置不锁高度——
        # 写死高度会把进度行和按钮裁掉，备注行出现/消失时高度也要跟着变。
        screen_w = root.winfo_screenwidth()
        screen_h = root.winfo_screenheight()
        width = 500
        x = max(20, screen_w // 2 - width // 2)
        y = max(20, int(screen_h * 0.10))
        self.win.geometry(f"+{x}+{y}")

        self._drag_x = 0
        self._drag_y = 0
        self._build()

    def _build(self) -> None:
        shell = tk.Frame(
            self.win, bg=theme.BORDER_LIGHT, highlightthickness=1,
            highlightbackground=theme.BORDER_LIGHT)
        shell.pack(fill="both", expand=True, padx=1, pady=1)
        pad = tk.Frame(shell, bg=BG)
        pad.pack(fill="both", expand=True)
        tk.Frame(pad, bg=theme.HIGHLIGHT, height=2).pack(fill="x")
        pad = tk.Frame(pad, bg=BG, padx=15, pady=11)
        pad.pack(fill="both", expand=True)
        accent = tk.Frame(pad, bg=ACCENT, width=3)
        accent.pack(side="left", fill="y", padx=(0, 11))
        body = tk.Frame(pad, bg=BG)
        body.pack(side="left", fill="both", expand=True)

        header = tk.Frame(body, bg=BG)
        header.pack(fill="x")
        self.title_var = tk.StringVar(value="鸣潮手搓练习辅助")
        self.mode_pill = tk.Label(
            header, text="下一步", bg=theme.ACCENT_DARK, fg=theme.ACCENT,
            font=theme.font(8, "bold"), padx=8, pady=2,
            highlightbackground=theme.BORDER, highlightthickness=1)
        self.mode_pill.pack(side="right")
        tk.Label(header, textvariable=self.title_var, bg=BG, fg=MUTED,
                 font=theme.font(8, "bold"), anchor="w", justify="left",
                 wraplength=340).pack(side="left", padx=(0, 8))

        self.step_var = tk.StringVar(value="—")
        tk.Label(body, textvariable=self.step_var, bg=BG, fg=FG,
                 font=theme.font(20, "bold"), anchor="w",
                 wraplength=450, justify="left").pack(fill="x", pady=(8, 3))

        hint_row = tk.Frame(body, bg=BG)
        hint_row.pack(fill="x")
        self.hint_marker = tk.Frame(hint_row, bg=ACCENT, width=3, height=18)
        self.hint_marker.pack(side="left", padx=(0, 8))
        self.hint_var = tk.StringVar(value="")
        self.hint_label = tk.Label(
            hint_row, textvariable=self.hint_var, bg=BG, fg=ACCENT,
            font=theme.font(10, "bold"), anchor="w",
            wraplength=430, justify="left")
        self.hint_label.pack(side="left", fill="x", expand=True)

        self.next_var = tk.StringVar(value="")
        tk.Label(body, textvariable=self.next_var, bg=BG, fg=MUTED,
                 font=theme.font(9), anchor="w",
                 wraplength=450, justify="left").pack(fill="x", pady=(7, 0))

        # 排轴备注（第一轮显示）：有内容时才占位置
        self.note_var = tk.StringVar(value="")
        self.note_label = tk.Label(body, textvariable=self.note_var, bg=theme.PANEL_2, fg=theme.FG_SOFT,
                                   font=theme.font(8), anchor="w",
                                   wraplength=440, justify="left", padx=8, pady=4)

        progress_row = tk.Frame(body, bg=BG)
        progress_row.pack(fill="x", pady=(8, 0))
        self.progress_row = progress_row
        self.progress_canvas = tk.Canvas(
            progress_row, width=310, height=6, bg=BG,
            highlightthickness=0, bd=0)
        self.progress_canvas.pack(side="left", fill="x", expand=True, pady=(5, 0))
        self.progress_track = self.progress_canvas.create_rectangle(
            0, 0, 310, 6, fill="#c4ced9", outline=theme.BORDER)
        self.progress_fill = self.progress_canvas.create_rectangle(
            0, 0, 0, 6, fill=theme.ACCENT, outline="")
        self.progress_var = tk.StringVar(value="")
        self.progress_label = tk.Label(
            progress_row, textvariable=self.progress_var, bg=BG, fg=MUTED,
            font=theme.mono(8), anchor="e", width=8)
        self.progress_label.pack(side="right", padx=(8, 0))

        # 按钮条
        bar = tk.Frame(body, bg=BG)
        bar.pack(fill="x", pady=(10, 0))
        for text, callback in (("跳过 (F8)", self._skip), ("上一步 (F7)", self._prev),
                               ("重来 (F6)", self._restart), ("退出 (Esc)", self._close)):
            tk.Button(
                bar, text=text, command=callback, bg="#e3eaf1", fg=FG,
                activebackground="#cbd6e2", activeforeground=FG,
                relief="flat", bd=0, highlightthickness=1,
                highlightbackground=theme.BORDER, highlightcolor=theme.ACCENT,
                cursor="hand2",
                font=theme.font(8), padx=8, pady=3,
                takefocus=False).pack(side="left", padx=(0, 5))

        self.status_var = tk.StringVar(value="")
        tk.Label(bar, textvariable=self.status_var, bg=BG, fg=MUTED,
                 font=theme.font(8), anchor="e").pack(
            side="right", fill="x", expand=True)
        self.demo_status_var = tk.StringVar(self.win, value="")
        self.demo_status_label = tk.Label(
            body, textvariable=self.demo_status_var, bg=BG, fg=OK,
            font=theme.font(9, "bold"), anchor="w", wraplength=448, justify="left")

        self.party_panel = tk.Frame(body, bg=theme.PANEL_2, padx=6, pady=4)
        self.party_status_var = tk.StringVar(self.win, value="")
        tk.Label(self.party_panel, textvariable=self.party_status_var,
                 bg=theme.PANEL_2, fg=MUTED, font=theme.font(8, "bold"),
                 wraplength=430, anchor="w", justify="left").grid(
            row=0, column=0, columnspan=3, sticky="ew")
        self.party_slot_vars = tuple(tk.StringVar(self.win, value="") for _ in range(3))
        for index, variable in enumerate(self.party_slot_vars):
            self.party_panel.columnconfigure(index, weight=1, uniform="slot")
            tk.Label(self.party_panel, textvariable=variable, bg=theme.PANEL_2,
                     fg=FG, font=theme.font(9), wraplength=136,
                     anchor="nw", justify="left").grid(row=1, column=index, sticky="nsew")
        self._bind_drag_tree(body)

    def _bind_drag_tree(self, widget) -> None:
        """Make labels and empty areas draggable, not only the outer border."""
        if not isinstance(widget, (tk.Button, tk.Canvas)):
            widget.bind("<ButtonPress-1>", self._start_drag, add="+")
            widget.bind("<B1-Motion>", self._on_drag, add="+")
        for child in widget.winfo_children():
            self._bind_drag_tree(child)

    # ---- 拖动 ----

    def _start_drag(self, event) -> None:
        self._drag_x = event.x_root - self.win.winfo_x()
        self._drag_y = event.y_root - self.win.winfo_y()

    def _on_drag(self, event) -> None:
        x = event.x_root - self._drag_x
        y = event.y_root - self._drag_y
        self.win.geometry(f"+{x}+{y}")

    # ---- 按钮 ----

    def _skip(self) -> None:
        if self.on_skip:
            self.on_skip()

    def _prev(self) -> None:
        if self.on_prev:
            self.on_prev()

    def _restart(self) -> None:
        if self.on_restart:
            self.on_restart()

    def _close(self) -> None:
        if self.on_close:
            self.on_close()
        else:
            self.destroy()

    # ---- 显示 ----

    def set_party_status(self, text: str, slots: tuple[str, str, str]) -> None:
        """Keep physical portrait slots visible across step and message updates."""
        if self._destroyed or self._party_shown == (text, slots):
            return
        try:
            previous_text, previous_slots = self._party_shown
            if text != previous_text:
                self.party_status_var.set(text)
            for index, (variable, name, previous) in enumerate(
                    zip(self.party_slot_vars, slots, previous_slots), 1):
                if name != previous:
                    variable.set(f"{index}  {name}" if name else "")
            if text and not previous_text:
                order = {"before": self.demo_status_label} if self._demo_visible else {}
                self.party_panel.pack(fill="x", pady=(6, 0), **order)
            elif previous_text and not text:
                self.party_panel.pack_forget()
            self._party_shown = (text, slots)
        except tk.TclError:
            return

    def set_demo_status(self, text: str, *, attention: bool = False) -> None:
        """Separate from step status, so the next HUD refresh cannot erase it."""
        if self._destroyed:
            return
        try:
            color = WARN if attention else OK
            if self.demo_status_var.get() != text:
                self.demo_status_var.set(text)
            if self.demo_status_label.cget("fg") != color:
                self.demo_status_label.configure(fg=color)
            if text and not self._demo_visible:
                self.demo_status_label.pack(fill="x", pady=(6, 0))
                self._demo_visible = True
            elif not text and self._demo_visible:
                self.demo_status_label.pack_forget()
                self._demo_visible = False
        except tk.TclError:
            return

    def set_step(self, title: str, step_text: str, hint: str = "",
                 next_text: str = "", warn: str = "", progress: str = "",
                 status: str = "", note: str = "") -> None:
        if self._destroyed:
            return
        values = (
            ("title", self.title_var, title),
            ("step", self.step_var, step_text),
            ("hint", self.hint_var, warn or hint),
            ("next", self.next_var, next_text),
            ("progress", self.progress_var, progress),
            ("status", self.status_var, status),
            ("note", self.note_var, note),
        )
        try:
            for key, variable, value in values:
                if self._shown.get(key) != value:
                    variable.set(value)
                    self._shown[key] = value
            self.hint_label_color(WARN if warn else ACCENT)
            self._update_progress(progress)
            if note and not self._note_visible:
                # before= 保住位置：重新 pack 默认会排到所有控件后面
                self.note_label.pack(fill="x", pady=(2, 0),
                                     before=self.progress_row)
                self._note_visible = True
            elif not note and self._note_visible:
                self.note_label.pack_forget()
                self._note_visible = False
        except tk.TclError:
            self._destroyed = True

    def _update_progress(self, progress: str) -> None:
        canvas = getattr(self, "progress_canvas", None)
        if canvas is None:
            return
        try:
            current, total = (int(part.strip()) for part in progress.split("/", 1))
            ratio = max(0.0, min(1.0, current / max(1, total)))
        except (ValueError, AttributeError):
            ratio = 0.0
        if abs(ratio - self._progress_ratio) < 0.001:
            return
        start = self._progress_ratio
        self._progress_ratio = ratio
        began = time.monotonic()
        if getattr(self, "_progress_after_id", None) is not None:
            try:
                canvas.after_cancel(self._progress_after_id)
            except (tk.TclError, AttributeError):
                pass

        def animate() -> None:
            try:
                t = min(1.0, (time.monotonic() - began) / 0.18)
                eased = 1 - (1 - t) ** 3
                width = max(1, canvas.winfo_width())
                value = start + (ratio - start) * eased
                canvas.coords(self.progress_fill, 0, 0, int(width * value), 6)
                if t < 1.0:
                    self._progress_after_id = canvas.after(16, animate)
                else:
                    self._progress_after_id = None
            except (tk.TclError, AttributeError):
                self._progress_after_id = None

        animate()

    def hint_label_color(self, color: str) -> None:
        if self._destroyed or self._hint_color == color:
            return
        try:
            self.hint_label.configure(fg=color)
            marker = getattr(self, "hint_marker", None)
            if marker is not None:
                marker.configure(bg=color)
            if color == WARN:
                self._pulse_warning()
        except tk.TclError:
            self._destroyed = True
            return
        self._hint_color = color

    def _pulse_warning(self) -> None:
        if not hasattr(self, "win") or getattr(self, "hint_marker", None) is None:
            return
        after_id = getattr(self, "_pulse_after_id", None)
        if after_id is not None:
            try:
                self.win.after_cancel(after_id)
            except (tk.TclError, AttributeError):
                pass
        began = time.monotonic()

        def animate() -> None:
            try:
                t = min(1.0, (time.monotonic() - began) / 0.32)
                color = "#c74f4f" if t < 0.5 and abs(
                    (t * 2) - 1) < 0.4 else WARN
                self.hint_marker.configure(bg=color)
                if t < 1.0:
                    self._pulse_after_id = self.win.after(40, animate)
                else:
                    self._pulse_after_id = None
                    self.hint_marker.configure(bg=WARN)
            except (tk.TclError, AttributeError):
                self._pulse_after_id = None

        self._pulse_after_id = self.win.after(1, animate)

    def show_message(self, text: str, hint: str = "") -> None:
        self.set_step("鸣潮手搓练习辅助", text, hint=hint)

    def set_alpha(self, alpha: float) -> None:
        self.win.attributes("-alpha", max(0.1, min(1.0, alpha)))

    def lift(self) -> None:
        self.win.lift()
        self.win.attributes("-topmost", True)

    def destroy(self) -> None:
        if self._destroyed:
            return
        self._destroyed = True
        for attr in ("_progress_after_id", "_pulse_after_id"):
            after_id = getattr(self, attr, None)
            if after_id is not None:
                try:
                    self.win.after_cancel(after_id)
                except (tk.TclError, AttributeError):
                    pass
                setattr(self, attr, None)
        try:
            self.win.destroy()
        except tk.TclError:
            pass


def format_step(step, roster=None) -> str:
    """把一步格式化成提示文字。"""
    if step.kind is StepKind.SWITCH:
        target = roster.display_name(step.to_char_id) if roster and step.to_char_id else (step.to_char_id or "")
        mark = " · 延奏→变奏" if step.intro else ""
        return f"按 {step.switch_key} 切到 {target}{mark}"
    return step.display
