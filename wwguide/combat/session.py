"""本地战斗与实时策略共用的单线程执行会话及输入保护。"""

from __future__ import annotations

from dataclasses import dataclass, field
import math
import threading
import time
import traceback
from typing import Callable

from wwguide.auto_input import GameFocusGuard, InputSender
from wwguide.roster.loader import Roster
from wwguide.vision.state import GameState


SEND_RETRY_BASE = 0.1
SEND_RETRY_MAX = 1.0
SEND_READY_TIMEOUT = 2.0
MAX_FRAME_AGE = 0.75
CONTROL_FRAME_WAIT_REASON = "等待新的战斗画面，请保持当前角色头像栏可见"
SCRIPT_ERROR_BACKOFF_BASE = 0.2
SCRIPT_ERROR_BACKOFF_MAX = 2.0


@dataclass(frozen=True)
class BattleView:
    state: GameState
    revision: int
    at: float
    frame: object | None = None
    layout: object | None = None
    team_generation: int = 0
    captured_at: float = 0.0
    published_at: float = 0.0


@dataclass(frozen=True)
class CaptureContext:
    generation: int
    focus_generation: int
    wall_at: float


@dataclass
class BattleStatus:
    action: str = "待命"
    current_char: str = ""
    tracks: list[tuple[str, str, float, bool]] = field(default_factory=list)
    note: str = ""


class LocalKeyReleaseError(RuntimeError):
    """A local action sent a down event but could not confirm its up event."""


@dataclass
class LocalInput:
    source: str
    op: str
    char_id: str
    slot: int
    revision: int = 0
    state: GameState | None = None
    team: tuple[str, ...] = ()
    team_generation: int = 0
    started_at: float = 0.0
    release_failed: bool = False
    lost_control_revision: int = 0
    released: bool = False


