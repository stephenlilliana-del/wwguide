"""Mechanic drills backed by existing, named roster actions and cited references.

The sources support the prerequisite and mechanic. The grouping is for practice
and the durations are estimates from the local roster, never measurements.
"""
from __future__ import annotations

from dataclasses import dataclass, replace

from wwguide.planner.rotation import PlanStep, StepKind, TeamPlan
from wwguide.practice import Track
from wwguide.roster.loader import Roster


@dataclass(frozen=True)
class Lesson:
    hero: str
    title: str
    prerequisite: str
    guidance: str
    # Require exact label, key and count. A changed rotation needs review.
    actions: tuple[tuple[str, str, int], ...]

    @property
    def reference(self):
        return "https://wuthering.gg/zh-Hans/characters/" + self.hero

    def track(self, roster: Roster) -> Track:
        char = roster.get(self.hero)
        if not char:
            raise ValueError("本机缺少这位角色的资料。")
        steps = []
        for label, key, count in self.actions:
            candidates = [a for a in char.rotation if (a.label, a.key, a.count) == (label, key, count)]
            if len(candidates) != 1:
                raise ValueError(f"{char.display}的动作配置已变化，请先核对「{label}」。")
            action = candidates[0]
            steps.append(PlanStep(StepKind.ACTION, char_id=self.hero, action=action,
                                  label=label, note=self.guidance, duration=action.duration))
        plan = TeamPlan(team=[self.hero], steps=steps, loop_count=1)
        result = Track.from_plan(plan, roster, source="分解练习")
        return replace(result, lesson=self.title, guidance=self.prerequisite + self.guidance,
                       reference=self.reference)


LESSONS = (
    Lesson("sanhua", "看准冰痕再松开", "前提是可以施放共鸣技能。",
           "技能可获得透视，扩大冰痕。实战看指针进入冰痕再松开，练习的 0.3 秒只检查长按手势。",
           (("E 朔雪永冻", "e", 1), ("按住左键 重击·爆裂", "lmb_hold", 1))),
    Lesson("jinhsi", "四段凌霄接惊龙破空", "先进入乘岁凌霄。",
           "完成第四段凌霄·普攻后，确认技能已替换为惊龙破空再施放。练习只数按键次数。",
           (("凌霄·普攻 1~4", "lmb", 4), ("E 惊龙破空", "e", 1))),
    Lesson("verina", "起跳接两段空中攻击", "起跳前至少准备两层光合能量。",
           "有光合能量时，每次空中攻击消耗一层触发星星花绽放。练习不会检查层数。",
           (("空格 跳跃", "space", 1), ("空中攻击·星星花绽放 1", "lmb", 1),
            ("空中攻击·星星花绽放 2", "lmb", 1))),
    Lesson("carlotta", "死兆接致死以终", "先进入枪花轮舞。",
           "四次死兆积累四点镜向箔后接致死以终。实战可以按普攻或解放，本段选用解放键。",
           (("R 死兆 ×4", "r", 4), ("R 致死以终", "r", 1))),
)
