"""主程序：识别阵容 → 排轴 → 叠加层逐步提示。

运行：
    python -m wwguide.app            # 打开主窗口（默认自动识别阵容）
    python -m wwguide.app --team jinhsi,changli,sanhua   # 主窗口预填手动阵容
    python -m wwguide.app --plan-only jinhsi,changli,sanhua  # 只打印轴，不启动界面
    python -m wwguide.app --shot data/debug/frame.png    # 用图片离线识别

默认只截屏读取画面并显示提示，不向游戏发送任何按键或鼠标输入；
只有在主窗口显式勾选「自动打出」后，才会按当前轴发送模拟按键。
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import threading
import time
import traceback
from hashlib import sha256
from pathlib import Path
from weakref import ref as weakref

from wwguide import __version__
from wwguide.deps import MIN_PYTHON, ensure_dependencies, tkinter_hint

ensure_dependencies()   # 缺 numpy/cv2 时给一句人话，不甩一屏堆栈

from wwguide.engine.coach import CoachEngine  # noqa: E402
from wwguide.planner.planner import explain, plan_team  # noqa: E402
from wwguide.planner.rotation import StepKind  # noqa: E402
from wwguide.roster.loader import load_roster  # noqa: E402
from wwguide.vision.capture import CaptureError, ScreenCapture  # noqa: E402
from wwguide.vision.character import (has_detector,  # noqa: E402
                                       read_character_state)
from wwguide.vision.identify import (identify_team, load_templates,  # noqa: E402
                                     refine_occupied_party, unidentified_slot_evidence)
from wwguide.vision.image_io import read_image, write_image  # noqa: E402
from wwguide.vision.layout import Layout  # noqa: E402
from wwguide.vision.party_identity import PartyIdentityMonitor  # noqa: E402
from wwguide.vision.state import read_frame  # noqa: E402

# 界面相关：只有开界面才需要 tkinter，--list / --plan-only 这些不该因为缺它而跑不了
try:
    import tkinter as tk
    from wwguide.ui.overlay import Overlay, format_step

    _TK_ERROR = None
except ImportError as exc:  # pragma: no cover - 取决于环境
    tk = None
    Overlay = None
    format_step = None
    _TK_ERROR = exc

def app_root() -> Path:
    """程序根目录：源码运行是项目目录，打包后是 exe 所在目录（data 放它旁边）。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[1]


ROOT = app_root()
DATA = ROOT / "data"

FRAME_INTERVAL_MS = 30   # 目标约 30 FPS（实际扣掉截屏+识别耗时）
IDLE_VISUAL_INTERVAL_MS = 100   # 未识别到阵容时的视觉读取间隔
PERF_REPORT_FRAMES = 120
PERF_REPORT_SECONDS = 4.0
TRACE_MAX_BYTES = 2 * 1024 * 1024


class PerfMonitor:
    """默认关闭的低开销性能观测器，按固定视觉帧数汇总一行。

    每个耗时指标只保留累计值、次数和最大值，不保存逐样本列表。战斗事件
    也直接归并到固定槽位，因此即使开启 ``--perf`` 也不会产生逐帧日志。
    """

    def __init__(self, report_frames: int = PERF_REPORT_FRAMES,
                 report_seconds: float = PERF_REPORT_SECONDS,
                 clock=time.perf_counter, emit=print,
                 tick_clock=None):
        self.report_frames = max(1, int(report_frames))
        self.report_seconds = max(0.1, float(report_seconds))
        self._clock = clock
        self._emit = emit
        self._tick_clock = clock if tick_clock is None else tick_clock
        self._lock = threading.Lock()
        self.frames = 0
        self.visual_frames = 0
        self._window_started_at: float | None = None
        self._last_tick_started: float | None = None
        self._last_visual_at: float | None = None
        self._totals: dict[str, float] = {}
        self._counts: dict[str, int] = {}
        self._maxima: dict[str, float] = {}
        self._events = self._empty_events()

    @staticmethod
    def _empty_events() -> dict[str, int | float]:
        return {
            "context": 0,
            "ready": 0,
            "down": 0,
            "send_failure": 0,
            "cast": 0,
            "switch": 0,
            "perform": 0,
            "linger": 0,
            "script_error": 0,
            "cast_fail": 0,
            "switch_fail": 0,
            "perform_fail": 0,
            "send_backoff": 0.0,
        }

    @staticmethod
    def _milliseconds(value) -> float | None:
        try:
            result = float(value)
        except (TypeError, ValueError):
            return None
        if result != result or result in (float("inf"), float("-inf")):
            return None
        return max(0.0, result)

    def _add_locked(self, key: str, milliseconds: float) -> None:
        value = self._milliseconds(milliseconds)
        if value is None:
            return
        self._totals[key] = self._totals.get(key, 0.0) + value
        self._counts[key] = self._counts.get(key, 0) + 1
        self._maxima[key] = max(self._maxima.get(key, 0.0), value)

    def add(self, key: str, milliseconds: float) -> None:
        if self._milliseconds(milliseconds) is None:
            return
        with self._lock:
            self._add_locked(key, milliseconds)

    def on_input_event(self, kind: str, **data) -> None:
        """兼容旧入口；输入和战斗事件都走同一套固定槽位。"""
        self.on_event(kind, **data)

    def on_event(self, kind: str, **data) -> None:
        """归并输入与战斗动作事件；未知事件忽略，避免字典无界增长。"""
        with self._lock:
            if kind in ("context", "ready", "down", "send_failure"):
                self._events[kind] += 1
            if kind == "ready":
                if data.get("context_to_ready_ms") is not None:
                    self._add_locked(
                        "context->ready", data["context_to_ready_ms"])
            elif kind == "down":
                if data.get("context_to_down_ms") is not None:
                    self._add_locked(
                        "context->down", data["context_to_down_ms"])
                if data.get("ready_to_down_ms") is not None:
                    self._add_locked(
                        "ready->down", data["ready_to_down_ms"])
                if data.get("snapshot_age_ms") is not None:
                    self._add_locked(
                        "snapshot_age", data["snapshot_age_ms"])
                if data.get("publish_to_down_ms") is not None:
                    self._add_locked(
                        "publish->down", data["publish_to_down_ms"])
            elif kind == "send_failure":
                self._events["send_backoff"] += data.get("delay", 0.0)
            elif kind in ("cast", "switch", "perform", "linger"):
                self._events[kind] += 1
                self._add_locked(kind, data.get("duration_ms"))
                if kind == "cast" and not data.get("confirmed", False):
                    self._events["cast_fail"] += 1
                elif kind == "switch" and not data.get("confirmed", False):
                    self._events["switch_fail"] += 1
                elif kind == "perform" and not data.get("ok", False):
                    self._events["perform_fail"] += 1
                if kind == "linger" and data.get("return_block_ms") is not None:
                    self._add_locked(
                        "linger_block", data["return_block_ms"])
            elif kind == "script_error":
                self._events["script_error"] += 1
                self._add_locked("script_error", data.get("duration_ms"))

    def on_tick(self, started: float, visual_started: float | None = None) -> None:
        tick_now = self._tick_clock()
        perf_now = self._clock()
        report = None
        with self._lock:
            if self._window_started_at is None:
                self._window_started_at = perf_now - max(0.0, tick_now - started)
            self._add_locked("tick_work", (tick_now - started) * 1000.0)
            if self._last_tick_started is not None:
                self._add_locked(
                    "tick_period", (started - self._last_tick_started) * 1000.0)
            self._last_tick_started = started
            if visual_started is not None:
                self.visual_frames += 1
                if self._last_visual_at is not None:
                    self._add_locked(
                        "visual_period",
                        (visual_started - self._last_visual_at) * 1000.0)
                self._last_visual_at = visual_started
            self.frames += 1
            elapsed = perf_now - self._window_started_at
            if (self.frames >= self.report_frames
                    or elapsed >= self.report_seconds):
                report = self._take_report_locked(elapsed)
        if report is not None:
            self._emit(report)

    def _metric_locked(self, key: str, label: str) -> str:
        count = self._counts.get(key, 0)
        if count <= 0:
            return f"{label}=n/a"
        average = self._totals.get(key, 0.0) / count
        maximum = self._maxima.get(key, average)
        return (
            f"{label}={average:.1f}ms "
            f"{label}_max={maximum:.1f}ms"
        )

    def _take_report_locked(self, elapsed: float | None) -> str:
        if elapsed is None:
            now = self._clock()
            elapsed = now - self._window_started_at if self._window_started_at is not None else 0.0
        parts = [
            f"frames={self.frames}",
            f"visual_frames={self.visual_frames}",
            f"fps={self.visual_frames / elapsed:.1f}" if elapsed > 0 else "fps=n/a",
            self._metric_locked("tick_period", "tick_period"),
            self._metric_locked("visual_period", "visual"),
        ]
        for key, label in (
            ("capture", "capture"),
            ("vision", "vision"),
            ("party", "party"),
            ("character", "char"),
            ("coach", "coach"),
            ("overlay", "overlay"),
            ("tick_work", "tick"),
            ("context->ready", "ctx→ready"),
            ("ready->down", "ready→down"),
            ("context->down", "ctx→down"),
            ("snapshot_age", "snap_age"),
            ("publish->down", "pub→down"),
        ):
            parts.append(self._metric_locked(key, label))
        for key in (
            "cast", "switch", "perform", "linger", "linger_block",
            "script_error",
        ):
            parts.append(self._metric_locked(key, key))
        parts.append(
            "events="
            f"ctx:{self._events['context']}/ready:{self._events['ready']}"
            f"/down:{self._events['down']}"
            f"/fail:{self._events['send_failure']}"
            f"/cast:{self._events['cast']}"
            f"/switch:{self._events['switch']}"
            f"/perform:{self._events['perform']}"
            f"/linger:{self._events['linger']}"
            f"/script_error:{self._events['script_error']}"
            f"/cast_fail:{self._events['cast_fail']}"
            f"/switch_fail:{self._events['switch_fail']}"
            f"/perform_fail:{self._events['perform_fail']}"
            f"/backoff:{self._events['send_backoff'] * 1000.0:.0f}ms")
        self.frames = 0
        self.visual_frames = 0
        self._window_started_at = None
        self._last_tick_started = None
        self._last_visual_at = None
        self._totals.clear()
        self._counts.clear()
        self._maxima.clear()
        self._events = self._empty_events()
        return "[性能] " + " ".join(parts)

    def flush(self, elapsed: float | None = None) -> None:
        with self._lock:
            if self.frames <= 0:
                return
            report = self._take_report_locked(elapsed)
        self._emit(report)


