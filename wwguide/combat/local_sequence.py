"""两个本地执行入口共用的、按步骤推进的战斗序列。"""

from __future__ import annotations

from dataclasses import dataclass
import math
import time
from collections.abc import Callable

from wwguide.combat.session import LocalInput, LocalKeyReleaseError, ScriptedBattleSession
from wwguide.custom_axis import (
    CANCEL_MODES, MAX_DURATION, MAX_REPEAT, PassiveWait, _condition, resolve_axis_duration,
)
from wwguide.planner.rotation import ActionTimeline
from wwguide.roster.loader import KEYS, OPS, UNTIL


SWITCH_CONFIRM_TIMEOUT = 1.5
ATTACK_INTERVAL = 0.10
MIN_PRESS = 0.02


@dataclass(frozen=True)
class LocalStep:
    char_id: str
    slot: int
    op: str
    key: str
    label: str
    duration: float
    delay: float = 0.0
    repeat: int = 1
    count: int = 1
    hold: bool = False
    condition: str | None = None
    timeline: ActionTimeline | None = None
    cancel: str = "none"
    wait_condition: str | None = None

    @property
    def sends_input(self) -> bool:
        return self.op == "switch" or self.key != "none"


@dataclass
class _StepProgress:
    delay_done: bool = False
    switch_confirmed: bool = False
    taps_sent: int = 0
    gap_pending: bool = False
    gap_duration: float = 0.0
    gap_revision: int = 0
    interrupted_hold: bool = False
    wait_phase: str = ""
    wait_left: float = 0.0
    passive_wait: PassiveWait | None = None


