"""Shared action vocabulary for simulator, recordings, and live policies."""

from __future__ import annotations

from typing import Any

SIM_ACTION_NAMES = (
    "attack", "heavy", "skill", "liberation", "echo",
    "switch_next", "dodge", "wait",
)
SWITCH_ACTION_NAMES = ("switch_1", "switch_2", "switch_3")
ACTION_NAMES = SIM_ACTION_NAMES + SWITCH_ACTION_NAMES
ACTION_COUNT = len(ACTION_NAMES)
SIM_ACTION_COUNT = len(SIM_ACTION_NAMES)
LIVE_ACTION_COUNT = len(ACTION_NAMES)
ACTION_TO_INDEX = {name: index for index, name in enumerate(ACTION_NAMES)}
INDEX_TO_ACTION = dict(enumerate(ACTION_NAMES))
ACTION_ALIASES = {
    "normal": "attack",
    "basic": "attack",
    "普攻": "attack",
    "heavy_attack": "heavy",
    "charged": "heavy",
    "重击": "heavy",
    "resonance": "skill",
    "e": "skill",
    "共鸣技能": "skill",
    "解放": "liberation",
    "r": "liberation",
    "声骸": "echo",
    "q": "echo",
    "switch": "switch_next",
    "切人": "switch_next",
    "switch_1": "switch_1", "switch_2": "switch_2", "switch_3": "switch_3",
    "切到1": "switch_1", "切到2": "switch_2", "切到3": "switch_3",
    "闪避": "dodge",
    "等待": "wait",
}


def normalize_action(value: str | int) -> str | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return INDEX_TO_ACTION.get(value)
    text = str(value or "").strip().lower()
    if text in ACTION_TO_INDEX:
        return text
    return ACTION_ALIASES.get(text)


def action_index(value: str | int) -> int | None:
    action = normalize_action(value)
    return None if action is None else ACTION_TO_INDEX[action]


def action_names_for_count(action_count: int) -> tuple[str, ...]:
    """Return the ordered names for a compatible model action head."""
    try:
        count = int(action_count)
    except (TypeError, ValueError) as exc:
        raise ValueError("策略动作数必须是整数") from exc
    if count == SIM_ACTION_COUNT:
        # Legacy live checkpoints also used eight heads.  Their first eight
        # names are identical, including switch_next.
        return SIM_ACTION_NAMES
    if count == LIVE_ACTION_COUNT:
        return ACTION_NAMES
    raise ValueError(
        f"不支持 {action_count} 动作的策略；仅支持 {SIM_ACTION_COUNT} "
        f"动作的旧实时/仿真模型和 {LIVE_ACTION_COUNT} 动作的新实时模型")


def action_name_for_count(index: int, action_count: int) -> str:
    names = action_names_for_count(action_count)
    if not 0 <= int(index) < len(names):
        raise ValueError(f"动作索引越界：{index}")
    return names[int(index)]


def allowed_actions(state: Any, *, team_size: int = 3,
                    slots: list[int] | None = None) -> list[str]:
    """Actions that are meaningful for the currently visible HUD state."""
    allowed = ["attack", "heavy", "wait"]
    if state.skill_ready("resonance"):
        allowed.append("skill")
    if state.skill_ready("echo"):
        allowed.append("echo")
    if state.skill_ready("liberation"):
        allowed.append("liberation")
    allowed.append("dodge")
    current = int(getattr(state, "current_index", -1))
    occupied = (list(range(min(3, int(team_size)))) if slots is None else
                sorted({slot for slot in slots if type(slot) is int and 0 <= slot <= 2}))
    if team_size > 1 and len(occupied) == team_size and current in occupied:
        allowed.append("switch_next")
        for slot in occupied:
            if slot != current:
                allowed.append(f"switch_{slot + 1}")
    return allowed