def parse_team(text: str) -> list[str]:
    return [part.strip() for part in text.replace("，", ",").split(",") if part.strip()]


def parse_region(text: str | None) -> tuple[int, int, int, int] | None:
    """把 "x,y,w,h" 解析成截屏区域；不给返回 None（整屏）。"""
    if not text:
        return None
    parts = [part.strip() for part in text.replace("，", ",").split(",")]
    if len(parts) != 4:
        raise SystemExit(f"--region 要写成 x,y,w,h（四个整数），现在给了 {len(parts)} 段")
    try:
        x, y, w, h = (int(part) for part in parts)
    except ValueError:
        raise SystemExit(f"--region 只能填整数: {text}") from None
    if w <= 0 or h <= 0:
        raise SystemExit(f"--region 的宽高必须为正: {text}")
    return x, y, w, h


def build_plan(team_ids: list[str], roster, slots: list[int] | None = None):
    plan = plan_team(team_ids, roster, slots)
    return plan


def resolve_team(text: str, roster) -> list[str]:
    """把 "jinhsi,今汐" 这样的输入解析成角色 id；空的或认不出的直接报错退出。"""
    entries = parse_team(text)
    if not entries:
        raise SystemExit("阵容是空的：给几个角色 id 或中文名，用逗号隔开")
    ids, unknown = [], []
    for entry in entries:
        char = roster.get(entry) or roster.by_name(entry)
        if char is None:
            unknown.append(entry)
        else:
            ids.append(char.id)
    if unknown:
        raise SystemExit(
            f"角色库里没有：{'、'.join(unknown)}\n"
            "用 --list 看库里有哪些角色（写 id 或中文名都行）")
    return ids


def print_plan(team_ids: list[str], roster) -> int:
    plan = build_plan(team_ids, roster)
    print(explain(plan, roster))
    # 警告（备选顺序接近、垫刀之类）不算失败，只有排不出轴才算
    return 0 if plan.steps else 1


