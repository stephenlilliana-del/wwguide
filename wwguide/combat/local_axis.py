"""以不可变的步骤副本执行自定义轴。"""

from __future__ import annotations

from collections.abc import Callable

from wwguide.combat.local_sequence import LocalSequence, LocalStep
from wwguide.combat.session import ScriptedBattleSession
from wwguide.custom_axis import ACTION_NAMES, CustomAxis, step_sends_input
from wwguide.planner.rotation import ActionTimeline


class LocalAxisRunner(LocalSequence):
    source = "local_axis"
    completion_label = "自定义轴已完成"

    def __init__(self, session: ScriptedBattleSession, axis: CustomAxis, *,
                 monotonic: Callable[[], float] | None = None) -> None:
        steps = []
        for step in axis.steps:
            sends_input = step_sends_input(step)
            steps.append(LocalStep(
                char_id=step.char_id, slot=step.slot, op=step.op,
                key=step.key if sends_input else "none",
                label=f"{axis.name} · {step.label or ACTION_NAMES[step.op]}",
                duration=step.duration, delay=step.delay, repeat=step.repeat,
                hold=step.hold or step.op == "heavy",
                condition=step.condition if sends_input else None,
                wait_condition=step.condition if not sends_input else None,
                cancel=step.cancel, timeline=(
                    ActionTimeline(**step.timeline.to_dict()) if step.timeline else None)))
        super().__init__(session, axis.team, axis.slots, tuple(steps),
                         axis.loop_from, axis.loop_count, monotonic=monotonic)
