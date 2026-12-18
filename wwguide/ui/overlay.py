"""屏幕叠加层。

一个半透明、置顶、可拖动的提示条，显示当前这一步该按什么。
纯显示组件：不读取游戏画面，不发送任何输入。
"""

from __future__ import annotations

import re
import tkinter as tk

from wwguide.planner.rotation import StepKind
from wwguide.ui import theme, widgets
from wwguide.ui.art import Glyph

BG = theme.BG_DEEP
FG = theme.FG
ACCENT = theme.ACCENT
MUTED = theme.MUTED
WARN = theme.WARN
OK = theme.GREEN

_HUD_WIDTH = 456
_INSET = 8
_BODY_WIDTH = _HUD_WIDTH - 2 * (_INSET + 1)
_NEXT_WIDTH = 156
_PROGRESS_HEIGHT = 4
_STEP_COUNTER = re.compile(r"^\s*(\d+)\s*/\s*(\d+)(?:\s|$)")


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
        self._progress_text = ""
        self._has_step_counter = False
        self._metrics_layout = (False, False, False)

        self.win = tk.Toplevel(root)
        self.win.title("wwguide")
        self.win.overrideredirect(True)
        self.win.attributes("-topmost", True)
        self.win.attributes("-alpha", 0.97)
        self.win.configure(bg=BG)
        self.win.protocol("WM_DELETE_WINDOW", self._close)

        # 高度由内容决定，长提示和角色名可完整换行。
        x = max(20, (root.winfo_screenwidth() - _HUD_WIDTH) // 2)
        y = max(20, int(root.winfo_screenheight() * 0.10))
        self.win.geometry(f"+{x}+{y}")

        self._drag_x = 0
        self._drag_y = 0
        self._build()

    def _build(self) -> None:
        shell = tk.Frame(
            self.win, bg=BG, highlightthickness=1,
            highlightbackground=theme.BORDER_LIGHT)
        shell.pack(fill="both", expand=True)
        shell.columnconfigure(0, minsize=_HUD_WIDTH - 2, weight=1)
        body = tk.Frame(shell, bg=BG)
        body.grid(row=0, column=0, sticky="ew", padx=_INSET, pady=(4, 5))

        header = tk.Frame(body, bg=BG)
        header.pack(fill="x", pady=(0, 3))
        Glyph(header, "wave", bg=BG, fg=ACCENT, size=17).pack(
            side="left", padx=(1, 6))
        self.title_var = tk.StringVar(self.win, value="鸣潮手搓练习辅助")
        widgets.label(header, textvariable=self.title_var, bg=BG, fg=MUTED,
                      size=9, weight="bold", pady=0,
                      wraplength=_BODY_WIDTH - 30).pack(side="left", fill="x", expand=True)

        self._build_cues(body)

        # 排轴备注（第一轮显示）：有内容时才占位置
        self.note_var = tk.StringVar(self.win)
        self.note_label = widgets.label(
            body, textvariable=self.note_var, bg=theme.PANEL_2, fg=theme.FG_SOFT,
            wraplength=_BODY_WIDTH - 16, padx=7, pady=2, size=9)

        self._build_metrics(body)

        # 固定在底部，头像位和录制状态可在上方独立展开。
        bar = tk.Frame(body, bg=BG)
        bar.pack(side="bottom", fill="x", pady=(5, 0))
        bar.rowconfigure(0, minsize=28)
        for index, (text, callback, kind) in enumerate((
            ("跳过 (F8)", self._skip, "secondary"),
            ("上一步 (F7)", self._prev, "secondary"),
            ("重来 (F6)", self._restart, "secondary"),
            ("退出 (Esc)", self._close, "danger"),
        )):
            bar.columnconfigure(index, weight=1, minsize=_BODY_WIDTH // 4)
            widgets.button(bar, text, callback, kind=kind, padx=5, pady=2).grid(
                row=0, column=index, sticky="nsew", padx=2)

        self.demo_status_var = tk.StringVar(self.win)
        self.demo_status_label = widgets.label(
            body, textvariable=self.demo_status_var, bg=theme.SUCCESS_BG,
            fg=OK, weight="bold", wraplength=_BODY_WIDTH - 16, padx=7, pady=2)

        self.party_panel = tk.Frame(body, bg=theme.PANEL_2, padx=4, pady=2)
        self.party_status_var = tk.StringVar(self.win)
        widgets.label(self.party_panel, textvariable=self.party_status_var,
                      bg=theme.PANEL_2, fg=theme.FG_SOFT, weight="bold",
                      wraplength=_BODY_WIDTH - 16, padx=3, pady=0).grid(
            row=0, column=0, columnspan=3, sticky="ew")
        self.party_slot_vars = tuple(tk.StringVar(self.win) for _ in range(3))
        slot_wrap = (_BODY_WIDTH - 8) // 3 - 20
        for index, variable in enumerate(self.party_slot_vars):
            self.party_panel.columnconfigure(index, weight=1, uniform="slot")
            widgets.label(self.party_panel, textvariable=variable, bg=theme.FIELD, fg=FG,
                          wraplength=slot_wrap, padx=5, pady=1, anchor="nw").grid(
                row=1, column=index, sticky="nsew", padx=2, pady=(2, 0))
        self._bind_drag_tree(shell)

    def _build_cues(self, body: tk.Frame) -> None:
        cues = tk.Frame(body, bg=BG)
        cues.pack(fill="x")
        cues.columnconfigure(0, weight=1)
        cues.rowconfigure(0, minsize=58)

        action = tk.Frame(cues, bg=theme.PANEL, padx=8, pady=4)
        action.grid(row=0, column=0, sticky="nsew")
        self.mode_pill = widgets.label(
            action, "当前动作", bg=theme.PANEL, fg=theme.FG_SOFT,
            size=8, weight="bold", padx=0, pady=0)
        self.mode_pill.pack(fill="x")
        self.step_var = tk.StringVar(self.win, value="—")
        self.step_label = widgets.label(
            action, textvariable=self.step_var, bg=theme.PANEL, fg=ACCENT,
            size=17, weight="bold", padx=0, pady=0, wraplength=_BODY_WIDTH - 16)
        self.step_label.pack(fill="x")

        upcoming = tk.Frame(cues, bg=theme.PANEL_2, padx=7, pady=4)
        upcoming.columnconfigure(0, minsize=_NEXT_WIDTH - 14)
        self.next_var = tk.StringVar(self.win)
        widgets.label(upcoming, textvariable=self.next_var, bg=theme.PANEL_2,
                      fg=theme.FG_SOFT, padx=0, pady=0,
                      wraplength=_NEXT_WIDTH - 14).grid(row=0, column=0, sticky="ew")

        def toggle_upcoming(*_):
            visible = bool(self.next_var.get())
            if visible != bool(upcoming.winfo_manager()):
                if visible:
                    upcoming.grid(row=0, column=1, sticky="nsew", padx=(5, 0))
                else:
                    upcoming.grid_remove()
                available = _BODY_WIDTH - (_NEXT_WIDTH + 5 if visible else 0)
                self.step_label.configure(wraplength=available - 16)

        self.next_var.trace_add("write", toggle_upcoming)

        self.hint_row = tk.Frame(body, bg=theme.ACCENT_DARK)
        self.hint_marker = tk.Frame(self.hint_row, bg=ACCENT, width=3)
        self.hint_marker.pack(side="left", fill="y")
        self.hint_tag = widgets.label(
            self.hint_row, "警告", bg=theme.DANGER_BG, fg=WARN,
            size=8, weight="bold", padx=0, pady=0, anchor="n")
        self.hint_var = tk.StringVar(self.win)
        self.hint_label = widgets.label(
            self.hint_row, textvariable=self.hint_var, bg=theme.ACCENT_DARK,
            fg=ACCENT, weight="bold", padx=7, pady=2, wraplength=_BODY_WIDTH - 20)
        self.hint_label.pack(side="left", fill="both", expand=True)

        def toggle_hint(*_):
            visible = bool(self.hint_var.get())
            if visible != bool(self.hint_row.winfo_manager()):
                if visible:
                    self.hint_row.pack(fill="x", after=cues, pady=(4, 0))
                else:
                    self.hint_row.pack_forget()

        self.hint_var.trace_add("write", toggle_hint)

    def _build_metrics(self, body: tk.Frame) -> None:
        self.progress_row = tk.Frame(body, bg=BG)
        self.progress_row.pack(fill="x")
        self.progress_row.columnconfigure(0, weight=1)
        # 留下一个网格项，清除进度和状态后 Tk 才会收起这一行。
        tk.Frame(self.progress_row, bg=BG, width=1, height=1).grid(row=3, column=0, sticky="w")
        self.status_var = tk.StringVar(self.win)
        self.status_label = widgets.label(
            self.progress_row, textvariable=self.status_var, bg=BG, fg=MUTED,
            padx=0, pady=0, wraplength=_BODY_WIDTH)
        self.progress_var = tk.StringVar(self.win)
        self.progress_label = tk.Label(
            self.progress_row, textvariable=self.progress_var, bg=BG, fg=theme.CYAN,
            font=theme.font(9), anchor="w", justify="left",
            padx=0, pady=0, wraplength=_BODY_WIDTH)
        self.progress_canvas = tk.Canvas(
            self.progress_row, width=1, height=_PROGRESS_HEIGHT, bg=theme.PANEL_3,
            highlightthickness=0, bd=0, takefocus=False)
        self.progress_fill = self.progress_canvas.create_rectangle(
            0, 0, 0, _PROGRESS_HEIGHT, fill=theme.CYAN, outline="")
        self.progress_canvas.bind("<Configure>", self._draw_progress)

    def _bind_drag_tree(self, widget) -> None:
        """Make labels and empty areas draggable, not only the outer border."""
        if isinstance(widget, tk.Button):
            return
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
                self.party_panel.pack(fill="x", pady=(4, 0), **order)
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
                self.demo_status_label.configure(
                    fg=color, bg=theme.DANGER_BG if attention else theme.SUCCESS_BG)
            if text and not self._demo_visible:
                self.demo_status_label.pack(fill="x", pady=(4, 0))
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
            self._update_progress(progress, status)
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

    def _update_progress(self, progress: str, status: str) -> None:
        if not hasattr(self, "progress_canvas"):
            return
        if progress != self._progress_text:
            self._progress_text = progress
            # 练习模式的步数后可跟计时，留场轨文案则没有进度比例。
            counter = _STEP_COUNTER.match(progress)
            self._has_step_counter = counter is not None
            ratio = 0.0
            if counter is not None:
                current, total = map(int, counter.groups())
                ratio = min(1.0, current / max(1, total))
            if ratio != self._progress_ratio:
                self._progress_ratio = ratio
                self._draw_progress()

        layout = (bool(status), bool(progress), self._has_step_counter)
        if layout == self._metrics_layout:
            return
        self._metrics_layout = layout
        has_status, has_progress, has_counter = layout
        if has_status:
            self.status_label.configure(wraplength=258 if has_counter else _BODY_WIDTH)
            self.status_label.grid(row=0, column=0, columnspan=1 if has_counter else 2,
                                   sticky="ew", pady=(4, 0))
        else:
            self.status_label.grid_remove()
        if has_progress:
            self.progress_label.configure(
                font=theme.mono(9) if has_counter else theme.font(9),
                anchor="e" if has_counter else "w",
                wraplength=(_BODY_WIDTH - 270) if has_counter else _BODY_WIDTH)
            self.progress_label.grid(
                row=0 if has_counter else 1, column=1 if has_counter else 0,
                columnspan=1 if has_counter else 2, sticky="ew", pady=(4, 0),
                padx=(6, 0) if has_counter else 0)
        else:
            self.progress_label.grid_remove()
        if has_counter:
            self.progress_canvas.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(2, 0))
        else:
            self.progress_canvas.grid_remove()

    def _draw_progress(self, event=None) -> None:
        width = event.width if event is not None else self.progress_canvas.winfo_width()
        self.progress_canvas.coords(
            self.progress_fill, 0, 0, round(width * self._progress_ratio), _PROGRESS_HEIGHT)

    def hint_label_color(self, color: str) -> None:
        if self._destroyed or self._hint_color == color:
            return
        try:
            marker = getattr(self, "hint_marker", None)
            if marker is not None:
                warning = color == WARN
                bg = theme.DANGER_BG if warning else theme.ACCENT_DARK
                self.hint_row.configure(bg=bg)
                marker.configure(bg=color)
                if warning:
                    self.hint_tag.pack(side="left", before=self.hint_label, padx=(7, 0), pady=(4, 0),
                                       anchor="n")
                else:
                    self.hint_tag.pack_forget()
                wrap = _BODY_WIDTH - 20 - (self.hint_tag.winfo_reqwidth() + 7 if warning else 0)
                self.hint_label.configure(bg=bg, wraplength=wrap)
            self.hint_label.configure(fg=color)
        except tk.TclError:
            self._destroyed = True
            return
        self._hint_color = color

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