class App:
    """主循环。"""

    def __init__(self, team_ids: list[str] | None, frame_path: str | None = None,
                 monitor: int = 1,
                 region: tuple[int, int, int, int] | None = None,
                 root=None, on_stop=None, auto_input: bool = False,
                 toggle_key: str = "F10", auto_start: bool = False,
                 perf: bool = False, rl_record: str | None = None,
                 rl_demo: str | None = None,
                 rl_model: str | None = None,
                 rl_min_confidence: float = 0.65,
                 axis_file: str | None = None, trial_seconds: int | None = None,
                 *, team_slots: list[int] | None = None):
        self.roster = load_roster(DATA / "roster")
        for error in self.roster.errors:
            print(f"[角色库] {error}", file=sys.stderr)
        if not self.roster.chars:
            raise SystemExit("角色库为空，先往 data/roster/ 放角色 JSON")

        if frame_path and (auto_input or rl_demo or rl_model):
            raise ValueError("静态图片只能用于预览，不能自动打出或录制真人操作")
        if rl_model and not auto_input:
            raise SystemExit("实时策略控制必须显式开启自动打出")
        if rl_model and axis_file:
            raise ValueError("自定义轴与实时策略不能同时控制，请先卸载其中一个")
        if rl_demo and (auto_input or rl_record):
            raise ValueError("录制真人示范时请使用只提示模式，关闭其他录制")
        self._using_live_model = bool(rl_model)
        self._rl_policy = None
        if rl_model:
            from wwguide.rl.numpy_policy import load_numpy_policy
            self._rl_policy = load_numpy_policy(rl_model)
        self._custom_axis = None
        if axis_file:
            from wwguide.custom_axis import load_axes_file, validate_playable_axis
            axes, warnings = load_axes_file(axis_file, self.roster)
            if len(axes) != 1:
                raise ValueError("请在轴编排页选中一条轴" if axes else
                                 "；".join(warnings) or "轴文件里没有可导入的轴")
            self._custom_axis = validate_playable_axis(axes[0], self.roster)
            team_ids = list(self._custom_axis.team)
        self.team_ids = team_ids
        self._manual_team_slots = list(team_slots) if team_slots is not None else None
        self.frame_path = frame_path
        self.region = region
        self.capture = None
        self.engine: CoachEngine | None = None
        self.plan = None
        self._static_frame = read_image(frame_path) if frame_path else None
        if frame_path and self._static_frame is None:
            raise ValueError(f"读不到图片: {frame_path}")
        self._layout: Layout | None = None
        self._layout_cache: dict[tuple[int, int], Layout] = {}
        self._running = True
        self._last_state = None
        self._paused_display_state = None
        self._last_frame = None
        self._failed = False          # 识别/排轴失败后不再每帧重试
        self._next_visual_at = 0.0    # 下一次允许抓帧/识别的时间
        self._perf = PerfMonitor(emit=self._emit_perf) if perf else None
        trace_enabled = root is None or (
            tk is not None and isinstance(root, tk.Tk))
        self._trace_path = (
            DATA / "debug" / "combat-trace.jsonl"
            if trace_enabled else None
        )
        self._trace_lock = threading.Lock()
        self._last_trace_state_at = 0.0
        self._tick_error_count = 0
        self._last_tick_error_report = 0.0
        self._rotate_trace()
        self._trace_write(
            "app_start",
            auto_input=bool(auto_input),
            auto_start=bool(auto_start),
        )
        self._team_elements_cache = None
        self._team_elements_key = None
        self._paused_overlay_dirty = False
        self._warned_narrow = False
        self._seen_frame = False      # 第一次拿到非全黑画面后就不再查黑屏
        self._black_shown = False
        self._templates = self._load_templates()
        self._rover_elements = rover_elements(self.roster)
        self._party_identity = PartyIdentityMonitor()
        self._party_focus_generation = None
        self._party_conflict_hint = ""
        self._party_rescanning = False

        # 自动打出：默认关闭；只有主窗口显式勾选后才会创建并发送模拟按键
        self.auto_input_enabled = bool(auto_input)
        self._auto_player = None
        self._combat_session = None
        self._rl_recorder = None
        self._rl_bridge = None
        self._rl_demo = None
        self._rl_controller = None
        self._axis_file = axis_file
        self._hotkey = None
        self.toggle_key = "F10"
        self._auto_paused_at: float | None = None
        self._auto_started_once = False
        if self.auto_input_enabled:
            from wwguide.combat.session import ScriptedBattleSession
            from wwguide.hotkey import DEFAULT_TOGGLE_KEY, normalize_key

            self.toggle_key = normalize_key(toggle_key) or DEFAULT_TOGGLE_KEY
            self._combat_session = ScriptedBattleSession(
                self.roster,
                on_event=self._on_combat_event,
            )
            # `_auto_player` 保留为兼容别名，热键、暂停与退出都走 B 方向会话。
            self._auto_player = self._combat_session
            if auto_start:
                self._auto_player.set_active(True)
                self._auto_paused_at = None
                self._auto_started_once = True
            else:
                self._auto_player.set_active(False)   # 按切换键后才开始打出
                self._auto_paused_at = time.time()
            self._trace_write(
                "run_start",
                source="auto_start" if self._auto_started_once else "manual",
                active=bool(self._auto_player.active),
                team=list(team_ids or []),
            )


        self._own_root = root is None
        self._on_stop = on_stop
        self._closed = False
        self._trial_timer = None
        self._trial_after_id = None
        self._after_id = None
        self._bound_sequences: list[str] = []
        self._binding_ids = {}
        self._previous_callback = None
        self._follow_user = True   # 自动打出时也跟随实际在场角色（手动干预/合轴都不脱节）
        try:
            try:
                self.capture = None if frame_path else ScreenCapture(monitor=monitor)
            except CaptureError as exc:
                raise SystemExit(f"截屏初始化失败：{exc}") from exc
            if self._own_root:
                self.root = tk.Tk()
                self.root.withdraw()
            else:
                self.root = root
            self._previous_callback = getattr(self.root, "report_callback_exception", None)
            self.root.report_callback_exception = self._report_callback_exception
            self.overlay = Overlay(self.root, on_skip=self._on_skip,
                                   on_prev=self._on_prev, on_restart=self._on_restart,
                                   on_close=self.stop)
            self._bind_keys()

            if self._custom_axis is not None:
                self._apply_custom_axis(self._custom_axis)
            elif team_ids:
                self._start_with_team(team_ids)
            else:
                self._show_auto_scan()

            if self._auto_player is not None:
                self._setup_auto_hotkey()
            if self._own_root:
                self.root.protocol("WM_DELETE_WINDOW", self.stop)
            self._attach_rl(
                record_path=rl_record,
                demo_path=rl_demo,
                live_model=rl_model,
                min_confidence=rl_min_confidence,
            )
            if trial_seconds is not None and self._combat_session is not None:
                # Even a stalled Tk event loop must not extend input time.
                self._trial_timer = threading.Timer(trial_seconds, self._combat_session.stop)
                self._trial_timer.daemon = True
                self._trial_timer.start()
                self._trial_after_id = self.root.after(trial_seconds * 1000, self.stop)
                self._trace_write("trial_start", seconds=trial_seconds)
            if self._rl_controller is not None:
                self._rl_controller.start()
            elif self._auto_player is not None:
                self._auto_player.start()
            self._after_id = self.root.after(FRAME_INTERVAL_MS, self._tick)
        except BaseException:
            self._on_stop = None
            self.stop()
            raise

    def _current_team(self):
        plan = self.plan
        return list(plan.team if plan else self.team_ids or [])

    def _current_slots(self):
        plan = self.plan
        return [plan.slot_of(cid) for cid in plan.team] if plan else []

    def _attach_rl(self, *, record_path: str | None = None,
                   demo_path: str | None = None,
                   live_model: str | None = None,
                   min_confidence: float = 0.65) -> None:
        """Attach opt-in live recording/evaluation without touching input by default."""
        if record_path:
            from wwguide.rl.bridge import CombatTransitionBridge
            from wwguide.rl.features import TransitionRecorder

            self._rl_recorder = TransitionRecorder(record_path)
            self._rl_bridge = CombatTransitionBridge(self._rl_recorder)
            self._rl_bridge.set_team(self._current_team())
        if demo_path and self.frame_path is None and not self.auto_input_enabled:
            from wwguide.auto_input import GameFocusGuard
            from wwguide.rl.demo import HumanInputRecorder
            from wwguide.rl.features import TransitionRecorder

            recorder = TransitionRecorder(demo_path)
            guard = GameFocusGuard()
            self._rl_demo = HumanInputRecorder(
                recorder,
                state_provider=lambda: self._last_state,
                team_ids_provider=self._current_team,
                slots_provider=self._current_slots,
                foreground_check=lambda: bool(guard.check()[0]),
                wait_interval=0.5,
            )
            self._rl_demo.start()
        if live_model:
            from wwguide.rl.control import LivePolicyController
            if self._combat_session is None:
                raise SystemExit("实时策略控制需要显式开启自动打出")
            self._rl_controller = LivePolicyController(
                self._combat_session, self._rl_policy,
                team_ids=self._current_team(),
                min_confidence=min_confidence,
            )

    # ---- 自动打出热键 ----

    def _setup_auto_hotkey(self) -> None:
        from wwguide.hotkey import GlobalHotkey

        listener = GlobalHotkey(self.toggle_key)
        if listener.start():
            self._hotkey = listener
            return
        # Registration may finish after start() times out. The constructor's
        # cleanup handles the overlay, but doesn't own this listener yet.
        listener.stop()
        raise SystemExit(
            f"切换按键 {self.toggle_key} 无法注册：{listener.error or '未知错误'}。"
            "可能被其他程序占用，请在主窗口换一个键。")

    def _toggle_auto(self) -> None:
        """切换键：开始自动打出 / 暂停；恢复时把暂停时长补回步骤计时。"""
        if self._auto_player is None:
            return
        if getattr(self, "_party_conflict_hint", ""):
            self.overlay.show_message("阵容变化，自动打出已停止", self._party_conflict_hint)
            return
        if getattr(self, "_party_rescanning", False):
            return
        App._interrupt_party_check(self)
        scripted = self._auto_player is getattr(self, "_combat_session", None)
        active = self._auto_player.toggle_active()
        if active:
            self._paused_display_state = None
            if (not scripted and self.engine is not None
                    and self._auto_paused_at is not None):
                paused = max(0.0, time.time() - self._auto_paused_at)
                self.engine.adjust_paused(paused)
            self._auto_paused_at = None
            self._auto_started_once = True
            self._paused_overlay_dirty = False
        else:
            self._auto_paused_at = time.time()
            self._paused_overlay_dirty = True
        if getattr(getattr(self, "_party_identity", None), "pending", False):
            App._show_party_status(self, "复核中" if active else "已暂停 · 等待复核")
        elif not active and getattr(self, "team_ids", None) and self.plan is not None:
            App._show_planned_party(self)
        else:
            App._show_auto_party_waiting(self, "等待战斗画面" if active else "已暂停")
        self._next_visual_at = 0.0
        trace = getattr(self, "_trace_write", None)
        if active and callable(trace):
            plan = getattr(self, "plan", None)
            trace(
                "run_start",
                source="hotkey",
                active=True,
                team=list(plan.team) if plan is not None else [],
            )

    # ---- 按键（只绑定到自己的窗口，不影响游戏）----

    def _bind_keys(self) -> None:
        handlers = (
            ("<F8>", lambda _e: self._on_skip()),
            ("<F7>", lambda _e: self._on_prev()),
            ("<F6>", lambda _e: self._on_restart()),
            ("<F5>", lambda _e: self._rescan()),
            ("<F9>", lambda _e: self._save_templates()),
            ("<Escape>", lambda _e: self.stop()),
        )
        for sequence, handler in handlers:
            if isinstance(self.root, tk.Misc):
                self._binding_ids[sequence] = self.root.bind_all(sequence, handler, add="+")
            else:
                self.root.bind_all(sequence, handler)
            self._bound_sequences.append(sequence)

    def _on_skip(self) -> None:
        if getattr(self, "_combat_session", None) is not None:
            self.overlay.show_message(
                "脚本模式不支持跳过当前动作",
                f"按 {self.toggle_key} 暂停/继续，或按 F6 重来")
            return
        if self.engine:
            self.engine.skip()
            self._paused_overlay_dirty = True

    def _on_prev(self) -> None:
        if getattr(self, "_combat_session", None) is not None:
            self.overlay.show_message(
                "脚本模式不支持回退单步",
                f"按 {self.toggle_key} 暂停/继续，或按 F6 重来")
            return
        if self.engine:
            self.engine.prev_step()
            self._paused_overlay_dirty = True

    def _on_restart(self) -> None:
        if self.engine:
            self.engine.restart()
            self._paused_overlay_dirty = True
        session = getattr(self, "_combat_session", None)
        if session is not None and self.plan is not None:
            App._interrupt_party_check(self)
            App._load_session_plan(self, session)

    def _load_session_plan(self, session):
        axis = getattr(self, "_custom_axis", None)
        if axis is not None:
            session.load_axis(axis)
        elif (not getattr(self, "_using_live_model", False)
              and callable(getattr(session, "load_local_plan", None))):
            session.load_local_plan(self.plan)
        else:
            session.set_team(self.plan.team, App._current_slots(self))

    def _invalidate_frame(self):
        self._last_state = None
        self._last_frame = None
        self._paused_display_state = None
        self._auto_refine_pending = None
        App._interrupt_party_check(self)
        session = getattr(self, "_combat_session", None)
        invalidate = getattr(session, "invalidate_snapshot", None)
        if callable(invalidate):
            invalidate()
        App._show_auto_party_waiting(self)

    def _save_templates(self, out_dir: Path | None = None) -> None:
        """把当前画面的头像存成识别模板（F9）。

        没有模板时可先按头像位手动指定阵容，进入战斗后按 F9 保存。
        返回工作台并切换到自动识别，再用保存的模板识别。
        """
        if not self.plan or self._last_frame is None or self._layout is None:
            self.overlay.show_message(
                "还存不了模板", "先在主窗口选「手动指定阵容」并开始，再在战斗画面里按 F9")
            return
        state = read_frame(self._last_frame, self._layout)
        if not state.hud_visible:
            self.overlay.show_message("还存不了模板", "当前画面里 HUD 不在（动画或菜单）")
            return
        out_dir = out_dir or DATA / "templates"
        out_dir.mkdir(parents=True, exist_ok=True)
        written = []
        for cid in self.plan.team:
            slot = self.plan.slot_of(cid)
            if slot < 0:
                continue
            rect = self._layout.char_boxes[slot]
            patch = self._last_frame[rect.as_slice()[0], rect.as_slice()[1]]
            if patch.size == 0:
                continue
            suffix = "" if slot == state.current_index else "_off"
            name = f"char_{cid}{suffix}.png"
            write_image(out_dir / name, patch)
            written.append(name)
        if written:
            mapping = "、".join(
                f"头像位 {self.plan.slot_of(cid) + 1}={cid}"
                for cid in self.plan.team if self.plan.slot_of(cid) >= 0)
            print(f"[模板] 已保存: {', '.join(written)}（{mapping}）")
            self.overlay.show_message("已保存头像模板", "、".join(written))
        else:
            self.overlay.show_message("没有可保存的头像", "检查阵容和头像位")

    def _rescan(self) -> None:
        """重新识别阵容（F5）。手动指定过阵容就重新排一遍，不退回自动识别。"""
        recovering = bool(getattr(self, "_party_conflict_hint", ""))
        if recovering and self.team_ids:
            self.overlay.show_message("阵容变化，自动打出已停止", self._party_conflict_hint)
            return
        # Retain a display-only reading for the same paused manual team.
        # Recording, template capture and input must wait for a fresh frame.
        display_state = None
        if self.team_ids and self._auto_player is not None and not self._auto_player.active:
            display_state = self._last_state or getattr(self, "_paused_display_state", None)
        App._invalidate_frame(self)
        self.engine = None
        self.plan = None
        self._preview_cache_key = None
        self._preview_cache = None
        self._team_elements_key = None
        self._team_elements_cache = None
        session = getattr(self, "_combat_session", None)
        if session is not None:
            session.clear_team()
            if recovering:
                session.clear_team_conflict()
        elif self._auto_player is not None:
            clear = getattr(self._auto_player, "clear_context", None)
            if clear is not None:
                clear()
        self._failed = False
        self._next_visual_at = 0.0
        self._paused_overlay_dirty = False
        self._templates = self._load_templates()
        self._warned_no_template = False
        self._last_unidentified_slots = ()
        self._auto_refine_pending = None
        if recovering:
            self._party_conflict_hint = ""
            self._party_rescanning = True
        if getattr(self, "_custom_axis", None) is not None:
            self._apply_custom_axis(self._custom_axis)
        elif self.team_ids:
            self._start_with_team(self.team_ids)
        else:
            App._show_auto_scan(self, rescanning=True)
        if self.engine is not None:
            self._paused_display_state = display_state

    # ---- 阵容识别 ----

    def _show_party_status(self, status: str, *, team=(), slots=(),
                           unassigned: str = "等待确认") -> None:
        show = getattr(getattr(self, "overlay", None), "set_party_status", None)
        if show is None:
            return
        if getattr(self, "_custom_axis", None) is not None:
            source = "自定义轴"
        elif getattr(self, "team_ids", None):
            source = "手动指定"
        else:
            source = "自动识别"
        names = {slot: self.roster.display_name(cid) for slot, cid in zip(slots, team)}
        show(f"头像位 · {source} · {status}",
             tuple(names.get(slot, unassigned) for slot in range(3)))

    def _show_auto_party_waiting(self, status: str = "等待战斗画面") -> None:
        if (getattr(self, "team_ids", None) or getattr(self, "_failed", False)
                or getattr(self, "_party_conflict_hint", "")):
            return
        if getattr(self, "plan", None) is None and not getattr(self, "_templates", ()):
            status = "无可用头像模板 · 按 Esc 返回工作台手动指定"
        App._show_party_status(self, status)

    def _show_auto_scan(self, *, rescanning: bool = False) -> None:
        App._show_auto_party_waiting(self, "重新识别中" if rescanning else "等待战斗画面")
        if not self._templates:
            self._warned_no_template = True
            self.overlay.show_message(
                "没有可用的头像模板", "按 Esc 返回工作台，在「阵容」页选择手动指定")
            return
        if rescanning:
            hint = (f"切回游戏，识别完成后按 {self.toggle_key} 开始"
                    if getattr(self, "_party_rescanning", False) else "保持战斗画面可见")
            self.overlay.show_message("重新识别阵容中…", hint)
        else:
            hint = (f"识别到阵容后按 {self.toggle_key} 开始自动打出"
                    if self._auto_player is not None else "进入战斗画面，稍等片刻")
            self.overlay.show_message("识别阵容中…", hint)

    def _show_planned_party(self, state=None) -> None:
        if self.plan is None:
            return
        if getattr(self, "team_ids", None):
            status = "已载入" if getattr(self, "_custom_axis", None) is not None else "已指定"
            unassigned = "未配置"
        else:
            if state is not None and not state.hud_visible:
                App._show_auto_party_waiting(self)
                return
            status = "已识别"
            unassigned = "等待确认"
        App._show_party_status(self, status, team=self.plan.team,
                               slots=App._current_slots(self), unassigned=unassigned)

    def _load_templates(self) -> list[tuple[str, object]]:
        """读取头像模板：[(角色 id, 图)]。"""
        return load_templates(DATA / "templates")

    def _identify_team(self, frame, layout, state=None):
        """从队伍头像识别角色 id，返回 (ids, slots)；一个都没认出来时返回 None。

        细节见 wwguide/vision/identify.py 和 data/templates/README.md。
        """
        return identify_team(frame, layout, self._templates, self._rover_elements,
                             state=state)

    def _start_with_team(self, team_ids: list[str],
                         slots: list[int] | None = None) -> None:
        if slots is None:
            slots = getattr(self, "_manual_team_slots", None)
        session = getattr(self, "_combat_session", None)
        self.engine = None
        self.plan = None
        self._custom_axis = None
        if session is not None and hasattr(session, "clear_team"):
            session.clear_team()
        unknown = [cid for cid in team_ids if self.roster.get(cid) is None]
        if unknown:
            self._failed = True
            App._show_party_status(self, "阵容不可用")
            self.overlay.show_message(
                f"角色库缺少：{'、'.join(unknown)}",
                "模板 id 和角色库对不上，或阵容写错了；按 F5 重试")
            return
        self.plan = build_plan(team_ids, self.roster, slots)
        if not self.plan.steps:
            self._failed = True
            App._show_party_status(self, "排轴失败")
            self.overlay.show_message("排轴失败", "; ".join(self.plan.warnings))
            return
        self._failed = False
        for warning in self.plan.warnings:
            print(f"[排轴] {warning}")
        self.engine = CoachEngine(plan=self.plan, roster=self.roster,
                                  follow_user=getattr(self, "_follow_user", True))
        self._party_identity = PartyIdentityMonitor()
        self._party_rescanning = False
        if session is not None:
            App._load_session_plan(self, session)
        self._preview_cache_key = None
        self._preview_cache = None
        self._team_elements_key = None
        self._team_elements_cache = None
        if self._auto_player is not None and not self._auto_player.active:
            self._auto_paused_at = time.time()
            self._paused_overlay_dirty = True
        rl_bridge = getattr(self, "_rl_bridge", None)
        if rl_bridge is not None:
            rl_bridge.set_team(team_ids)
        rl_controller = getattr(self, "_rl_controller", None)
        if rl_controller is not None:
            rl_controller.team_ids = list(team_ids)
        App._show_planned_party(self)

    def _apply_custom_axis(self, axis) -> None:
        """Use a local custom axis for hints and for opt-in automatic input."""
        from wwguide.custom_axis import axis_to_plan, validate_playable_axis

        session = getattr(self, "_combat_session", None)
        if getattr(self, "_using_live_model", False):
            raise ValueError("请先卸载实时策略")
        checked = validate_playable_axis(axis, self.roster)
        self._custom_axis = checked
        plan = axis_to_plan(checked, self.roster)
        self.team_ids = list(checked.team)
        self.plan = plan
        self._failed = False
        self.engine = CoachEngine(
            plan=plan, roster=self.roster,
            follow_user=getattr(self, "_follow_user", True))
        self._party_identity = PartyIdentityMonitor()
        if session is not None:
            session.load_axis(checked)
        rl_bridge = getattr(self, "_rl_bridge", None)
        if rl_bridge is not None:
            rl_bridge.set_team(checked.team)
        self._preview_cache_key = None
        self._preview_cache = None
        self._team_elements_key = None
        self._team_elements_cache = None
        self._paused_overlay_dirty = True
        App._show_planned_party(self)

    # ---- 主循环 ----

    def _grab_frame(self):
        if self._static_frame is not None:
            return self._static_frame
        try:
            return self.capture.grab(self.region)
        except Exception as exc:  # pragma: no cover
            self.overlay.show_message("截屏失败", str(exc))
            return None

    def _layout_for(self, width: int, height: int) -> Layout:
        key = (int(width), int(height))
        layout = self._layout_cache.get(key)
        if layout is None:
            layout = Layout(*key)
            if len(self._layout_cache) >= 4:
                self._layout_cache.clear()
            self._layout_cache[key] = layout
        return layout

    def _rotate_trace(self) -> None:
        path = getattr(self, "_trace_path", None)
        if path is None:
            return
        try:
            if path.exists() and path.stat().st_size > TRACE_MAX_BYTES:
                backup = path.with_name(path.name + ".1")
                if backup.exists():
                    backup.unlink()
                path.replace(backup)
        except OSError:
            pass

    def _trace_write(self, kind: str, **data) -> None:
        path = getattr(self, "_trace_path", None)
        if path is None:
            return
        record = {
            "wall": round(time.time(), 3),
            "mono": round(time.monotonic(), 3),
            "kind": kind,
        }
        record.update(data)
        try:
            line = json.dumps(
                record, ensure_ascii=False, separators=(",", ":"),
                default=str)
            with self._trace_lock:
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open("a", encoding="utf-8") as handle:
                    handle.write(line + "\n")
        except (OSError, TypeError, ValueError):
            pass

    def _emit_perf(self, report: str) -> None:
        # A windowed build has no console. Persist the same bounded summary.
        self._trace_write("perf", summary=report)
        print(report, flush=True)

    def _on_combat_event(self, kind: str, **data) -> None:
        if kind == "local_input":
            if getattr(self, "_perf", None) is not None and data.get("key") in ("e", "q", "r"):
                self._trace_write("skill_input", key=data["key"], slot=data["slot"],
                                  revision=data["revision"], char_id=data["char_id"])
            bridge = getattr(self, "_rl_bridge", None)
            session = getattr(self, "_combat_session", None)
            if bridge is not None and session is not None:
                if (data.get("team_generation") == session.team_generation
                        and data.get("input_generation") == session.input_generation):
                    try:
                        bridge.observe_local_input(data, slots=App._current_slots(self))
                    except (ValueError, OSError) as exc:
                        self._trace_write("recording_error", detail=str(exc))
            return
        perf = getattr(self, "_perf", None)
        if perf is not None:
            perf.on_input_event(kind, **data)
        # down 成功事件频率最高，逐条落盘没有诊断价值；其余动作/切人/
        # 失败/异常事件足够稀疏，保留下来用于还原停顿时最后发生的事。
        if kind != "down":
            self._trace_write("combat_event", event=kind, **data)

    def _trace_combat_state(self, state, session) -> None:
        now = time.monotonic()
        if now - self._last_trace_state_at < 1.0:
            return
        self._last_trace_state_at = now
        status = session.status()
        latest = session.latest()
        frame_age_ms = (
            max(0.0, time.time() - float(state.frame_time)) * 1000.0
            if getattr(state, "frame_time", 0.0) else None
        )
        skills = {}
        readings = getattr(state, "skills", {}) or {}
        for name in ("resonance", "echo", "liberation"):
            reading = readings.get(name)
            skills[name] = {
                "ready": bool(reading and reading.ready),
                "cooldown": bool(reading and reading.on_cooldown),
                "confidence": round(
                    float(reading.confidence if reading else 0.0), 3),
            }
        self._trace_write(
            "state",
            revision=(latest.revision if latest is not None else None),
            frame_age_ms=(
                round(frame_age_ms, 1) if frame_age_ms is not None else None),
            hud_visible=bool(state.hud_visible),
            party_visible=bool(state.party_visible),
            current_index=int(state.current_index),
            control_visible=bool(state.control_visible),
            input_visible=bool(state.input_visible),
            concerto=round(float(state.concerto), 3),
            skills=skills,
            active=bool(session.active),
            running=bool(session.running),
            thread_alive=bool(
                getattr(session, "thread_alive", False)),
            pause_reason=session.pause_reason,
            action=status.action,
            status_char=status.current_char,
            note=status.note,
            tracks=[
                {
                    "char_id": char_id,
                    "label": label,
                    "remaining": round(float(remaining), 2),
                    "return_ends_state": bool(return_ends_state),
                }
                for char_id, label, remaining, return_ends_state
                in status.tracks
            ],
        )

    def _report_callback_exception(self, exc_type, exc_value, exc_tb) -> None:
        detail = "".join(traceback.format_exception(
            exc_type, exc_value, exc_tb))
        self._trace_write("tk_callback_error", detail=detail)
        print(detail, file=sys.stderr)
        try:
            self.overlay.show_message(
                "界面回调出错", f"{exc_type.__name__} · 已写入 trace")
        except Exception:
            pass

    def _visual_interval_ms(self) -> int:
        if self.engine is None:
            return IDLE_VISUAL_INTERVAL_MS
        return FRAME_INTERVAL_MS

    def _should_skip_visual(self, now: float) -> bool:
        """返回 True 时本轮只轮询热键，不抓帧也不跑识别。"""
        if self.engine is None and (self._failed or self.team_ids):
            return True
        paused = (self._auto_player is not None
                  and not self._auto_player.active)
        if paused and self.engine is not None:
            state = self._last_state or getattr(self, "_paused_display_state", None)
            if state is None:
                return now < self._next_visual_at
            if self._paused_overlay_dirty:
                self._show_auto_paused_overlay(state)
                self._paused_overlay_dirty = False
            return True
        return now < self._next_visual_at

    def _tick(self) -> None:
        self._after_id = None
        if not self._running:
            return
        frame_started = time.monotonic()
        started = time.perf_counter()
        perf = getattr(self, "_perf", None)
        visual_started = None
        now = time.monotonic()
        deadline = frame_started + FRAME_INTERVAL_MS / 1000.0
        try:
            was_active = (self._auto_player is not None
                          and self._auto_player.active)
            if self._hotkey is not None:
                if not getattr(self._hotkey, "registered", True):
                    print("全局切换热键已失效，停止自动打出。", file=sys.stderr)
                    self.stop()
                    return
                if self._hotkey.poll():
                    self._toggle_auto()
            became_active = (self._auto_player is not None
                             and self._auto_player.active)
            if became_active and not was_active:
                self._next_visual_at = 0.0
            now = time.monotonic()
            if not self._should_skip_visual(now):
                visual_started = now
                combat_session = getattr(self, "_combat_session", None)
                # Two-capture identity checks must keep advancing while the
                # paused combat clock is frozen. Snapshots still use that clock.
                captured_at = now
                if combat_session is not None and getattr(self, "engine", None) is not None:
                    captured_at = combat_session.now()
                begin_capture = getattr(combat_session, "begin_capture", None)
                capture = begin_capture() if begin_capture is not None else None
                if begin_capture is not None and capture is None:
                    App._interrupt_party_check(self)
                    self._auto_refine_pending = None
                    state = self._last_state
                    self._last_frame = self._last_state = self._paused_display_state = None
                    if state is not None and self.engine is not None:
                        self._show_script_overlay(state, paused=not combat_session.active)
                    App._show_auto_party_waiting(self)
                    self._next_visual_at = frame_started + self._visual_interval_ms() / 1000.0
                    return
                capture_started = time.perf_counter()
                frame = self._grab_frame()
                if perf is not None:
                    perf.add("capture",
                             (time.perf_counter() - capture_started) * 1000.0)
                if frame is None:
                    App._invalidate_frame(self)
                else:
                    layout = self._layout_for(frame.shape[1], frame.shape[0])
                    if layout.is_narrow:
                        App._invalidate_frame(self)
                        # 比 16:9 窄的画面右侧 HUD 会被裁掉，读出来的全是错的，
                        # 不如直说。窗口模式用 --region 框出 16:9 的画面。
                        if not self._warned_narrow:
                            self._warned_narrow = True
                            print("[画面] 画面比 16:9 窄，HUD 坐标会错位："
                                  "用 --region 框出 16:9 的游戏画面，或改成全屏",
                                  file=sys.stderr)
                            self.overlay.show_message(
                                "画面比 16:9 窄", "用 --region 框出 16:9 的游戏画面，或改成全屏")
                    else:
                        self._warned_narrow = False
                        self._layout = layout
                        if not self._seen_frame:
                            # 全黑画面（独占全屏、锁屏）会让界面一直停在"识别阵容中…"，
                            # 看不出是环境问题，所以第一次就直说。
                            if int(frame.max()) == 0:
                                self._black_shown = True
                                self.overlay.show_message(
                                    "截屏是全黑的",
                                    "游戏若是独占全屏请改成无边框窗口；锁屏或熄屏时也会这样")
                            else:
                                self._seen_frame = True
                                if self._black_shown and self.engine is None and not self._failed:
                                    # 画面恢复了：把黑屏提示撤掉，别让它一直挂着
                                    App._show_auto_scan(self)
                        if self._seen_frame:
                            self._process(frame, layout, captured_at=captured_at, capture=capture)
                        else:
                            App._invalidate_frame(self)
                interval_ms = self._visual_interval_ms()
                # 下一视觉帧按本次抓帧起点排绝对截止时间。主循环在这一轮结束前
                # 不会再 tick，因此目标也不能早于下一轮最早的截止时间；若处理
                # 已超期，下一轮会立即追赶，而不是在完成时间上再追加一个周期。
                self._next_visual_at = max(
                    frame_started + interval_ms / 1000.0,
                    deadline,
                )
        except Exception as exc:
            App._invalidate_frame(self)
            self._tick_error_count += 1
            now = time.monotonic()
            if now - self._last_tick_error_report >= 1.0:
                self._last_tick_error_report = now
                detail = traceback.format_exc()
                self._trace_write(
                    "tick_error",
                    error=type(exc).__name__,
                    detail=detail,
                    count=self._tick_error_count,
                )
                print(detail, file=sys.stderr)
                try:
                    self.overlay.show_message(
                        "画面处理出错，已自动恢复",
                        f"{type(exc).__name__} · 详见 data/debug/combat-trace.jsonl",
                    )
                except Exception:
                    pass
        finally:
            if self._running:
                try:
                    if perf is not None:
                        try:
                            perf.on_tick(started, visual_started)
                        except Exception:
                            self._perf = None
                            self._trace_write("perf_failed", detail=traceback.format_exc())
                    # An early timer must not turn a sub-ms wait into another
                    # full 30 ms polling interval.
                    if now < self._next_visual_at:
                        deadline = min(deadline, self._next_visual_at)
                    delay = max(1, math.ceil((deadline - time.monotonic()) * 1000.0))
                    self._after_id = self.root.after(delay, self._tick)
                except Exception:
                    self.stop()
                    self._trace_write(
                        "schedule_failed", detail=traceback.format_exc())

    def _char_at_slot(self, slot: int) -> str | None:
        if self.plan is None or slot < 0:
            return None
        for cid in self.plan.team:
            if self.plan.slot_of(cid) == slot:
                return cid
        return None

    def _auto_token(self, progress):
        return (self.engine.loops, progress.index, progress.started_at,
                progress.attempts)

    def _team_elements(self) -> list[str] | None:
        """三个头像位各自的元素（协奏环按当前角色元素取色）。

        read_frame 是按**头像位**索引这个列表的，而 plan.team 是队伍顺序——
        两者不一致时（自动识别只认出第 1、3 格）必须按头像位填，否则协奏环
        会按错元素的色相去取色。
        """
        if not self.plan:
            return None
        key = tuple((cid, self.plan.slot_of(cid)) for cid in self.plan.team)
        if key == getattr(self, "_team_elements_key", None):
            cached = getattr(self, "_team_elements_cache", None)
            if cached is not None:
                return cached
        elements = [""] * 3
        for cid in self.plan.team:
            char = self.roster.get(cid)
            slot = self.plan.slot_of(cid)
            if char is not None and 0 <= slot < len(elements):
                elements[slot] = char.element
        self._team_elements_key = key
        self._team_elements_cache = elements
        return elements

    def _preview_texts(self):
        """只在步骤、轮次或阵容变化时重建提示文本。"""
        key = (
            id(self.plan),
            self.engine.loops,
            self.engine.current.index,
            self.engine.current.started_at,
        )
        if getattr(self, "_preview_cache_key", None) == key:
            cached = getattr(self, "_preview_cache", None)
            if cached is not None:
                return cached
        total = len(self.plan.steps)
        upcoming = self.engine.upcoming(2)
        next_text = "下一步：" + " → ".join(
            format_step(item, self.roster) for item in upcoming)
        if not upcoming:
            next_text = "最后一步"
        title = " / ".join(
            self.roster.display_name(c) for c in self.plan.team)
        notes = [w for w in self.plan.warnings
                 if not w.startswith("备选顺序")]
        note = "；".join(notes[:2]) if self.engine.loops == 0 else ""
        cached = (title, next_text, note, total)
        self._preview_cache_key = key
        self._preview_cache = cached
        return cached

    def _confirm_refined_party(self, frame, layout, team, slots, unresolved,
                               observed_unknown, captured_at):
        if not unresolved or not set(unresolved) <= set(observed_unknown):
            self._auto_refine_pending = None
            return None
        proposal = refine_occupied_party(
            frame, layout, getattr(self, "_templates", []), team, slots, unresolved)
        if not proposal or any(self.roster.get(cid) is None for _, cid in proposal):
            self._auto_refine_pending = None
            return None
        now = time.monotonic()
        # A candidate from a different capture scale or ROI is not a second
        # observation under the same geometry. Keep waiting for two fresh ones.
        geometry = (frame.shape[:2], tuple(layout.char_boxes))
        previous = getattr(self, "_auto_refine_pending", None)
        first_digest = None
        if previous is not None:
            old_proposal, old_frame, old_capture, seen_at, old_geometry, old_digest = previous
            if (old_proposal == proposal and old_geometry == geometry
                    and 0 <= now - seen_at <= 2.0):
                stamp_is_new = (captured_at is None or old_capture is None
                                or captured_at > old_capture)
                if old_frame() is frame or not stamp_is_new:
                    return None
                first_digest = old_digest

        # Compare the entire logical BGR frame, including the scene outside the
        # HUD. MSS returns a strided view, so hash its pixels without the padding.
        pixels = frame.data if frame.flags.c_contiguous else frame.tobytes()
        digest = sha256(pixels).digest()
        if first_digest is not None:
            if digest == first_digest:
                return None
            self._auto_refine_pending = None
            return [cid for _, cid in proposal], [slot for slot, _ in proposal]
        self._auto_refine_pending = (proposal, weakref(frame), captured_at, now, geometry, digest)
        return None


    def _interrupt_party_check(self) -> None:
        monitor = getattr(self, "_party_identity", None)
        if monitor is not None:
            monitor.interrupt()

    def _check_bound_party(self, frame, layout, state, session, capture) -> bool:
        monitor = self._party_identity
        expected = dict(zip(App._current_slots(self), self.plan.team))
        was_pending = monitor.pending
        conflicts = monitor.observe(
            frame, layout, state, captured_at=capture.wall_at, expected=expected,
            templates=self._templates, rover_elements=self._rover_elements)
        if conflicts:
            names = self.roster.display_name
            changes = "、".join(
                f"{slot + 1}（{names(expected[slot]) if slot in expected else '计划未使用'}"
                f" → {names(char_id)}）" for slot, char_id in sorted(conflicts.items()))
            reason = f"头像位 {changes} 的身份与计划冲突"
            if not session.block_team(reason, capture=capture):
                monitor.interrupt()
                return False
            if self._custom_axis is not None:
                recovery = "按 Esc 返回工作台，确认自定义轴的角色和头像位后重新开始"
            elif self.team_ids:
                recovery = "按 Esc 返回工作台，按游戏头像位顺序重新手动指定阵容"
            else:
                recovery = f"按 F5 后切回游戏重新识别阵容，确认后按 {self.toggle_key} 开始"
            self._party_conflict_hint = f"{reason}。{recovery}"
            self.plan = self.engine = None
            self._failed = True
            self._last_frame = self._last_state = self._paused_display_state = None
            self._trace_write("party_conflict", expected=expected, observed=conflicts)
            App._show_party_status(self, "阵容冲突")
            self.overlay.show_message("阵容变化，自动打出已停止", self._party_conflict_hint)
            return False
        if monitor.pending:
            if session.latest() is not None:
                session.invalidate_snapshot()
            self._last_frame = self._last_state = self._paused_display_state = None
            App._show_party_status(self, "复核中")
            if not was_pending:
                self.overlay.show_message("正在复核阵容", "已暂停按键，请保持队伍头像可见")
            return False
        return True

    def _process(self, frame, layout, *, captured_at=None, capture=None) -> None:
        if getattr(self, "_party_conflict_hint", ""):
            return
        if self.engine is None and (self._failed or self.team_ids):
            if self._auto_player is not None:
                clear = getattr(self._auto_player, "clear_context", None)
                if clear is not None:
                    clear()
            return
        session = getattr(self, "_combat_session", None)
        if capture is not None:
            if self._party_focus_generation != capture.focus_generation:
                App._interrupt_party_check(self)
                self._auto_refine_pending = None
                self._party_focus_generation = capture.focus_generation
            if not session.capture_is_current(capture):
                App._interrupt_party_check(self)
                self._auto_refine_pending = None
                App._show_auto_party_waiting(self)
                return
        perf = getattr(self, "_perf", None)
        vision_started = time.perf_counter()
        state = read_frame(frame, layout, frame_time=time.time(),
                           elements=self._team_elements())
        if perf is not None:
            perf.add("vision", (time.perf_counter() - vision_started) * 1000.0)
        if capture is not None and self.engine is not None:
            party_started = time.perf_counter()
            ready = App._check_bound_party(self, frame, layout, state, session, capture)
            if perf is not None:
                perf.add("party", (time.perf_counter() - party_started) * 1000.0)
            if not ready:
                return
        if state.hud_visible and self.plan is not None:
            char_id = self._char_at_slot(state.current_index)
            if has_detector(char_id):
                char_started = time.perf_counter()
                reading = read_character_state(frame, layout, char_id)
                if perf is not None:
                    perf.add(
                        "character",
                        (time.perf_counter() - char_started) * 1000.0)
                state.forte = reading.forte
                state.forte_confidence = reading.confidence
        if session is not None and self.engine is not None:
            view = session.update_snapshot(
                state, frame=frame, layout=layout,
                captured_at=captured_at, capture=capture)
            if capture is not None and view is None:
                App._interrupt_party_check(self)
                App._show_auto_party_waiting(self)
                return
            trace_state = getattr(self, "_trace_combat_state", None)
            if callable(trace_state) and session.active:
                trace_state(state, session)
        self._last_frame = frame
        self._last_state = state
        self._paused_display_state = None

        if self.engine is None:
            if self._auto_player is not None and session is None:
                clear = getattr(self._auto_player, "clear_context", None)
                if clear is not None:
                    clear()
            # 手动指定过阵容、或上次已经失败时不再自动识别：
            # 否则会每帧重试，还可能悄悄换成屏幕上的另一支队伍。
            if self._failed or self.team_ids:
                return
            if not state.hud_visible:
                self._auto_refine_pending = None
                App._show_auto_party_waiting(self)
                return
            party_started = time.perf_counter()
            found = self._identify_team(frame, layout, state)
            if not found:
                if perf is not None:
                    perf.add("party", (time.perf_counter() - party_started) * 1000.0)
                self._auto_refine_pending = None
                App._show_auto_party_waiting(self, "未匹配到头像")
            if found:
                team, slots = found
                occupancy = unidentified_slot_evidence(frame, layout, slots, state)
                observed_unknown = tuple(occupancy)
                previous_unknown = getattr(self, "_last_unidentified_slots", ())
                # Keep previously established occupancy through brief HUD flicker.
                # An explicit rescan resets the record; recognition resolves a slot.
                unresolved = tuple(sorted((set(previous_unknown) | set(observed_unknown))
                                          - set(slots)))
                if unresolved:
                    confirmed = App._confirm_refined_party(
                        self, frame, layout, team, slots, unresolved, observed_unknown, captured_at)
                    if confirmed:
                        team, slots = confirmed
                    else:
                        if perf is not None:
                            perf.add("party", (time.perf_counter() - party_started) * 1000.0)
                        App._show_party_status(self, "身份待确认", team=team, slots=slots)
                        if unresolved != previous_unknown:
                            self._last_unidentified_slots = unresolved
                            labels = {"active_ring": "在场高亮环", "numeric_plaque": "数字键牌",
                                      "key_and_element": "数字键与元素图标"}
                            places = "、".join(
                                f"{index + 1}（{labels.get(occupancy.get(index), '此前有队伍标记')}）"
                                for index in unresolved)
                            self.overlay.show_message(
                                "阵容尚未识别完整",
                                f"头像位 {places} 身份未确认；请等待识别或手动指定整队")
                        return
                self._last_unidentified_slots = ()
                self._auto_refine_pending = None
                names = " / ".join(self.roster.display_name(c) for c in team)
                if perf is not None:
                    perf.add("party", (time.perf_counter() - party_started) * 1000.0)
                    self._trace_write("party", team=team, slots=slots, refined=list(unresolved))
                print(f"[识别] 阵容: {names}")
                if capture is not None and not session.capture_is_current(capture):
                    App._show_auto_party_waiting(self)
                    return
                self._start_with_team(team, slots)
                if (session is not None and self.plan is not None
                        and self.engine is not None):
                    overlay_started = time.perf_counter()
                    self._show_script_overlay(state, paused=not session.active)
                    if perf is not None:
                        perf.add(
                            "overlay",
                            (time.perf_counter() - overlay_started) * 1000.0)
            elif not self._warned_no_template:
                self._warned_no_template = True
                self.overlay.show_message(
                    "未能自动识别阵容",
                    "在主窗口改成手动指定阵容，或见 data/templates/README.md 添加头像模板")
            return

        if session is not None:
            overlay_started = time.perf_counter()
            App._show_planned_party(self, state)
            if not session.active:
                self._show_script_overlay(state, paused=True)
                self._paused_overlay_dirty = False
            else:
                self._show_script_overlay(state)
            if perf is not None:
                perf.add(
                    "overlay",
                    (time.perf_counter() - overlay_started) * 1000.0)
            return

        if self._auto_player is not None and not self._auto_player.active:
            self._show_auto_paused_overlay(state)
            self._paused_overlay_dirty = False
            return

        coach_started = time.perf_counter()
        progress = self.engine.update(state)
        if getattr(self.engine, "finished", False):
            self.overlay.show_message(f"练习完成 · 共 {self.engine.loops} 轮",
                                      "按 F6 重来，按 Esc 返回工作台")
            return
        if perf is not None:
            perf.add("coach", (time.perf_counter() - coach_started) * 1000.0)
        rl_bridge = getattr(self, "_rl_bridge", None)
        if rl_bridge is not None:
            rl_bridge.observe_plan_step(state, progress.step)
        step = progress.step
        if self._auto_player is not None:
            token = self._auto_token(progress)
            if step.kind is StepKind.ACTION and step.char_id:
                owner = self.plan.slot_of(step.char_id)
                char_ok = owner >= 0 and state.current_index == owner
            else:
                char_ok = True   # 切人步骤按数字键；不认识在场角色时也允许重发
            # 角色专属界面可能只保留头像 HUD：动作仍等完整技能栏，切人只要求
            # 能可靠确认当前角色，避免夏空演绎等状态把切人键一起锁死。
            input_visible = state.hud_visible or (
                step.kind is StepKind.SWITCH and state.control_visible)
            self._auto_player.set_context(token, step, input_visible, char_ok)
        overlay_started = time.perf_counter()
        App._show_planned_party(self, state)
        title, next_text, note, total = self._preview_texts()
        warn = progress.warn
        status = f"协奏 {state.concerto * 100:.0f}%"
        if self._auto_player is not None:
            pause = self._auto_player.pause_reason
            if pause:
                warn = (warn + "；" if warn else "") + f"自动打出暂停：{pause}"
                status = f"自动暂停 · {status}"
            else:
                status = f"自动·{self.toggle_key} · {status}"
        self.overlay.set_step(
            title=f"{title}　第 {self.engine.loops + 1} 轮",
            step_text=format_step(progress.step, self.roster),
            hint=progress.hint,
            next_text=next_text,
            warn=warn,
            progress=f"{progress.index + 1}/{total}　{progress.elapsed:.1f}s",
            status=status,
            note=note,
        )
        if perf is not None:
            perf.add("overlay", (time.perf_counter() - overlay_started) * 1000.0)

    _warned_no_template = False

    def _combat_track_text(self, tracks) -> str:
        rows: list[str] = []
        for char_id, label, remaining, return_ends_state in tracks:
            name = self.roster.display_name(char_id)
            marker = "回切会结束" if return_ends_state else "可回切"
            rows.append(f"{name}·{label} {remaining:.1f}s({marker})")
        return "；".join(rows)

    def _show_script_overlay(self, state, *, paused: bool = False) -> None:
        """显示 B 方向脚本运行态：前台动作、后台留场轨与回切约束。"""
        session = getattr(self, "_combat_session", None)
        if session is None or self.plan is None:
            return
        status = session.status()
        title = " / ".join(
            self.roster.display_name(char_id) for char_id in self.plan.team)
        current = self.roster.display_name(status.current_char) if status.current_char else ""
        if not current and state.current_index >= 0:
            char_id = self._char_at_slot(state.current_index)
            if char_id:
                current = self.roster.display_name(char_id)
        action = status.action or "等待前台动作"
        track_text = self._combat_track_text(status.tracks)
        if paused:
            prefix = "已暂停" if self._auto_started_once else "待开始"
            hint = f"{prefix}，按 {self.toggle_key} 继续"
        else:
            hint = f"前台：{current or '识别中'}"
        warn = session.pause_reason
        if warn:
            hint = f"自动打出暂停：{warn}"
        next_text = (
            f"后台留场：{track_text}" if track_text else "后台留场：无")
        progress = f"留场轨 {len(status.tracks)}"
        if status.note:
            progress += f" · 策略：{status.note}"
        auto_state = "待开始" if not self._auto_started_once else (
            "已暂停" if paused else f"自动·{self.toggle_key}")
        self.overlay.set_step(
            title=title,
            step_text=action,
            hint=hint,
            next_text=next_text,
            warn=warn,
            progress=progress,
            status=(
                f"{auto_state} · 协奏 {state.concerto * 100:.0f}%"
                f" · 后台 {len(status.tracks)}"),
            note="",
        )

    def _show_auto_paused_overlay(self, state) -> None:
        """自动打出待开始/已暂停：提示条停当前步骤，不推进教练引擎。"""
        if getattr(self, "_combat_session", None) is not None:
            self._show_script_overlay(state, paused=True)
            return
        if self.engine is None or self.plan is None:
            return
        progress = self.engine.current
        title, next_text, note, total = self._preview_texts()
        if self._auto_started_once:
            hint = f"已暂停，按 {self.toggle_key} 继续"
            prefix = f"已暂停({self.toggle_key})"
        else:
            hint = f"按 {self.toggle_key} 开始自动打出"
            prefix = f"待开始({self.toggle_key})"
        self.overlay.set_step(
            title=f"{title}　第 {self.engine.loops + 1} 轮",
            step_text=format_step(progress.step, self.roster),
            hint=hint,
            next_text=next_text,
            warn="",
            progress=f"{progress.index + 1}/{total}　{progress.elapsed:.1f}s",
            status=f"{prefix} · 协奏 {state.concerto * 100:.0f}%",
            note=note,
        )

    def focus_game(self) -> None:
        """自动打出开始前把游戏窗口提到前台（失败由自动打出的前台检查提示）。"""
        if self._auto_player is not None:
            self._auto_player.focus_game()

    def run(self) -> None:
        self.root.mainloop()

    def stop(self) -> None:
        """退出提示：关掉叠加层和截屏；有主窗口就交还给它，没有就关掉自己的 root。"""
        if self._closed:
            return
        self._closed = True
        self._running = False
        # Revoke input before waiting for the hotkey or any other worker.
        if self._auto_player is not None:
            try:
                self._auto_player.set_active(False)
            except Exception:
                pass
        if getattr(self, "_trial_timer", None) is not None:
            self._trial_timer.cancel()
            self._trial_timer = None
            if self._trial_after_id is not None:
                try:
                    self.root.after_cancel(self._trial_after_id)
                except tk.TclError:
                    pass
                self._trial_after_id = None
            self._trace_write("trial_stop")
        if self._after_id is not None:
            try:
                self.root.after_cancel(self._after_id)
            except Exception:  # pragma: no cover
                pass
            self._after_id = None
        for sequence in self._bound_sequences:
            try:
                ident = getattr(self, "_binding_ids", {}).get(sequence)
                if ident:
                    self.root._unbind(("bind", "all", sequence), ident)
                else:
                    self.root.unbind_all(sequence)
            except Exception:  # pragma: no cover
                pass
        self._bound_sequences.clear()
        if getattr(self, "_previous_callback", None) is not None:
            self.root.report_callback_exception = self._previous_callback
        if self._hotkey is not None:
            try:
                self._hotkey.stop()
            except Exception:  # pragma: no cover
                pass
            self._hotkey = None
        if getattr(self, "_rl_controller", None) is not None:
            try:
                self._rl_controller.stop()
            except Exception:
                pass
        if self._auto_player is not None:
            try:
                self._auto_player.stop()
            except Exception:  # pragma: no cover
                pass
        if getattr(self, "_rl_demo", None) is not None:
            try:
                self._rl_demo.stop()
            except Exception:  # pragma: no cover
                pass
            self._rl_demo = None
        if self._perf is not None:
            try:
                self._perf.flush()
            except Exception:
                pass
        if self.capture:
            try:
                self.capture.close()
            except Exception:
                pass
        try:
            self.overlay.destroy()
        except Exception:  # pragma: no cover
            pass
        if self._on_stop is not None:
            self._on_stop()
        elif self._own_root:
            try:
                self.root.destroy()
            except Exception:  # pragma: no cover
                pass