class ScriptedBattleSession:
    """仅运行显式装入的本地任务，外部策略独占输入时工作线程休眠。"""

    def __init__(
        self,
        roster: Roster,
        sender=None,
        guard=None,
        stop_event=None,
        monotonic: Callable[[], float] = time.monotonic,
        on_status: Callable[[BattleStatus], None] | None = None,
        on_event: Callable[..., None] | None = None,
    ) -> None:
        self.roster = roster
        self._sender = sender if sender is not None else InputSender()
        self._guard = guard if guard is not None else GameFocusGuard()
        self._stop = stop_event or threading.Event()
        self._monotonic = monotonic
        self._on_status = on_status
        self._on_event = on_event
        self._lock = threading.Condition(threading.RLock())
        self._input_lock = threading.Lock()
        self._context_lock = threading.RLock()
        self._transitioning = False
        self._external_control = False
        self._rl_policy_active = False
        self._input_after_revision = 0
        self._published_wall = 0.0
        self._last_capture_wall = float("-inf")
        self._capture_focused = False
        self._focus_generation = 0
        self._capture_focus_reason = ""
        self._team_conflict = ""
        self._status_notify_lock = threading.RLock()
        self._thread: threading.Thread | None = None
        self._running = False
        self._active = True
        self._generation = 0
        self._team_ids: list[str] = []
        self._slots: list[int] = []
        self._team_generation = 0
        self._revision = 0
        self._latest: BattleView | None = None
        self._paused_total = 0.0
        self._paused_since: float | None = None
        self._auto_pause_tokens: set[str] = set()
        self._pause_reason = ""
        self._send_pause_reason = ""
        self._status = BattleStatus()
        self._task = None
        self._send_failures = 0
        self._last_ready_wall = 0.0
        self._last_input_revision = 0
        self._consecutive_errors = 0
        self._held_keys: dict[str, int] = {}
        self._custom_axis = None
        self._local_plan = None

    @property
    def active(self) -> bool:
        with self._lock:
            return self._active

    @property
    def running(self) -> bool:
        with self._lock:
            return self._running and not self._stop.is_set()

    @property
    def thread_alive(self) -> bool:
        thread = self._thread
        return bool(thread is not None and thread.is_alive())

    @property
    def team_generation(self) -> int:
        with self._lock:
            return self._team_generation

    @property
    def input_generation(self) -> int:
        with self._lock:
            return self._generation

    @property
    def pause_reason(self) -> str:
        with self._lock:
            return self._team_conflict or self._pause_reason

    @pause_reason.setter
    def pause_reason(self, value: str) -> None:
        with self._lock:
            self._pause_reason = str(value or "")

    @property
    def last_input_revision(self) -> int:
        with self._lock:
            return self._last_input_revision

    def _clock_should_pause_locked(self) -> bool:
        return (not self._active) or bool(self._auto_pause_tokens)

    def _sync_clock_pause_locked(self, wall_now: float) -> None:
        should_pause = self._clock_should_pause_locked()
        if should_pause and self._paused_since is None:
            self._paused_since = wall_now
        elif not should_pause and self._paused_since is not None:
            self._paused_total += max(0.0, wall_now - self._paused_since)
            self._paused_since = None

    def _set_auto_pause_locked(self, token: str, paused: bool) -> None:
        wall_now = self._monotonic()
        if paused:
            self._auto_pause_tokens.add(token)
        else:
            self._auto_pause_tokens.discard(token)
        self._sync_clock_pause_locked(wall_now)

    def set_active(self, active: bool) -> None:
        next_active = bool(active)
        with self._lock:
            if (next_active and self._team_conflict) or next_active == self._active:
                return
            wall_now = self._monotonic()
            self._active = next_active
            self._input_after_revision = self._revision
            self._generation += 1
            self._sync_clock_pause_locked(wall_now)
            self._lock.notify_all()
        if not next_active:
            self._release_all()

    def toggle_active(self) -> bool:
        self.set_active(not self.active)
        return self.active

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            if self._stop.is_set():
                return
            self._running = True
            self._thread = threading.Thread(
                target=self._run, name="wwguide-combat-script", daemon=True)
            self._lock.notify_all()
            self._thread.start()

    def stop(self) -> None:
        with self._lock:
            self._running = False
            self._stop.set()
            self._generation += 1
            self._auto_pause_tokens.clear()
            self._sync_clock_pause_locked(self._monotonic())
            self._lock.notify_all()
        self._release_all()
        thread = self._thread
        if thread is threading.current_thread():
            return
        if thread is not None and thread.is_alive():
            thread.join(timeout=1.2)
        if thread is not None and thread.is_alive():
            self._release_all()
            thread.join(timeout=0.5)

    def focus_game(self) -> bool:
        try:
            return bool(self._guard.focus())
        except Exception:
            return False

    def _reset_locked(self, *, discard_task: bool) -> None:
        self._generation += 1
        self._input_after_revision = self._revision
        self._latest = None
        if discard_task:
            self._task = self._custom_axis = self._local_plan = None
            self._status = BattleStatus()
        self._send_failures = 0
        self._consecutive_errors = 0
        self._pause_reason = self._send_pause_reason = ""
        self._auto_pause_tokens.clear()
        self._sync_clock_pause_locked(self._monotonic())
        self._lock.notify_all()

    def _bind_team_locked(self, ids: list[str], slots: list[int]) -> None:
        if ids != self._team_ids or slots != self._slots:
            self._team_ids = list(ids)
            self._slots = list(slots)
            self._team_generation += 1

    def _change_context(
        self, *, team=None, axis=None, plan=None, external=None,
        discard_task: bool = True, clear_only: str | None = None,
    ) -> None:
        with self._context_lock:
            with self._lock:
                if team is not None and team == (self._team_ids, self._slots):
                    return
                if external is not None and external == self._external_control:
                    return
                if clear_only and getattr(self._task, "source", None) != clear_only:
                    return
                if self._external_control and (axis is not None or plan is not None):
                    raise RuntimeError("请先停用实时策略，再装入本地战斗任务")
                self._transitioning = True
                self._reset_locked(discard_task=discard_task)
                if team is not None:
                    self._bind_team_locked(*team)
                if external is not None:
                    self._external_control = self._rl_policy_active = external
            try:
                self._release_all()
                if axis is not None:
                    from wwguide.combat.local_axis import LocalAxisRunner
                    from wwguide.custom_axis import validate_playable_axis

                    axis = validate_playable_axis(axis, self.roster)
                    task = LocalAxisRunner(self, axis)
                elif plan is not None:
                    from wwguide.combat.local_plan import LocalPlanRunner

                    task = LocalPlanRunner(self, plan)
                else:
                    return
                with self._lock:
                    self._bind_team_locked(task.team, task.slots)
                    self._input_after_revision = self._revision
                    self._latest = None
                    self._custom_axis = axis
                    self._local_plan = plan
                    self._task = task
            finally:
                with self._lock:
                    self._transitioning = False
                    self._lock.notify_all()

    def clear_context(self) -> None:
        self._change_context()

    def invalidate_snapshot(self) -> None:
        """截帧失败时释放按键并等待新画面，保留当前步骤。"""
        self._change_context(discard_task=False)

    def block_team(self, reason: str, *, capture: CaptureContext) -> bool:
        """Discard the old mapping and latch inactive until an explicit rescan."""
        with self._context_lock, self._input_lock:
            with self._lock:
                if self._team_conflict or not self._capture_current_locked(capture):
                    return False
                self._team_conflict = reason
                self._active = False
                self._reset_locked(discard_task=True)
                self._bind_team_locked([], [])
            self._release_all_locked()
        return True

    def clear_team_conflict(self) -> None:
        """A rescan may replace the mapping. Starting still requires its own toggle."""
        with self._lock:
            self._team_conflict = ""

    def set_external_control(self, enabled: bool) -> None:
        self._change_context(external=bool(enabled))

    def load_axis(self, axis) -> None:
        if axis is None:
            self.clear_context()
            raise ValueError("未指定自定义轴")
        self._change_context(axis=axis)

    def clear_axis(self) -> None:
        self._change_context(clear_only="local_axis")

    def load_local_plan(self, plan) -> None:
        if plan is None:
            self.clear_context()
            raise ValueError("未指定本地战斗计划")
        self._change_context(plan=plan)

    def clear_local_plan(self) -> None:
        self._change_context(clear_only="local_plan")

    def set_team(self, team_ids: list[str], slots: list[int] | None = None) -> None:
        ids = list(team_ids)
        slot_list = list(slots) if slots is not None else list(range(len(ids)))
        self._change_context(team=(ids, slot_list))

    def clear_team(self) -> None:
        self.set_team([])

    def begin_capture(self) -> CaptureContext | None:
        with self._lock:
            if self._stop.is_set():
                return None
            generation = self._generation
        if not self._check_capture_focus():
            return None
        with self._lock:
            return CaptureContext(generation, self._focus_generation, time.monotonic())

    def _check_capture_focus(self) -> bool:
        focused, reason = self._check_guard()
        with self._lock:
            lost = self._capture_focused and not focused
            if focused:
                self._capture_focused = True
                if self._pause_reason == self._capture_focus_reason:
                    self._pause_reason = ""
                self._capture_focus_reason = ""
            else:
                self._guard_lost_locked(reason)
                self._capture_focus_reason = reason
        if lost:
            self._release_all()
        return focused

    def _capture_current_locked(self, capture: CaptureContext) -> bool:
        return (not self._stop.is_set() and not self._transitioning
                and capture.generation == self._generation
                and capture.focus_generation == self._focus_generation
                and self._capture_focused and capture.wall_at > self._last_capture_wall
                and 0.0 <= time.monotonic() - capture.wall_at <= MAX_FRAME_AGE)

    def capture_is_current(self, capture: CaptureContext) -> bool:
        if not self._check_capture_focus():
            return False
        with self._lock:
            return self._capture_current_locked(capture)

    def update_snapshot(
        self,
        state: GameState,
        *,
        frame=None,
        layout=None,
        at: float | None = None,
        captured_at: float | None = None,
        capture: CaptureContext | None = None,
    ) -> BattleView | None:
        with self._lock:
            if self._team_conflict:
                return None
            if capture is not None:
                if not self._capture_current_locked(capture):
                    return None
                self._last_capture_wall = capture.wall_at
            battle_now = (
                self._battle_time_locked() if at is None else float(at)
            )
            capture_time = (
                battle_now
                if captured_at is None
                else float(captured_at)
            )
            self._revision += 1
            view = BattleView(
                state=state, revision=self._revision, at=battle_now,
                frame=frame, layout=layout,
                team_generation=self._team_generation,
                captured_at=capture_time,
                published_at=battle_now)
            self._latest = view
            self._published_wall = time.monotonic()
            self._lock.notify_all()
            return view

    # ---- 战斗时钟（暂停期间冻结）----

    def _battle_time_locked(self) -> float:
        wall_now = self._monotonic()
        paused = self._paused_total
        if self._paused_since is not None:
            paused += max(0.0, wall_now - self._paused_since)
        return wall_now - paused

    def now(self) -> float:
        with self._lock:
            return self._battle_time_locked()

    def wall_now(self) -> float:
        """真实墙钟，用于限制单个动作的端到端最长时间。

        自动暂停会冻结战斗时钟，但不应让发送失败后的 2/7/8 秒动作上限
        变成无限等待。手动暂停仍由 ``wait_active`` 在动作入口阻塞。
        """
        return time.monotonic()

    def revision(self) -> int:
        with self._lock:
            return self._revision

    @property
    def invalidated_through_revision(self) -> int:
        """Snapshots at or below this revision are no longer usable."""
        with self._lock:
            return self._input_after_revision

    def latest(self) -> BattleView | None:
        with self._lock:
            return self._latest

    def wait_next(
        self,
        after_revision: int,
        timeout: float = 0.5,
        *,
        require_control: bool = False,
    ) -> BattleView | None:
        timeout = max(0.0, float(timeout))
        deadline = self.now() + timeout
        wall_deadline = time.monotonic() + timeout
        manual_pause_started: float | None = None
        manual_paused_total = 0.0
        with self._lock:
            while self._running and not self._stop.is_set():
                if not self._active:
                    if manual_pause_started is None:
                        manual_pause_started = time.monotonic()
                    self._lock.wait(0.05)
                    continue
                if manual_pause_started is not None:
                    manual_paused_total += max(
                        0.0, time.monotonic() - manual_pause_started)
                    manual_pause_started = None
                if self._latest is not None and self._latest.revision > after_revision:
                    view = self._latest
                    if not require_control or view.state.input_visible:
                        return view
                remaining = deadline - self._battle_time_locked()
                if remaining <= 0:
                    return None
                wait_time = remaining
                if self._auto_pause_tokens:
                    wall_remaining = (
                        wall_deadline + manual_paused_total - time.monotonic())
                    if wall_remaining <= 0:
                        return None
                    wait_time = min(wait_time, wall_remaining)
                self._lock.wait(min(wait_time, 0.05))
        return None

    def wait_active(self) -> bool:
        with self._lock:
            while self._running and not self._stop.is_set():
                if self._active:
                    return True
                self._lock.wait(0.1)
        return False

    def sleep(
        self, seconds: float, *, expected_generation: int | None = None,
    ) -> bool:
        delay = max(0.0, float(seconds))
        if expected_generation is not None:
            return self._wait_wall(delay, expected_generation=expected_generation)
        if delay <= 0:
            return self._running and not self._stop.is_set()
        deadline = self.now() + delay
        wall_deadline = time.monotonic() + delay
        manual_pause_started: float | None = None
        manual_paused_total = 0.0
        with self._lock:
            while self._running and not self._stop.is_set():
                if not self._active:
                    if manual_pause_started is None:
                        manual_pause_started = time.monotonic()
                    self._lock.wait(0.05)
                    continue
                if manual_pause_started is not None:
                    manual_paused_total += max(
                        0.0, time.monotonic() - manual_pause_started)
                    manual_pause_started = None
                remaining = deadline - self._battle_time_locked()
                if remaining <= 0:
                    return True
                wait_time = remaining
                if self._auto_pause_tokens:
                    wall_remaining = (
                        wall_deadline + manual_paused_total - time.monotonic())
                    if wall_remaining <= 0:
                        return True
                    wait_time = min(wait_time, wall_remaining)
                self._lock.wait(min(wait_time, 0.05))
        return False

    def _wait_wall(
        self,
        seconds: float,
        *,
        team_generation: int | None = None,
        expected_generation: int | None = None,
    ) -> bool:
        deadline = time.monotonic() + max(0.0, float(seconds))
        with self._lock:
            while self._running and not self._stop.is_set():
                if (expected_generation is not None
                        and not self._input_valid_locked(expected_generation)):
                    return False
                if (team_generation is not None
                        and self._team_generation != team_generation):
                    return False
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return True
                self._lock.wait(min(remaining, 0.05))
        return False

    # ---- 状态与输入 ----

    def set_status(
        self,
        action: str,
        current_char: str,
        tracks: list[tuple[str, str, float, bool]] | None = None,
        note: str = "",
        *,
        expected_generation: int | None = None,
    ) -> None:
        status = BattleStatus(
            action=action, current_char=current_char,
            tracks=list(tracks or []), note=note)
        with self._status_notify_lock:
            with self._lock:
                if expected_generation is not None and expected_generation != self._generation:
                    return
                self._status = status
            if self._on_status is not None:
                try:
                    self._on_status(status)
                except Exception:
                    pass

    def status(self) -> BattleStatus:
        with self._lock:
            return BattleStatus(
                action=self._status.action,
                current_char=self._status.current_char,
                tracks=list(self._status.tracks),
                note=self._status.note,
            )

    def _notify_event(self, kind: str, **data) -> None:
        if self._on_event is None:
            return
        try:
            self._on_event(kind, **data)
        except Exception:
            pass

    def _release_all_locked(self) -> bool:
        had_held_keys = bool(self._held_keys)
        self._held_keys.clear()
        if had_held_keys:
            with self._lock:
                self._generation += 1
                self._lock.notify_all()
        try:
            self._sender.release_all()
        except Exception:
            pass
        return had_held_keys

    def _release_all(self) -> bool:
        with self._input_lock:
            had_held_keys = self._release_all_locked()
        return had_held_keys

    def _check_guard(self) -> tuple[bool, str]:
        try:
            return self._guard.check()
        except Exception as exc:
            return False, f"检查游戏窗口失败：{exc}"

    def _usable_view_locked(
        self, require_control: bool, after_revision: int = 0,
    ) -> BattleView | None:
        view = self._latest
        if (view is None or view.team_generation != self._team_generation
                or view.revision <= max(after_revision, self._input_after_revision)):
            return None
        state = view.state
        if require_control and (
                not state.input_visible
                or state.current_index not in (0, 1, 2)
                or (self._slots and state.current_index not in self._slots)):
            return None
        try:
            ages = (
                self._battle_time_locked() - view.captured_at,
                view.published_at - view.captured_at,
                time.monotonic() - self._published_wall
                + view.published_at - view.captured_at,
                time.time() - float(state.frame_time) if state.frame_time else 0.0,
            )
        except (TypeError, ValueError, OverflowError):
            return None
        if any(not 0.0 <= age <= MAX_FRAME_AGE for age in ages):
            return None
        return view

    def _guard_lost_locked(self, reason: str) -> None:
        if self._capture_focused:
            self._capture_focused = False
            self._focus_generation += 1
            self._latest = None
        self._pause_reason = reason
        if self._task is not None or self._external_control:
            self._input_after_revision = self._revision
        self._lock.notify_all()

    def wait_send_ready(
        self,
        *,
        require_control: bool = True,
        timeout: float | None = SEND_READY_TIMEOUT,
        expected_generation: int | None = None,
        after_revision: int = 0,
    ) -> BattleView | None:
        deadline = (math.inf if timeout is None
                    else time.monotonic() + max(0.0, float(timeout)))
        start_team = self.team_generation
        guard_token = f"guard:{threading.get_ident()}"
        frame_token = f"control-frame:{threading.get_ident()}"
        # Local execution has an indefinite readiness wait. Short-lived per-input
        # and post-action confirmation waits keep their original timeout behavior.
        report_frame_wait = timeout is None and require_control and not after_revision
        reported_frame_wait = False
        guard_reason = ""
        try:
            while True:
                with self._lock:
                    if (not self._running or self._stop.is_set()
                            or self._team_generation != start_team
                            or (expected_generation is not None
                                and not self._input_valid_locked(expected_generation))):
                        return None
                    if not self._active or self._transitioning:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            return None
                        self._lock.wait(min(remaining, 0.05))
                        continue
                    generation = self._generation
                ok, reason = self._check_guard()
                if not ok:
                    with self._input_lock:
                        with self._lock:
                            if not self._input_valid_locked(generation):
                                return None
                            guard_reason = reason
                            self._guard_lost_locked(reason)
                            self._set_auto_pause_locked(guard_token, True)
                        self._release_all_locked()
                with self._lock:
                    if not self._input_valid_locked(generation):
                        return None
                    if ok:
                        if guard_reason and self._pause_reason == guard_reason:
                            self._pause_reason = ""
                        guard_reason = ""
                        self._set_auto_pause_locked(guard_token, False)
                        view = self._usable_view_locked(require_control, after_revision)
                        if view is not None:
                            self._set_auto_pause_locked("send", False)
                            self._last_ready_wall = time.monotonic()
                            return view
                        if report_frame_wait:
                            if not self._pause_reason:
                                self._pause_reason = CONTROL_FRAME_WAIT_REASON
                                reported_frame_wait = True
                            self._set_auto_pause_locked(frame_token, True)
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        return None
                    self._lock.wait(min(remaining, 0.05))
        finally:
            with self._lock:
                self._set_auto_pause_locked(guard_token, False)
                if report_frame_wait:
                    self._set_auto_pause_locked(frame_token, False)
                    if (reported_frame_wait
                            and self._pause_reason == CONTROL_FRAME_WAIT_REASON):
                        self._pause_reason = ""

    def _input_valid_locked(self, generation: int) -> bool:
        return (self._running and not self._stop.is_set()
                and self._active and not self._transitioning
                and self._generation == generation)

    def local_generation(self, task) -> int | None:
        with self._lock:
            if (self._task is task and not self._external_control
                    and self._input_valid_locked(self._generation)):
                return self._generation
            return None

    def _down_bound(
        self,
        key: str,
        *,
        require_control: bool = True,
        expected_generation: int | None = None,
        expected_slot: int | None = None,
        local_input: LocalInput | None = None,
    ) -> tuple[bool, int | None]:
        if expected_generation is None:
            expected_generation = self.input_generation
        if self.wait_send_ready(
                require_control=require_control,
                expected_generation=expected_generation,
                timeout=0.25 if local_input is not None else SEND_READY_TIMEOUT) is None:
            return False, None
        success_event: dict | None = None
        failure_event: dict | None = None
        team_generation = 0
        generation: int | None = None
        with self._input_lock:
            focused, reason = self._check_guard()
            with self._lock:
                generation = self._generation
                if (generation != expected_generation
                        or not self._input_valid_locked(generation)
                        or key in self._held_keys):
                    return False, None
                if not focused:
                    self._guard_lost_locked(reason)
                    return False, None
                snapshot = self._usable_view_locked(require_control)
                if (snapshot is None or (expected_slot is not None
                        and snapshot.state.current_index != expected_slot)):
                    return False, None
                if local_input is not None and (
                        self._external_control or self._task is None
                        or self._task.source != local_input.source):
                    return False, None
                team_generation = self._team_generation
                ready_at = self._last_ready_wall or time.monotonic()
                battle_now = self._battle_time_locked()
                snapshot_age_ms = max(0.0, (battle_now - snapshot.captured_at) * 1000.0)
                publish_to_down_ms = max(0.0, (battle_now - snapshot.published_at) * 1000.0)
                if local_input is not None:
                    local_input.revision = snapshot.revision
                    local_input.state = snapshot.state
                    local_input.team = tuple(self._team_ids)
                    local_input.team_generation = team_generation
                    local_input.started_at = time.monotonic()
            ok = False
            exception_message = ""
            try:
                ok = bool(self._sender.down(key))
            except Exception as exc:
                exception_message = f"自动打出出错：{type(exc).__name__}"
            with self._lock:
                still_valid = (
                    self._input_valid_locked(generation)
                    and self._team_generation == team_generation
                )
                if ok and still_valid:
                    self._held_keys[key] = generation
                    self._last_input_revision = snapshot.revision
                    self._send_failures = 0
                    self._pause_reason = ""
                    self._send_pause_reason = ""
                    self._set_auto_pause_locked("send", False)
                    success_event = {
                        "key": key,
                        "revision": snapshot.revision,
                        "ready_to_down_ms": max(
                            0.0, (time.monotonic() - ready_at) * 1000.0),
                        "snapshot_age_ms": snapshot_age_ms,
                        "publish_to_down_ms": publish_to_down_ms,
                    }
                elif still_valid:
                    self._send_failures += 1
                    shift = min(self._send_failures - 1, 6)
                    delay = min(
                        SEND_RETRY_BASE * (2 ** shift), SEND_RETRY_MAX)
                    reason = (
                        exception_message
                        or getattr(self._sender, "last_error", "")
                        or "发送按键失败"
                    )
                    self._pause_reason = reason
                    self._send_pause_reason = reason
                    self._set_auto_pause_locked("send", True)
                    failure_event = {
                        "key": key,
                        "failures": self._send_failures,
                        "delay": delay,
                        "reason": reason,
                    }
                self._lock.notify_all()
            if success_event is None:
                try:
                    self._sender.up(key)
                except Exception:
                    pass
        if success_event is not None:
            self._notify_event("down", **success_event)
            return True, generation
        if failure_event is not None:
            self._notify_event("send_failure", **failure_event)
            self._wait_wall(
                failure_event["delay"], team_generation=team_generation,
                expected_generation=generation)
        return False, None

    def clear_transient_pause(self, token: str = "send") -> None:
        """释放指定自动暂停；动作超时或脚本异常后调用，避免时钟一直冻结。"""
        with self._lock:
            self._set_auto_pause_locked(token, False)
            if (self._send_pause_reason
                    and self._pause_reason == self._send_pause_reason):
                if not self._auto_pause_tokens:
                    self._pause_reason = ""
                self._send_pause_reason = ""
            self._lock.notify_all()

    def down(self, key: str, *, require_control: bool = True) -> bool:
        ok, _generation = self._down_bound(
            key, require_control=require_control)
        return ok

    def _up_bound(
        self, key: str, generation: int | None = None, *,
        local_input: LocalInput | None = None,
    ) -> bool:
        with self._input_lock:
            if generation is not None and self._held_keys.get(key) != generation:
                return False
            try:
                released = self._sender.up(key) is not False
            except Exception:
                released = False
            if not released:
                if local_input is not None:
                    local_input.release_failed = True
                self._release_all_locked()
                with self._lock:
                    self._pause_reason = "松开按键失败，请检查游戏窗口"
                    self._input_after_revision = self._revision
                return False
            self._held_keys.pop(key, None)
            with self._lock:
                return generation is None or self._input_valid_locked(generation)

    def up(self, key: str) -> None:
        self._up_bound(key)

    def is_key_held(self, key: str) -> bool:
        with self._input_lock:
            return key in self._held_keys

    def _wait_for_bound_input(
        self, generation: int, seconds: float, *,
        until: Callable[[GameState], bool] | None = None,
        require_control: bool = False,
        expected_slot: int | None = None,
        after_revision: int = 0,
        local_input: LocalInput | None = None,
    ) -> bool:
        duration = max(0.0, float(seconds))
        deadline = self.now() + duration
        wall_deadline = time.monotonic() + duration
        while True:
            focused, reason = self._check_guard()
            with self._lock:
                if not self._input_valid_locked(generation):
                    return False
                if not focused:
                    self._guard_lost_locked(reason)
                    return False
                view = self._usable_view_locked(require_control)
                if view is None:
                    # Distinguish a fresh but temporarily unreadable portrait
                    # from a stale frame, lost focus or a different character.
                    raw = self._usable_view_locked(False, after_revision)
                    if (local_input is not None and require_control and raw is not None
                            and raw.state.current_index < 0):
                        local_input.lost_control_revision = raw.revision
                    return False
                if expected_slot is not None and view.state.current_index != expected_slot:
                    return False
                remaining = min(deadline - self._battle_time_locked(),
                                wall_deadline - time.monotonic())
                if remaining <= 0:
                    return True
                if until is None or view.revision <= after_revision:
                    self._lock.wait(min(remaining, 0.04))
                    continue
                after_revision = view.revision
            if until(view.state):
                return True

    def wait_bound_input(self, generation: int, seconds: float) -> bool:
        """等待固定输入代次内的战斗时间；暂停或强制松键会立即失效。"""
        return self._wait_for_bound_input(generation, seconds)

    def tap(
        self,
        key: str,
        hold: float = 0.02,
        *,
        require_control: bool = True,
        expected_generation: int | None = None,
        expected_slot: int | None = None,
        local_input: LocalInput | None = None,
    ) -> bool:
        return self.hold(
            key, hold, require_control=require_control,
            expected_generation=expected_generation, expected_slot=expected_slot,
            local_input=local_input, allow_transition=True)

    def hold(
        self,
        key: str,
        duration: float,
        *,
        until: Callable[[GameState], bool] | None = None,
        require_control: bool = True,
        expected_generation: int | None = None,
        expected_slot: int | None = None,
        local_input: LocalInput | None = None,
        allow_transition: bool = False,
    ) -> bool:
        if not math.isfinite(duration) or duration < 0:
            return False
        ok, generation = self._down_bound(
            key, require_control=require_control,
            expected_generation=expected_generation, expected_slot=expected_slot,
            local_input=local_input)
        if not ok or generation is None:
            return False
        try:
            completed = self._wait_for_bound_input(
                generation, duration, until=until,
                require_control=require_control and not allow_transition,
                expected_slot=None if allow_transition else expected_slot,
                after_revision=self.last_input_revision, local_input=local_input)
        finally:
            released = self._up_bound(key, generation, local_input=local_input)
            if local_input is not None:
                local_input.released = released
        if local_input is not None and local_input.release_failed:
            reason = f"松开按键失败（{key}）；请检查按键状态后重新开始"
            self._notify_event(
                "local_release_failure", key=key, source=local_input.source,
                op=local_input.op, char_id=local_input.char_id, slot=local_input.slot,
                revision=local_input.revision, reason=reason)
            raise LocalKeyReleaseError(reason)
        if not completed or not released:
            return False
        if local_input is not None:
            self._notify_event(
                "local_input", key=key,
                hold_seconds=max(0.0, time.monotonic() - local_input.started_at),
                state=local_input.state, team=list(local_input.team),
                team_generation=local_input.team_generation,
                revision=local_input.revision, source=local_input.source,
                op=local_input.op, char_id=local_input.char_id,
                slot=local_input.slot, input_generation=generation)
        return True

    def chord(
        self,
        hold_key: str,
        press_key: str,
        *,
        hold_before: float = 0.02,
        hold_after: float = 0.0,
        press_hold: float = 0.02,
        require_control: bool = True,
    ) -> bool:
        """按住 ``hold_key`` 的期间插入一次 ``press_key``。

        两个键共用同一个输入锁，但按住状态在锁外持续；任一阶段失焦、暂停、
        停队或发送失败时都在 ``finally`` 里释放 ``hold_key``。
        """
        ok, generation = self._down_bound(
            hold_key, require_control=require_control)
        if not ok or generation is None:
            return False
        completed = False
        try:
            if hold_before > 0:
                if not self._wait_for_bound_input(
                        generation, hold_before):
                    return False
            press_ok, press_generation = self._down_bound(
                press_key,
                require_control=require_control,
                expected_generation=generation,
            )
            if (not press_ok or press_generation is None
                    or press_generation != generation):
                return False
            try:
                if press_hold > 0:
                    if not self._wait_for_bound_input(
                            press_generation, press_hold):
                        return False
            finally:
                self._up_bound(press_key, press_generation)
            if hold_after > 0:
                if not self._wait_for_bound_input(
                        generation, hold_after):
                    return False
            completed = True
            return True
        finally:
            self._up_bound(hold_key, generation)

    # ---- 工作线程 ----

    def _team_snapshot(self) -> tuple[list[str], list[int], int]:
        with self._lock:
            return list(self._team_ids), list(self._slots), self._team_generation

    def _task_for_current_team(self):
        with self._lock:
            if self._external_control or self._transitioning:
                return None
            return self._task

    def _finish_task(self, task, reason: str = "") -> None:
        with self._context_lock:
            with self._lock:
                if self._task is not task:
                    return
                self._reset_locked(discard_task=True)
                self._pause_reason = reason
            self._release_all()
            generation = self.input_generation
        self.set_status(
            "执行已停止" if reason else task.completion_label,
            "", note=reason or "全部步骤已完成，等待下次启动",
            expected_generation=generation)

    def _run(self) -> None:
        try:
            while self.wait_active():
                task = self._task_for_current_team()
                if task is None:
                    with self._lock:
                        if (self._task is None or self._external_control
                                or self._transitioning):
                            self._lock.wait(0.25)
                    continue
                generation = self.input_generation
                try:
                    task.tick()
                except Exception as exc:
                    reason = f"战斗脚本出错：{type(exc).__name__}"
                    current_status = self.status()
                    with self._lock:
                        if self._task is not task and self._generation != generation:
                            continue
                        self._consecutive_errors += 1
                        failures = self._consecutive_errors
                        self._pause_reason = reason
                        self._lock.notify_all()
                    if hasattr(task, "source"):
                        self._finish_task(task, reason)
                    else:
                        self._release_all()
                        self.clear_transient_pause()
                    delay = min(
                        SCRIPT_ERROR_BACKOFF_BASE * (2 ** min(failures - 1, 5)),
                        SCRIPT_ERROR_BACKOFF_MAX)
                    self._notify_event(
                        "script_error",
                        error=type(exc).__name__,
                        detail=traceback.format_exc(),
                        action=current_status.action,
                        current_char=current_status.current_char,
                        failures=failures,
                        delay=delay)
                    self._wait_wall(delay, expected_generation=generation)
                    continue
                self._consecutive_errors = 0
                if task.done:
                    self._finish_task(task, task.error)
        finally:
            with self._lock:
                self._running = False
                self._auto_pause_tokens.clear()
                self._sync_clock_pause_locked(self._monotonic())
                self._lock.notify_all()
            self._release_all()

    def current_view(self) -> BattleView | None:
        return self.latest()

    def current_char_id(self) -> str | None:
        with self._lock:
            view = self._usable_view_locked(require_control=True)
            if view is None:
                return None
            slot = view.state.current_index
            for index, char_slot in enumerate(self._slots):
                if char_slot == slot and index < len(self._team_ids):
                    return self._team_ids[index]
            return None

    def set_task_note(self, note: str) -> None:
        current = self.status()
        self.set_status(current.action, current.current_char,
                        current.tracks, note)
