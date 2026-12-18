"""轴的数据结构：一次完整的循环由若干"角色段落"组成。"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

from wwguide.roster.loader import Character, Step


class StepKind(str, Enum):
    """轴上一步的类型。"""

    SWITCH = "switch"      # 切人
    ACTION = "action"      # 角色动作（来自 rotation）
    WAIT = "wait"          # 等待/垫刀
    NOTE = "note"          # 纯提示


@dataclass(frozen=True)
class ActionTimeline:
    """单个动作的时间窗口，供合轴与响应时机计算使用。"""

    hit_start: float | None = None
    hit_end: float | None = None
    cancel_start: float | None = None
    lock_end: float | None = None
    recovery_end: float | None = None
    off_field_after_swap: bool = False
    preserve_damage: bool = False
    preserve_buff: bool = False
    switch_cooldown: float | None = None
    liberation_resets_switch_cd: bool = False
    confidence: str = "low"


@dataclass
class PlanStep:
    """轴上的一步。"""

    kind: StepKind
    char_id: str | None = None        # 这一步由谁执行
    to_char_id: str | None = None     # switch 专用：切到谁
    switch_key: str | None = None     # switch 专用：按哪个数字键
    action: Step | None = None        # ACTION 专用
    label: str = ""
    note: str = ""
    duration: float = 0.0
    intro: bool = False               # 这一步是否带变奏（协奏满时切人）
    outro: bool = False               # 这一步是否带延奏（切人时协奏满）
    timeline: ActionTimeline | None = None
    hold: bool = False
    cancel: str = "none"
    wait_condition: str | None = None  # 自定义轴的被动等待

    @property
    def display(self) -> str:
        return self.label or (self.action.label if self.action else "")


@dataclass(frozen=True)
class OrderEstimate:
    """A planner comparison, not a measured combat result."""

    order: tuple[str, ...]
    time: float
    score: float
    reasons: tuple[str, ...]


@dataclass
class TeamPlan:
    """一支队伍的完整轴。"""

    team: list[str]
    steps: list[PlanStep] = field(default_factory=list)
    loop_from: int = 0            # 循环从第几步开始（跳过开场铺垫）
    cycle_time: float = 0.0       # 一个循环的估计时长
    score: float = 0.0             # 规划器评分（越高越好）
    warnings: list[str] = field(default_factory=list)
    # 每个角色在 HUD 上的头像位（0 起）。默认按队伍顺序排 1/2/3；
    # 自动识别只认出 1~2 个头像格时，队伍不满 3 人但头像位可能是 0 和 2。
    slots: list[int] = field(default_factory=list)
    loop_count: int | None = None
    custom_axis: bool = False
    estimates: tuple[OrderEstimate, ...] = ()

    def slot_of(self, char_id: str) -> int:
        """角色在 HUD 上的头像位（0 起），找不到返回 -1。"""
        if self.slots:
            for cid, slot in zip(self.team, self.slots):
                if cid == char_id:
                    return slot
        try:
            return self.team.index(char_id)
        except ValueError:
            return -1

    def to_text(self, roster=None) -> str:
        """导出成可读文本。"""
        name = (lambda cid: roster.display_name(cid) if roster else cid)
        lines = []
        for i, step in enumerate(self.steps, 1):
            who = name(step.char_id) if step.char_id else ""
            if step.kind is StepKind.SWITCH:
                mark = "（延奏→变奏）" if step.intro else ""
                lines.append(f"{i:2d}. 切到 {name(step.to_char_id)} [{step.switch_key}]{mark}")
            else:
                prefix = f"[{who}] " if who else ""
                lines.append(f"{i:2d}. {prefix}{step.display}")
        return "\n".join(lines)


def char_field_time(char: Character, steps: list[Step] | None = None) -> float:
    """一个角色打完一套的时长：有 rotation 就按累加，否则用 field_time。"""
    source = steps if steps is not None else char.rotation
    total = sum(step.duration for step in source)
    return total if total > 0 else char.field_time