def rover_elements(roster) -> dict[str, str]:
    """{元素: 漂泊者形态 id}：四个形态头像是同一张图，靠元素图标定形态。"""
    return {char.element: char.id for char in roster.all()
            if char.id.startswith("rover-")}


def run_identify(image_path: str, roster) -> int:
    """用一张截图识别阵容并打印结果（不开界面）。"""
    frame = read_image(image_path)
    if frame is None:
        print(f"读不到图片: {image_path}", file=sys.stderr)
        return 1
    layout = Layout(frame.shape[1], frame.shape[0])
    if layout.is_narrow:
        print("画面比 16:9 窄，HUD 坐标会错位，识别结果不可信",
              file=sys.stderr)
    found = identify_team(frame, layout, load_templates(DATA / "templates"),
                          rover_elements(roster))
    if not found:
        print("认不出阵容（没有模板，或 HUD 不在画面上）")
        return 1
    ids, slots = found
    for cid, slot in zip(ids, slots):
        print(f"头像位 {slot + 1}: {roster.display_name(cid)}（{cid}）")
    return 0


def run_selftest(roster, monitor: int = 1) -> int:
    """检查运行环境：Python 版本、角色库、头像模板、截屏后端。"""
    ok = True
    version = f"{sys.version_info[0]}.{sys.version_info[1]}"
    need = f"{MIN_PYTHON[0]}.{MIN_PYTHON[1]}"
    if sys.version_info >= MIN_PYTHON:
        print(f"Python: {version}")
    else:
        ok = False
        print(f"Python: {version}（需要 {need} 以上）")

    print(f"角色库: {len(roster.chars)} 个角色，{len(roster.errors)} 个加载错误")
    for error in roster.errors:
        print(f"  [错误] {error}")
    if roster.errors:
        ok = False

    templates = load_templates(DATA / "templates")
    covered = {name for name, _ in templates}
    print(f"头像模板: {len(templates)} 张，覆盖 {len(covered)} 个角色")
    if not templates:
        print("  [提示] 没有模板时只能用 --team 手动指定阵容")

    try:
        capture = ScreenCapture(monitor=monitor)
    except CaptureError as exc:
        print(f"截屏: 失败（{exc}）")
        return 1
    try:
        frame = capture.grab()
        size = f"{frame.shape[1]}x{frame.shape[0]}"
        if int(frame.max()) == 0:
            print(f"截屏: {capture.backend} 可用，当前屏幕 {size}，但画面是全黑的"
                  "（游戏若是独占全屏请改成无边框窗口；锁屏或熄屏时也会这样）")
        elif Layout(frame.shape[1], frame.shape[0]).is_narrow:
            print(f"截屏: {capture.backend} 可用，当前屏幕 {size}"
                  "（比 16:9 窄，HUD 坐标会错位）")
        else:
            print(f"截屏: {capture.backend} 可用，当前屏幕 {size}")
    except Exception as exc:  # 截屏失败是环境问题，报出来就行
        ok = False
        print(f"截屏: 失败（{exc}）")
    finally:
        capture.close()
    return 0 if ok else 1


