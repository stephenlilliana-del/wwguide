"""Read-only recorder for human demonstrations on the live game.

The recorder observes physical keyboard/mouse state with Windows
``GetAsyncKeyState``.  It never sends input, reads game memory, or changes
game files.  Only presses made while the game window is in the foreground and
the vision pipeline reports a usable combat HUD are written to the normal
21-dimensional JSONL format used by :class:`LivePolicyTrainer`.
"""

from __future__ import annotations

from copy import deepcopy
import ctypes
from dataclasses import dataclass
import math
import sys
import threading
import time
from typing import Any, Callable, Mapping

from wwguide.rl.actions import normalize_action
from wwguide.rl.features import TransitionRecorder


# Physical keys that map to the existing live action vocabulary.  Jump is
# intentionally not included because the current 21-dimensional policy has no
# jump action; silently turning it into another action would corrupt labels.
HUMAN_KEY_VK: dict[str, int] = {
    "lmb": 0x01,
    "e": 0x45,
    "q": 0x51,
    "r": 0x52,
    "1": 0x31,
    "2": 0x32,
    "3": 0x33,
    "shift": 0xA0,
}
HUMAN_KEY_ACTIONS: dict[str, str] = {
    "e": "skill",
    "q": "echo",
    "r": "liberation",
    "1": "switch_1",
    "2": "switch_2",
    "3": "switch_3",
    "shift": "dodge",
}
HEAVY_HOLD_SECONDS = 0.35
MAX_STATE_AGE_SECONDS = 0.75
_FOREGROUND_RETRY_SECONDS = 0.05
_MIN_CONTINUOUS_GAP_SECONDS = 0.10
_MAX_CONTINUOUS_GAP_SECONDS = 0.25
_DIAGNOSTIC_FIELDS = (
    "actions_written", "wait_written", "action_edges", "polls", "key_snapshots",
    "foreground_blocked", "hud_blocked", "backend_errors", "writer_errors",
    "lost_segments", "poll_gaps", "max_poll_gap_ms",
    "discarded_holds", "discarded_hold_context", "discarded_hold_gap",
    "discarded_hold_observation", "discarded_hold_unreleased", "discarded_snapshots",
)


@dataclass(frozen=True)
class _HoldContext:
    team_ids: tuple[str, ...]
    slots: tuple[int, ...]
    active_slot: int


@dataclass(frozen=True)
class _PendingHold:
    observation: Any
    started_at: float
    context: _HoldContext


class WindowsKeyState:
    """Read physical key state without registering a global hook."""

    def __init__(self) -> None:
        if sys.platform != "win32":
            raise RuntimeError("真人操作采集只支持 Windows")
        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
        self._user32.GetAsyncKeyState.restype = ctypes.c_short

    def __call__(self) -> dict[str, bool]:
        return {
            name: bool(self._user32.GetAsyncKeyState(vk) & 0x8000)
            for name, vk in HUMAN_KEY_VK.items()
        }


