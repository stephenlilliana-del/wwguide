"""鸣潮本地工作台：一个面向练习、排轴、采集和模型控制的桌面工作台。

The window is deliberately split into small pages so a new user can follow
the normal workflow (overview -> roster -> axis -> training -> settings)
without reading a wall of checkboxes.  The long-lived session contract stays
in this module: ``App`` is still the only thing that owns a live session,
and all elevated restarts pass through :func:`elevated_args`.
"""

from __future__ import annotations

import ctypes
import math
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import ttk

from wwguide import __version__
from wwguide.app import App, ROOT, parse_region
from wwguide.hotkey import (key_from_vk, load_toggle_key, save_toggle_key)
from wwguide.planner.planner import plan_team
from wwguide.ui import theme
from wwguide.ui.art import Glyph, Panorama, emblem
from wwguide.ui.overlay import ACCENT, BG, FG, MUTED, WARN
from wwguide.ui.widgets import (Card, CommandPalette, MetricCard, NavItem,
                                Pill, ScrollFrame, SkeletonOverlay, Switch,
                                Toast, Tooltip, button, cancel_animations,
                                entry, label)

SETTINGS_PATH = ROOT / "data" / "settings.json"

PANEL = theme.PANEL
FIELD = theme.FIELD
BORDER = theme.BORDER
ACCENT_ACTIVE = theme.ACCENT_HOVER
EMPTY_CHOICE = "（空）"
UI_FONT = theme.UI_FONT
ELEMENT_LABELS = {"spectro": "衍射", "electric": "导电", "fire": "热熔",
                  "ice": "冷凝", "wind": "气动", "havoc": "湮灭"}
ROLE_LABELS = {"main_dps": "主输出", "sub_dps": "副输出", "support": "辅助", "healer": "治疗"}
CONFIDENCE_LABELS = {"high": "高", "medium": "中", "low": "低"}


def _wrap_to_width(widget: tk.Label, padding: int = 4) -> None:
    def fit(event) -> None:
        if event.width > padding + 1:
            width = event.width - padding
            if width != int(widget.cget("wraplength")):
                widget.configure(wraplength=width)

    widget.bind("<Configure>", fit)


def _layout_page_columns(body: tk.Frame, primary: tk.Frame, secondary: tk.Frame,
                         *, weights: tuple[int, int]) -> None:
    stacked = None

    def fit(event=None) -> None:
        nonlocal stacked
        stack = event is not None and event.width < 760
        if stack == stacked:
            return
        stacked = stack
        if stack:
            body.columnconfigure(0, weight=1, uniform="")
            body.columnconfigure(1, weight=0, uniform="")
            primary.grid(row=0, column=0, sticky="new", padx=0, pady=(0, 12))
            secondary.grid(row=1, column=0, sticky="new", pady=(0, 12))
        else:
            for column, weight in enumerate(weights):
                body.columnconfigure(column, weight=weight, uniform="page")
            primary.grid(row=0, column=0, sticky="new", padx=(0, 12), pady=0)
            secondary.grid(row=0, column=1, sticky="new", pady=0)

    body.bind("<Configure>", fit, add="+")
    fit()


def is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def elevated_args(team_ids: list[str] | None, monitor: int = 1, region=None,
                  frame_path: str | None = None,
                  perf: bool = False, rl_record: str | None = None,
                  rl_demo: str | None = None,
                  rl_model: str | None = None,
                  rl_min_confidence: float = 0.65,
                  axis_file: str | None = None, trial_seconds: int | None = None,
                  *, team_slots: list[int] | None = None) -> list[str]:
    """以管理员身份重启时传给新实例的参数。

    带 --auto-start：提权后的新窗口直接开始自动打出，不用用户再点一次。
    """
    args = ["--auto", "--auto-start"]
    if trial_seconds is not None:
        args += ["--trial-seconds", str(trial_seconds)]
    if team_ids:
        args += ["--team", ",".join(team_ids)]
        if team_slots is not None:
            args += ["--team-slots", ",".join(str(slot + 1) for slot in team_slots)]
    if monitor != 1:
        args += ["--monitor", str(monitor)]
    if region:
        args += ["--region", ",".join(str(v) for v in region)]
    if frame_path:
        args += ["--shot", str(frame_path)]
    if perf:
        args += ["--perf"]
    if rl_record:
        args += ["--rl-record", str(rl_record)]
    if rl_demo:
        args += ["--rl-demo", str(rl_demo)]
    if rl_model:
        args += ["--rl-model", str(rl_model)]
    if abs(float(rl_min_confidence) - 0.65) > 1e-9:
        args += ["--rl-min-confidence", str(rl_min_confidence)]
    if axis_file:
        args += ["--axis", str(axis_file)]
    return args


def _perf_enabled(window) -> bool:
    variable = getattr(window, "perf_var", None)
    if variable is not None:
        try:
            return bool(variable.get())
        except (AttributeError, tk.TclError):
            pass
    return bool(getattr(window, "perf", False))


def relaunch_as_admin(args: list[str]) -> bool:
    """用 UAC 以管理员身份重新启动自己（自动打出需要向高完整性游戏进程发输入时）。"""
    if getattr(sys, "frozen", False):
        exe = sys.executable
        params = subprocess.list2cmdline(args)
    else:
        # A newly opened elevated console can take focus from the game and
        # block the Tk thread on stdout when QuickEdit selects text.
        windowed = Path(sys.executable).with_name("pythonw.exe")
        exe = str(windowed) if windowed.is_file() else sys.executable
        params = subprocess.list2cmdline(["-m", "wwguide.app", *args])
    try:
        shell32 = ctypes.windll.shell32
        shell32.ShellExecuteW.argtypes = [
            ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_wchar_p,
            ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_int]
        shell32.ShellExecuteW.restype = ctypes.c_void_p
        result = shell32.ShellExecuteW(
            None, "runas", exe, params, str(ROOT), 1)
        return bool(result and int(result) > 32)
    except Exception:
        return False


def choice_for(char) -> str:
    """下拉框里显示的一项：中文名 · 角色 id。"""
    return f"{char.display} · {char.id}"


def parse_choices(choices, roster) -> list[str]:
    """把三个下拉框的选中项转成角色 id；空阵容/重复/认不出抛 ValueError。"""
    ids: list[str] = []
    for choice in choices:
        if not choice or choice == EMPTY_CHOICE:
            continue
        char_id = choice.rsplit(" · ", 1)[-1]
        if roster.get(char_id) is None:
            raise ValueError(f"认不出角色：{choice}")
        if char_id in ids:
            raise ValueError(f"同一个角色选了两次：{roster.display_name(char_id)}")
        ids.append(char_id)
    if not ids:
        raise ValueError("手动指定阵容时至少选一个角色，或改回「自动识别阵容」")
    return ids


