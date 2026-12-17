"""将本地排轴器的步骤编译成不可变的执行序列。"""

from __future__ import annotations

from collections.abc import Callable

from wwguide.combat.local_sequence import LocalSequence, LocalStep
from wwguide.combat.session import LocalInput, ScriptedBattleSession
from wwguide.planner.rotation import PlanStep, StepKind, TeamPlan


def _compile_step(plan: TeamPlan, step: PlanStep) -> LocalStep:
    if step.kind is StepKind.SWITCH:
        target = step.to_char_id or ""
        slot = plan.slot_of(target)
        if slot < 0 or (step.switch_key and step.switch_key != str(slot + 1)):
            raise ValueError("计划中的切人键与目标头像位不一致")
        return LocalStep(target, slot, "switch", "none",
                         step.display or "切换角色", step.duration)
    char_id = step.char_id or ""
    slot = plan.slot_of(char_id)
    if step.kind in (StepKind.WAIT, StepKind.NOTE):
        return LocalStep(char_id, slot, "wait", "none", step.display or "等待",
                         step.duration)
    action = step.action
    if step.kind is not StepKind.ACTION or action is None:
        raise ValueError("计划中的角色动作为空")
    hold = (step.hold or action.key == "lmb_hold" or action.op == "heavy"
            or (not plan.custom_axis and any(
                marker in action.label for marker in ("长按", "按住"))))
    key = "lmb" if action.key == "lmb_hold" else action.key
    if action.op in ("wait", "intro"):
        key = "none"
    return LocalStep(
        char_id, slot, action.op, key, step.display or action.op,
        step.duration or action.duration, hold=hold, condition=action.until,
        count=action.count, cancel=step.cancel,
        timeline=step.timeline if plan.custom_axis or step.cancel != "none" else None)


class LocalPlanRunner(LocalSequence):
    source = "local_plan"
    completion_label = "本地战斗计划已完成"

    def __init__(self, session: ScriptedBattleSession, plan: TeamPlan, *,
                 monotonic: Callable[[], float] | None = None) -> None:
        if session.roster.chars and any(
                session.roster.get(char_id) is None for char_id in plan.team):
            raise ValueError("计划包含本地角色库中不存在的角色")
        self._custom_timing = plan.custom_axis
        steps = tuple(_compile_step(plan, step) for step in plan.steps)
        super().__init__(session, plan.team, plan.slots, steps,
                         plan.loop_from, plan.loop_count, monotonic=monotonic)

    def _wait_for_stable_hud(self, slot: int, generation: int) -> bool:
        """Wait for three consecutive full HUD frames with the original character."""
        revision = self.session.revision()
        streak = 0
        started = self._monotonic()
        while (remaining := started + 3.0 - self._monotonic()) > 0:
            view = self.session.wait_send_ready(
                require_control=False, after_revision=revision, timeout=remaining,
                expected_generation=generation)
            if view is None:
                break
            if view.revision != revision + 1:
                streak = 0
            revision = view.revision
            if view.state.input_visible and view.state.current_index != slot:
                self.error = "长按前后在场角色发生变化，已停止"
                return False
            if view.state.hud_visible and view.state.current_index == slot:
                streak += 1
                if streak == 3:
                    self.session._notify_event(
                        "hud_restored", slot=slot, revision=revision,
                        duration_ms=round((self._monotonic() - started) * 1000, 2))
                    return True
            else:
                streak = 0
        self.error = "未能连续确认当前角色和技能栏，已停止长按"
        return False

    def _interrupted_hold(self, request: LocalInput, generation: int, duration: float) -> bool:
        if self._custom_timing or self.steps[self.index].key != "lmb":
            return super()._interrupted_hold(request, generation, duration)
        # The key is already up. Do not replay an interrupted attack, count it
        # as completed input or resume from a different character.
        self._progress.interrupted_hold = True
        remaining = max(0, duration - (self._monotonic() - request.started_at))
        self.session._notify_event("hold_interrupted", slot=request.slot,
                                   revision=request.lost_control_revision, op=request.op)
        return self._settle_hold(request.slot, generation, remaining)

    def _settle_hold(self, slot: int, generation: int, remaining: float) -> bool:
        if not self._wait_progress("hold-settle", remaining, generation)[0]:
            return False
        return self._wait_for_stable_hud(slot, generation)

    def _execute(self, step: LocalStep, generation: int, duration: float) -> bool:
        if self._progress.interrupted_hold:
            return self._settle_hold(step.slot, generation, 0.0)
        return super()._execute(step, generation, duration)

    def _press(self, step: LocalStep, generation: int, duration: float) -> bool:
        if self._custom_timing:
            return super()._press(step, generation, duration)
        if (step.hold and self.index > 0 and self.steps[self.index - 1].op == "liberation"
                and self.steps[self.index - 1].slot == step.slot):
            if not self._wait_for_stable_hud(step.slot, generation):
                return False
        # Keep timing and multi-stage inputs intact. Only skip an ordinary
        # single tap when the same character has two clear cooldown readings.
        skill = {("skill", "e"): "resonance", ("echo", "q"): "echo",
                 ("liberation", "r"): "liberation"}.get((step.op, step.key))
        progress = self._progress
        if progress.wait_phase == "cooldown":
            return self._wait_progress("cooldown", duration, generation)[0]
        if (skill and not step.hold and not step.condition and step.count == 1
                and not progress.taps_sent):
            first = self.session.latest()
            if first and _cooling(first.state, step.slot, skill):
                started = self._monotonic()
                second = self.session.wait_send_ready(
                    after_revision=first.revision, expected_generation=generation, timeout=0.3)
                if second is None or second.state.current_index != step.slot:
                    self.error = "未能复核当前角色的技能冷却，已停止后续动作"
                    return False
                if _cooling(second.state, step.slot, skill):
                    self.session._notify_event("cooldown_skip", slot=step.slot,
                                               skill=skill, revision=second.revision)
                    remaining = max(0.0, duration - (self._monotonic() - started))
                    return self._wait_progress("cooldown", remaining, generation)[0]
        return super()._press(step, generation, duration)


def _cooling(state, slot: int, skill: str) -> bool:
    reading = state.skills.get(skill)
    return bool(state.hud_visible and state.current_index == slot and reading
                and reading.on_cooldown and not reading.ready and reading.confidence >= 0.9)
