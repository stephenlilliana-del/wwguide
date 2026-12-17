"""动作时间轴查询入口。

在动作数据完成逐帧标定前，所有动作都保守返回 ``None``，让调用方沿用
现有的固定时长逻辑，避免把未经验证的取消帧或伤害帧当成真实数据。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from wwguide.planner.rotation import ActionTimeline


MIN_ACTION_TIME = 0.05
RELIABLE_CONFIDENCE = frozenset({"medium", "high"})


@dataclass(frozen=True)
class ActionWindow:
    """一个动作三种退出方式的最早安全时刻。

    ``normal`` 是完整播完的时长，``chain`` 是接同角色下一动作（或垫刀）
    的最早时刻，``switch`` 是直接切人的最早时刻。
    """

    normal: float
    chain: float
    switch: float


def resolve_action_window(duration: float,
                          timeline: ActionTimeline | None) -> ActionWindow:
    """统一排轴器和教练引擎的动作退出窗口。

    无标定或低置信度严格沿用旧时长。有标定时，``cancel_start`` 控制同角色
    接续的最早时刻，``lock_end`` 单独控制直接切人的输入锁；两者取值来源
    不同，不能互相截断。伤害保护会把等待下界提升到 ``hit_end``，只有明确
    标注 ``off_field_after_swap`` 时才允许直接切人后继续结算。
    ``preserve_buff`` 始终阻断提前退出。
    """
    if timeline is None or timeline.confidence not in RELIABLE_CONFIDENCE:
        return ActionWindow(duration, duration, duration)

    base = max(MIN_ACTION_TIME, duration)
    protected_hit = timeline.hit_end if timeline.preserve_damage else None
    normal = max(
        base,
        timeline.lock_end or 0.0,
        timeline.cancel_start or 0.0,
        protected_hit or 0.0,
    )
    if timeline.preserve_buff or timeline.cancel_start is None:
        return ActionWindow(normal, normal, normal)

    if timeline.preserve_damage and protected_hit is None:
        chain = normal
    else:
        chain = max(MIN_ACTION_TIME, timeline.cancel_start,
                    protected_hit or 0.0)

    if timeline.lock_end is not None:
        switch_base = timeline.lock_end
    else:
        switch_base = timeline.cancel_start
    if (timeline.preserve_damage and protected_hit is None
            and not timeline.off_field_after_swap):
        switch = normal
    else:
        switch = max(
            MIN_ACTION_TIME,
            switch_base,
            0.0 if timeline.off_field_after_swap else (protected_hit or 0.0),
        )
    return ActionWindow(normal=normal, chain=chain, switch=switch)


def preserved_damage(damage: float, *, exit_time: float,
                     timeline: ActionTimeline | None,
                     switching: bool) -> float:
    """按实际退出时刻估算保留下来的动作伤害权重。

    没有标定、已过最后命中帧，或切人后明确继续结算时计全额；在命中窗口内
    提前退出按已过窗口比例折算。
    """
    if damage <= 0:
        return 0.0
    if timeline is None or timeline.confidence not in RELIABLE_CONFIDENCE:
        return damage
    if switching and timeline.off_field_after_swap:
        return damage
    if timeline.hit_end is None or exit_time >= timeline.hit_end:
        return damage
    hit_start = max(0.0, timeline.hit_start or 0.0)
    if exit_time <= hit_start:
        return 0.0
    span = timeline.hit_end - hit_start
    if span <= 0:
        return 0.0
    return damage * min(1.0, (exit_time - hit_start) / span)


# 标定后的时间轴按 (char_id, op, label, until) 索引；动作的标签或判定条件
# 变化时必须重新标定，不能误用旧窗口。
_CALIBRATED_TIMELINES: dict[tuple[str, str, str, str | None], ActionTimeline] = {
    ("sanhua", "skill", "E 朔雪永冻", None): ActionTimeline(
        hit_start=0.317,
        hit_end=0.517,
        cancel_start=1.000,
        recovery_end=1.600,
        confidence="high",
    ),
    ("sanhua", "liberation", "R 焦瞑冻土", None): ActionTimeline(
        hit_start=0.000,
        hit_end=0.200,
        lock_end=0.317,
        cancel_start=0.433,
        recovery_end=0.817,
        confidence="medium",
    ),
    ("camellya", "skill", "E 红椿盛绽", None): ActionTimeline(
        hit_start=0.167,
        hit_end=0.783,
        cancel_start=1.267,
        recovery_end=1.567,
        confidence="high",
    ),
    ("camellya", "forte", "E 一日花", None): ActionTimeline(
        hit_start=1.000,
        hit_end=1.250,
        cancel_start=1.300,
        recovery_end=1.450,
        confidence="high",
    ),
    ("camellya", "intro", "变奏技（自动）", None): ActionTimeline(
        hit_start=0.683,
        hit_end=0.883,
        cancel_start=1.200,
        lock_end=1.417,
        recovery_end=1.417,
        confidence="medium",
    ),
    ("cartethyia", "intro", "变奏技（自动）", None): ActionTimeline(
        hit_start=0.583,
        hit_end=1.183,
        cancel_start=0.883,
        lock_end=0.883,
        recovery_end=1.150,
        off_field_after_swap=True,
        preserve_damage=True,
        confidence="medium",
    ),
    ("cartethyia", "skill", "E 此剑以人之名", None): ActionTimeline(
        hit_start=0.067,
        hit_end=0.867,
        cancel_start=0.900,
        recovery_end=None,
        confidence="high",
    ),
    ("cartethyia", "attack", "空中攻击 下落", None): ActionTimeline(
        hit_start=0.017,
        hit_end=0.367,
        cancel_start=0.367,
        recovery_end=0.833,
        confidence="medium",
    ),
    ("carlotta", "forte", "E 暴力美学", None): ActionTimeline(
        hit_start=0.133,
        hit_end=0.783,
        cancel_start=0.783,
        recovery_end=1.167,
        preserve_damage=True,
        confidence="medium",
    ),
    ("carlotta", "skill", "E 示我璀璨", None): ActionTimeline(
        hit_start=0.667,
        hit_end=1.467,
        cancel_start=1.500,
        recovery_end=None,
        confidence="high",
    ),
    ("carlotta", "forte", "按住左键 末路见行", None): ActionTimeline(
        hit_start=0.300,
        hit_end=1.500,
        cancel_start=1.667,
        recovery_end=2.183,
        confidence="medium",
    ),
    ("carlotta", "forte", "R 致死以终", None): ActionTimeline(
        hit_start=0.000,
        hit_end=0.033,
        lock_end=0.817,
        cancel_start=0.817,
        recovery_end=1.967,
        confidence="medium",
    ),
}


def timeline_for(char_id: str, step: Any | None) -> ActionTimeline | None:
    """返回角色动作的标定时间轴；没有标定数据时返回 ``None``。

    兼容传入 roster 的 ``Step`` 或轴上的 ``PlanStep``。切人步骤不是角色
    动作，因此始终返回 ``None``。
    """
    action = getattr(step, "action", step)
    if action is None:
        return None
    op = getattr(action, "op", None)
    if op is None:
        return None
    label = getattr(action, "label", "") or ""
    until = getattr(action, "until", None)
    return _CALIBRATED_TIMELINES.get((char_id, op, label, until))