class MainWindow:
    """程序主页面。"""

    def __init__(self, roster, team_ids: list[str] | None = None,
                 monitor: int = 1, region=None, frame_path: str | None = None,
                 auto_input: bool = False, auto_start: bool = False,
                 perf: bool = False, rl_record: str | None = None,
                 rl_demo: str | None = None,
                 rl_model: str | None = None,
                 rl_min_confidence: float = 0.65,
                 axis_file: str | None = None, trial_seconds: int | None = None,
                 *, team_slots: list[int] | None = None):
        self.trial_seconds = trial_seconds
        self.roster = roster
        self.frame_path = frame_path
        self.perf = bool(perf)
        self.rl_record = rl_record
        self.rl_demo = rl_demo
        self.rl_model = rl_model
        self.rl_min_confidence = float(rl_min_confidence)
        self.axis_file = axis_file
        self.axis = None
        self._imported_axes: list = []
        self._axis_bundle_source: str | None = None
        self._axis_draft_paths: dict[int, str] = {}
        self.session: App | None = None
        self._auto_start = bool(auto_start and auto_input)
        self._auto_start_after_id = None
        self._focus_after_id = None
        self._current_page = "overview"
        self._nav_items: dict[str, NavItem] = {}
        self._pages: dict[str, tk.Frame] = {}
        self._page_scroll: dict[str, ScrollFrame] = {}
        self._page_focus: dict[str, tk.Widget] = {}
        self._page_animation_after_id = None
        self._page_animation_generation = 0
        self._skeleton_overlay = None
        self._status_animation_after_id = None
        self._status_animation_generation = 0
        self._palette = None
        self._toast = None
        self._hud_review_dialog = None
        self._axis_rows: list[dict] = []
        self._axis_meta: dict[str, dict] = {}
        self._axis_sort_column = "step"
        self._axis_sort_reverse = False
        self._bound_shortcuts: list[str] = []
        self._compact = False
        self._template_poll_after_id = None
        self._template_refresh_pending = False

        self.root = tk.Tk()
        self.root.title(f"鸣潮手搓练习辅助 · 本地工作台 {__version__}")
        self.root.configure(bg=theme.BG)
        self.root.minsize(1080, 720)
        self.root.geometry("1280x820")
        self.root.resizable(True, True)
        self.root.bind("<Configure>", self._on_root_resize, add="+")
        self._set_icon()
        self._style_ttk()

        self.mode_var = tk.StringVar(value="manual" if team_ids else "auto")
        self.template_status_var = tk.StringVar(value="正在检查本机头像模板…")
        self.monitor_var = tk.StringVar(value=str(monitor))
        self.region_var = tk.StringVar(value=(
            ",".join(str(v) for v in region) if region else ""))
        self.message_var = tk.StringVar(value="")
        self.auto_var = tk.BooleanVar(value=bool(auto_input))
        self.record_var = tk.BooleanVar(value=bool(rl_record))
        self.demo_var = tk.BooleanVar(value=bool(rl_demo))
        if rl_model and (rl_record or rl_demo):
            self.demo_var.set(False)
            self.record_var.set(False)
        self.axis_name_var = tk.StringVar(
            value="当前使用自动排轴（可选导入自己的轴）")
        if axis_file:
            try:
                from wwguide.custom_axis import load_axis_file
                self.axis = load_axis_file(axis_file, roster)
                self.axis_name_var.set(
                    f"{self.axis.name} · {len(self.axis.steps)} 步 · "
                    f"{self.axis.total_duration:.1f}s")
            except Exception as exc:
                self._auto_start = False
                self.auto_var.set(False)
                self.axis_name_var.set(f"轴文件无效：{exc}")
        self._sync_axis_batch_button()
        self.rl_model_var = tk.StringVar(value=(
            f"实时策略：{Path(rl_model).name}" if rl_model
            else "实时策略：未选择（默认按当前轴）"))
        self.rl_confidence_var = tk.StringVar(
            value=f"{max(0.0, min(1.0, float(rl_min_confidence))):.2f}")
        self.page_title_var = tk.StringVar(value="总览")
        self.page_subtitle_var = tk.StringVar(
            value="")
        self.status_var = tk.StringVar(
            value="就绪 · 提示模式不会发送任何输入")
        self.plan_summary_var = tk.StringVar(value="尚未生成排轴")
        self.plan_detail_var = tk.StringVar(
            value="选择阵容后，工作台会自动推荐一条可练习的循环轴。")
        self.axis_summary_var = tk.StringVar(
            value="当前使用自动排轴 · 也可以导入自己的轴")
        self.data_summary_var = tk.StringVar(value="录制概览尚未刷新")
        self.recording_preview_var = tk.StringVar(value="")
        self.demo_session_var = tk.StringVar(value="真人示范未启用")
        self.demo_session_detail_var = tk.StringVar(value="")
        self._demo_recorder = None
        self._demo_output: Path | None = None
        self._demo_poll_after_id = None
        self._demo_stopping = False
        self._demo_quitting = False
        self._used_demo_target: str | None = None
        self._last_demo_output: Path | None = None
        self.demo_var.trace_add("write", self._refresh_demo_preparation)
        self._refresh_demo_preparation()
        self.training_quality_var = tk.StringVar(
            value="录制概览仅在点击「刷新概览」时读取。")
        self.recording_check_var = tk.StringVar(value="样本体检：尚未选择文件")
        self.recording_check_detail_var = tk.StringVar(
            value="只读检查所选 JSONL，不训练、不创建模型。")
        self.video_status_var = tk.StringVar(value="尚未建立视频索引")
        from wwguide.ui.video_training import MANIFEST_HINT
        self.video_detail_var = tk.StringVar(value=MANIFEST_HINT)
        self._last_video_index: Path | None = None
        self._last_visual_model: Path | None = None
        self._video_job_running = False
        self._video_job_generation = 0
        self._video_job_after_id = None
        self.axis_filter_var = tk.StringVar(value="")
        self.axis_count_var = tk.StringVar(value="共 0 步")
        self.training_state_var = tk.StringVar(value="概览未刷新 · 未自动读取录制")
        self.training_state_detail_var = tk.StringVar(
            value="可选择文件做只读体检，也可手动刷新录制概览。")
        self.model_status_var = tk.StringVar(
            value=f"已选择：{Path(rl_model).name}" if rl_model else "未选择实时模型 · 默认按当前轴")
        self.live_eval_var = tk.StringVar(
            value="尚未评估 · 选择模型后可在一份真人示范上检查")
        self.live_eval_detail_var = tk.StringVar(value="")
        self.perf_var = tk.BooleanVar(value=bool(perf))
        self.toggle_key = load_toggle_key(SETTINGS_PATH)
        self.key_var = tk.StringVar(value=self.toggle_key)
        self._capturing = False

        self._choices = [EMPTY_CHOICE] + [
            choice_for(c) for c in sorted(roster.all(), key=lambda c: c.display)]
        self.team_vars = [tk.StringVar(value=EMPTY_CHOICE) for _ in range(3)]
        if team_ids:
            slots = range(len(self.team_vars)) if team_slots is None else team_slots
            for slot, char_id in zip(slots, team_ids):
                char = roster.get(char_id)
                if char is not None:
                    self.team_vars[slot].set(choice_for(char))

        self._build()
        self._on_mode_change()
        if self.auto_var.get():
            self._on_auto_toggle()
        self._refresh_overview()
        self._show_page("overview")
        self._bind_shortcuts()
        self.root.protocol("WM_DELETE_WINDOW", self.quit_app)
        self._center()
        self._refresh_template_status()
        if self._auto_start:
            # 提权重启后的实例：窗口画出来就直接开始，不用再点一次
            self._auto_start_after_id = self.root.after(
                50, self._start_from_auto)

    def _on_root_resize(self, event=None) -> None:
        if event is None or getattr(event, "widget", None) is not self.root:
            return
        compact = int(getattr(event, "width", 0)) < 1160
        if compact == getattr(self, "_compact", False):
            return
        self._compact = compact
        try:
            self.sidebar.configure(width=170 if compact else 194)
        except (AttributeError, tk.TclError):
            pass

    # ---- 外观 ----

    def _set_icon(self) -> None:
        icon = ROOT / "assets" / "wwguide.ico"
        if icon.exists():
            try:
                self.root.iconbitmap(default=str(icon))
            except tk.TclError:
                pass

    def _style_ttk(self) -> None:
        theme.apply_theme(self.root)

    # ---- 工作台骨架 ----

    def _build(self) -> None:
        shell = tk.Frame(self.root, bg=theme.BG)
        shell.pack(fill="both", expand=True)

        self.sidebar = tk.Frame(shell, bg=theme.SIDEBAR, width=194)
        self.sidebar.pack(side="left", fill="y")
        self.sidebar.pack_propagate(False)
        tk.Frame(shell, bg=theme.BORDER, width=1).pack(side="left", fill="y")
        self._build_sidebar()

        main = tk.Frame(shell, bg=theme.BG)
        main.pack(side="left", fill="both", expand=True)
        self._build_topbar(main)
        self.content = tk.Frame(main, bg=theme.BG)
        self.content.pack(fill="both", expand=True, padx=22, pady=(0, 8))
        self._build_pages()
        self._build_statusbar(main)
        self._toast = Toast(self.root)

    def _build_sidebar(self) -> None:
        brand = tk.Frame(self.sidebar, bg=theme.SIDEBAR)
        brand.pack(fill="x", padx=14, pady=(26, 32))
        emblem(brand, 40).pack(side="left")
        words = tk.Frame(brand, bg=theme.SIDEBAR)
        words.pack(side="left", padx=(9, 0))
        label(words, "鸣潮练习", size=12, weight="bold", bg=theme.SIDEBAR).pack(anchor="w")
        label(words, "W W G U I D E", size=7, fg=theme.ACCENT, bg=theme.SIDEBAR).pack(anchor="w")

        label(self.sidebar, "工作台", size=8, fg=theme.SUBTLE,
              bg=theme.SIDEBAR).pack(fill="x", padx=26, pady=(0, 8))
        for key, text in (("overview", "总览"), ("team", "阵容"), ("axis", "轴编排"),
                          ("training", "训练数据"), ("settings", "设置")):
            item = NavItem(self.sidebar, icon=key, label=text,
                           command=lambda k=key: self._show_page(k))
            item.pack(fill="x", padx=10, pady=3)
            self._nav_items[key] = item

        footer = tk.Frame(self.sidebar, bg=theme.SIDEBAR)
        footer.pack(side="bottom", fill="x", padx=20, pady=20)
        label(footer, "Ctrl + 1–5   切换页面", size=8, fg=theme.MUTED,
              bg=theme.SIDEBAR).pack(anchor="w")
        tk.Frame(footer, bg=theme.BORDER, height=1).pack(fill="x", pady=14)
        label(footer, f"本地版   v{__version__}", size=8, fg=theme.SUBTLE,
              bg=theme.SIDEBAR).pack(anchor="w")

    def _build_topbar(self, parent) -> None:
        bar = tk.Frame(parent, bg=theme.BG, padx=22, pady=14)
        bar.pack(fill="x")
        label(bar, "", size=17, weight="bold", textvariable=self.page_title_var).pack(side="left")
        self.top_status = Pill(bar, "提示模式", fg=theme.GREEN, bg=theme.SUCCESS_BG)
        self.top_status.pack(side="right", padx=(10, 0))
        jump = button(bar, "快速跳转    Ctrl + K", self._open_palette,
                      kind="ghost", padx=11, pady=5, font_size=8)
        jump.pack(side="right")
        Tooltip(jump, "搜索页面和常用动作（Ctrl+K）")
        label(bar, "", size=9, fg=theme.MUTED,
              textvariable=self.page_subtitle_var).pack(side="left", padx=18)

    def _build_statusbar(self, parent) -> None:
        bar = tk.Frame(parent, bg=theme.BG_DEEP, padx=22, pady=6)
        bar.pack(fill="x", side="bottom")
        self.key_status = Pill(bar, f"热键 {self.toggle_key}", fg=theme.ACCENT,
                               bg=theme.ACCENT_DARK, padx=8, pady=2)
        self.key_status.pack(side="right")
        tk.Label(bar, textvariable=self.status_var, bg=theme.BG_DEEP,
                 fg=theme.MUTED, font=theme.font(8), anchor="w").pack(side="left", fill="x", expand=True)

    def _build_pages(self) -> None:
        for key, builder in (
            ("overview", self._build_overview),
            ("team", self._build_team_page),
            ("axis", self._build_axis_page),
            ("training", self._build_training_page),
            ("settings", self._build_settings_page),
        ):
            page = tk.Frame(self.content, bg=theme.BG)
            self._pages[key] = page
            builder(page)

    def _bind_shortcuts(self) -> None:
        self._unbind_shortcuts()
        for index, key in enumerate(
                ("overview", "team", "axis", "training", "settings"), 1):
            sequence = f"<Control-Key-{index}>"
            self.root.bind_all(
                sequence, lambda _event, page=key: self._shortcut_page(page))
            self._bound_shortcuts.append(sequence)
        for sequence, handler in (
                ("<Control-k>", self._shortcut_palette),
                ("<Control-K>", self._shortcut_palette),
                ("<Escape>", self._shortcut_escape)):
            self.root.bind_all(sequence, handler)
            self._bound_shortcuts.append(sequence)

    def _unbind_shortcuts(self) -> None:
        for sequence in getattr(self, "_bound_shortcuts", []):
            try:
                self.root.unbind_all(sequence)
            except tk.TclError:
                pass
        if hasattr(self, "_bound_shortcuts"):
            self._bound_shortcuts.clear()

    def _shortcut_page(self, key: str):
        if getattr(self, "_palette", None) is not None:
            return "break"
        self._show_page(key)
        return "break"

    def _shortcut_palette(self, _event=None):
        if getattr(self, "_palette", None) is None:
            self._open_palette()
        return "break"

    def _shortcut_escape(self, _event=None):
        if getattr(self, "_capturing", False):
            self._end_capture()
            return "break"
        if getattr(self, "_palette", None) is not None:
            return "break"
        return None

    def _palette_commands(self) -> list[dict]:
        return [
            {"label": "打开总览", "hint": "Ctrl+1", "keywords": "overview 首页",
             "command": lambda: self._show_page("overview")},
            {"label": "打开阵容", "hint": "Ctrl+2", "keywords": "team 角色 队伍",
             "command": lambda: self._show_page("team")},
            {"label": "打开轴编排", "hint": "Ctrl+3", "keywords": "axis 时间线 导入 导出",
             "command": lambda: self._show_page("axis")},
            {"label": "打开训练数据", "hint": "Ctrl+4", "keywords": "training 录制 示范 模型",
             "command": lambda: self._show_page("training")},
            {"label": "打开设置", "hint": "Ctrl+5", "keywords": "settings 热键 区域",
             "command": lambda: self._show_page("settings")},
            {"label": "开始提示", "hint": "总览", "keywords": "start 练习 启动",
             "command": self.start_session},
            {"label": "导入自定义轴", "hint": "轴编排", "keywords": "import axis json txt csv",
             "command": self._import_axis},
            {"label": "导出自定义轴", "hint": "JSON", "keywords": "export axis json",
             "command": lambda: self._export_axis(False)},
            {"label": "运行环境自检", "hint": "设置", "keywords": "selftest 诊断",
             "command": self._run_selftest},
            {"label": "打开数据目录", "hint": "本地文件", "keywords": "folder data 文件夹",
             "command": self._open_data_dir},
        ]

    def _open_palette(self) -> None:
        if getattr(self, "_palette", None) is not None:
            try:
                self._palette.lift()
                self._palette.query_entry.focus_set()
            except tk.TclError:
                pass
            return
        self._palette = CommandPalette(
            self.root, self._palette_commands(),
            on_close=self._on_palette_closed,
        )

    def _on_palette_closed(self) -> None:
        self._palette = None

    def _show_page(self, key: str) -> None:
        if key not in self._pages:
            return
        previous_page = self._current_page
        if getattr(self, "_page_animation_after_id", None) is not None:
            try:
                self.root.after_cancel(self._page_animation_after_id)
            except tk.TclError:
                pass
            self._page_animation_after_id = None
        self._current_page = key
        for page_key, page in self._pages.items():
            if page_key == key:
                if previous_page != key:
                    page.pack(fill="both", expand=True, padx=(10, 0), pady=0)
                else:
                    page.pack(fill="both", expand=True, padx=0, pady=0)
            else:
                page.pack_forget()
        if previous_page != key:
            self._page_animation_generation += 1
            generation = self._page_animation_generation
            if getattr(self, "_skeleton_overlay", None) is not None:
                self._skeleton_overlay.close()
            self._skeleton_overlay = SkeletonOverlay(self.content)
            self._skeleton_overlay.place(
                x=10, y=0, relwidth=1.0, relheight=1.0)
            began = time.monotonic()

            def animate_page() -> None:
                if generation != self._page_animation_generation:
                    return
                try:
                    t = min(1.0, (time.monotonic() - began) /
                            (theme.MOTION_NORMAL / 1000))
                    eased = 1 - (1 - t) ** 3
                    pad = int(round(10 * (1 - eased)))
                    self._pages[key].pack_configure(padx=(pad, 0), pady=0)
                    if t < 1.0:
                        self._page_animation_after_id = self.root.after(
                            16, animate_page)
                    else:
                        self._page_animation_after_id = None
                        self._pages[key].pack_configure(padx=0, pady=0)
                        if getattr(self, "_skeleton_overlay", None) is not None:
                            self._skeleton_overlay.close()
                            self._skeleton_overlay = None
                except (tk.TclError, KeyError):
                    self._page_animation_after_id = None
                    if getattr(self, "_skeleton_overlay", None) is not None:
                        self._skeleton_overlay.close()
                        self._skeleton_overlay = None

            self._page_animation_after_id = self.root.after(1, animate_page)
        for nav_key, item in self._nav_items.items():
            item.set_active(nav_key == key)
        titles = {
            "overview": ("总览", "练习准备"),
            "team": ("阵容", "按 HUD 头像位配置队伍，支持自动识别或手动指定。"),
            "axis": ("轴编排", "导入自己的轴，检查每一步的动作、时间窗和可信度。"),
            "training": ("训练数据", "录制真人操作、检查样本分布、训练并加载实时策略。"),
            "settings": ("设置", "画面区域、启动热键、自动打出边界和运行诊断。"),
        }
        title, subtitle = titles.get(key, (key, ""))
        self.page_title_var.set(title)
        self.page_subtitle_var.set(subtitle)
        scroll = self._page_scroll.get(key)
        if scroll is not None:
            scroll.scroll_to_top()
        focus_target = self._page_focus.get(key)
        if focus_target is not None:
            try:
                self.root.after_idle(focus_target.focus_set)
            except (AttributeError, tk.TclError):
                pass

    def _message_label(self, parent, *, bg: str = theme.BG) -> tk.Label:
        lbl = tk.Label(parent, textvariable=self.message_var, bg=bg,
                       fg=theme.MUTED, font=theme.font(9), anchor="w",
                       justify="left", wraplength=760)
        return lbl

    # ---- 页面：总览 ----

    def _build_overview(self, page) -> None:
        scroll = ScrollFrame(page)
        scroll.pack(fill="both", expand=True)
        self._page_scroll["overview"] = scroll
        body = scroll.inner
        body.columnconfigure(0, weight=3, uniform="columns")
        body.columnconfigure(1, weight=2, uniform="columns")

        hero = Panorama(body, height=246)
        hero.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 14))
        ink = hero.INK
        controls = tk.Frame(hero, bg=ink)
        controls.columnconfigure(0, weight=1)
        hero.create_window(26, 0, anchor="w", window=controls, tags="controls")
        self.start_source_var = tk.StringVar(self.root)
        self.start_source_detail_var = tk.StringVar(self.root)
        label(controls, "P R A C T I C E    /    练习", size=8, weight="bold",
              fg=theme.CYAN, bg=ink).grid(row=0, column=0, sticky="w")
        self.start_source_label = label(
            controls, "", name="start_source", textvariable=self.start_source_var,
            size=15, weight="bold", fg=theme.ACCENT, bg=ink, wraplength=402)
        self.start_source_label.grid(row=1, column=0, sticky="w", pady=(6, 4))
        source_detail = label(controls, "", name="start_source_detail", textvariable=self.start_source_detail_var,
                       size=9, fg=theme.FG_SOFT, bg=ink, wraplength=402)
        source_detail.grid(row=2, column=0, sticky="w")
        hero_buttons = tk.Frame(controls, bg=ink)
        hero_buttons.grid(row=3, column=0, sticky="w", pady=(16, 9))
        self.start_button = button(hero_buttons, "开始提示", self.start_session,
                                   kind="primary", padx=24, pady=8, font_size=11)
        self.start_button.pack(side="left", padx=(0, 10))
        self.overview_team_button = button(
            hero_buttons, "编辑阵容", lambda: self._show_page("team"),
            kind="secondary", padx=14, pady=9)
        self.overview_team_button.pack(side="left")
        self.overview_template_label = label(
            controls, textvariable=self.template_status_var, size=8,
            fg=theme.MUTED, bg=ink, wraplength=402)
        self.overview_template_label.grid(row=4, column=0, sticky="w")

        def fit_controls(event):
            if event.widget is hero:
                width = max(330, min(520, int(event.width * .46) - 30))
                for widget in (self.start_source_label, source_detail, self.overview_template_label):
                    widget.configure(wraplength=width)
                hero.coords("controls", 26, event.height // 2)
            elif event.widget is controls:
                hero.configure(height=max(246, event.height + 40))

        hero.bind("<Configure>", fit_controls, add="+")
        controls.bind("<Configure>", fit_controls)
        metrics = tk.Frame(body, bg=theme.BG)
        metrics.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(0, 14))
        for index in range(4):
            metrics.columnconfigure(index, weight=1, uniform="stat")
        self.team_metric = tk.StringVar(value="自动识别")
        self.steps_metric = tk.StringVar(value="—")
        self.duration_metric = tk.StringVar(value="—")
        self.data_metric = tk.StringVar(value="—")
        self._metric_cards = [
            MetricCard(metrics, "当前阵容", self.team_metric, "按头像位从上到下",
                       accent=theme.CYAN, icon="team"),
            MetricCard(metrics, "循环步骤", self.steps_metric, "自动排轴或自定义轴",
                       accent=theme.ACCENT, icon="axis"),
            MetricCard(metrics, "预计时长", self.duration_metric, "一轮循环的估算",
                       accent=theme.GREEN, icon="clock"),
            MetricCard(metrics, "训练样本", self.data_metric, "真实示范与录制",
                       accent=theme.PURPLE, icon="training"),
        ]
        for index, card in enumerate(self._metric_cards):
            card.grid(row=0, column=index, sticky="nsew",
                      padx=((0, 8) if index == 0 else
                            (8, 0) if index == 3 else 4))

        plan_card = Card(body, title="当前轴", subtitle="自动推荐 / 自定义导入",
                         accent=theme.ACCENT)
        plan_card.grid(row=2, column=0, sticky="nsew", padx=(0, 8), pady=(0, 14))
        label(plan_card.body, "", size=12, weight="bold",
              textvariable=self.plan_summary_var, bg=theme.PANEL).pack(anchor="w")
        label(plan_card.body, "", size=9, fg=theme.MUTED,
              textvariable=self.plan_detail_var, bg=theme.PANEL,
              wraplength=400).pack(anchor="w", pady=(4, 10))
        self.overview_axis_list = tk.Frame(plan_card.body, bg=theme.PANEL)
        self.overview_axis_list.pack(fill="x")
        self.overview_empty_hint = label(
            plan_card.body,
            "也可以从轴编排页导入已有方案。",
            size=9, fg=theme.MUTED, bg=theme.PANEL, wraplength=390,
        )
        button(plan_card.body, "打开轴编排", lambda: self._show_page("axis"),
               kind="ghost", padx=10, pady=4).pack(anchor="w", pady=(10, 0))

        data_card = Card(body, title="训练数据", subtitle="只读采集",
                         accent=theme.PURPLE)
        data_card.grid(row=2, column=1, sticky="nsew", pady=(0, 14))
        label(data_card.body, "", size=11, weight="bold",
              textvariable=self.data_summary_var, bg=theme.PANEL).pack(anchor="w")
        label(data_card.body,
              "采集只读取画面和你本人的按键，不会向游戏发送输入。"
              "先录真人示范，再离线训练小型策略。",
              size=9, fg=theme.MUTED, bg=theme.PANEL, wraplength=280).pack(
            anchor="w", pady=(5, 12))
        button(data_card.body, "打开训练数据", lambda: self._show_page("training"),
               kind="cyan", padx=12, pady=5).pack(anchor="w")
        self.data_empty_hint = label(
            data_card.body,
            "还没有录制样本。打开训练数据页，先录一小段真人示范。",
            size=8, fg=theme.SUBTLE, bg=theme.PANEL, wraplength=280,
        )

        workflow = Card(body, title="推荐流程", subtitle="第一次使用按这个顺序")
        workflow.grid(row=3, column=0, columnspan=2, sticky="ew")
        steps = [
            ("01", "确认阵容", "在「阵容」页选择自动识别或手动指定。"),
            ("02", "检查轴", "在「轴编排」页看每一步和预计时长，必要时导入自己的轴。"),
            ("03", "开始练习", "回到总览点开始提示；只在明确需要时才开启自动打出。"),
            ("04", "积累数据", "训练数据页录制真人操作，检查分布后离线训练模型。"),
        ]
        for row, (number, title, detail) in enumerate(steps):
            line = tk.Frame(workflow.body, bg=theme.PANEL)
            line.pack(fill="x", pady=4)
            label(line, number, size=10, weight="bold", fg=theme.ACCENT,
                  bg=theme.PANEL).pack(side="left", padx=(0, 12))
            label(line, title, size=9, weight="bold", bg=theme.PANEL).pack(side="left")
            label(line, detail, size=9, fg=theme.MUTED, bg=theme.PANEL).pack(
                side="left", padx=(12, 0))

    # ---- 页面：阵容 ----

    def _build_team_page(self, page) -> None:
        scroll = ScrollFrame(page)
        scroll.pack(fill="both", expand=True)
        self._page_scroll["team"] = scroll
        body = scroll.inner

        primary = tk.Frame(body, bg=theme.BG)
        slots_card = Card(primary, title="三席编队", accent=theme.ACCENT)
        slots_card.pack(fill="x", pady=(0, 12))
        modes = tk.Frame(slots_card.body, bg=theme.PANEL)
        modes.pack(fill="x")
        for column, (text, value) in enumerate((
                ("自动识别阵容", "auto"), ("手动指定阵容", "manual"))):
            modes.columnconfigure(column, weight=1, uniform="mode")
            tk.Radiobutton(
                modes, text=text, variable=self.mode_var, value=value,
                command=self._on_mode_change, indicatoron=False, takefocus=True,
                bg=theme.FIELD, fg=theme.FG, selectcolor=theme.ACCENT_DARK,
                activebackground=theme.PANEL_3, activeforeground=theme.FG,
                relief="flat", offrelief="flat", bd=1, highlightthickness=1,
                highlightbackground=theme.BORDER, highlightcolor=theme.FOCUS_RING,
                font=theme.font(9, "bold"), pady=6).grid(
                    row=0, column=column, sticky="ew",
                    padx=(0, 4) if column == 0 else (4, 0))

        legend = tk.Frame(slots_card.body, bg=theme.PANEL)
        legend.pack(fill="x", pady=(13, 5))
        label(legend, "HUD 右侧头像位 · 对应换人键", size=8, fg=theme.MUTED,
              bg=theme.PANEL).pack(side="left")
        self.team_seat_count = Pill(legend, fg=theme.CYAN, bg=theme.INFO_BG)
        self.team_seat_count.pack(side="right")

        self.combos = []
        self._team_seat_status = []
        for slot, (position, var) in enumerate(
                zip(("顶部", "中间", "底部"), self.team_vars), start=1):
            seat = tk.Frame(slots_card.body, bg=theme.PANEL_2, padx=9, pady=6)
            seat.pack(fill="x", pady=(0, 5))
            tk.Label(seat, text=str(slot), width=2, bg=theme.ACCENT_DARK,
                     fg=theme.ACCENT, font=theme.mono(15, "bold"),
                     padx=3, pady=2).pack(side="left")
            label(seat, position, size=9, fg=theme.FG_SOFT,
                  bg=theme.PANEL_2).pack(side="left", padx=(8, 12))
            status = Pill(seat, padx=6)
            status.pack(side="right", padx=(8, 0))
            combo = ttk.Combobox(seat, textvariable=var, values=self._choices,
                                 state="readonly", width=12, style="Workbench.TCombobox")
            combo.pack(side="left", fill="x", expand=True)
            combo.bind("<<ComboboxSelected>>", lambda _e: self._refresh_overview())
            self.combos.append(combo)
            self._team_seat_status.append(status)

        self.team_seat_hint = label(slots_card.body, size=9, bg=theme.PANEL, wraplength=355)
        self.team_seat_hint.pack(fill="x", pady=(3, 0))
        _wrap_to_width(self.team_seat_hint)

        info = Card(primary, title="角色资料")
        info.pack(fill="x", pady=(0, 12))
        self.team_info = tk.Frame(info.body, bg=theme.PANEL)
        self.team_info.pack(fill="x")

        templates = Card(body, title="头像模板", accent=theme.CYAN)
        coverage = tk.Frame(templates.body, bg=theme.FIELD, padx=10, pady=7)
        coverage.pack(fill="x")
        coverage_head = tk.Frame(coverage, bg=theme.FIELD)
        coverage_head.pack(fill="x")
        label(coverage_head, "本机模板", size=9, weight="bold",
              bg=theme.FIELD).pack(side="left")
        self.template_refresh_button = button(
            coverage_head, "刷新模板", self._refresh_template_status,
            kind="ghost", padx=8, pady=3, font_size=8)
        self.template_refresh_button.pack(side="right")
        self.team_template_label = label(
            coverage, textvariable=self.template_status_var,
            size=9, fg=theme.MUTED, bg=theme.FIELD, wraplength=265)
        self.team_template_label.pack(fill="x", pady=(3, 2))
        _wrap_to_width(self.team_template_label)

        guide_head = tk.Frame(templates.body, bg=theme.PANEL)
        guide_head.pack(fill="x", pady=(17, 7))
        Pill(guide_head, "F9").pack(side="left")
        label(guide_head, "补存头像模板", size=10, weight="bold",
              bg=theme.PANEL).pack(side="left", padx=(8, 0))
        self.template_guide_label = label(
            templates.body,
            "1   按头像位手选角色，关闭「自动打出」，再在「总览」点「开始提示」。\n\n"
            "2   战斗 HUD 可见后按 F9，将头像存入 data/templates。可切换在场角色后再补存。\n\n"
            "3   按 Esc 或「退出」返回，切回「自动识别阵容」，再开始提示。",
            size=9, fg=theme.FG_SOFT, bg=theme.PANEL, wraplength=275)
        self.template_guide_label.pack(fill="x")
        _wrap_to_width(self.template_guide_label)
        tk.Frame(templates.body, bg=theme.BORDER, height=1).pack(fill="x", pady=12)
        axis_tip = label(templates.body, "自定义轴优先使用轴内阵容。要按画面识别，先在「轴编排」清除当前轴。",
                         size=8, fg=theme.MUTED, bg=theme.PANEL, wraplength=275)
        axis_tip.pack(fill="x")
        _wrap_to_width(axis_tip)

        _layout_page_columns(body, primary, templates, weights=(5, 4))
        self._refresh_team_info()

    def _open_manual_team(self) -> None:
        self.mode_var.set("manual")
        self._on_mode_change()
        self._show_page("team")

    def _refresh_template_status(self) -> None:
        if self._template_poll_after_id is not None:
            self._template_refresh_pending = True
            return
        from wwguide.app import DATA
        from wwguide.ui.template_status import check_template_coverage

        folder = DATA / "templates"
        roster_ids = frozenset(char.id for char in self.roster.all())
        results = queue.SimpleQueue()
        self.template_refresh_button.configure(state="disabled")

        def scan() -> None:
            try:
                result = check_template_coverage(folder, roster_ids)
            except Exception as exc:
                result = exc
            results.put(result)

        def poll() -> None:
            try:
                result = results.get_nowait()
            except queue.Empty:
                self._template_poll_after_id = self.root.after(40, poll)
                return
            self._template_poll_after_id = None
            if self._template_refresh_pending:
                self._template_refresh_pending = False
                self._refresh_template_status()
                return
            self.template_refresh_button.configure(state="normal")
            button_text, button_action = "手动选阵容", self._open_manual_team
            if isinstance(result, Exception):
                text = "无法检查头像模板 · 可刷新，或手动选阵容"
                color = theme.ORANGE
            elif not result.covered:
                text = "没有可用的头像模板 · 可先手动选阵容"
                color = theme.ORANGE
            elif result.covered < result.total:
                text = f"头像模板部分覆盖 · {result.covered}/{result.total} 类头像可用"
                color = theme.ORANGE
            else:
                text = f"头像模板可用 · 已覆盖角色库 {result.total} 类头像"
                color = theme.GREEN
                button_text, button_action = "编辑阵容", lambda: self._show_page("team")
            self.template_status_var.set(text)
            self.overview_template_label.configure(fg=color)
            self.team_template_label.configure(fg=color)
            self.overview_team_button.configure(text=button_text, command=button_action)
            if isinstance(result, Exception) and not isinstance(result, OSError):
                self.root.report_callback_exception(type(result), result, result.__traceback__)

        threading.Thread(target=scan, daemon=True, name="template-coverage").start()
        self._template_poll_after_id = self.root.after(40, poll)

    # ---- 页面：轴编排 ----

    def _build_axis_page(self, page) -> None:
        scroll = ScrollFrame(page)
        scroll.pack(fill="both", expand=True)
        self._page_scroll["axis"] = scroll
        body = scroll.inner
        body.columnconfigure(0, weight=1)

        toolbar = Card(body, padding=12)
        toolbar.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        heading = tk.Frame(toolbar.body, bg=theme.PANEL)
        heading.pack(fill="x")
        Glyph(heading, "axis", size=24, bg=theme.PANEL, fg=theme.ACCENT).pack(
            side="left", anchor="n", padx=(1, 9), pady=3)
        self.axis_overview = tk.Frame(heading, bg=theme.PANEL)
        self.axis_overview.pack(side="left", fill="x", expand=True)
        self.axis_title = label(self.axis_overview, size=13, weight="bold", bg=theme.PANEL)
        self.axis_title.pack(fill="x")
        self.axis_overview_note = label(
            self.axis_overview, size=9, fg=theme.MUTED, bg=theme.PANEL)
        self.axis_overview_note.pack(fill="x", pady=(2, 0))

        actions = tk.Frame(toolbar.body, bg=theme.PANEL)
        actions.pack(fill="x", pady=(10, 0))
        self.axis_edit_button = button(
            actions, "编辑轴", self._open_axis_editor, kind="primary",
            padx=10, pady=5)
        self.axis_edit_button.pack(side="left", padx=(0, 6))
        button(actions, "导入自定义轴", self._import_axis,
               padx=10, pady=5).pack(side="left", padx=(0, 6))
        self.axis_collection_button = button(
            actions, "切换合集", self._switch_axis_member, kind="ghost", padx=8, pady=5)
        self.axis_collection_button.pack(side="left", padx=(0, 6))
        exchange = tk.Frame(actions, bg=theme.PANEL)
        exchange.pack(side="right")
        button(exchange, "导出 JSON", lambda: self._export_axis(False),
               kind="ghost", padx=8, pady=5).pack(side="left", padx=(0, 5))
        button(exchange, "导出文本", lambda: self._export_axis(True),
               kind="ghost", padx=8, pady=5).pack(side="left", padx=(0, 5))
        self.axis_batch_button = button(
            exchange, "导出合集", self._export_axis_batch, kind="ghost", padx=8, pady=5)
        self.axis_batch_button.pack(side="left", padx=(0, 8))
        self._sync_axis_batch_button()
        button(exchange, "清除", self._clear_axis, kind="danger",
               padx=8, pady=5).pack(side="left")

        workspace = tk.Frame(body, bg=theme.BG)
        workspace.grid(row=1, column=0, sticky="nsew")
        workspace.columnconfigure(0, weight=1)
        workspace.columnconfigure(1, minsize=246)
        workspace.rowconfigure(0, weight=1)
        table_card = Card(workspace, padding=10)
        table_card.grid(row=0, column=0, sticky="nsew", padx=(0, 10))
        table_head = tk.Frame(table_card.body, bg=theme.PANEL)
        table_head.pack(fill="x", pady=(0, 8))
        label(table_head, "步骤时间线", size=11, weight="bold", bg=theme.PANEL).pack(side="left")
        self.axis_count_label = Pill(
            table_head, textvariable=self.axis_count_var, fg=theme.CYAN, bg=theme.INFO_BG,
            padx=7, pady=2,
        )
        self.axis_count_label.pack(side="right")

        controls = tk.Frame(table_card.body, bg=theme.PANEL)
        controls.pack(fill="x", pady=(0, 8))
        Glyph(controls, "search", size=15, bg=theme.PANEL, fg=theme.MUTED).pack(side="left")
        label(controls, "筛选步骤", size=8, fg=theme.MUTED, bg=theme.PANEL).pack(
            side="left", padx=(4, 8))
        self.axis_filter_var.trace_add("write", lambda *_a: self._apply_axis_view())
        self.axis_filter_entry = entry(controls, self.axis_filter_var, width=16)
        self.axis_filter_entry.pack(side="left", fill="x", expand=True)
        self.axis_filter_entry.bind(
            "<Escape>", lambda _e: (self.axis_filter_var.set(""), "break")[1])
        Tooltip(self.axis_filter_entry, "搜索角色、动作、按键、条件或备注（Esc 清空）")
        button(controls, "清空筛选", lambda: self.axis_filter_var.set(""),
               kind="ghost", padx=7, pady=3, font_size=8).pack(side="right", padx=(6, 0))

        self.axis_table_body = tk.Frame(table_card.body, bg=theme.PANEL)
        self.axis_table_body.pack(fill="both", expand=True)
        headings = {"step": "步", "char": "角色", "action": "动作", "key": "按键",
                    "duration": "时长", "condition": "条件", "confidence": "可信度"}
        self._axis_headings = headings
        self.axis_tree = ttk.Treeview(
            self.axis_table_body, columns=tuple(headings), show="headings",
            style="Workbench.Treeview", height=11)
        widths = (45, 76, 118, 54, 56, 72, 69)
        minwidths = (38, 62, 86, 44, 48, 52, 59)
        for (column, heading), width, minimum in zip(headings.items(), widths, minwidths):
            self.axis_tree.heading(
                column, text=heading,
                anchor="w" if column in ("char", "action") else "center",
                command=lambda col=column: self._sort_axis_by(col),
            )
            self.axis_tree.column(column, width=width, minwidth=minimum, stretch=True,
                                  anchor="w" if column in ("char", "action") else "center")
        self.axis_tree.tag_configure("alternate", background=theme.BG)
        self.axis_tree.tag_configure("switch", foreground=theme.CYAN)
        scrollbar = ttk.Scrollbar(self.axis_table_body, orient="vertical",
                                  command=self.axis_tree.yview,
                                  style="Workbench.Vertical.TScrollbar")
        self.axis_tree.configure(yscrollcommand=scrollbar.set)
        self.axis_tree.bind("<<TreeviewSelect>>", self._on_axis_select)
        self.axis_table_body.columnconfigure(0, weight=1)
        self.axis_table_body.rowconfigure(0, weight=1)
        self.axis_tree.grid(row=0, column=0, sticky="nsew")
        scrollbar.grid(row=0, column=1, sticky="ns")
        self.axis_empty_hint = label(
            self.axis_table_body, size=9, fg=theme.MUTED, bg=theme.FIELD,
            anchor="center", wraplength=320,
        )

        inspector = Card(workspace, padding=10)
        inspector.grid(row=0, column=1, sticky="nsew")
        inspector_head = tk.Frame(inspector.body, bg=theme.PANEL)
        inspector_head.pack(fill="x", pady=(0, 8))
        label(inspector_head, "步骤详情", size=11, weight="bold", bg=theme.PANEL).pack(side="left")
        self.axis_detail_step = Pill(inspector_head, fg=theme.CYAN, bg=theme.INFO_BG, padx=7, pady=2)
        self.axis_detail_step.pack(side="right")
        detail_box = tk.Frame(inspector.body, bg=theme.PANEL)
        detail_box.pack(fill="both", expand=True)
        self.axis_detail = tk.Text(
            detail_box, width=22, height=7, bg=theme.FIELD, fg=theme.FG_SOFT,
            relief="flat", highlightthickness=1, highlightbackground=theme.BORDER,
            highlightcolor=theme.CYAN, font=theme.font(9), padx=10, pady=8,
            wrap="word", state="disabled", takefocus=1, spacing1=2, spacing3=4,
        )
        detail_scroll = ttk.Scrollbar(detail_box, orient="vertical", command=self.axis_detail.yview,
                                      style="Workbench.Vertical.TScrollbar")
        detail_scroll.pack(side="right", fill="y")
        self.axis_detail.pack(side="left", fill="both", expand=True)
        self.axis_detail.configure(yscrollcommand=detail_scroll.set)
        self.axis_detail.tag_configure("title", font=theme.font(11, "bold"),
                                       foreground=theme.ACCENT, spacing3=7)
        self.axis_detail.tag_configure("heading", font=theme.font(9, "bold"),
                                       foreground=theme.CYAN, spacing1=7)
        self.axis_detail.tag_configure("warning", foreground=theme.ORANGE)
        self.axis_usage_note = label(
            inspector.body, "提示模式和自动打出都会使用此轴；不确定的时间窗按低可信度执行。",
            size=8, fg=theme.ORANGE, bg=theme.WARNING_BG, wraplength=198, padx=7, pady=6,
        )

        def fit_workspace(_event) -> None:
            body.rowconfigure(1, minsize=max(0, scroll.canvas.winfo_height() - toolbar.winfo_reqheight() - 11))

        scroll.canvas.bind("<Configure>", fit_workspace, add="+")
        toolbar.bind("<Configure>", fit_workspace)
        self.axis_overview.bind("<Configure>", lambda event: self.axis_title.configure(
            wraplength=max(1, min(700, event.width - 2))))

    # ---- 页面：训练数据 ----

    def _build_training_page(self, page) -> None:
        from wwguide.ui.video_training import wrap_label

        scroll = ScrollFrame(page)
        scroll.pack(fill="both", expand=True)
        self._page_scroll["training"] = scroll
        self._page_focus["training"] = scroll.canvas
        scroll.canvas.bind(
            "<Configure>", lambda event: self._resize_video_actions(event.width), add="+")
        body = scroll.inner
        body.columnconfigure((0, 1), weight=1, uniform="training")

        readiness = Card(body, padding=9, bg=theme.PANEL_2, border=theme.BORDER_LIGHT)
        readiness.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 9))
        Glyph(readiness.body, "training", bg=theme.PANEL_2, fg=theme.CYAN, size=20).pack(
            side="left", padx=(2, 8))
        self.training_state_badge = Pill(
            readiness.body, textvariable=self.training_state_var,
            fg=theme.ACCENT, bg=theme.ACCENT_DARK)
        self.training_state_badge.pack(side="left")
        wrap_label(readiness.body, size=8, fg=theme.MUTED, bg=theme.PANEL_2,
                   textvariable=self.training_state_detail_var).pack(
            side="left", fill="x", expand=True, padx=(10, 0))

        capture = Card(body, title="采集与真人示范", subtitle="只读采集，不发送输入",
                       padding=12, accent=theme.CYAN)
        capture.grid(row=1, column=0, sticky="nsew", padx=(0, 5), pady=(0, 9))
        for attr, title, var, hint in (
            ("rl_record_check", "只读采集对局数据", self.record_var,
             "记录当前提示轴或脚本动作，单独保存。"),
            ("rl_demo_check", "准备真人操作示范", self.demo_var,
             "单独记录本人按下的战斗键。"),
        ):
            row = tk.Frame(capture.body, bg=theme.PANEL)
            row.pack(fill="x", pady=(0, 5))
            switch = Switch(row, var, bg=theme.PANEL)
            setattr(self, attr, switch)
            switch.pack(side="left", padx=(0, 9))
            description = tk.Frame(row, bg=theme.PANEL)
            description.pack(side="left", fill="x", expand=True)
            label(description, title, weight="bold", bg=theme.PANEL).pack(anchor="w")
            wrap_label(description, hint, size=8, fg=theme.MUTED, bg=theme.PANEL).pack(fill="x")

        demo_status = tk.Frame(capture.body, bg=theme.FIELD, padx=8, pady=5)
        demo_status.pack(fill="x", pady=(3, 7))
        wrap_label(demo_status, size=9, weight="bold", fg=theme.CYAN, bg=theme.FIELD,
                   textvariable=self.demo_session_var).pack(fill="x")
        wrap_label(demo_status, size=8, fg=theme.MUTED, bg=theme.FIELD,
                   textvariable=self.demo_session_detail_var).pack(fill="x")
        demo_actions = tk.Frame(capture.body, bg=theme.PANEL)
        demo_actions.pack(fill="x")
        self.demo_start_button = button(
            demo_actions, "开始真人示范", self._start_human_demo, kind="primary", padx=10, pady=4)
        self.demo_start_button.pack(side="left")
        self.demo_copy_button = button(
            demo_actions, "复制本次脱敏诊断", self._copy_demo_diagnostics,
            kind="ghost", padx=9, pady=4)
        self.demo_copy_button.pack(side="left", padx=(6, 0))
        label(demo_actions, "Esc 停止录制", size=8, fg=theme.MUTED,
              bg=theme.PANEL).pack(side="left", padx=(8, 0))
        self._refresh_demo_preparation()

        model = Card(body, title="实时策略", padding=12, accent=theme.GREEN)
        model.grid(row=1, column=1, sticky="nsew", padx=(5, 0), pady=(0, 9))
        wrap_label(model.body, size=10, weight="bold", bg=theme.PANEL,
                   textvariable=self.model_status_var).pack(fill="x")
        wrap_label(
            model.body, "支持 .npz 或兼容的 .pt。勾选自动打出并开始会话后才启用；"
                        "模型不确定、画面不可靠或会话未开始时只等待。",
            size=8, fg=theme.MUTED, bg=theme.PANEL).pack(fill="x", pady=(2, 7))
        model_actions = tk.Frame(model.body, bg=theme.PANEL)
        model_actions.pack(fill="x")
        self.choose_model_button = button(
            model_actions, "选择实时策略", self._choose_rl_model, kind="primary", padx=9, pady=4)
        self.choose_model_button.pack(side="left")
        self.clear_model_button = button(
            model_actions, "清除选择", self._clear_rl_model, kind="ghost", padx=8, pady=4)
        self.clear_model_button.pack(side="left", padx=6)
        self.clear_model_button.configure(state="normal" if self.rl_model else "disabled")
        self.live_eval_button = button(
            model_actions, "评估实时策略", self._evaluate_rl_model,
            kind="secondary", padx=9, pady=4)
        self.live_eval_button.pack(side="left")

        confidence_row = tk.Frame(model.body, bg=theme.PANEL)
        confidence_row.pack(fill="x", pady=(6, 0))
        label(confidence_row, "最低置信度", size=9, fg=theme.FG_SOFT,
              bg=theme.PANEL).pack(side="left")
        tk.Spinbox(
            confidence_row, from_=0.0, to=1.0, increment=0.05, width=6,
            textvariable=self.rl_confidence_var,
            bg=theme.FIELD, fg=theme.FG, buttonbackground=theme.FIELD,
            insertbackground=theme.FG, relief="flat", highlightthickness=1,
            highlightbackground=theme.BORDER, highlightcolor=theme.ACCENT,
            font=theme.font(9),
        ).pack(side="left", padx=(8, 0))
        button(
            confidence_row, "应用", self._on_rl_confidence_change,
            kind="ghost", padx=8, pady=3, font_size=8,
        ).pack(side="left", padx=(6, 0))
        wrap_label(
            model.body, "低于该值只等待不按键。0.65 为保守起点，改动用于下次会话。",
            size=8, fg=theme.MUTED, bg=theme.PANEL).pack(fill="x", pady=(2, 0))
        wrap_label(model.body, size=8, weight="bold", fg=theme.FG_SOFT, bg=theme.PANEL,
                   textvariable=self.live_eval_var).pack(fill="x", pady=(5, 0))
        eval_detail = wrap_label(model.body, size=8, fg=theme.MUTED, bg=theme.PANEL,
                                 textvariable=self.live_eval_detail_var)

        def show_eval_detail(*_args):
            if self.live_eval_detail_var.get():
                eval_detail.pack(fill="x")
            else:
                eval_detail.pack_forget()

        self.live_eval_detail_var.trace_add("write", show_eval_detail)
        show_eval_detail()

        self._build_video_training_controls(body)

        stats = Card(body, padding=12)
        stats.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(0, 9))
        stats.body.columnconfigure((0, 2), weight=1, uniform="recordings")
        overview = tk.Frame(stats.body, bg=theme.PANEL)
        overview.grid(row=0, column=0, sticky="new")
        tk.Frame(stats.body, bg=theme.BORDER, width=1).grid(
            row=0, column=1, sticky="ns", padx=12)
        check = tk.Frame(stats.body, bg=theme.PANEL)
        check.grid(row=0, column=2, sticky="new")
        overview_actions = tk.Frame(overview, bg=theme.PANEL)
        overview_actions.pack(fill="x", pady=(0, 5))
        self.data_refresh_button = button(
            overview_actions, "刷新概览", self._refresh_data_page, kind="ghost", padx=9, pady=4)
        self.data_refresh_button.pack(side="right")
        label(overview_actions, "录制概览", size=11, weight="bold", bg=theme.PANEL).pack(
            side="left")
        wrap_label(overview, weight="bold", bg=theme.PANEL,
                   textvariable=self.data_summary_var).pack(fill="x")
        wrap_label(overview, size=8, fg=theme.FG_SOFT, bg=theme.PANEL,
                   textvariable=self.training_quality_var).pack(fill="x")
        self.data_preview = wrap_label(
            overview, textvariable=self.recording_preview_var, bg=theme.FIELD,
            fg=theme.FG_SOFT, padx=6, pady=4)
        self.data_preview.configure(font=theme.mono(9))
        self.data_empty_hint = wrap_label(
            overview,
            "还没有录制文件。勾选「准备真人操作示范」，再点「开始真人示范」。"
            "普通「开始提示」不会录制真人示范。",
            size=8, fg=theme.MUTED, bg=theme.PANEL)
        self.recording_check_button = button(
            check, "选择 JSONL 做样本体检", self._choose_live_preflight,
            kind="secondary", padx=9, pady=4)
        self.recording_check_button.pack(anchor="w", pady=(0, 5))
        wrap_label(check, weight="bold", bg=theme.PANEL,
                   textvariable=self.recording_check_var).pack(fill="x")
        wrap_label(check, size=8, fg=theme.MUTED, bg=theme.PANEL,
                   textvariable=self.recording_check_detail_var).pack(fill="x", pady=(2, 0))

        help_card = Card(body, padding=10)
        help_card.grid(row=4, column=0, columnspan=2, sticky="ew")
        label(help_card.body, "离线训练流程", weight="bold", bg=theme.PANEL).pack(anchor="w")
        wrap_label(
            help_card.body,
            "等浮层显示录制就绪再操作；每次新建文件。用 live-train 按整段录制留出验证，"
            "导出便携 .npz。选择模型后评估准确率、macro-F1、置信度和 ECE，再到训练场或"
            "低风险战斗验证。",
            size=8, fg=theme.MUTED, bg=theme.PANEL).pack(fill="x", pady=(2, 0))

    def _build_video_training_controls(self, parent) -> None:
        from wwguide.ui.video_training import wrap_label

        video = Card(parent, padding=12, bg=theme.PANEL_2, border=theme.BORDER_LIGHT)
        video.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(0, 9))
        head = tk.Frame(video.body, bg=video.bg)
        head.pack(fill="x", pady=(0, 5))
        Glyph(head, "training", bg=video.bg, fg=theme.CYAN, size=18).pack(
            side="left", padx=(0, 7))
        label(head, "授权视频", size=11, weight="bold", bg=video.bg).pack(side="left")
        self.video_smoke_button = button(
            head, "运行合成样例", self._run_video_smoke_sample,
            kind="secondary", padx=9, pady=4)
        self.video_smoke_button.pack(side="right")
        wrap_label(
            head, "仅限本机授权素材 · 不下载或上传录像，不生成按键标签",
            size=8, fg=theme.FG_SOFT, bg=video.bg,
        ).pack(side="left", fill="x", expand=True, padx=10)

        self.video_actions = tk.Frame(video.body, bg=video.bg)
        self.video_actions.pack(fill="x")
        self._video_workflows = []
        for title, actions in (
            ("视觉自监督", (
                ("video_index_button", "建立视觉索引", self._choose_video_manifest, "secondary"),
                ("video_candidate_button", "切候选片段", self._choose_video_candidates, "ghost"),
                ("video_train_button", "训练视觉编码器", self._choose_video_index, "primary"),
                ("video_eval_button", "评估检索", self._choose_video_eval_index, "ghost"),
            )),
            ("HUD 状态", (
                ("video_hud_button", "提取 HUD 观测", self._choose_video_hud, "secondary"),
                ("video_audit_button", "审计 HUD 数据", self._choose_video_hud_audit, "ghost"),
                ("video_world_button", "训练状态预测器", self._train_hud_world_model, "primary"),
                ("video_review_button", "查看复核帧", self._show_hud_review, "ghost"),
            )),
        ):
            workflow = tk.Frame(self.video_actions, bg=theme.PANEL, padx=8, pady=4)
            workflow.pack(fill="x", pady=(0, 4))
            label(workflow, title, weight="bold", fg=theme.CYAN, bg=theme.PANEL).grid(
                row=0, column=0, sticky="w", padx=(0, 9))
            buttons = []
            for attr, title, command, kind in actions:
                widget = button(workflow, title, command, kind=kind, padx=8, pady=3)
                setattr(self, attr, widget)
                buttons.append(widget)
            self._video_workflows.append((workflow, buttons))
        self._video_action_buttons = [
            widget for _, buttons in self._video_workflows for widget in buttons
        ] + [self.video_smoke_button]
        self._video_actions_columns = 0
        self._resize_video_actions(820)

        wrap_label(video.body, size=9, weight="bold", bg=video.bg,
                   textvariable=self.video_status_var).pack(fill="x", pady=(2, 0))
        wrap_label(video.body, size=8, fg=theme.FG_SOFT, bg=video.bg,
                   textvariable=self.video_detail_var).pack(fill="x", pady=(1, 0))

    def _resize_video_actions(self, width: int) -> None:
        workflows = getattr(self, "_video_workflows", ())
        if not workflows:
            return
        # Reserve width for the workflow label, card edges and button gutters.
        action_width = max(widget.winfo_reqwidth() for _, buttons in workflows for widget in buttons)
        title_width = max(workflow.grid_slaves(row=0, column=0)[0].winfo_reqwidth()
                          for workflow, _ in workflows)
        available = width - title_width - 55
        columns = max(1, min(4, available // (action_width + 5)))
        if columns == getattr(self, "_video_actions_columns", 0):
            return
        self._video_actions_columns = columns
        for workflow, buttons in workflows:
            for column in range(1, 5):
                workflow.columnconfigure(column, weight=0, uniform="")
            for index, widget in enumerate(buttons):
                row, column = divmod(index, columns)
                widget.grid(row=row, column=column + 1, sticky="ew",
                            padx=(5, 0), pady=(4 if row else 0, 0))
                workflow.columnconfigure(column + 1, weight=1, uniform="video_actions")


    # ---- 页面：设置 ----

    def _build_settings_page(self, page) -> None:
        scroll = ScrollFrame(page)
        scroll.pack(fill="both", expand=True)
        self._page_scroll["settings"] = scroll
        body = scroll.inner

        primary = tk.Frame(body, bg=theme.BG)
        screen = Card(primary, title="画面与截屏", accent=theme.CYAN)
        screen.pack(fill="x", pady=(0, 12))
        self._build_display_settings(screen.body)
        diagnostics = Card(primary, title="运行诊断", accent=theme.CYAN)
        diagnostics.pack(fill="x", pady=(0, 12))
        self._build_diagnostics_settings(diagnostics.body)

        operation = Card(body, title="操作与热键", accent=theme.ACCENT)
        self._build_operation_settings(operation.body)
        _layout_page_columns(body, primary, operation, weights=(4, 5))

    def _build_display_settings(self, panel: tk.Frame) -> None:
        panel.columnconfigure(1, weight=1)
        label(panel, "显示器", size=9, weight="bold", bg=theme.PANEL).grid(
            row=0, column=0, sticky="w", padx=(0, 14))
        tk.Spinbox(panel, from_=1, to=8, textvariable=self.monitor_var, width=5,
                   bg=theme.FIELD, fg=theme.FG, buttonbackground=theme.FIELD,
                   insertbackground=theme.FG, relief="flat", highlightthickness=1,
                   highlightbackground=theme.BORDER, highlightcolor=theme.ACCENT,
                   font=theme.font(9)).grid(row=0, column=1, sticky="w", ipady=4)
        monitor_help = label(panel, "多屏时选择游戏所在的显示器，编号从 1 开始。",
                             size=8, fg=theme.MUTED, bg=theme.PANEL, wraplength=260)
        monitor_help.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(6, 12))
        _wrap_to_width(monitor_help)
        tk.Frame(panel, bg=theme.BORDER, height=1).grid(
            row=2, column=0, columnspan=2, sticky="ew", pady=(0, 12))
        label(panel, "截屏区域", size=9, weight="bold", bg=theme.PANEL).grid(
            row=3, column=0, sticky="w", padx=(0, 14))
        entry(panel, self.region_var, width=16).grid(row=3, column=1, sticky="ew", ipady=4)
        region_help = label(panel, "格式为 x,y,w,h，留空截整屏。窗口模式请框出 16:9 的游戏画面。",
                            size=8, fg=theme.MUTED, bg=theme.PANEL, wraplength=260)
        region_help.grid(row=4, column=0, columnspan=2, sticky="ew", pady=(6, 0))
        _wrap_to_width(region_help)

    def _build_operation_settings(self, panel: tk.Frame) -> None:
        head = tk.Frame(panel, bg=theme.PANEL)
        head.pack(fill="x")
        label(head, "自动打出", size=11, weight="bold", bg=theme.PANEL).pack(side="left")
        self.auto_check = Switch(head, self.auto_var, command=self._on_auto_toggle, bg=theme.PANEL)
        self.auto_check.pack(side="right")
        auto_status = Pill(head)
        auto_status.pack(side="right", padx=(8, 8))
        auto_help = label(panel, size=9, bg=theme.PANEL, wraplength=345)
        auto_help.pack(fill="x", pady=(5, 0))
        _wrap_to_width(auto_help)

        def describe_auto(*_args) -> None:
            if self.auto_var.get():
                auto_status.configure(text="已开启", fg=theme.ORANGE, bg=theme.WARNING_BG)
                auto_help.configure(text="按当前轴或已载入的实时策略发送模拟键鼠操作。",
                                    fg=theme.FG_SOFT)
            else:
                auto_status.configure(text="已关闭 · 只提示", fg=theme.GREEN, bg=theme.SUCCESS_BG)
                auto_help.configure(text="启用后会发送模拟键鼠操作，存在账号被警告或封禁的风险。",
                                    fg=theme.ORANGE)

        self.auto_var.trace_add("write", describe_auto)
        describe_auto()

        warning = tk.Frame(panel, bg=theme.PANEL)
        warning.pack(fill="x")
        self.risk_frame = tk.Frame(warning, bg=theme.DANGER_BG, padx=11, pady=9,
                                   highlightbackground=theme.RED, highlightthickness=1)
        label(self.risk_frame, "自动打出风险", size=9, weight="bold",
              fg=theme.RED, bg=theme.DANGER_BG).pack(anchor="w")
        risk = label(self.risk_frame,
                     "向游戏窗口发送模拟按键可能违反游戏用户协议，导致账号被警告或封禁，后果自行承担。"
                     "仅向前台游戏窗口发送，切窗会暂停。非管理员启动自动打出时会请求 UAC 提权。",
                     size=9, fg=theme.FG, bg=theme.DANGER_BG, wraplength=325)
        risk.pack(fill="x", pady=(4, 0))
        _wrap_to_width(risk)

        tk.Frame(panel, bg=theme.BORDER, height=1).pack(fill="x", pady=(14, 0))
        key_section = tk.Frame(panel, bg=theme.PANEL)
        key_section.pack(fill="x")
        self.key_row = tk.Frame(key_section, bg=theme.PANEL)
        self.key_row.pack(fill="x", pady=(12, 0))
        label(self.key_row, "开始 / 暂停自动打出", size=9, weight="bold",
              bg=theme.PANEL).pack(side="left")
        self.capture_button = button(self.key_row, "录制按键", self._start_capture,
                                     kind="primary", padx=10, pady=4, font_size=8)
        self.capture_button.pack(side="right")
        Pill(self.key_row, textvariable=self.key_var).pack(side="right", padx=(8, 8))

        label(panel, "练习提示条 · 可拖动", size=9, weight="bold", bg=theme.PANEL).pack(
            anchor="w", pady=(15, 6))
        reference = tk.Frame(panel, bg=theme.PANEL)
        reference.pack(fill="x")
        for index, (key, meaning) in enumerate((
                ("F5", "重新识别"), ("F8", "跳过"),
                ("F6", "重来"), ("F9", "保存模板"),
                ("F7", "上一步"), ("Esc", "停止并返回工作台"))):
            row, column = divmod(index, 2)
            reference.columnconfigure(column, weight=1, uniform="keys")
            item = tk.Frame(reference, bg=theme.PANEL_2, padx=7, pady=3)
            item.grid(row=row, column=column, sticky="ew",
                      padx=(0, 4) if column == 0 else (4, 0), pady=(0, 4))
            tk.Label(item, text=key, width=3, font=theme.mono(8, "bold"),
                     fg=theme.ACCENT, bg=theme.FIELD, padx=3, pady=2).pack(side="left")
            description = label(item, meaning, size=8, fg=theme.FG_SOFT,
                                bg=theme.PANEL_2, wraplength=120)
            description.pack(side="left", fill="x", expand=True, padx=(6, 0))
            _wrap_to_width(description)
        desk_keys = label(
            panel, "工作台  Ctrl+1~5 切换页面 · Ctrl+K 快速跳转 · Esc 关闭面板或取消录制热键。",
            size=8, fg=theme.MUTED, bg=theme.PANEL, wraplength=340)
        desk_keys.pack(fill="x", pady=(7, 0))
        _wrap_to_width(desk_keys)

    def _build_diagnostics_settings(self, panel: tk.Frame) -> None:
        telemetry = tk.Frame(panel, bg=theme.PANEL_2, padx=9, pady=7)
        telemetry.pack(fill="x")
        label(telemetry, "性能遥测（--perf）", size=9, weight="bold",
              bg=theme.PANEL_2).pack(side="left")
        Switch(telemetry, self.perf_var, bg=theme.PANEL_2).pack(side="right")
        actions = tk.Frame(panel, bg=theme.PANEL)
        actions.pack(fill="x", pady=(10, 0))
        button(actions, "运行环境自检", self._run_selftest, kind="secondary",
               padx=10, pady=4).pack(side="left")
        button(actions, "打开数据目录", self._open_data_dir, kind="ghost",
               padx=10, pady=4).pack(side="left", padx=(8, 0))
        self.message_label = self._message_label(panel, bg=theme.FIELD)
        self.message_label.configure(padx=8, pady=5, wraplength=280)
        _wrap_to_width(self.message_label, padding=16)

        def show_message(*_args) -> None:
            if self.message_var.get():
                self.message_label.pack(fill="x", pady=(10, 0))
            else:
                self.message_label.pack_forget()

        self.message_var.trace_add("write", show_message)
        show_message()

    # ---- 页面数据刷新 ----

    def _selected_team_ids(self) -> list[str] | None:
        try:
            team = self.selected_team()
        except ValueError:
            return None
        if team is None:
            return None
        return team

    def _on_axis_select(self, _event=None) -> None:
        tree = getattr(self, "axis_tree", None)
        detail = getattr(self, "axis_detail", None)
        if tree is None or detail is None:
            return
        selected = tree.selection()
        axis = getattr(self, "axis", None)
        self.axis_detail_step.configure(text="未选中")
        lines = []
        if selected:
            item_id = selected[0]
            number, actor, action, key, duration, condition, confidence = tree.item(item_id, "values")
            meta = self._axis_meta[item_id]
            self.axis_detail_step.configure(text=f"第 {number} 步")
            lines.extend(((str(action), "title"), (str(actor), ""),
                          (f"按键 {key} · 时长 {duration}", ""),
                          (f"条件 {condition} · 可信度 {confidence}", "")))
            if meta.get("kind") == "switch":
                lines.append((f"切换：{meta.get('char_id') or '—'} → "
                              f"{meta.get('to_char_id') or '—'}", ""))
            elif meta.get("op"):
                lines.append((f"动作：{meta['op']} · 延迟 {meta['delay']:g}s · "
                              f"重复 {meta['repeat']} 次", ""))
            timeline = meta.get("timeline")
            if timeline is not None:
                windows = [(caption, getattr(timeline, name)) for name, caption in (
                    ("hit_start", "命中开始"), ("hit_end", "命中结束"),
                    ("cancel_start", "可取消"), ("lock_end", "锁定结束"),
                    ("recovery_end", "后摇结束"),
                ) if getattr(timeline, name) is not None]
                if windows:
                    lines.append(("动作时间窗", "heading"))
                    lines.extend((f"{caption}  {value:g}s", "") for caption, value in windows)
            if meta.get("note"):
                lines.extend((("备注", "heading"), (meta["note"], "")))
        else:
            lines.append(("从时间线选择一步，查看动作、时间窗和备注。", ""))
            if axis is not None:
                lines.extend((("轴阵容", "heading"),
                              (" / ".join(self.roster.display_name(cid) for cid in axis.team), "")))
        if axis is not None and axis.warnings:
            lines.append(("轴提示", "heading"))
            lines.extend((warning, "warning") for warning in axis.warnings[:3])

        detail.configure(state="normal")
        detail.delete("1.0", "end")
        for value, tag in lines:
            detail.insert("end", value + "\n", tag)
        detail.configure(state="disabled")
        detail.yview_moveto(0)

    def _refresh_start_source(self) -> None:
        headline_var = getattr(self, "start_source_var", None)
        if headline_var is None:
            return
        from wwguide.ui.launch_source import describe_start_source

        axis = getattr(self, "axis", None)
        members = getattr(self, "_imported_axes", ())
        collection = next(((index, len(members)) for index, member in enumerate(members, 1)
                           if member is axis), None) if len(members) > 1 else None
        manual_team = None
        manual_error = ""
        if axis is None and self.mode_var.get() == "manual":
            try:
                manual_team = tuple(self.roster.display_name(cid) for cid in self.selected_team())
            except ValueError as exc:
                manual_team = ()
                manual_error = str(exc)
        model = getattr(self, "rl_model", None)
        result = describe_start_source(
            auto_input=self.auto_var.get(), manual_team=manual_team, manual_error=manual_error,
            axis_name=axis.name if axis is not None else None,
            axis_requested=bool(getattr(self, "axis_file", None)), collection=collection,
            model_name=Path(model).name if model else None,
            static_frame=bool(getattr(self, "frame_path", None)),
        )
        headline_var.set(result.headline)
        self.start_source_detail_var.set(result.detail)
        self.start_source_label.configure(fg=theme.ORANGE if result.blocked else theme.ACCENT)

    def _refresh_overview(self) -> None:
        self._refresh_start_source()
        if not hasattr(self, "team_metric"):
            return
        try:
            team = self._selected_team_ids()
        except Exception:
            team = None
        if team is None:
            self.team_metric.set("手选待确认" if self.mode_var.get() == "manual" else "自动识别")
        else:
            self.team_metric.set(" / ".join(self.roster.display_name(c) for c in team))
        plan = None
        try:
            if getattr(self, "axis", None) is not None:
                from wwguide.custom_axis import axis_to_plan, validate_axis
                plan = axis_to_plan(validate_axis(self.axis, self.roster), self.roster)
            elif team:
                plan = plan_team(team, self.roster, self._selected_team_slots())
        except Exception:
            plan = None
        if plan is not None and getattr(plan, "steps", None):
            self.steps_metric.set(str(len(plan.steps)))
            self.duration_metric.set(f"{plan.cycle_time:.1f}s")
            self.plan_summary_var.set(
                f"{' / '.join(self.roster.display_name(c) for c in plan.team)} · "
                f"{len(plan.steps)} 步 · {plan.cycle_time:.1f}s")
            warnings = "；".join(plan.warnings[:2]) if plan.warnings else "自动排轴完成，可开始练习。"
            self.plan_detail_var.set(warnings)
            self._render_overview_steps(plan)
        else:
            self.steps_metric.set("—")
            self.duration_metric.set("—")
            self.plan_summary_var.set("尚未生成排轴")
            self.plan_detail_var.set("选择阵容后，工作台会自动推荐一条可练习的循环轴。")
            self._render_overview_steps(None)
        empty_hint = getattr(self, "overview_empty_hint", None)
        if empty_hint is not None:
            if plan is not None and getattr(plan, "steps", None):
                empty_hint.pack_forget()
            elif not empty_hint.winfo_manager():
                empty_hint.pack(anchor="w", pady=(8, 0))
        self._refresh_axis_page(plan)
        self._refresh_team_info()

    def _render_overview_steps(self, plan) -> None:
        frame = getattr(self, "overview_axis_list", None)
        if frame is None:
            return
        for child in frame.winfo_children():
            child.destroy()
        if plan is None or not getattr(plan, "steps", None):
            return
        for index, step in enumerate(plan.steps[:5], 1):
            line = tk.Frame(frame, bg=theme.PANEL)
            line.pack(fill="x", pady=2)
            label(line, f"{index:02d}", size=9, weight="bold", fg=theme.ACCENT,
                  bg=theme.PANEL, width=3).pack(side="left")
            label(line, step.display, size=9, fg=theme.FG_SOFT,
                  bg=theme.PANEL).pack(side="left")
        if len(plan.steps) > 5:
            label(frame, f"还有 {len(plan.steps) - 5} 步，打开轴编排查看完整时间线。",
                  size=8, fg=theme.MUTED, bg=theme.PANEL).pack(anchor="w", pady=(3, 0))

    def _refresh_team_info(self) -> None:
        frame = getattr(self, "team_info", None)
        if frame is None:
            return
        manual = self.mode_var.get() == "manual"
        filled = [var.get() not in ("", EMPTY_CHOICE) for var in self.team_vars]
        error = ""
        try:
            team = self.selected_team()
        except ValueError as exc:
            team = None
            if any(filled):
                error = str(exc)
        axis_selected = self.axis is not None

        if manual:
            count = f"已选 {sum(filled)} / 3"
            hint = error or ("启动时优先使用自定义轴内的阵容。"
                             if axis_selected else "至少选择一位实际出场角色，其余头像位留空。")
        else:
            count = "自定义轴优先" if axis_selected else "等待识别"
            hint = ("启动时使用自定义轴内的阵容。"
                    if axis_selected else "开始提示后，从战斗画面右侧识别角色。")
        self.team_seat_count.configure(text=count, fg=theme.ORANGE if error else theme.CYAN,
                                       bg=theme.WARNING_BG if error else theme.INFO_BG)
        self.team_seat_hint.configure(text=hint, fg=theme.ORANGE if error else theme.MUTED)

        for status, has_choice in zip(self._team_seat_status, filled):
            text, fg, bg = "空位", theme.MUTED, theme.FIELD
            if manual and has_choice:
                if error:
                    text, fg, bg = "待确认", theme.ORANGE, theme.WARNING_BG
                else:
                    text, fg, bg = "已指定", theme.GREEN, theme.SUCCESS_BG
            elif not manual:
                text = "手选已保留" if has_choice else ("由轴决定" if axis_selected else "待识别")
            status.configure(text=text, fg=fg, bg=bg)

        for child in frame.winfo_children():
            child.destroy()
        if not team:
            text = ("确认手选阵容后显示角色资料。"
                    if manual else "切换到手动指定阵容可查看角色资料。")
            hint_label = label(frame, text, size=9, fg=theme.MUTED, bg=theme.PANEL, wraplength=355)
            hint_label.pack(fill="x")
            _wrap_to_width(hint_label)
            return
        slots = self._selected_team_slots() or range(len(team))
        for slot, char_id in zip(slots, team):
            char = self.roster.get(char_id)
            if char is None:
                continue
            row = tk.Frame(frame, bg=theme.PANEL_2, padx=9, pady=5)
            row.pack(fill="x", pady=(0, 6))
            Pill(row, f"头像位 {slot + 1}").pack(side="left", anchor="n", padx=(0, 9))
            details = tk.Frame(row, bg=theme.PANEL_2)
            details.pack(side="left", fill="x", expand=True)
            element = ELEMENT_LABELS.get(char.element, char.element)
            role = ROLE_LABELS.get(char.role, char.role)
            confidence = CONFIDENCE_LABELS.get(char.confidence, char.confidence)
            name = label(details, f"{char.display}  ·  {element} / {role}",
                         size=9, weight="bold", bg=theme.PANEL_2, wraplength=290)
            name.pack(fill="x")
            _wrap_to_width(name)
            stats = label(details, f"站场 {char.field_time:.1f} 秒 · {len(char.rotation)} 步 · "
                                   f"可信度 {confidence}", size=8, fg=theme.MUTED,
                          bg=theme.PANEL_2, wraplength=290)
            stats.pack(fill="x")
            _wrap_to_width(stats)

    def _refresh_axis_page(self, plan=None) -> None:
        tree = getattr(self, "axis_tree", None)
        if tree is None:
            return
        for item in tree.get_children():
            tree.delete(item)
        self._axis_rows = []
        self._axis_meta = {}
        overview = getattr(self, "axis_title", None)
        if getattr(self, "axis", None) is not None:
            axis = self.axis
            self.axis_summary_var.set(
                f"{axis.name} · {len(axis.steps)} 步 · {axis.total_duration:.1f}s")
            if overview is not None:
                overview.configure(text=axis.name)
                loop_text = ("不循环" if axis.loop_from is None else
                             f"第 {axis.loop_from + 1} 步起循环 · "
                             + ("无限轮" if axis.loop_count is None else f"共 {axis.loop_count} 轮"))
                self.axis_overview_note.configure(
                    text=f"自定义轴 · 首轮预计 {axis.total_duration:.1f}s · {loop_text}")
                self.axis_usage_note.pack(fill="x", pady=(8, 0))
            for index, step in enumerate(axis.steps, 1):
                char = self.roster.get(step.char_id)
                self._axis_rows.append({
                    "values": (
                        f"{index:02d}", char.display if char else step.char_id,
                        step.label or step.op, step.key, f"{step.duration:g}s",
                        step.condition or "—", step.confidence),
                    "sort": {
                        "step": index, "char": char.display if char else step.char_id,
                        "action": step.label or step.op, "key": step.key,
                        "duration": float(step.duration), "condition": step.condition or "",
                        "confidence": {"high": 3, "medium": 2, "low": 1}.get(
                            step.confidence, 0),
                    },
                    "meta": {
                        "id": step.id, "char_id": step.char_id,
                        "op": step.op, "key": step.key,
                        "duration": step.duration, "delay": step.delay,
                        "repeat": step.repeat, "condition": step.condition,
                        "note": step.note, "confidence": step.confidence,
                        "label": step.label, "slot": step.slot, "timeline": step.timeline,
                    },
                })
        else:
            self.axis_summary_var.set("当前使用自动排轴 · 也可以导入自己的轴")
            if overview is not None:
                overview.configure(text="自动排轴")
                self.axis_usage_note.pack_forget()
                if plan is not None and getattr(plan, "steps", None):
                    self.axis_overview_note.configure(text=f"预计循环 {plan.cycle_time:.1f}s · "
                                                           f"评分 {plan.score:.1f} · 建议先按提示练习")
                else:
                    self.axis_overview_note.configure(text="在阵容页选择角色后，这里会显示完整时间线。")
            if plan is not None and getattr(plan, "steps", None):
                for index, step in enumerate(plan.steps, 1):
                    char = self.roster.get(step.char_id) if step.char_id else None
                    is_switch = (step.kind is not None and
                                 getattr(step.kind, "value", "") == "switch")
                    key = step.switch_key if is_switch else (
                        step.action.key if step.action else "—")
                    action = step.display
                    timeline = getattr(step, "timeline", None)
                    confidence = (
                        getattr(timeline, "confidence", None) or "自动")
                    condition = (
                        getattr(step.action, "until", None)
                        if step.action is not None else None) or "—"
                    self._axis_rows.append({
                        "values": (
                            f"{index:02d}",
                            char.display if char else (step.char_id or "—"),
                            action, key or "—", f"{step.duration:g}s",
                            condition, confidence),
                        "sort": {
                            "step": index,
                            "char": char.display if char else (step.char_id or ""),
                            "action": action, "key": key or "",
                            "duration": float(step.duration or 0.0),
                            "condition": condition,
                            "confidence": {"high": 3, "medium": 2, "low": 1}.get(
                                confidence, 0),
                        },
                        "meta": {
                            "kind": getattr(step.kind, "value", ""),
                            "char_id": step.char_id, "to_char_id": step.to_char_id,
                            "switch_key": step.switch_key, "action": action,
                            "key": key, "duration": step.duration,
                            "op": (step.action.op if step.action is not None
                                   else getattr(step.kind, "value", "")),
                            "delay": 0.0, "repeat": 1,
                            "note": step.note, "confidence": confidence, "timeline": timeline,
                        },
                    })
        self._apply_axis_view()

    def _sort_axis_by(self, column: str) -> None:
        if column == self._axis_sort_column:
            self._axis_sort_reverse = not self._axis_sort_reverse
        else:
            self._axis_sort_column = column
            self._axis_sort_reverse = False
        self._apply_axis_view()

    def _apply_axis_view(self) -> None:
        tree = getattr(self, "axis_tree", None)
        if tree is None:
            return
        query = getattr(self, "axis_filter_var", None)
        needle = query.get().strip().lower() if query is not None else ""
        rows = list(getattr(self, "_axis_rows", []))
        if needle:
            rows = [
                row for row in rows
                if needle in " ".join(str(v) for v in row["values"]).lower()
                or needle in str(row["meta"].get("note", "")).lower()
            ]
        column = getattr(self, "_axis_sort_column", "step")
        reverse = bool(getattr(self, "_axis_sort_reverse", False))
        for name, heading in self._axis_headings.items():
            direction = (" ↓" if reverse else " ↑") if name == column else ""
            tree.heading(name, text=heading + direction)
        rows.sort(
            key=lambda row: row["sort"].get(
                column, "" if column in ("char", "action", "key", "condition")
                else 0),
            reverse=reverse,
        )
        selected = tree.selection()
        for item in tree.get_children():
            tree.delete(item)
        self._axis_meta = {}
        for index, row in enumerate(rows):
            tags = []
            if index % 2:
                tags.append("alternate")
            if row["meta"].get("kind") == "switch" or row["meta"].get("op") == "switch":
                tags.append("switch")
            item_id = tree.insert("", "end", iid=str(row["sort"]["step"]),
                                  values=row["values"], tags=tags)
            self._axis_meta[item_id] = row["meta"]
        if selected and tree.exists(selected[0]):
            tree.selection_set(selected[0])
            tree.focus(selected[0])
            tree.see(selected[0])
        self._on_axis_select()
        total = len(getattr(self, "_axis_rows", []))
        if hasattr(self, "axis_count_var"):
            if needle:
                self.axis_count_var.set(f"筛选 {len(rows)} / {total} 步")
            else:
                self.axis_count_var.set(f"共 {total} 步")
        empty_hint = getattr(self, "axis_empty_hint", None)
        if empty_hint is not None:
            if rows:
                empty_hint.grid_remove()
            else:
                empty_hint.configure(text=("没有符合筛选条件的步骤。"
                                           if needle else "请在阵容页选择角色，或导入自定义轴。"))
                empty_hint.grid(
                    row=0, column=0, columnspan=2, sticky="nsew", pady=40)

    def _refresh_data_page(self) -> None:
        if not hasattr(self, "data_summary_var"):
            return
        from wwguide.app import DATA
        from wwguide.ui.demo_status import DEMO_SESSIONS_DIR

        rl_dir = DATA / "rl"
        history = sorted((rl_dir / DEMO_SESSIONS_DIR).glob("demo-*.jsonl"), reverse=True)[:20]
        last_output = getattr(self, "_last_demo_output", None)
        candidates = list(dict.fromkeys(path for path in (
            *history, last_output, rl_dir / "human-demo.jsonl",
            rl_dir / "live-recording.jsonl", rl_dir / "human-demo-smoke.jsonl",
        ) if path is not None and path.is_file()))
        if not candidates:
            self.data_summary_var.set("尚未发现录制文件")
            self.recording_preview_var.set("")
            self.training_quality_var.set("录制质量：等待真实示范样本")
            self.training_state_var.set("待采集 · 先录一段真人示范")
            self.training_state_detail_var.set("没有录制样本时，不会生成或启用模型。")
            if hasattr(self, "training_state_badge"):
                self.training_state_badge.configure(
                    fg=theme.ACCENT, bg=theme.ACCENT_DARK)
            self.data_metric.set("0")
            empty_hint = getattr(self, "data_empty_hint", None)
            if empty_hint is not None and not empty_hint.winfo_manager():
                empty_hint.pack(fill="x", pady=(4, 0))
            if getattr(self, "data_preview", None) is not None:
                self.data_preview.pack_forget()
            return
        total = 0
        lines = []
        source_counts: dict[str, int] = {}
        action_counts: dict[str, int] = {}
        invalid_lines = 0
        usable_count = 0
        human_actions = human_waits = 0
        from wwguide.rl.actions import normalize_action
        for path in candidates:
            try:
                raw_lines = [
                    line for line in path.read_text(
                        encoding="utf-8", errors="replace").splitlines()
                    if line.strip()
                ]
            except OSError:
                raw_lines = []
            rows = len(raw_lines)
            for raw in raw_lines:
                try:
                    import json
                    item = json.loads(raw)
                    if not isinstance(item, dict):
                        invalid_lines += 1
                        continue
                    metadata = item.get("metadata") or {}
                    if not isinstance(metadata, dict):
                        invalid_lines += 1
                        continue
                    source = str(metadata.get("source") or "unknown")
                    action = str(item.get("action") or "unknown")
                except (TypeError, ValueError, json.JSONDecodeError):
                    invalid_lines += 1
                    continue
                observation = item.get("observation")
                if (not isinstance(observation, list)
                        or len(observation) != 21):
                    invalid_lines += 1
                    continue
                try:
                    if not all(math.isfinite(float(value))
                               for value in observation):
                        invalid_lines += 1
                        continue
                    reward = float(item.get("reward", 0.0))
                    if not math.isfinite(reward):
                        invalid_lines += 1
                        continue
                except (TypeError, ValueError):
                    invalid_lines += 1
                    continue
                normalized = normalize_action(action)
                if normalized is None:
                    invalid_lines += 1
                    continue
                source_counts[source] = source_counts.get(source, 0) + 1
                action_counts[normalized] = action_counts.get(normalized, 0) + 1
                usable_count += 1
                if path.name.lower() != "human-demo-smoke.jsonl" and source.strip().lower() == "human":
                    human_actions += normalized != "wait"
                    human_waits += normalized == "wait"
            total += rows
            lines.append(f"{path.name:<28} {rows:>6} 条")
        self.data_summary_var.set(f"最近 {len(candidates)} 个文件 · {total} 条记录")
        self.recording_preview_var.set("\n".join(lines))
        if source_counts or action_counts:
            sources = " / ".join(
                f"{name} {count}" for name, count in sorted(source_counts.items()))
            actions = "、".join(
                f"{name} {count}" for name, count in sorted(
                    action_counts.items(), key=lambda pair: (-pair[1], pair[0]))[:5])
            quality = f"来源：{sources} · 动作：{actions or '无'}"
            if invalid_lines:
                quality += f" · 损坏行 {invalid_lines}"
            self.training_quality_var.set(quality)
        else:
            quality = "录制质量：文件中没有可用样本"
            if invalid_lines:
                quality += f" · 损坏行 {invalid_lines}"
            self.training_quality_var.set(quality)
        self.data_metric.set(str(total))
        usable = usable_count
        if usable == 0:
            state, state_color, state_bg = (
                "无有效样本 · 检查录制文件", theme.RED, theme.DANGER_BG)
            detail = "文件存在，但没有能解析的样本；损坏行不会进入训练。"
        elif human_actions == 0:
            state, state_color, state_bg = (
                "只有等待 · 未录到真人动作" if human_waits else "尚无有效真人动作",
                theme.ORANGE, theme.WARNING_BG)
            detail = (f"有 {human_waits} 条真人等待记录，但不能当作动作示范；请在录制就绪后重录。"
                      if human_waits else "普通采集或合成结果不算真人示范，请录一段本人动作。")
        elif human_actions < 30:
            state, state_color, state_bg = (
                "样本偏少 · 先录几场真人示范", theme.ORANGE, theme.WARNING_BG)
            detail = f"目前 {human_actions} 条真人动作（不含等待）；训练前核对动作覆盖。"
        else:
            state, state_color, state_bg = (
                "可继续 · 先检查分布和留出", theme.GREEN, theme.SUCCESS_BG)
            detail = f"目前 {human_actions} 条真人动作（不含等待）；训练仍需按整段录制留出。"
        if invalid_lines:
            detail += f" 已发现 {invalid_lines} 条损坏记录。"
        self.training_state_var.set(state)
        self.training_state_detail_var.set(detail)
        if hasattr(self, "training_state_badge"):
            self.training_state_badge.configure(fg=state_color, bg=state_bg)
        empty_hint = getattr(self, "data_empty_hint", None)
        if empty_hint is not None and empty_hint.winfo_manager():
            empty_hint.pack_forget()
        if getattr(self, "data_preview", None) is not None and not self.data_preview.winfo_manager():
            self.data_preview.pack(fill="x", pady=(5, 0))

    def _run_selftest(self) -> None:
        import subprocess
        try:
            exe = sys.executable
            if getattr(sys, "frozen", False):
                subprocess.Popen([exe, "--selftest"], cwd=str(ROOT))
            else:
                subprocess.Popen([exe, "-m", "wwguide.app", "--selftest"], cwd=str(ROOT))
            self.set_message("已在新窗口启动环境自检。", error=False)
        except Exception as exc:
            self.set_message(f"自检启动失败：{exc}", error=True)

    def _open_data_dir(self) -> None:
        from wwguide.app import DATA
        try:
            import os
            os.startfile(str(DATA))  # type: ignore[attr-defined]
        except Exception as exc:
            self.set_message(f"无法打开数据目录：{exc}", error=True)

    def _on_mode_change(self) -> None:
        state = "readonly" if self.mode_var.get() == "manual" else "disabled"
        for combo in getattr(self, "combos", []):
            combo.configure(state=state)
        self._refresh_overview()

    def _on_auto_toggle(self) -> None:
        enabled = self.auto_var.get()
        if enabled:
            if getattr(self, "demo_var", None) is not None and self.demo_var.get():
                self.demo_var.set(False)
                self.set_message(
                    "真人示范与自动打出不能同时录制；已暂停真人示范。", error=False)
            if getattr(self, "record_var", None) is not None and self.record_var.get():
                self.record_var.set(False)
                self.set_message(
                    "实时策略与录制不能同时开启，避免把模型动作写成训练标签。",
                    error=False)
            if getattr(self, "rl_demo_check", None) is not None:
                self.rl_demo_check.configure(state="disabled")
            self.key_row.pack(fill="x", pady=(12, 0))
            self.risk_frame.pack(fill="x", pady=(12, 0))
            self.start_button.configure(text="开始自动打出", bg=theme.ORANGE,
                                        activebackground="#ffd09d",
                                        fg=theme.ACCENT_TEXT, activeforeground=theme.ACCENT_TEXT)
            self.top_status.configure(text="自动打出", fg=theme.ORANGE,
                                      bg=theme.WARNING_BG)
        else:
            if getattr(self, "rl_demo_check", None) is not None:
                self.rl_demo_check.configure(state="normal")
            if self._capturing:
                self._end_capture()
            if not self.key_row.winfo_manager():
                self.key_row.pack(fill="x", pady=(12, 0))
            self.risk_frame.pack_forget()
            self.start_button.configure(text="开始提示", bg=theme.ACCENT,
                                        activebackground=ACCENT_ACTIVE,
                                        fg=theme.ACCENT_TEXT,
                                        activeforeground=theme.ACCENT_TEXT)
            self.top_status.configure(text="提示模式", fg=theme.GREEN,
                                      bg=theme.SUCCESS_BG)
        self._refresh_start_source()
        try:
            self.root.update_idletasks()
        except tk.TclError:
            pass

    def _on_rl_confidence_change(self) -> None:
        try:
            value = float(self.rl_confidence_var.get())
        except (TypeError, ValueError):
            self.rl_confidence_var.set(
                f"{getattr(self, 'rl_min_confidence', 0.65):.2f}")
            self.set_message("最低置信度必须是 0 到 1 之间的数字", error=True)
            return
        if not math.isfinite(value) or not 0.0 <= value <= 1.0:
            self.rl_confidence_var.set(
                f"{getattr(self, 'rl_min_confidence', 0.65):.2f}")
            self.set_message("最低置信度必须在 0 到 1 之间", error=True)
            return
        self.rl_min_confidence = round(value, 3)
        self.rl_confidence_var.set(f"{self.rl_min_confidence:.2f}")
        self.set_message(
            f"实时策略最低置信度已设为 {self.rl_min_confidence:.2f}", error=False)

    def _start_capture(self) -> None:
        if getattr(self, "_palette", None) is not None:
            self._palette.close()
        self.root.unbind_all("<KeyPress>")
        self._capturing = True
        self.capture_button.configure(text="请按新键…")
        self.root.bind_all("<KeyPress>", self._on_capture_key)
        self.root.focus_force()

    def _on_capture_key(self, event):
        if not self._capturing:
            return
        if event.keysym == "Escape":
            self._end_capture()
            return "break"
        name = key_from_vk(int(event.keycode))
        if name is None:
            self.set_message(
                "不支持这个按键，换一个（支持 F1~F12、字母、数字和常见符号/编辑键）",
                error=True)
            return "break"
        self.toggle_key = name
        self.key_var.set(name)
        self._end_capture()
        if not save_toggle_key(SETTINGS_PATH, name):
            self.set_message(f"切换键 {name} 仅本次生效，无法保存设置，请检查写入权限。", error=True)
            return "break"
        self.set_message(f"开始/暂停自动打出按键已设为 {name}", error=False)
        return "break"

    def _end_capture(self) -> None:
        self._capturing = False
        try:
            self.capture_button.configure(text="录制按键")
            self.root.unbind_all("<KeyPress>")
        except tk.TclError:
            pass

    def _center(self) -> None:
        try:
            self.root.update_idletasks()
            w = max(1080, min(1340, self.root.winfo_screenwidth() - 80))
            h = max(720, min(880, self.root.winfo_screenheight() - 100))
            x = max(10, (self.root.winfo_screenwidth() - w) // 2)
            y = max(10, (self.root.winfo_screenheight() - h - 48) // 2)
            self.root.geometry(f"{w}x{h}+{x}+{y}")
        except tk.TclError:
            pass

    # ---- 操作 ----

    def set_message(self, text: str, error: bool = False) -> None:
        self.message_var.set(text)
        if hasattr(self, "message_label"):
            self.message_label.configure(fg=theme.WARN if error else theme.MUTED)
        if hasattr(self, "status_var"):
            self.status_var.set(text or "就绪 · 提示模式不会发送任何输入")
        if hasattr(self, "top_status") and not self.auto_var.get():
            self.top_status.configure(text="需要处理" if error else "提示模式",
                                      fg=theme.RED if error else theme.GREEN,
                                      bg=theme.DANGER_BG if error else theme.SUCCESS_BG)
        if error and hasattr(self, "top_status"):
            self._pulse_status_badge()
        if text and getattr(self, "_toast", None) is not None:
            try:
                self._toast.show(text, error=error)
            except tk.TclError:
                pass

    def _pulse_status_badge(self) -> None:
        """Short, bounded attention pulse for errors; no infinite animation."""
        if getattr(self, "_status_animation_after_id", None) is not None:
            try:
                self.root.after_cancel(self._status_animation_after_id)
            except tk.TclError:
                pass
            self._status_animation_after_id = None
        self._status_animation_generation += 1
        generation = self._status_animation_generation
        began = time.monotonic()

        def animate() -> None:
            if generation != self._status_animation_generation:
                return
            try:
                t = min(1.0, (time.monotonic() - began) / 0.36)
                if t >= 1.0:
                    self.top_status.configure(bg=theme.DANGER_BG)
                    self._status_animation_after_id = None
                    return
                # Two soft breaths are enough to notice without distracting.
                strength = abs(math.sin(t * math.pi * 2))
                bg = "#623345" if strength > 0.5 else theme.DANGER_BG
                self.top_status.configure(bg=bg)
                self._status_animation_after_id = self.root.after(40, animate)
            except tk.TclError:
                self._status_animation_after_id = None

        self._status_animation_after_id = self.root.after(1, animate)

    def selected_team(self) -> list[str] | None:
        """自动识别返回 None；手动阵容返回 id 列表；不合法抛 ValueError。"""
        if self.mode_var.get() != "manual":
            return None
        return parse_choices([var.get() for var in self.team_vars], self.roster)

    def _selected_team_slots(self) -> list[int] | None:
        """手选有空槽时传递实际位置，连续的头像位沿用默认排列。"""
        slots = [slot for slot, var in enumerate(getattr(self, "team_vars", ()))
                 if var.get() not in ("", EMPTY_CHOICE)]
        return slots if slots != list(range(len(slots))) else None

    def _start_human_demo(self) -> None:
        self.start_session(record_demo=True)

    def start_session(self, *, record_demo: bool = False) -> None:
        if self.session is not None:
            return
        if record_demo and (self.auto_var.get() or not self.demo_var.get()):
            self.set_message("请先关闭自动打出，并勾选准备真人操作示范。未开始录制。", error=True)
            return
        self._cancel_auto_start()
        auto_start = self._auto_start
        self._auto_start = False
        try:
            axis = getattr(self, "axis", None)
            if axis is None and getattr(self, "axis_file", None):
                raise ValueError("未能加载指定的轴，请重新导入、选择单条轴或清除自定义轴。")
            team_ids = list(axis.team) if axis is not None else self.selected_team()
            team_slots = (MainWindow._selected_team_slots(self)
                          if axis is None and team_ids is not None else None)
            monitor_text = self.monitor_var.get().strip()
            try:
                monitor = int(monitor_text)
            except ValueError:
                raise ValueError(f"显示器编号要填整数：{monitor_text}") from None
            if monitor < 1:
                raise ValueError("显示器编号从 1 开始")
            region = parse_region(self.region_var.get().strip() or None)
            session_axis_file = None
            if axis is not None:
                from wwguide.app import DATA
                from wwguide.custom_axis import save_axis_snapshot, validate_playable_axis
                checked = validate_playable_axis(axis, self.roster)
                session_axis_file = str(save_axis_snapshot(checked, DATA / "user" / "axis-snapshots"))
            elif team_ids is not None:
                plan = (plan_team(team_ids, self.roster, team_slots) if team_slots is not None
                        else plan_team(team_ids, self.roster))
                if not plan.steps:
                    raise ValueError("排不了轴：" + "；".join(plan.warnings))
        except (ValueError, OSError, SystemExit) as exc:
            self.set_message(str(exc), error=True)
            return

        if self.auto_var.get() and not is_admin():
            # 游戏若以管理员权限运行，普通权限进程发按键会被 Windows 拦截
            record_path = (
                self._rl_record_path()
                if callable(getattr(self, "_rl_record_path", None))
                else None
            )
            if relaunch_as_admin(elevated_args(
                    team_ids, monitor, region, self.frame_path,
                    _perf_enabled(self),
                    rl_record=record_path,
                    rl_demo=None,
                    rl_model=getattr(self, "rl_model", None),
                    rl_min_confidence=getattr(self, "rl_min_confidence", 0.65),
                    axis_file=session_axis_file,
                    trial_seconds=getattr(self, "trial_seconds", None),
                    team_slots=team_slots)):
                self.quit_app()
                return
            self.set_message(
                "自动打出需要管理员权限：UAC 已取消或提权失败。"
                "请重试，或取消勾选「自动打出」用只提示模式。", error=True)
            return

        try:
            record_path = (
                self._rl_record_path()
                if callable(getattr(self, "_rl_record_path", None))
                else None
            )
            # A checked switch or explicit --rl-demo path prepares settings.
            # Only the separate Start Human Demonstration action can reserve
            # a destination and pass it into this otherwise normal session.
            demo_path = self._rl_demo_path() if record_demo else None
            if record_demo and not demo_path:
                raise ValueError("真人示范未开始：没有可用的新录制路径。")
            self.session = App(team_ids, frame_path=self.frame_path, monitor=monitor,
                               region=region, root=self.root,
                               on_stop=self._on_session_stop,
                               auto_input=self.auto_var.get(),
                               toggle_key=self.toggle_key,
                               auto_start=auto_start,
                               perf=_perf_enabled(self),
                               rl_record=record_path,
                               rl_demo=demo_path,
                               rl_model=getattr(self, "rl_model", None),
                               rl_min_confidence=getattr(
                                   self, "rl_min_confidence", 0.65),
                               axis_file=session_axis_file,
                               trial_seconds=getattr(self, "trial_seconds", None),
                               team_slots=team_slots)
        except SystemExit as exc:
            self.session = None
            self.set_message(str(exc), error=True)
            return
        except Exception as exc:
            self.session = None
            self.set_message(f"启动失败：{type(exc).__name__}: {exc}", error=True)
            return
        self.set_message("")
        if demo_path is not None:
            self._begin_demo_status(Path(demo_path))
        elif (getattr(self, "demo_var", None) is not None and self.demo_var.get()
              and not self.auto_var.get()):
            if hasattr(self, "demo_session_var"):
                self.demo_session_var.set("本次只提示 · 未录制真人示范")
                self.demo_session_detail_var.set("退出后可回训练数据点「开始真人示范」。")
                from wwguide.ui.demo_status import format_demo_diagnostics
                self._demo_diagnostics_text = format_demo_diagnostics(phase="prompt_only")
            hint = getattr(getattr(self.session, "overlay", None), "set_demo_status", None)
            if callable(hint):
                hint("本次只提示 · 未录制真人示范")
        self.root.withdraw()
        if (getattr(self.session, "rl_policy", None) is not None
                and not getattr(self.session, "auto_input_enabled", False)):
            self.set_message("实时策略已加载，但不会在后台静默发键。", error=False)
        if self.session.auto_input_enabled:
            # 主窗口隐藏后把前台还给游戏，自动打出只往游戏窗口发按键
            self._cancel_focus_game()
            session = self.session
            self._focus_after_id = self.root.after(
                120, lambda: self._focus_session(session))

    def _rl_record_path(self) -> str | None:
        if not getattr(self, "record_var", None) or not self.record_var.get():
            return None
        configured = getattr(self, "rl_record", None)
        if configured:
            return str(configured)
        from wwguide.app import DATA
        return str(DATA / "rl" / "live-recording.jsonl")

    def _rl_demo_path(self) -> str | None:
        if (not getattr(self, "demo_var", None) or not self.demo_var.get()
                or self.auto_var.get()):
            return None
        if getattr(self, "_demo_recorder", None) is not None and self._demo_recorder.running:
            raise ValueError("上次真人示范尚未停止，请先等它收尾。")
        if (getattr(self, "rl_model", None) or getattr(self, "frame_path", None)
                or (getattr(self, "record_var", None) is not None and self.record_var.get())):
            raise ValueError("真人示范需要只提示模式与实时游戏画面；不要同时加载模型或勾选普通采集。")
        from wwguide.app import DATA
        from wwguide.ui.demo_status import reserve_demo_file

        configured = getattr(self, "rl_demo", None)
        explicit = Path(configured) if configured and configured != getattr(
            self, "_used_demo_target", None) else None
        target = reserve_demo_file(DATA / "rl", explicit)
        if explicit is not None:
            self._used_demo_target = configured
        return str(target)

    def _refresh_demo_preparation(self, *_args) -> None:
        enabled = self.demo_var.get() and not self.auto_var.get()
        widget = getattr(self, "demo_start_button", None)
        if widget is not None:
            widget.configure(state="normal" if enabled else "disabled")
        if getattr(self, "_demo_recorder", None) is not None:
            return
        self.demo_session_var.set(
            "准备真人示范 · 尚未开始录制" if enabled else "真人示范未启用")
        self.demo_session_detail_var.set(
            "只有点「开始真人示范」才录；普通「开始提示」不录。"
            if enabled else "关闭自动打出并勾选准备，再单独开始录制。")
        from wwguide.ui.demo_status import format_demo_diagnostics
        self._demo_diagnostics_text = format_demo_diagnostics(phase="prepared" if enabled else "idle")

    def _copy_demo_diagnostics(self) -> None:
        from wwguide.ui.demo_status import format_demo_diagnostics

        text = getattr(self, "_demo_diagnostics_text", None) or format_demo_diagnostics()
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(text)
        except tk.TclError:
            self.set_message("剪贴板暂不可用，诊断未复制。请稍后重试。", error=True)
            return
        self.set_message("脱敏诊断已复制，未发送。", error=False)

    def _cancel_demo_poll(self) -> None:
        after_id = getattr(self, "_demo_poll_after_id", None)
        if after_id is not None:
            try:
                self.root.after_cancel(after_id)
            except (AttributeError, tk.TclError):
                pass
            self._demo_poll_after_id = None

    def _begin_demo_status(self, path: Path) -> None:
        self._cancel_demo_poll()
        self._demo_output = path
        self._demo_recorder = getattr(self.session, "_rl_demo", None)
        self._demo_stopping = False
        self._demo_seen_ready = False
        self._demo_last_readiness = None
        self._poll_demo_status()

    def _poll_demo_status(self):
        from wwguide.ui.demo_status import (
            demo_diagnostic_counters, describe_demo, format_demo_diagnostics,
            known_demo_readiness,
        )

        self._demo_poll_after_id = None
        recorder = getattr(self, "_demo_recorder", None)
        running = bool(recorder is not None and recorder.running)
        diagnostics = getattr(recorder, "diagnostics", None)
        try:
            raw = diagnostics() if callable(diagnostics) else None
        except Exception:
            raw = None
        if isinstance(raw, dict) and raw.get("readiness") == "ready" and not self._demo_stopping:
            # A reliable HUD alone can appear before App has finished
            # recognizing all occupied slots. Do not claim readiness then.
            if getattr(self.session, "plan", None) is None:
                raw = {**raw, "readiness": "awaiting_team"}
        if not isinstance(raw, dict):
            raw = None
        if raw is not None and not self._demo_stopping and running:
            readiness = known_demo_readiness(raw.get("readiness"))
            self._demo_last_readiness = readiness
            if readiness == "ready":
                self._demo_seen_ready = True
        if self._demo_stopping:
            phase = "stopping" if running else "stopped"
        else:
            phase = "running" if running else "not_running"
        self._demo_diagnostics_text = format_demo_diagnostics(
            raw, phase=phase, seen_ready=self._demo_seen_ready,
            last_readiness=self._demo_last_readiness,
        )
        view = describe_demo(raw, running=running, stopping=self._demo_stopping)
        self.demo_session_var.set(view.headline)
        path = self._demo_output
        counters = (f" {demo_diagnostic_counters(raw)}。"
                    if phase == "stopped" and raw is not None else "")
        self.demo_session_detail_var.set(
            view.detail + counters + (f" 文件：{path.name}" if path else ""))
        if not self._demo_stopping:
            reveal = getattr(getattr(self.session, "overlay", None), "set_demo_status", None)
            if callable(reveal):
                reveal(view.headline, attention=view.attention)
        if running and not self._demo_quitting:
            self._demo_poll_after_id = self.root.after(500, self._poll_demo_status)
        elif self._demo_stopping:
            self._last_demo_output = path
            self._demo_output = None
            self._demo_recorder = None
            if self.session is None:
                self.set_message(view.headline, error=view.attention)
        return view

    def _finish_demo_status(self):
        self._cancel_demo_poll()
        self._demo_stopping = True
        return self._poll_demo_status()

    def _apply_axis_to_ui(self, axis, path: str) -> None:
        self.axis = axis
        self.axis_file = path
        imported = getattr(self, "_imported_axes", None)
        if not imported or not any(item is axis for item in imported):
            self._imported_axes = [axis]
            self._axis_bundle_source = None
            self._axis_draft_paths = {}
        elif len(imported) > 1 and not getattr(self, "_axis_bundle_source", None):
            self._axis_bundle_source = path
        text = f"{axis.name} · {len(axis.steps)} 步 · {axis.total_duration:.1f}s"
        self.axis_name_var.set(text)
        if hasattr(self, "axis_summary_var"):
            self.axis_summary_var.set(text)
        self._refresh_overview()
        self._sync_axis_batch_button()

    def _sync_axis_batch_button(self) -> None:
        axes = getattr(self, "_imported_axes", []) or []
        index = next((i for i, member in enumerate(axes) if member is self.axis), None)
        batched = len(axes) > 1
        can_switch = batched and index is not None
        for name, options in (
            ("axis_batch_button", {"state": "normal" if batched else "disabled"}),
            ("axis_collection_button", {
                "state": "normal" if can_switch else "disabled",
                "text": f"切换合集 · {index + 1}/{len(axes)}" if can_switch else "切换合集",
            }),
        ):
            widget = getattr(self, name, None)
            if widget is not None:
                try:
                    widget.configure(**options)
                except tk.TclError:
                    pass

    def _set_axis_collection(self, axes, path: str, selected) -> None:
        self._imported_axes = list(axes)
        self._axis_bundle_source = path if len(axes) > 1 else None
        self._axis_draft_paths = {}
        self._apply_axis_to_ui(selected, path)

    def _switch_axis_member(self) -> None:
        axes = getattr(self, "_imported_axes", []) or []
        source = getattr(self, "_axis_bundle_source", None)
        current = self.axis
        index = next((i for i, member in enumerate(axes) if member is current), None)
        if len(axes) < 2 or index is None or not source or self.session is not None:
            return
        selected = self._choose_collection_member(axes, index)
        if (selected is None or selected == index or not 0 <= selected < len(axes)
                or getattr(self, "_imported_axes", None) is not axes or self.axis is not current
                or self.session is not None):
            return
        member = axes[selected]
        # Never reload the source on switch. The selected in-memory member
        # is also the one start_session validates and snapshots for playback.
        path = self._axis_draft_paths.get(id(member), source)
        self._apply_axis_to_ui(member, path)
        self.set_message(f"已切换合集 · {selected + 1}/{len(axes)}：{member.name}")

    def _choose_collection_member(self, axes, current: int) -> int | None:
        dialog = tk.Toplevel(self.root, name="axis_member_dialog")
        dialog.title("切换合集成员")
        dialog.transient(self.root)
        dialog.minsize(480, 270)
        frame = tk.Frame(dialog, bg=theme.PANEL, padx=16, pady=13)
        frame.pack(fill="both", expand=True)
        label(frame, f"当前 {current + 1}/{len(axes)} · 选择另一条轴",
              size=10, weight="bold", bg=theme.PANEL).pack(anchor="w", pady=(0, 8))
        actions = tk.Frame(frame, bg=theme.PANEL)
        actions.pack(side="bottom", fill="x", pady=(9, 0))
        scroll = ttk.Scrollbar(frame, orient="vertical")
        scroll.pack(side="right", fill="y")
        members = tk.Listbox(
            frame, name="members", width=58, height=min(12, len(axes) + 2),
            font=theme.font(9), bg=theme.FIELD, fg=theme.FG_SOFT,
            selectbackground=theme.ACCENT, selectforeground=theme.ACCENT_TEXT,
            exportselection=False, yscrollcommand=scroll.set,
        )
        scroll.configure(command=members.yview)
        members.pack(side="left", fill="both", expand=True)
        for i, axis in enumerate(axes, 1):
            team = " / ".join(self.roster.display_name(cid) for cid in axis.team)
            draft = " · 已编辑" if id(axis) in self._axis_draft_paths else ""
            members.insert("end", f"{i}. {axis.name} · {team} · {len(axis.steps)} 步{draft}")
        members.selection_set(current)
        members.activate(current)
        members.see(current)
        selected = None

        def accept() -> None:
            nonlocal selected
            row = members.curselection()
            if row:
                selected = int(row[0])
                dialog.destroy()

        button(actions, "切换到所选", accept, kind="primary", padx=10, pady=4).pack(side="right")
        button(actions, "取消", dialog.destroy, kind="secondary", padx=10, pady=4).pack(
            side="right", padx=(0, 7))
        dialog.bind("<Return>", lambda _event: (accept(), "break")[1])
        dialog.bind("<Escape>", lambda _event: (dialog.destroy(), "break")[1])
        members.bind("<Double-Button-1>", lambda _event: (accept(), "break")[1])
        dialog.grab_set()
        members.focus_set()
        dialog.wait_window()
        return selected

    def _save_edited_axis(self, axis) -> None:
        from wwguide.custom_axis import save_axis_file, validate_axis

        axis = validate_axis(axis, self.roster)
        path = getattr(self, "axis_file", None)
        previous = getattr(self, "axis", None)
        draft_paths = getattr(self, "_axis_draft_paths", {})
        owner_path = draft_paths.get(id(previous)) if previous is not None else None
        writable = False
        if path and owner_path == str(path) and previous is not None:
            # Do not replace imported sources or a draft changed on disk since
            # our last save. Only a still-current, editor-owned draft is writable.
            try:
                writable = Path(path).read_bytes() == previous.to_json().encode("utf-8")
            except OSError:
                pass
        if writable:
            save_axis_file(axis, path)
        else:
            from wwguide.app import DATA
            # A fresh draft/import must never replace an unrelated saved edit.
            # Let the writer reserve each filename atomically, including races.
            from itertools import count
            for number in count(1):
                filename = "edited-axis.json" if number == 1 else f"edited-axis-{number}.json"
                candidate = DATA / "user" / filename
                # Avoid a temporary file and fsync for each known collision.
                # overwrite=False below still handles simultaneous reservations.
                if candidate.exists():
                    continue
                try:
                    save_axis_file(axis, candidate, overwrite=False)
                except FileExistsError:
                    continue
                path = candidate
                break
        # Keep the other members available for batch export. Identity is
        # deliberate: separate members can have identical names and contents.
        if previous is not None:
            self._imported_axes = [
                axis if member is previous else member
                for member in getattr(self, "_imported_axes", [])
            ]
        self._apply_axis_to_ui(axis, str(path))
        draft_paths = self._axis_draft_paths
        if previous is not None:
            draft_paths.pop(id(previous), None)
        draft_paths[id(axis)] = str(path)
        self._refresh_axis_page()
        self.set_message(
            f"已保存自定义轴：{axis.name}，{len(axis.steps)} 步。"
            + ("" if writable else f"新草稿：{path}"))

    def _open_axis_editor(self) -> None:
        from wwguide.ui.axis_editor import open_axis_editor

        open_axis_editor(self)

    def _import_axis(self) -> None:
        from tkinter import filedialog, messagebox
        from wwguide.custom_axis import load_axes_file

        path = filedialog.askopenfilename(
            title="导入自定义轴",
            filetypes=(
                ("自定义轴 / 社区排轴备份", "*.json *.backup *.txt *.axis *.csv"),
                ("所有文件", "*.*"),
            ))
        if not path:
            return
        try:
            axes, warnings = load_axes_file(path, self.roster, for_editing=True)
        except Exception as exc:
            messagebox.showerror("导入自定义轴失败", str(exc))
            self.set_message(f"自定义轴导入失败：{exc}", error=True)
            return
        if not axes:
            detail = "；".join(warnings) if warnings else "文件里没有可导入的轴。"
            messagebox.showwarning("没有可导入的轴", detail)
            self.set_message(f"自定义轴导入失败：{detail}", error=True)
            return
        axis = axes[0]
        if len(axes) > 1:
            axis = self._choose_imported_axis(axes)
            if axis is None:
                return
        self._set_axis_collection(axes, path, axis)
        status = f"已导入 {axis.name}（{len(axis.steps)} 步，预计 {axis.total_duration:.1f} 秒）"
        if len(axes) > 1:
            status += f"；另有 {len(axes) - 1} 条轴，可在「切换合集」中选择"
        if axis.warnings:
            status += "；" + "；".join(axis.warnings[:2])
        if warnings:
            # The parser can recover valid axes and skip broken members. Do not
            # let the active axis's own timing warnings hide that partial import.
            status += f"；部分内容已跳过（{len(warnings)} 条导入提示）"
            detail = "\n".join(warnings[:8])
            if len(warnings) > 8:
                detail += f"\n另有 {len(warnings) - 8} 条提示。"
            messagebox.showwarning("部分内容未导入", detail, parent=self.root)
        self.set_message(status, error=False)

    def _choose_imported_axis(self, axes):
        """Choose one axis from a multi-axis bundle without loading it all."""
        from tkinter import messagebox, simpledialog

        options = [
            f"{index + 1}. {axis.name}（{len(axis.steps)} 步）"
            for index, axis in enumerate(axes)
        ]
        if len(options) <= 12:
            answer = simpledialog.askstring(
                "选择要导入的轴",
                "这个文件包含多条轴，输入编号：\n\n" + "\n".join(options),
                parent=self.root,
            )
            if answer is None:
                return None
            try:
                selected = int(answer.strip())
            except ValueError:
                messagebox.showwarning("编号无效", "请输入列表中的数字编号。")
                return None
            if not 1 <= selected <= len(axes):
                messagebox.showwarning("编号无效", "请输入列表中的数字编号。")
                return None
            return axes[selected - 1]
        dialog = tk.Toplevel(self.root)
        dialog.title("选择要导入的轴")
        dialog.transient(self.root)
        dialog.grab_set()
        frame = tk.Frame(dialog, bg=theme.PANEL, padx=16, pady=14)
        frame.pack(fill="both", expand=True)
        label(frame, f"这个文件包含 {len(axes)} 条轴，选择一条：", size=10,
              weight="bold", bg=theme.PANEL).pack(anchor="w", pady=(0, 8))
        listbox = tk.Listbox(frame, width=58, height=12, font=theme.font(9),
                             bg=theme.FIELD, fg=theme.FG_SOFT,
                             selectbackground=theme.ACCENT,
                             selectforeground=theme.ACCENT_TEXT,
                             relief="flat", highlightthickness=1,
                             highlightbackground=theme.BORDER)
        for option in options:
            listbox.insert("end", option)
        listbox.selection_set(0)
        listbox.pack(fill="both", expand=True)
        selected: dict[str, int | None] = {"index": None}
        def accept() -> None:
            chosen = listbox.curselection()
            selected["index"] = int(chosen[0]) if chosen else 0
            dialog.destroy()
        def cancel() -> None:
            dialog.destroy()
        buttons = tk.Frame(frame, bg=theme.PANEL)
        buttons.pack(fill="x", pady=(10, 0))
        button(buttons, "导入所选", accept, kind="primary",
               padx=12, pady=5).pack(side="right")
        button(buttons, "取消", cancel, kind="secondary",
               padx=12, pady=5).pack(side="right", padx=(0, 6))
        listbox.bind("<Double-Button-1>", lambda _e: accept())
        dialog.wait_window()
        return axes[selected["index"]] if selected["index"] is not None else None

    def _export_axis(self, text_format: bool) -> None:
        from tkinter import filedialog, messagebox
        from wwguide.custom_axis import save_axis_file

        axis = getattr(self, "axis", None)
        if axis is None:
            messagebox.showwarning("还没有自定义轴", "请先在轴编排页导入一条自定义轴。")
            self.set_message("当前是自动排轴；请先导入一条自定义轴再导出。", error=True)
            return
        suffix = ".txt" if text_format else ".json"
        path = filedialog.asksaveasfilename(
            title="导出自定义轴",
            initialfile=axis.name + suffix,
            defaultextension=suffix,
            filetypes=(("文本轴", "*.txt") if text_format else ("JSON", "*.json"),))
        if not path:
            return
        try:
            save_axis_file(axis, path, text_format=text_format)
        except Exception as exc:
            messagebox.showerror("导出自定义轴失败", str(exc))
            self.set_message(f"自定义轴导出失败：{exc}", error=True)
            return
        self.set_message(f"已导出自定义轴：{path}")

    def _export_axis_batch(self) -> None:
        from tkinter import filedialog, messagebox
        from wwguide.custom_axis import save_community_axes

        axes = list(getattr(self, "_imported_axes", []) or [])
        if len(axes) < 2:
            messagebox.showwarning(
                "没有多条轴", "请先导入一个包含多条轴的合集或社区排轴备份。")
            return
        path = filedialog.asksaveasfilename(
            title="导出轴合集", initialfile="鸣潮轴合集.json",
            defaultextension=".json", filetypes=(("JSON 合集", "*.json"),))
        if not path:
            return
        try:
            save_community_axes(axes, path)
        except Exception as exc:
            messagebox.showerror("导出轴合集失败", str(exc))
            self.set_message(f"轴合集导出失败：{exc}", error=True)
            return
        self.set_message(f"已导出轴合集：{path}（{len(axes)} 条轴）")

    def _clear_axis(self) -> None:
        from tkinter import messagebox

        if getattr(self, "axis", None) is None and not getattr(self, "axis_file", None):
            self.set_message("当前已是自动排轴，无需清除。", error=False)
            return
        if not messagebox.askyesno(
                "清除自定义轴",
                "清除后提示和自动打出会回到自动排轴，确定继续吗？"):
            return
        self.axis = None
        self.axis_file = None
        self._imported_axes = []
        self._axis_bundle_source = None
        self._axis_draft_paths = {}
        self._sync_axis_batch_button()
        self.axis_name_var.set("当前使用自动排轴（可选导入自己的轴）")
        if hasattr(self, "axis_summary_var"):
            self.axis_summary_var.set("当前使用自动排轴 · 也可以导入自己的轴")
        self._refresh_overview()
        self.set_message("已清除自定义轴，当前回到自动排轴。")

    def _clear_rl_model(self) -> None:
        if self.session is not None or not self.rl_model:
            return
        self._cancel_auto_start()
        self._auto_start = False
        self.rl_model = None
        self.rl_model_var.set("实时策略：未选择（默认按当前轴）")
        self.model_status_var.set("未选择实时模型 · 默认按当前轴")
        self.live_eval_var.set("尚未评估 · 选择模型后可在一份真人示范上检查")
        self.live_eval_detail_var.set("")
        self.clear_model_button.configure(state="disabled")
        self.auto_var.set(False)
        self._on_auto_toggle()
        self._refresh_demo_preparation()
        self.set_message("已清除模型选择并切回只提示模式，模型文件保留。", error=False)

    def _choose_rl_model(self) -> None:
        from tkinter import filedialog, messagebox

        path = filedialog.askopenfilename(
            title="选择实时策略模型",
            filetypes=(("实时策略模型", "*.npz *.pt *.pth"), ("所有文件", "*.*")))
        if not path:
            return
        from wwguide.rl.numpy_policy import load_numpy_policy
        try:
            model = load_numpy_policy(path)
            summary = (
                f"{model.observation_dim} 维观测 · {model.action_count} 个动作"
            )
            diagnostics = model.training_diagnostics()
        except Exception as exc:
            messagebox.showerror(
                "实时策略模型无效",
                f"这个文件不能用于本地实时策略：\n{exc}")
            return
        self.rl_model = path
        if hasattr(self, "clear_model_button"):
            self.clear_model_button.configure(state="normal")
            self.live_eval_var.set("尚未评估当前模型")
            self.live_eval_detail_var.set("")
        self.rl_model_var.set(f"实时策略：{Path(path).name}")
        self._refresh_start_source()
        if hasattr(self, "model_status_var"):
            message = f"已选择：{Path(path).name} · {summary}"
            if diagnostics.get("available"):
                message += (
                    f"\n验证准确率 {diagnostics['validation_accuracy']:.0%} · "
                    f"macro-F1 {diagnostics['validation_macro_f1']:.2f} · "
                    f"ECE {diagnostics['validation_ece']:.3f} · "
                    f"验证样本 {diagnostics['validation_samples']}")
                weakest = diagnostics.get("weakest_action")
                if weakest:
                    message += (
                        f"\n最弱动作：{weakest['action']} "
                        f"({weakest['accuracy']:.0%})")
                if diagnostics.get("warnings"):
                    message += f"\n注意：{diagnostics['warnings'][0]}"
            else:
                message += f"\n{diagnostics.get('reason', '没有训练摘要')}"
            self.model_status_var.set(message)
        messagebox.showinfo(
            "已选择实时策略模型",
            "请到「设置」页同时开启自动打出。模型只会在你显式开启自动打出后运行。")

    def _choose_live_preflight(self) -> None:
        from tkinter import filedialog
        from wwguide.ui.live_preflight import describe_live_preflight

        if self._video_job_running:
            self.set_message("已有只读检查或训练任务在处理，请稍候。", error=False)
            return
        chosen = filedialog.askopenfilenames(
            title="选择要只读体检的本地 JSONL",
            filetypes=(("录制数据", "*.jsonl"),),
            parent=self.root,
        )
        if not chosen:
            return
        if isinstance(chosen, str):
            chosen = self.root.tk.splitlist(chosen)
        paths = list(dict.fromkeys(Path(path) for path in chosen))
        if not paths:
            return
        if any(not path.is_absolute() or path.suffix.lower() != ".jsonl"
               or path.as_posix().startswith("//") for path in paths):
            self.set_message("请选择本机 JSONL 文件，未读取任何录制。", error=True)
            return

        def job():
            from wwguide.rl.live_data import preview_live_training
            return describe_live_preflight(preview_live_training(paths))

        self._run_video_job(
            "只读样本体检", job, lambda view: view,
            failure_tip="确认选定的 JSONL 仍可读，再尝试体检。没有写入模型。",
            result_vars=(self.recording_check_var, self.recording_check_detail_var),
            result_area="录制概览",
        )

    def _evaluate_rl_model(self) -> None:
        from tkinter import filedialog

        model_path = getattr(self, "rl_model", None)
        if not model_path:
            self.set_message("请先选择实时策略模型，再运行评估。", error=True)
            return
        recording = filedialog.askopenfilename(
            title="选择真人示范或已执行动作录制",
            filetypes=(("录制数据", "*.jsonl"), ("所有文件", "*.*")))
        if not recording:
            return

        threshold = self.rl_min_confidence

        def job():
            from wwguide.rl.evaluation import evaluate_live_policy
            from wwguide.rl.numpy_policy import load_numpy_policy
            from wwguide.rl.features import read_transitions

            model = load_numpy_policy(model_path)
            rows, invalid = read_transitions(recording, strict=False)
            rows = [
                row for row in rows
                if str(row.metadata.get("source", "")).strip().lower()
                not in {"hint", "hint_unverified"}
            ]
            from wwguide.rl.actions import normalize_action
            if rows and not any(normalize_action(row.action) not in (None, "wait") for row in rows):
                raise ValueError("该录制只有等待，不能评估实际动作；请换一份已录到动作的示范。")
            metrics = evaluate_live_policy(model, rows, confidence_threshold=threshold)
            metrics["invalid_lines"] = invalid
            if not metrics.get("samples"):
                raise ValueError("没有可用的已执行动作样本")
            return metrics

        def format_result(metrics):
            if not metrics.get("samples"):
                return "评估未完成：没有可用的已执行动作样本"
            return (
                f"样本 {metrics['samples']} · 准确率 {metrics['accuracy']:.0%} · "
                f"macro-F1 {metrics['macro_f1']:.2f} · "
                f"置信度 {metrics['mean_confidence']:.0%} · "
                f"ECE {metrics['ece']:.3f}"
                + (f" · 已跳过 {metrics['invalid_lines']} 行坏数据" if metrics["invalid_lines"] else "")
            )

        self._run_video_job(
            "评估实时策略", job, format_result,
            result_vars=(self.live_eval_var, self.live_eval_detail_var),
            result_area="实时策略区", extra_controls=(self.choose_model_button, self.clear_model_button))

    def _run_video_job(self, label: str, job, on_done, *, failure_tip: str = "",
                       with_progress: bool = False, result_vars=None,
                       result_area: str = "授权视频区", extra_controls=()) -> None:
        from wwguide.ui.video_training import VideoJobView

        if self._video_job_running:
            self.set_message("已有训练或评估任务在运行，请稍候。", error=False)
            return
        self._video_job_running = True
        self._video_job_generation += 1
        generation = self._video_job_generation
        results: queue.Queue = queue.Queue()
        status_var, detail_var = (result_vars if result_vars is not None
                                  else (self.video_status_var, self.video_detail_var))
        status_var.set(f"{label}：正在处理本地文件…")
        detail_var.set("正在后台处理；可以切换页面，完成后会显示结果和下一步。")
        button_states = []
        for widget in (*self._video_action_buttons, self.live_eval_button,
                       getattr(self, "recording_check_button", None), *extra_controls):
            if widget is None:
                continue
            try:
                button_states.append((widget, widget.cget("state")))
                widget.configure(state="disabled")
            except tk.TclError:
                pass

        def report_progress(phase: str) -> None:
            results.put(("progress", phase))

        def worker() -> None:
            try:
                payload = job(report_progress) if with_progress else job()
                error = None
            except Exception as exc:
                payload = None
                error = str(exc) or type(exc).__name__
            results.put(("result", (payload, error)))

        threading.Thread(target=worker, name="wwguide-video-job",
                         daemon=True).start()

        def poll() -> None:
            self._video_job_after_id = None
            if generation != self._video_job_generation:
                return
            try:
                while True:
                    kind, update = results.get_nowait()
                    if kind == "result":
                        payload, error = update
                        break
                    phase = " ".join(str(update).split())[:80]
                    if phase:
                        status_var.set(f"{label}：{phase}…")
            except queue.Empty:
                self._video_job_after_id = self.root.after(50, poll)
                return
            self._video_job_running = False
            for widget, previous_state in button_states:
                try:
                    widget.configure(state=previous_state)
                except tk.TclError:
                    pass
            if error is not None:
                status_var.set(f"{label}失败：{error}")
                detail_var.set(failure_tip)
                self.set_message(f"{label}失败，详情见{result_area}。", error=True)
            else:
                try:
                    summary = on_done(payload)
                except Exception as exc:
                    status_var.set(f"{label}失败：{exc}")
                    detail_var.set(failure_tip)
                    self.set_message(f"{label}失败，详情见{result_area}。", error=True)
                else:
                    if isinstance(summary, VideoJobView):
                        status_var.set(summary.status)
                        detail_var.set(summary.detail)
                        self.set_message(summary.status, error=summary.error)
                    else:
                        status_var.set(summary)
                        detail_var.set("")
                        self.set_message(f"{label}完成。", error=False)

        self._video_job_after_id = self.root.after(50, poll)

    def _run_video_smoke_sample(self) -> None:
        from wwguide.ui.video_training import describe_video_smoke

        def job(progress):
            from wwguide.rl.video_smoke import run_video_smoke
            return describe_video_smoke(run_video_smoke(progress=progress))

        self._run_video_job(
            "运行合成样例", job, lambda view: view, with_progress=True,
            failure_tip="合成样例不需要录像或正式模型。请根据错误提示修复依赖后重试。")

    @staticmethod
    def _video_picker_default(path: Path | None) -> dict[str, str]:
        if path is None:
            return {}
        return {"initialdir": str(path.parent), "initialfile": path.name}

    def _choose_video_manifest(self) -> None:
        from tkinter import filedialog
        from wwguide.ui.video_training import MANIFEST_HINT, describe_built_index

        path = filedialog.askopenfilename(
            title="选择授权视频清单",
            filetypes=(("视频索引清单", "*.json"), ("所有文件", "*.*")))
        if not path:
            return
        output = Path(path).with_name("wwguide-video-index")

        def job():
            from wwguide.rl.video_dataset import build_video_index
            try:
                result = build_video_index(path, output, diverse_count=30)
            except ValueError as exc:
                # Do not advertise a command-line override for missing permission
                # in the UI's authorized training flow.
                detail = str(exc).split("，或仅使用 --allow-unverified", 1)[0]
                raise ValueError(detail) from exc
            return describe_built_index(result)

        def done(view):
            self._last_video_index = output / "index.json"
            return view

        self._run_video_job(
            "建立视觉索引", job, done,
            failure_tip=MANIFEST_HINT + " 若素材无法解码，请先确认路径可打开、格式可读，修复后重建。")

    def _choose_video_candidates(self) -> None:
        from tkinter import filedialog

        path = filedialog.askopenfilename(
            title="选择视频视觉索引",
            filetypes=(("视频索引", "index.json"), ("JSON", "*.json")))
        if not path:
            return
        output = str(Path(path).parent / "wwguide-candidates")

        def job():
            from wwguide.rl.video_dataset import build_candidate_clips
            return build_candidate_clips(path, output)

        def done(report):
            totals = report.get("totals", {})
            return (
                f"候选片段：{totals.get('candidates', 0)} 段 · "
                f"{totals.get('clips', 0)} 个来源片段 · "
                "已写入 candidates.json / candidates.md"
                "（未裁剪视频；仅供人工复核，不含动作标签）")

        self._run_video_job("切候选片段", job, done)

    def _choose_video_hud(self) -> None:
        from tkinter import filedialog

        path = filedialog.askopenfilename(
            title="选择授权视频清单",
            filetypes=(("视频索引清单", "*.json"), ("所有文件", "*.*")))
        if not path:
            return
        output = str(Path(path).with_name("wwguide-video-hud"))

        def job():
            from wwguide.rl.video_dataset import (
                audit_hud_observations, build_hud_observations,
                build_hud_sequences,
            )
            result = build_hud_observations(
                path, output, sample_fps=4.0, max_frames_per_clip=2000)
            report = audit_hud_observations(output)
            sequences = build_hud_sequences(output)
            return {
                "clips": result.clips,
                "frames": result.frames,
                "readable": result.readable_frames,
                "invalid": result.invalid_frames,
                "output": output,
                "readiness": report.get("readiness", ""),
                "advice": report.get("advice", ""),
                "sequence_frames": sequences.get("frames", 0),
            }

        def done(payload):
            return (
                f"HUD 观测：{payload['readable']} / {payload['frames']} 帧可读 · "
                f"时序特征 {payload.get('sequence_frames', 0)} 帧 · "
                f"结论：{payload.get('advice', '—')}（不含动作标签）")

        self._run_video_job("提取 HUD 观测", job, done)

    def _choose_video_hud_audit(self) -> None:
        from tkinter import filedialog
        from wwguide.ui.video_training import VideoJobView

        path = filedialog.askopenfilename(
            title="选择 HUD 观测文件",
            filetypes=(("HUD 观测", "hud-observations.jsonl"),
                       ("JSONL", "*.jsonl"), ("所有文件", "*.*")))
        if not path:
            return

        def job():
            from wwguide.rl.video_dataset import audit_hud_observations, build_hud_sequences
            return audit_hud_observations(path), build_hud_sequences(path)

        def done(payload):
            report, sequences = payload
            weakest = report.get("weakest_clip") or {}
            weakest_text = (
                f" · 最弱片段 {weakest.get('clip_id')} "
                f"(HUD {weakest.get('hud_visible_ratio', 0):.0%})"
                if weakest else "")
            return VideoJobView(
                f"HUD 数据审计：{report['valid_records']} 条有效 / {report['records']} 条记录 · "
                f"HUD 可见 {report['hud_visible_ratio']:.0%} · "
                f"队伍可靠 {report['team_reliable_ratio']:.0%}{weakest_text}",
                f"时序 {sequences.get('frames', 0)} 帧 · 结论：{report.get('advice', '—')}\n"
                "输出在观测目录：hud-audit.json 与 hud-sequences.npz。不生成按键标签。",
            )

        self._run_video_job(
            "审计 HUD 数据", job, done,
            failure_tip="请先「提取 HUD 观测」，再选择生成的 hud-observations.jsonl。")

    def _train_hud_world_model(self) -> None:
        from tkinter import filedialog

        path = filedialog.askopenfilename(
            title="选择 HUD 时序文件",
            filetypes=(("HUD 时序", "hud-sequences.npz"), ("NPZ", "*.npz"),
                       ("所有文件", "*.*")))
        if not path:
            return
        output = str(Path(path).with_name("hud-world.npz"))

        def job():
            from wwguide.rl.hud_world_model import (
                HudWorldConfig, predict_hud_errors, train_hud_world_model,
            )
            result = train_hud_world_model(path, output, HudWorldConfig())
            errors = predict_hud_errors(path, output)
            return {"result": result, "errors": errors}

        def done(payload):
            result = payload["result"]
            top = payload["errors"]["highest_error_frames"][:1]
            self._hud_review_path = str(
                Path(output).with_name("hud-world-errors.json"))
            top_text = (
                f" · 最需复核 {top[0]['clip_id']} 帧 {top[0]['index']}"
                if top else "")
            from wwguide.ui.video_training import VideoJobView

            held_out = (result.evaluation_scope == "held_out_clips"
                        and result.split_basis == "recording_source")
            scope = (f"录像来源组留出 · {result.validation_sources} 个来源组"
                     if held_out else "仅训练内自测（无独立验证）")
            guidance = ("点「查看复核帧」检查高误差位置；这些不是动作标签或实战验证。"
                        if held_out else "至少补齐两个不同录制来源的 HUD 观测，再提取、审计并训练。")
            warnings = "；".join((result.warnings or [])[:2])
            return VideoJobView(
                f"HUD 状态预测器 · {scope} · MSE {result.validation_mse:.4f} · "
                f"MAE {result.validation_mae:.4f} · 相对保持现状 {result.skill_vs_baseline:+.0%}",
                f"模型：{output}{top_text}\n{warnings}\n{guidance}",
            )

        self._run_video_job(
            "训练状态预测器", job, done,
            failure_tip="请先提取并审计 HUD 观测，再选择生成的 hud-sequences.npz。")

    def _show_hud_review(self) -> None:
        import json
        from tkinter import messagebox

        existing = getattr(self, "_hud_review_dialog", None)
        if existing is not None:
            try:
                if existing.winfo_exists():
                    existing.deiconify()
                    existing.lift()
                    existing.focus_set()
                    return
            except tk.TclError:
                pass
            self._hud_review_dialog = None
        path = getattr(self, "_hud_review_path", "")
        if not path:
            messagebox.showinfo(
                "还没有复核清单",
                "请先训练一次 HUD 状态预测器，系统会生成 hud-review.md。")
            return
        report_path = Path(path)
        if not report_path.exists():
            messagebox.showwarning("复核清单不存在", f"找不到：{report_path}")
            return
        try:
            payload = json.loads(report_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            messagebox.showerror("无法读取复核清单", str(exc))
            return
        if not isinstance(payload, dict):
            messagebox.showerror("无法读取复核清单", "复核报告应为 JSON 对象。")
            return

        def review_rows(key):
            values = payload.get(key)
            if not isinstance(values, list):
                return []
            return [row for row in values[:20] if isinstance(row, dict)]

        def number(value, digits, suffix=""):
            return f"{value:.{digits}f}{suffix}" if isinstance(value, (int, float)) else "—"

        segments = [
            (
                row.get("clip_id", ""), number(row.get("time_start"), 3, "s"),
                number(row.get("time_end"), 3, "s"), row.get("frames", 0),
                number(row.get("peak_mse", 0.0), 6), row.get("frame_ref_start", "") or "—",
            )
            for row in review_rows("high_error_segments")
        ]
        frames = [
            (
                row.get("clip_id", ""), number(row.get("time_seconds"), 3, "s"),
                row.get("index", ""), number(row.get("mse", 0.0), 6),
                row.get("frame_ref", "") or "—",
            )
            for row in review_rows("highest_error_frames")
        ]

        from wwguide.ui.video_training import build_hud_review

        dialog = tk.Toplevel(self.root)
        self._hud_review_dialog = dialog
        dialog.title("按预测误差排序的复核帧")
        dialog.transient(self.root)
        dialog.geometry("860x540")
        dialog.minsize(660, 420)
        dialog.configure(bg=theme.BG)

        def close():
            self._close_hud_review(dialog)

        dialog.protocol("WM_DELETE_WINDOW", close)
        build_hud_review(dialog, report_path, segments, frames, close)


    def _close_hud_review(self, dialog) -> None:
        if getattr(self, "_hud_review_dialog", None) is dialog:
            self._hud_review_dialog = None
        try:
            dialog.destroy()
        except tk.TclError:
            pass

    def _choose_video_index(self) -> None:
        from tempfile import TemporaryDirectory
        from tkinter import filedialog
        from wwguide.ui.video_training import (
            INDEPENDENT_HINT, describe_visual_training, read_visual_index,
        )

        path = filedialog.askopenfilename(
            title="选择训练用 index.json",
            filetypes=(("视频索引", "index.json"), ("JSON", "*.json")),
            **self._video_picker_default(self._last_video_index))
        if not path:
            return
        index_path = Path(path)
        output = filedialog.asksaveasfilename(
            title="保存这次视觉编码器", initialdir=str(index_path.parent),
            initialfile="visual_encoder.npz", defaultextension=".npz",
            filetypes=(("视觉编码器", "*.npz"),))
        if not output:
            return
        target = Path(output)

        def job():
            from wwguide.rl.visual_pretrain import (
                VisualTrainConfig, load_visual_encoder, train_visual_encoder,
            )
            index = read_visual_index(index_path)
            if target.suffix != ".npz":
                raise ValueError("编码器文件名须以 .npz 结尾。")
            if target.resolve() in {index.path.with_name(name).resolve()
                                    for name in ("features.npz", "contrastive_pairs.npz")}:
                raise ValueError("不能覆盖索引特征或对比样本；请选择独立的模型文件名。")
            # Never publish a half-written model. The destination selected by
            # the user only changes after the new model passes its loader.
            with TemporaryDirectory(prefix=".wwguide-encoder-", dir=target.parent) as scratch:
                temporary = Path(scratch) / target.name
                result = train_visual_encoder(index.path.parent, temporary,
                                              VisualTrainConfig())
                model = load_visual_encoder(temporary)
                view = describe_visual_training(result, index, model, target)
                temporary.replace(target)
            return view

        def done(view):
            self._last_video_index = index_path
            self._last_visual_model = target
            return view

        self._run_video_job("训练视觉编码器", job, done, failure_tip=INDEPENDENT_HINT)

    def _choose_video_eval_index(self) -> None:
        from tkinter import filedialog
        from wwguide.ui.video_training import (
            INDEPENDENT_HINT, describe_visual_evaluation, read_visual_index,
        )

        model = filedialog.askopenfilename(
            title="选择视觉编码器",
            filetypes=(("视觉编码器", "*.npz"), ("所有文件", "*.*")),
            **self._video_picker_default(self._last_visual_model))
        if not model:
            return
        index = filedialog.askopenfilename(
            title="选择评估用 index.json",
            filetypes=(("视频索引", "index.json"), ("JSON", "*.json")),
            **self._video_picker_default(self._last_video_index))
        if not index:
            return

        def job():
            from wwguide.rl.visual_pretrain import evaluate_visual_encoder
            bundle = read_visual_index(index)
            return describe_visual_evaluation(evaluate_visual_encoder(model, bundle.path.parent))

        def done(view):
            self._last_video_index = Path(index)
            self._last_visual_model = Path(model)
            return view

        self._run_video_job("评估视觉编码器", job, done, failure_tip=INDEPENDENT_HINT)

    def _load_axis_path(self, path: str) -> None:
        from wwguide.custom_axis import load_axes_file
        axes, warnings = load_axes_file(path, self.roster)
        if not axes:
            raise ValueError("；".join(warnings) or "文件里没有可导入的轴")
        self._set_axis_collection(axes, path, axes[0])

    def _start_from_auto(self) -> None:
        self._auto_start_after_id = None
        if self.session is None:
            self.start_session()

    def _cancel_auto_start(self) -> None:
        after_id = self._auto_start_after_id
        self._auto_start_after_id = None
        if after_id is None:
            return
        try:
            self.root.after_cancel(after_id)
        except (AttributeError, tk.TclError):
            pass

    def _focus_session(self, session: App) -> None:
        self._focus_after_id = None
        if self.session is session:
            session.focus_game()

    def _cancel_focus_game(self) -> None:
        after_id = self._focus_after_id
        self._focus_after_id = None
        if after_id is None:
            return
        try:
            self.root.after_cancel(after_id)
        except (AttributeError, tk.TclError):
            pass

    def _on_session_stop(self) -> None:
        """提示条退出（Esc / 退出按钮）后回到主窗口，而不是把整个程序关掉。"""
        self._cancel_focus_game()
        self._cancel_auto_start()
        self._auto_start = False
        self.session = None
        if getattr(self, "trial_seconds", None) is not None:
            if not getattr(self, "_demo_quitting", False):
                self.quit_app()
            return
        try:
            self.root.deiconify()
            self.root.lift()
            self.root.focus_force()
        except tk.TclError:
            pass
        if hasattr(self, "template_refresh_button") and not self._demo_quitting:
            self._refresh_template_status()
        if getattr(self, "_demo_output", None) is not None:
            view = self._finish_demo_status()
            if self._demo_output is not None:
                self.set_message(view.headline, error=False)
        else:
            if hasattr(self, "demo_session_var"):
                self._refresh_demo_preparation()
            self.set_message("已停止提示。调整设置后可以再次开始。", error=False)

    def quit_app(self) -> None:
        self._demo_quitting = True
        self._cancel_demo_poll()
        cancel_animations(self.root)
        self._video_job_generation += 1
        if self._video_job_after_id is not None:
            try:
                self.root.after_cancel(self._video_job_after_id)
            except tk.TclError:
                pass
            self._video_job_after_id = None
        self._page_animation_generation += 1
        self._status_animation_generation += 1
        for attr in ("_page_animation_after_id", "_status_animation_after_id",
                     "_template_poll_after_id"):
            after_id = getattr(self, attr, None)
            if after_id is not None:
                try:
                    self.root.after_cancel(after_id)
                except tk.TclError:
                    pass
                setattr(self, attr, None)
        self._unbind_shortcuts()
        if getattr(self, "_palette", None) is not None:
            try:
                self._palette.close()
            except tk.TclError:
                pass
            self._palette = None
        if getattr(self, "_toast", None) is not None:
            try:
                self._toast.hide()
            except tk.TclError:
                pass
        self._cancel_focus_game()
        self._cancel_auto_start()
        self._auto_start = False
        if self.session is not None:
            self.session.stop()
        try:
            self.root.destroy()
        except tk.TclError:
            pass

    def run(self) -> None:
        self.root.mainloop()