def ensure_streams() -> None:
    """无控制台的窗口程序里 stdout/stderr 是 None，换成空设备免得打印报错。"""
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    ensure_streams()
    parser = argparse.ArgumentParser(
        description="鸣潮手搓练习辅助",
        epilog="离线工具请使用 python -m wwguide --axis-tool --help。"
               "导出示例可运行 python -m wwguide --axis-tool card --output demo.html。")
    parser.add_argument("--version", action="version",
                        version=f"wwguide {__version__}")
    parser.add_argument("--team",
                        help="手动指定阵容，逗号分隔，按 HUD 头像位从上到下写"
                             "（角色 id 或中文名）")
    parser.add_argument("--team-slots", help=argparse.SUPPRESS)
    parser.add_argument("--plan-only", metavar="TEAM",
                        help="只打印轴文本，不启动界面")
    parser.add_argument("--identify", metavar="IMAGE",
                        help="用一张截图识别阵容并打印结果，不开界面")
    parser.add_argument("--shot", metavar="IMAGE",
                        help="用一张截图代替实时截屏来跑界面（调试用）")
    parser.add_argument("--monitor", type=int, default=1,
                        help="截第几个显示器（默认 1；多屏时游戏不在主屏用这个）")
    parser.add_argument("--region", metavar="X,Y,W,H",
                        help="只截这块屏幕区域（窗口模式时填游戏画面在屏幕上的位置和大小）")
    parser.add_argument("--auto", action="store_true",
                        help="主窗口预先勾选「自动打出」（模拟按键，需管理员权限）")
    parser.add_argument("--auto-start", action="store_true",
                        help=argparse.SUPPRESS)   # 提权重启后自动开始
    parser.add_argument("--trial-seconds", type=int, metavar="N",
                        help="为本次自动打出设置 1 到 60 秒上限，结束后退出并记录性能")
    parser.add_argument("--perf", action="store_true",
                        help="每 120 帧输出一行性能遥测（默认关闭）")
    parser.add_argument("--rl-record", metavar="FILE",
                        help="把真实画面状态和当前动作只读记录到 JSONL")
    parser.add_argument("--rl-demo", metavar="FILE",
                        help="只读录制你本人的战斗按键示范（不向游戏发送输入）")
    parser.add_argument("--rl-model", metavar="FILE",
                        help="显式加载 21 维实时策略并参与自动打出（需 --auto）")
    parser.add_argument("--rl-min-confidence", type=float, default=0.65,
                        help="实时策略最低置信度，低于它只等待不按键")
    parser.add_argument("--axis", metavar="FILE",
                        help="加载本地自定义轴（JSON、文本、CSV）；提示或自动打出都可使用")
    parser.add_argument("--selftest", action="store_true",
                        help="检查运行环境：Python 版本、角色库、头像模板、截屏后端")
    parser.add_argument("--list", action="store_true", help="列出角色库")
    args = parser.parse_args(argv)
    if args.trial_seconds is not None:
        if not args.auto or not 1 <= args.trial_seconds <= 60:
            parser.error("--trial-seconds 需要 --auto 且秒数须在 1 到 60 之间")
        if args.shot or args.rl_demo or args.rl_record or args.rl_model:
            parser.error("限时实测只支持本地排轴，不支持静态图片、录制或实时模型")
        args.perf = True

    roster = load_roster(DATA / "roster")
    if args.list:
        for char in roster.all():
            print(f"{char.id:14s} {char.name_cn:6s} {char.element:9s} "
                  f"{char.role:9s} {char.confidence}")
        for error in roster.errors:
            print(f"[错误] {error}", file=sys.stderr)
        return 1 if roster.errors else 0

    if args.selftest:
        return run_selftest(roster, monitor=args.monitor)
    if args.identify:
        return run_identify(args.identify, roster)
    if args.plan_only is not None:
        return print_plan(resolve_team(args.plan_only, roster), roster)

    team = resolve_team(args.team, roster) if args.team is not None else None
    team_slots = None
    if args.team_slots is not None:
        try:
            team_slots = [int(part) - 1 for part in args.team_slots.split(",")]
        except ValueError:
            parser.error("--team-slots 需要以逗号分隔的头像位编号（1 至 3）")
        if (team is None or len(team_slots) != len(team)
                or len(set(team_slots)) != len(team_slots)
                or any(not 0 <= slot < 3 for slot in team_slots)):
            parser.error("--team-slots 必须与 --team 一一对应，使用互不重复的头像位编号（1 至 3）")
    if _TK_ERROR is not None:
        print(f"开不了界面：{_TK_ERROR}\n{tkinter_hint()}", file=sys.stderr)
        return 1
    region = parse_region(args.region)
    from wwguide.ui.main_window import MainWindow

    MainWindow(roster, team_ids=team, monitor=args.monitor, region=region,
               frame_path=args.shot, auto_input=args.auto,
               auto_start=args.auto_start and args.auto,
               perf=args.perf, rl_record=args.rl_record,
               rl_demo=args.rl_demo,
               rl_model=args.rl_model,
               rl_min_confidence=args.rl_min_confidence,
               axis_file=args.axis, trial_seconds=args.trial_seconds,
               team_slots=team_slots).run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