class HumanInputRecorder:
    """Pair physical key presses with reliable local vision observations.

    ``key_state``, ``monotonic`` and ``clock_time`` are injectable so the
    recorder can be tested without a real game or a real keyboard.
    """

    def __init__(
        self,
        recorder: TransitionRecorder,
        *,
        state_provider: Callable[[], Any],
        team_ids_provider: Callable[[], list[str]] | None = None,
        slots_provider: Callable[[], list[int]] | None = None,
        foreground_check: Callable[[], bool] | None = None,
        key_state: Callable[[], Mapping[str, bool]] | None = None,
        monotonic: Callable[[], float] = time.monotonic,
        clock_time: Callable[[], float] = time.time,
        poll_interval: float = 0.008,
        heavy_hold: float = HEAVY_HOLD_SECONDS,
        wait_interval: float = 0.0,
        on_diagnostics: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.recorder = recorder
        self.state_provider = state_provider
        self.team_ids_provider = team_ids_provider or (lambda: [])
        self.slots_provider = slots_provider
        # An absent foreground check is not permission to sample system keys.
        self.foreground_check = foreground_check or (lambda: False)
        self.key_state = key_state or WindowsKeyState()
        self.on_diagnostics = on_diagnostics
        self.monotonic = monotonic
        self.clock_time = clock_time
        self.poll_interval = max(0.002, float(poll_interval))
        self.heavy_hold = max(0.05, float(heavy_hold))
        self.wait_interval = max(0.0, float(wait_interval))
        self.records = 0
        self.skipped = 0
        self.last_action = ""
        self.last_error = ""
        self._session_team: list[str] | None = None
        self._team_changed = False
        self._team_unavailable = False
        self._down: set[str] = set()
        self._pending_lmb: _PendingHold | None = None
        # Use the same monotonic clock as key polling.  An injected clock may
        # legitimately start at a small or negative value.
        self._last_wait_at = float("-inf")
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._diag_lock = threading.Lock()
        self._diag = dict.fromkeys(_DIAGNOSTIC_FIELDS, 0)
        self._diag_reported = False
        self._readiness = "awaiting_checks"
        self._ready_at: float | None = None
        self._last_poll_at: float | None = None
        self._foreground_retry_at = float("-inf")
        self._needs_seed = False
        self._tracking_segment = False

    @property
    def running(self) -> bool:
        return bool(self._thread is not None and self._thread.is_alive())

    def _foreground(self) -> bool:
        try:
            return bool(self.foreground_check())
        except Exception as exc:
            self.last_error = f"前台检查失败：{type(exc).__name__}"
            return False

    def diagnostics(self) -> dict[str, Any]:
        """Take a thread-safe local snapshot; it contains no keys, names or paths.

        A lack of mapped actions does not imply the user did not press anything:
        short presses may be missed, and Windows can return zero without explaining why.
        """
        with self._diag_lock:
            result = dict(self._diag)
            result["readiness"] = self._readiness
            ready_at = self._ready_at
        if result["readiness"] == "ready":
            since_ready = self.monotonic() - ready_at if ready_at is not None else math.inf
            if not 0.0 <= since_ready <= max(0.25, 6 * self.poll_interval):
                # Don't present a historic guard check as safe while a worker stalls.
                result["readiness"] = "awaiting_checks"
        result["schema_version"] = 1
        if result["actions_written"]:
            result["status"] = "has_actions"
            result["message"] = "已采到非等待动作；可继续检查覆盖与样本质量。"
        elif result["wait_written"]:
            result["status"] = "wait_only"
            result["message"] = "只记录了等待，未采到有效动作，不能用于动作模仿训练。"
        else:
            result["status"] = "no_samples"
            result["message"] = "尚无有效录制样本，不能用于动作模仿训练。"
        return result

    def _bump(self, field: str, amount: int = 1, *, readiness: str | None = None) -> None:
        with self._diag_lock:
            self._diag[field] += amount
            if readiness is not None:
                self._readiness = readiness

    def _interval_exceeded(self, previous: float, now: float) -> bool:
        gap = now - previous
        # Allow scheduler jitter as well as deliberately slower polling, but
        # never infer a physical hold across more than a quarter second unseen.
        limit = min(_MAX_CONTINUOUS_GAP_SECONDS,
                    max(_MIN_CONTINUOUS_GAP_SECONDS, 5 * self.poll_interval))
        return not 0.0 <= gap <= limit + 1e-9

    def _note_poll(self, now: float) -> None:
        previous, self._last_poll_at = self._last_poll_at, now
        discontinuity = previous is not None and self._interval_exceeded(previous, now)
        with self._diag_lock:
            self._diag["polls"] += 1
            if previous is not None and math.isfinite(now - previous) and now > previous:
                self._diag["max_poll_gap_ms"] = max(
                    self._diag["max_poll_gap_ms"], round((now - previous) * 1000.0, 1))
            if discontinuity:
                self._diag["poll_gaps"] += 1
                self._readiness = "awaiting_checks"
        if discontinuity:
            self._break_segment("discarded_hold_gap")

    def _break_segment(self, hold_reason: str | None = None) -> None:
        with self._diag_lock:
            if self._tracking_segment:
                self._diag["lost_segments"] += 1
            if self._pending_lmb is not None:
                self._diag["discarded_holds"] += 1
                if hold_reason is not None:
                    self._diag[hold_reason] += 1
        self._tracking_segment = False
        self._needs_seed = True
        self._down.clear()
        self._pending_lmb = None

    def _foreground_ready(self, now: float) -> bool:
        # Back off denials when another app owns focus (the real guard may
        # enumerate windows). Never reuse a successful check to authorize input.
        if now >= self._foreground_retry_at:
            if self._foreground():
                return True
            self._foreground_retry_at = now + _FOREGROUND_RETRY_SECONDS
        self._bump("foreground_blocked", readiness="awaiting_foreground")
        self._break_segment()
        return False

    def _observation_usable(self, state: Any) -> bool:
        try:
            if self._state_ready(state):
                return True
        except Exception as exc:
            self.last_error = f"画面状态读取失败：{type(exc).__name__}"
        self._bump("hud_blocked", readiness="awaiting_hud")
        self._break_segment("discarded_hold_observation")
        return False

    def _eligible_state(self, now: float) -> Any:
        try:
            state = self.state_provider()
        except Exception as exc:
            self.last_error = f"画面状态读取失败：{type(exc).__name__}"
            state = None
        if not self._observation_usable(state):
            return None
        return state if self._foreground_ready(now) else None

    def _snapshot_keys(self) -> set[str] | None:
        try:
            snapshot = self.key_state()  # One snapshot, not one call per key.
            down = {name for name in HUMAN_KEY_VK if bool(snapshot.get(name, False))}
        except Exception as exc:
            self.last_error = f"按键后端读取失败：{type(exc).__name__}"
            self._bump("backend_errors", readiness="backend_error")
            self._break_segment()
            return None
        self._bump("key_snapshots")
        return down

    def _qualify_snapshot(self, state: Any, started_at: float) -> float | None:
        now = self.monotonic()
        if not self._observation_usable(state):
            self._bump("discarded_snapshots")
            return None
        if self._interval_exceeded(started_at, now):
            self._bump("discarded_snapshots", readiness="awaiting_checks")
            self._break_segment("discarded_hold_gap")
            return None
        with self._diag_lock:
            self._readiness = "ready"
            self._ready_at = now
        return now

    def _seed_current_keys(self) -> None:
        """Read a baseline so a previously held key cannot become a press edge."""
        self._needs_seed = True
        started_at = self.monotonic()
        state = self._eligible_state(started_at)
        if state is None:
            return
        down = self._snapshot_keys()
        if down is not None and self._qualify_snapshot(state, started_at) is not None:
            self._down = down
            self._tracking_segment = True
            self._needs_seed = False

    def _state_ready(self, state: Any) -> bool:
        if state is None or not bool(getattr(state, "input_visible", False)):
            return False
        frame_time = float(getattr(state, "frame_time", 0.0) or 0.0)
        return (math.isfinite(frame_time) and frame_time > 0.0
                and abs(self.clock_time() - frame_time) <= MAX_STATE_AGE_SECONDS)

    def _team_ids(self) -> list[str] | None:
        """Return team ids, [] when no team is known, None when this sample is unsafe."""
        if self._team_changed:
            return None
        try:
            team = list(self.team_ids_provider() or [])
        except Exception:
            if self._session_team is not None:
                if not self._team_unavailable:
                    self._team_unavailable = True
                    self.last_error = "阵容暂时无法识别，已暂停记录样本"
                    self.skipped += 1
            return [] if self._session_team is None else None
        if not team:
            if self._session_team is not None:
                if not self._team_unavailable:
                    self._team_unavailable = True
                    self.last_error = "阵容暂时无法识别，已暂停记录样本"
                    self.skipped += 1
            return [] if self._session_team is None else None
        if self._team_unavailable:
            self._team_unavailable = False
            self.last_error = "阵容已恢复识别，继续记录样本"
        if self._session_team is None:
            self._session_team = list(team)
        elif team != self._session_team:
            self._team_changed = True
            self.last_error = "录制期间阵容发生变化，已跳过该段样本"
            self.skipped += 1
            return None
        return team

    def _record(
        self,
        key: str,
        state: Any,
        *,
        down_at: float,
        released_at: float,
        context: _HoldContext | None = None,
    ) -> None:
        action = HUMAN_KEY_ACTIONS.get(key)
        if key == "lmb":
            held = max(0.0, released_at - down_at)
            action = "heavy" if held >= self.heavy_hold else "attack"
        normalized = normalize_action(action or "")
        if normalized is None:
            return
        held_ms = round(max(0.0, released_at - down_at) * 1000.0, 1)
        if context is None:
            team_ids = self._team_ids()
            if team_ids is None:
                return
            slots = self._slots(team_ids)
            if slots is None:
                return
        else:
            team_ids, slots = list(context.team_ids), list(context.slots)
        current_char = self._current_char(state, team_ids, slots)
        metadata = {
            "source": "human",
            "key": key,
            "held_ms": held_ms,
            "team": team_ids,
            "current_char": current_char,
        }
        self._write_state(state, normalized, team_ids, slots, metadata)

    def _write_state(self, state: Any, action: str, team_ids: list[str],
                     slots: list[int], metadata: dict[str, Any]) -> None:
        with self._lock:
            try:
                self.recorder.record_state(
                    state, action, 0.0, team_ids=team_ids, slots=slots, metadata=metadata)
            except Exception as exc:
                self.last_error = f"样本写入失败：{type(exc).__name__}"
                self._bump("writer_errors")
                return
            self.records += 1
            self.last_action = action
            self._bump("wait_written" if action == "wait" else "actions_written")

    def _hold_context(self, state: Any) -> _HoldContext | None:
        team_ids = self._team_ids()
        if not team_ids:
            return None
        slots = self._slots(team_ids)
        if slots is None:
            return None
        active = getattr(state, "current_index", -1)
        if type(active) is not int or active not in slots:
            return None
        return _HoldContext(tuple(team_ids), tuple(slots), active)

    def _on_down(self, key: str, now: float, state: Any) -> bool:
        # Check again at acceptance to handle a focus change during the snapshot.
        if not self._foreground_ready(now) or not self._observation_usable(state):
            return False
        self._bump("action_edges")
        if key == "lmb":
            context = self._hold_context(state)
            if context is None:
                self._bump("discarded_holds")
                self._bump("discarded_hold_context")
                self._break_segment()
                return False
            try:
                observation = deepcopy(state)
            except Exception as exc:
                self.last_error = f"无法保存按下时的观测：{type(exc).__name__}"
                self._bump("discarded_holds")
                self._bump("discarded_hold_observation")
                self._break_segment()
                return False
            self._pending_lmb = _PendingHold(observation, now, context)
        else:
            self._record(key, state, down_at=now, released_at=now)
        return True

    def _maybe_record_wait(self, now: float, state: Any) -> None:
        if self.wait_interval <= 0.0 or self._down or self._pending_lmb is not None:
            return
        if now - self._last_wait_at < self.wait_interval:
            return
        if not self._foreground_ready(now) or not self._observation_usable(state):
            return
        team_ids = self._team_ids()
        if team_ids is None:
            return
        slots = self._slots(team_ids)
        if slots is None:
            return
        self._last_wait_at = now  # Throttle writer failures, not just successful writes.
        self._write_state(state, "wait", team_ids, slots, {
            "source": "human",
            "key": "",
            "held_ms": 0.0,
            "team": team_ids,
            "current_char": self._current_char(state, team_ids, slots),
        })

    def _slots(self, team_ids: list[str]) -> list[int] | None:
        if self.slots_provider is None:
            return list(range(len(team_ids)))
        try:
            slots = list(self.slots_provider())
            if (team_ids and len(slots) == len(team_ids) == len(set(slots))
                    and all(type(x) is int and x in range(3) for x in slots)):
                return slots
        except Exception:
            pass
        self.skipped += 1
        return None

    @staticmethod
    def _current_char(state: Any, team_ids: list[str],
                      slots: list[int] | None = None) -> str:
        explicit = getattr(state, "current_char", "")
        if explicit:
            return str(explicit)
        index = getattr(state, "current_index", -1)
        occupied = list(range(len(team_ids))) if slots is None else slots
        if index in occupied:
            return str(team_ids[occupied.index(index)])
        return ""

    def _on_up(self, key: str, now: float, state: Any) -> bool:
        if key != "lmb" or self._pending_lmb is None:
            return True
        if not self._foreground_ready(now) or not self._observation_usable(state):
            return False
        pending, self._pending_lmb = self._pending_lmb, None
        self._record("lmb", pending.observation, down_at=pending.started_at,
                     released_at=now, context=pending.context)
        return True

    def poll_once(self) -> None:
        """Only sample one mapped-key snapshot inside a checked game/HUD segment."""
        started_at = self.monotonic()
        self._note_poll(started_at)
        state = self._eligible_state(started_at)
        if state is None:
            return
        current = self._snapshot_keys()
        if current is None:
            return
        now = self._qualify_snapshot(state, started_at)
        if now is None:
            return
        pending = self._pending_lmb
        if pending is not None and self._hold_context(state) != pending.context:
            self._break_segment("discarded_hold_context")
        self._tracking_segment = True
        if self._needs_seed:
            # No rising edge on startup or after any unobserved interval.
            self._down = current
            self._needs_seed = False
        else:
            for key in HUMAN_KEY_VK:
                is_down = key in current
                was_down = key in self._down
                if is_down and not was_down:
                    self._down.add(key)
                    if not self._on_down(key, now, state):
                        return
                elif not is_down and was_down:
                    self._down.discard(key)
                    if not self._on_up(key, now, state):
                        return
        self._maybe_record_wait(now, state)

    def flush(self) -> None:
        """Stop does not provide a physical release time for an in-flight hold."""
        if self._pending_lmb is not None:
            self._break_segment("discarded_hold_unreleased")

    def _finish_diagnostics(self) -> None:
        with self._diag_lock:
            if self._diag_reported:
                return
            self._diag_reported = True
            self._readiness = "stopped"
        if self.on_diagnostics is not None:
            try:
                self.on_diagnostics(self.diagnostics())
            except Exception:
                pass  # Observer failure does not change the captured data.

    def _run(self) -> None:
        self._needs_seed = True
        self._last_poll_at = None
        self._foreground_retry_at = float("-inf")
        try:
            while not self._stop.is_set():
                try:
                    self.poll_once()
                except Exception as exc:
                    self.last_error = f"采集轮询失败：{type(exc).__name__}"
                    self._break_segment()
                self._stop.wait(self.poll_interval)
        finally:
            try:
                self.flush()
            except Exception as exc:
                self.last_error = f"结束录制失败：{type(exc).__name__}"
            self._finish_diagnostics()

    def start(self) -> bool:
        if self._thread is not None and self._thread.is_alive():
            return False
        self._stop.clear()
        with self._diag_lock:
            self._diag_reported = False
            self._readiness = "awaiting_checks"
        thread = threading.Thread(target=self._run, name="wwguide-human-demo", daemon=True)
        self._thread = thread
        try:
            thread.start()
        except Exception:
            self._thread = None
            raise
        return True

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None:
            if thread is threading.current_thread():
                return
            thread.join(timeout=1.0)
            if not thread.is_alive():
                self._thread = None
            # The worker owns the final flush; don't contend with a slow writer.
            return
        self.flush()
        self._finish_diagnostics()