class LocalSequence:
    source: str
    completion_label: str

    def __init__(
        self, session: ScriptedBattleSession, team: list[str], slots: list[int],
        steps: tuple[LocalStep, ...], loop_from: int | None, loop_count: int | None,
        *, monotonic: Callable[[], float] | None = None,
    ) -> None:
        self.session = session
        self._monotonic = monotonic if monotonic is not None else lambda: time.monotonic()
        self.team = list(team)
        self.slots = list(slots) if slots else list(range(len(team)))
        self.steps = steps
        self.loop_from = loop_from
        self.loop_count = loop_count
        self.index = 0
        self.repeat = 0
        self.cycle = 1
        self.done = False
        self.error = ""
        self._progress = _StepProgress()
        self._validate()

    def _validate(self) -> None:
        if (not self.team or len(self.team) != len(self.slots)
                or len(set(self.team)) != len(self.team)
                or len(set(self.slots)) != len(self.slots)
                or any(type(slot) is not int or not 0 <= slot <= 2 for slot in self.slots)
                or any(not isinstance(char_id, str) or not char_id.strip()
                       for char_id in self.team)):
            raise ValueError("队伍角色与头像位必须一一对应")
        if not self.steps or not any(step.sends_input for step in self.steps):
            raise ValueError("战斗计划中没有可执行的动作")
        if self.loop_from is not None:
            if type(self.loop_from) is not int or not 0 <= self.loop_from < len(self.steps):
                raise ValueError("循环起点超出步骤范围")
            if self.loop_count is None and not any(
                    step.sends_input for step in self.steps[self.loop_from:]):
                raise ValueError("循环部分没有可执行的动作")
        if self.loop_count is not None and (
                type(self.loop_count) is not int or self.loop_count < 1):
            raise ValueError("循环次数必须是正整数")
        mapping = dict(zip(self.team, self.slots))
        for index, step in enumerate(self.steps, 1):
            if (step.op not in (*OPS, "switch") or step.key not in KEYS
                    or step.cancel not in CANCEL_MODES
                    or (step.condition is not None and step.condition not in UNTIL)
                    or (step.wait_condition is not None and (
                        step.sends_input or step.wait_condition not in UNTIL))
                    or not all(math.isfinite(value) and 0 <= value <= MAX_DURATION
                               for value in (step.duration, step.delay))
                    or not all(type(value) is int and 1 <= value <= MAX_REPEAT
                               for value in (step.count, step.repeat))
                    or ((step.sends_input or step.wait_condition is not None)
                        and mapping.get(step.char_id) != step.slot)):
                raise ValueError(f"战斗计划第 {index} 步的角色、按键或时序无效")

    def _next_index(self, step: LocalStep) -> int | None:
        if self.repeat + 1 < step.repeat:
            return self.index
        if self.index + 1 < len(self.steps):
            return self.index + 1
        if self.loop_count is not None and self.cycle >= self.loop_count:
            return None
        return self.loop_from

    def _duration(self, step: LocalStep, next_index: int | None) -> float:
        if step.wait_condition is not None:
            return step.duration
        following = None if next_index is None else self.steps[next_index]
        has_next = following is not None and following.sends_input
        duration = resolve_axis_duration(
            step.duration, step.timeline, step.cancel,
            switching=has_next and following.slot != step.slot,
            has_next=has_next)
        if not math.isfinite(duration) or not 0 <= duration <= MAX_DURATION:
            raise ValueError("动作时间窗无效")
        return max(MIN_PRESS, duration) if step.sends_input else duration

    def _switch(self, step: LocalStep, generation: int, current_slot: int) -> bool:
        request = LocalInput(self.source, "switch", step.char_id, step.slot)
        if not self.session.tap(
                str(step.slot + 1), 0.03, expected_generation=generation,
                expected_slot=current_slot, local_input=request):
            return False
        revision = request.revision
        confirmed = False
        deadline = self._monotonic() + SWITCH_CONFIRM_TIMEOUT
        while (remaining := deadline - self._monotonic()) > 0:
            view = self.session.wait_send_ready(
                after_revision=revision, timeout=remaining,
                expected_generation=generation)
            if view is None:
                break
            revision = view.revision
            if view.state.current_index == step.slot:
                confirmed = True
                break
        # A successful key dispatch alone does not establish a switch.
        if request.started_at and self.session.local_generation(self) == generation:
            self.session._notify_event(
                "switch", source=self.source, slot=step.slot, from_slot=current_slot,
                confirmed=confirmed, sent_revision=request.revision, revision=revision,
                duration_ms=round((time.monotonic() - request.started_at) * 1000, 2))
        if confirmed:
            return True
        self.error = f"未确认切换到第 {step.slot + 1} 位角色，已停止后续动作"
        return False

    def _wait_condition(
        self, step: LocalStep, generation: int, revision: int, deadline: float,
    ) -> bool:
        while (remaining := deadline - self._monotonic()) > 0:
            view = self.session.wait_send_ready(
                after_revision=revision, timeout=remaining,
                expected_generation=generation)
            if view is None:
                return False
            if view.state.current_index == step.slot and _condition(view.state, step.condition):
                return True
            revision = view.revision
        return False

    def _wait_passive_condition(self, step: LocalStep, generation: int, duration: float) -> bool:
        condition = step.wait_condition
        assert condition is not None
        wait = self._progress.passive_wait
        if wait is None:
            wait = self._progress.passive_wait = PassiveWait(
                condition, step.slot, self.session.now() + duration)
        revision = self.session.revision()
        view = None
        # Session time stops during pauses. Keep the same deadline when a
        # generation change interrupts this wait, but require fresh evidence.
        while self.session.local_generation(self) == generation:
            now = self.session.now()
            if view is not None:
                # A focus loss can invalidate snapshots without changing the
                # input generation or leaving a gap in published revisions.
                invalidated = self.session.invalidated_through_revision
                if revision <= invalidated or view.revision != revision + 1:
                    wait.reset_streak()
                revision = view.revision
                if revision <= invalidated:
                    view = None
            outcome = wait.poll(now, view.state if view is not None else None)
            if outcome is not None:
                self.session._notify_event(
                    "condition_wait", source=self.source, condition=condition, outcome=outcome.value,
                    char_id=step.char_id, slot=step.slot, cycle=self.cycle,
                    step=self.index + 1, repeat=self.repeat + 1, revision=revision)
                return True
            view = self.session.wait_send_ready(
                require_control=False, after_revision=revision, timeout=wait.deadline - now,
                expected_generation=generation)
            if view is None:
                wait.reset_streak()
        wait.reset_streak()
        return False

    def _wait_progress(
        self, phase: str, seconds: float, generation: int, *,
        conditional_step: LocalStep | None = None, after_revision: int = 0,
    ) -> tuple[bool, bool]:
        """Return (elapsed or matched, matched), keeping time across invalidation."""
        progress = self._progress
        if progress.wait_phase != phase:
            progress.wait_phase = phase
            progress.wait_left = max(0.0, seconds)
        remaining = progress.wait_left
        deadline = self._monotonic() + remaining
        matched = False
        if conditional_step is not None:
            matched = self._wait_condition(conditional_step, generation, after_revision, deadline)
            remaining = max(0.0, deadline - self._monotonic())
        completed = matched or self.session.sleep(remaining, expected_generation=generation)
        if completed:
            progress.wait_phase = ""
            progress.wait_left = 0.0
        else:
            progress.wait_left = max(0.0, deadline - self._monotonic())
        return completed, matched

    def _finish_tap_gap(self, step: LocalStep, generation: int) -> tuple[bool, bool]:
        progress = self._progress
        completed, matched = self._wait_progress(
            "tap-gap", progress.gap_duration, generation,
            conditional_step=step if step.condition else None,
            after_revision=progress.gap_revision)
        if completed:
            progress.gap_pending = False
        return completed, matched

    @staticmethod
    def _tap_count(step: LocalStep, duration: float) -> int:
        if step.op == "attack" and step.count == 1:
            return max(1, math.ceil(duration / ATTACK_INTERVAL))
        return step.count

    def _press(self, step: LocalStep, generation: int, duration: float) -> bool:
        if step.hold:
            request = LocalInput(self.source, step.op, step.char_id, step.slot)
            completed = self.session.hold(
                step.key, duration, expected_generation=generation,
                expected_slot=step.slot,
                until=(lambda state: _condition(state, step.condition))
                if step.condition else None,
                local_input=request)
            if not completed and request.released and request.lost_control_revision:
                return self._interrupted_hold(request, generation, duration)
            return completed
        count = self._tap_count(step, duration)
        interval = max(MIN_PRESS, duration / count)
        progress = self._progress
        if progress.gap_pending:
            completed, matched = self._finish_tap_gap(step, generation)
            if not completed or matched:
                return completed
        # Rebase deadlines after resuming rather than performing a burst to catch up.
        started = self._monotonic() - progress.taps_sent * interval
        for index in range(progress.taps_sent, count):
            request = LocalInput(self.source, step.op, step.char_id, step.slot)
            if not self.session.tap(
                    step.key, MIN_PRESS, expected_generation=generation,
                    expected_slot=step.slot, local_input=request):
                return False
            # Confirmed tap-and-release must not be replayed after F10 or frame reset.
            progress.taps_sent = index + 1
            progress.gap_pending = True
            progress.gap_duration = max(0.0, started + (index + 1) * interval
                                        - self._monotonic())
            progress.gap_revision = request.revision
            completed, matched = self._finish_tap_gap(step, generation)
            if not completed or matched:
                return completed
        return True

    def _interrupted_hold(self, request: LocalInput, generation: int, duration: float) -> bool:
        self.error = "长按时未能确认在场角色，已松键并停止"
        return False

    def _execute(self, step: LocalStep, generation: int, duration: float) -> bool:
        progress = self._progress
        if step.delay and not progress.delay_done:
            completed, _ = self._wait_progress("delay", step.delay, generation)
            if not completed:
                return False
            progress.delay_done = True
        if not step.sends_input:
            if step.wait_condition is not None:
                return self._wait_passive_condition(step, generation, duration)
            completed, _ = self._wait_progress(
                "passive", duration, generation,
                conditional_step=step if step.condition else None,
                after_revision=self.session.revision() if step.condition else 0)
            return completed
        if step.op == "switch" and progress.switch_confirmed:
            completed, _ = self._wait_progress("switch-settle", duration, generation)
            return completed
        if (step.op != "switch" and not step.hold
                and progress.taps_sent >= self._tap_count(step, duration)):
            # The last press has already completed: only the post-action gap remains.
            return self._press(step, generation, duration)
        view = self.session.wait_send_ready(timeout=None, expected_generation=generation)
        if view is None:
            return False
        started = self._monotonic()
        current_slot = view.state.current_index
        if current_slot != step.slot and not self._switch(step, generation, current_slot):
            return False
        if step.op == "switch":
            progress.switch_confirmed = True
            remaining = max(0.0, duration - (self._monotonic() - started))
            completed, _ = self._wait_progress("switch-settle", remaining, generation)
            return completed
        return self._press(step, generation, duration)

    def tick(self) -> None:
        generation = self.session.local_generation(self)
        if generation is None or self.done:
            return
        step = self.steps[self.index]
        next_index = self._next_index(step)
        duration = self._duration(step, next_index)
        self.session.set_status(
            step.label, step.char_id, [],
            f"第 {self.cycle} 轮 · 第 {self.index + 1}/{len(self.steps)} 步 · {duration:g} 秒",
            expected_generation=generation)
        self.error = ""
        try:
            completed = self._execute(step, generation, duration)
        except LocalKeyReleaseError as exc:
            # Cleanup advances the generation, but this is not a resumable pause:
            # the game may already have seen the press.
            self.done = True
            self.error = f"第 {self.cycle} 轮第 {self.index + 1} 步：{exc}"
            return
        if not completed:
            if self.session.local_generation(self) == generation:
                self.done = True
                self.error = self.error or self.session.pause_reason or "输入未完成，请检查前台角色和画面"
            return
        self._progress = _StepProgress()
        if self.repeat + 1 < step.repeat:
            self.repeat += 1
        elif next_index is None:
            self.done = True
        else:
            if next_index <= self.index:
                self.cycle += 1
            self.repeat = 0
            self.index = next_index
