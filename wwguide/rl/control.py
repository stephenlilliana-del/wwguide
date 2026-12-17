"""Explicitly opt-in live policy execution for the local combat session.

This is a thin, conservative adapter over ``ScriptedBattleSession``.  It does
not bypass focus checks, pause handling, held-key cleanup, or input-generation
validation: every action goes through the same guarded input methods used by
the handcrafted scripts.  If the policy is uncertain or vision is unreliable,
it waits instead of guessing.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
import threading
import time

from wwguide.rl.actions import allowed_actions
from wwguide.rl.features import encode_game_state


@dataclass
class PolicyDecision:
    action: str
    confidence: float
    executed: bool
    reason: str = ""


@dataclass
class PolicyAudit:
    """Small, bounded execution ledger for diagnosing live decisions."""

    decisions: int = 0
    executed: int = 0
    waits: int = 0
    low_confidence: int = 0
    not_allowed: int = 0
    policy_wait: int = 0
    session_invalid: int = 0
    input_rejected: int = 0
    rate_limited: int = 0
    inference_errors: int = 0
    team_mismatch: int = 0
    action_counts: dict[str, int] | None = None
    reason_counts: dict[str, int] | None = None

    def record(self, decision: "PolicyDecision") -> None:
        self.decisions += 1
        self.executed += int(decision.executed)
        self.waits += int(not decision.executed)
        if decision.reason == "low_confidence":
            self.low_confidence += 1
        elif decision.reason == "not_allowed":
            self.not_allowed += 1
        elif decision.reason == "policy_wait":
            self.policy_wait += 1
        elif decision.reason == "session_invalid":
            self.session_invalid += 1
        elif decision.reason == "input_rejected":
            self.input_rejected += 1
        elif decision.reason == "rate_limited":
            self.rate_limited += 1
        elif decision.reason == "inference_error":
            self.inference_errors += 1
        elif decision.reason == "team_mismatch":
            self.team_mismatch += 1
        actions = self.action_counts
        if actions is None:
            actions = self.action_counts = {}
        actions[decision.action] = actions.get(decision.action, 0) + 1
        reasons = self.reason_counts
        if reasons is None:
            reasons = self.reason_counts = {}
        reason = decision.reason or ("executed" if decision.executed else "wait")
        reasons[reason] = reasons.get(reason, 0) + 1

    def as_dict(self) -> dict:
        return {
            "decisions": self.decisions,
            "executed": self.executed,
            "waits": self.waits,
            "low_confidence": self.low_confidence,
            "not_allowed": self.not_allowed,
            "policy_wait": self.policy_wait,
            "session_invalid": self.session_invalid,
            "input_rejected": self.input_rejected,
            "rate_limited": self.rate_limited,
            "inference_errors": self.inference_errors,
            "team_mismatch": self.team_mismatch,
            "action_counts": dict(self.action_counts or {}),
            "reason_counts": dict(self.reason_counts or {}),
        }


class LivePolicyController:
    def __init__(
        self,
        session,
        policy,
        *,
        team_ids: list[str] | None = None,
        min_confidence: float = 0.65,
        step_interval: float = 0.18,
        max_steps: int = 0,
        max_actions_per_second: float = 6.0,
    ) -> None:
        self.session = session
        self.policy = policy
        self.team_ids = list(team_ids or [])
        threshold = float(min_confidence)
        if not math.isfinite(threshold):
            raise ValueError("最低置信度必须是有限数值")
        self.min_confidence = max(0.0, min(1.0, threshold))
        self.step_interval = max(0.05, float(step_interval))
        self.max_steps = max(0, int(max_steps))
        self.max_actions_per_second = max(0.0, float(max_actions_per_second))
        self.steps = 0
        self._last_action_at = float("-inf")
        self._action_times: list[float] = []
        self.last_decision: PolicyDecision | None = None
        self.audit = PolicyAudit()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

    @property
    def running(self) -> bool:
        return bool(self._thread is not None and self._thread.is_alive())

    def start(self) -> bool:
        """Run inference off the UI thread, retaining ownership while paused."""
        if not self.acquire():
            return False
        self._thread = threading.Thread(target=self.run_until_stopped,
                                        name="wwguide-rl-policy", daemon=True)
        try:
            self._thread.start()
        except BaseException:
            self.release()
            raise
        return True

    def _set_control(self, enabled: bool) -> None:
        setter = getattr(self.session, "set_external_control", None)
        if callable(setter):
            setter(enabled)
            return
        self.session._external_control = enabled
        self.session._rl_policy_active = enabled
        lock = getattr(self.session, "_lock", None)
        if lock is not None:
            with lock:
                lock.notify_all()
        if not enabled:
            release = getattr(self.session, "_release_all", None)
            if callable(release):
                release()

    def acquire(self) -> bool:
        if self.running:
            return False
        self._stop.clear()
        self._last_revision = None
        self._set_control(True)
        try:
            start = getattr(self.session, "start", None)
            if callable(start):
                start()
        except BaseException:
            self.release()
            raise
        return True

    def release(self) -> None:
        self._stop.set()
        self._set_control(False)

    def stop(self) -> None:
        self.release()
        thread = self._thread
        if thread and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=1.0)
        if not self.running:
            self._thread = None

    def _valid(self, generation: int) -> bool:
        value = getattr(self.session, "input_generation", generation)
        if callable(value):
            value = value()
        running = getattr(self.session, "running", True)
        if callable(running):
            running = running()
        active = getattr(self.session, "active", True)
        if callable(active):
            active = active()
        return (
            not self._stop.is_set() and bool(running)
            and bool(active)
            and value == generation
        )

    def _tap_action(self, action: str, generation: int, slot: int,
                    occupied: list[int]) -> bool:
        args = {"expected_generation": generation, "expected_slot": slot}
        if action == "heavy":
            return bool(self.session.hold("lmb", 0.35, **args))
        keys = {"attack": "lmb", "skill": "e", "echo": "q",
                "liberation": "r", "dodge": "shift"}
        if action.startswith("switch_"):
            target = (occupied[(occupied.index(slot) + 1) % len(occupied)]
                      if action == "switch_next" else int(action[-1]) - 1)
            if target == slot or target not in occupied:
                return False
            key = str(target + 1)
        else:
            key = keys[action]
        return bool(self.session.tap(key, hold=0.04 if key == "lmb" else 0.03,
                                     **args))

    def _record(self, decision: PolicyDecision) -> PolicyDecision:
        self.steps += 1
        self.last_decision = decision
        self.audit.record(decision)
        return decision

    def step(self) -> PolicyDecision | None:
        """Use each fresh observation at most once, including after a pause."""
        if self._stop.is_set() or (self.max_steps and self.steps >= self.max_steps):
            return None
        generation = getattr(self.session, "input_generation", None)
        if callable(generation):
            generation = generation()
        if generation is None or not self._valid(generation):
            return None
        latest = self.session.latest()
        if latest is None or not getattr(latest.state, "input_visible", False):
            return None
        revision = getattr(latest, "revision", None)
        if revision is not None:
            if revision == getattr(self, "_last_revision", None):
                return None
            self._last_revision = revision
        try:
            frame_time = float(getattr(latest.state, "frame_time", 0.0) or 0.0)
        except (TypeError, ValueError, OverflowError):
            return None
        if (not math.isfinite(frame_time) or frame_time < 0
                or (frame_time and abs(time.time() - frame_time) > 0.75)):
            return None
        team = getattr(self.session, "_team_snapshot", None)
        try:
            if callable(team):
                snapshot = team()
                ids, slots = list(snapshot[0]), list(snapshot[1])
            else:
                ids = list(self.team_ids)
                slots = list(range(len(ids)))
            if (not ids or (self.team_ids and self.team_ids != ids)
                    or len(ids) != len(set(ids)) or len(slots) != len(ids)
                    or len(set(slots)) != len(ids)
                    or any(type(s) is not int or not 0 <= s <= 2 for s in slots)):
                return self._record(PolicyDecision("wait", 0, False, "team_mismatch"))
        except Exception:
            return self._record(PolicyDecision("wait", 0, False, "team_mismatch"))
        slot = getattr(latest.state, "current_index", -1)
        if slot not in slots:
            return self._record(PolicyDecision("wait", 0, False, "not_allowed"))
        try:
            observation = encode_game_state(latest.state, ids, slots)
            model = getattr(self.policy, "model", self.policy)
            action, confidence = model.choose(observation)
            confidence = float(confidence)
            action_count = int(getattr(model, "action_count", 11))
            if (not isinstance(action, str) or not 0.0 <= confidence <= 1.0
                    or action_count not in (8, 11)):
                raise ValueError("策略输出无效")
            allowed = allowed_actions(latest.state, team_size=len(ids), slots=slots)
            if action_count == 8:
                allowed = [a for a in allowed if a not in ("switch_1", "switch_2", "switch_3")]
            if action.startswith("switch_"):
                current = getattr(self.session, "current_char_id", None)
                if not callable(current) or current() != ids[slots.index(slot)]:
                    allowed = ["wait"]
        except Exception:
            return self._record(PolicyDecision("wait", 0, False, "inference_error"))
        if confidence < self.min_confidence:
            return self._record(PolicyDecision("wait", confidence, False, "low_confidence"))
        if action not in allowed:
            return self._record(PolicyDecision("wait", confidence, False, "not_allowed"))
        now = time.monotonic()
        self._action_times = [stamp for stamp in self._action_times if stamp >= now - 1]
        _, _, decision = self._execute_decision(
            action, confidence, generation, now, slot, slots)
        return self._record(decision)

    def _execute_decision(
        self,
        action: str,
        confidence: float,
        generation: int,
        now: float,
        slot: int,
        slots: list[int],
    ) -> tuple[str, float, PolicyDecision]:
        if action == "wait":
            return action, confidence, PolicyDecision(
                action, confidence, False, "policy_wait")
        if not self._valid(generation):
            return action, confidence, PolicyDecision(
                action, confidence, False, "session_invalid")
        if (self.max_actions_per_second > 0.0
                and len(self._action_times) >= max(
                    1, int(self.max_actions_per_second))):
            return action, confidence, PolicyDecision(
                action, confidence, False, "rate_limited")
        try:
            executed = self._tap_action(action, generation, slot, slots)
        except Exception:
            executed = False
        if executed:
            self._last_action_at = now
            self._action_times.append(now)
        return action, confidence, PolicyDecision(
            action, confidence, executed,
            "" if executed else "input_rejected")

    def tick_if_active(self) -> PolicyDecision | None:
        """Run one decision when the shared auto-play toggle is active."""
        active = getattr(self.session, "active", True)
        if callable(active):
            active = active()
        if not active:
            return None
        return self.step()

    def run_until_stopped(self, *, max_wall_seconds: float = 0.0) -> None:
        deadline = (
            time.monotonic() + max(0.0, float(max_wall_seconds))
            if max_wall_seconds else None
        )
        try:
            while True:
                running = getattr(self.session, "running", True)
                active = getattr(self.session, "active", True)
                if callable(running):
                    running = running()
                if callable(active):
                    active = active()
                if not running or (self.max_steps and self.steps >= self.max_steps):
                    return
                if self._stop.is_set():
                    return
                if deadline is not None and time.monotonic() >= deadline:
                    return
                if active:
                    self.step()
                if self._stop.wait(self.step_interval if active else 0.05):
                    return
        finally:
            if not self._stop.is_set():
                self.release()
