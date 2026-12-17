"""Local custom combat axes: editable data, import/export and plan adapter.

The format is deliberately data-first.  A step records *what* is pressed,
*when* it becomes safe to leave the action, and how confident the timing is.
It can be entered as a compact text axis, edited as JSON/CSV, or imported
from community guide prose with conservative low-confidence defaults.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import os
import tempfile
from dataclasses import dataclass, field, replace
from enum import Enum
from pathlib import Path
import re
import shlex
import sys
from typing import TYPE_CHECKING, Any, Iterable

from wwguide.planner.rotation import (ActionTimeline, PlanStep, StepKind,
                                      TeamPlan)
from wwguide.roster.loader import KEYS, OPS, UNTIL, Roster, Step

if TYPE_CHECKING:
    from wwguide.vision.state import GameState


SCHEMA_VERSION = 2
SUPPORTED_VERSIONS = (1, 2)
MAX_DURATION = 600.0
MAX_REPEAT = 100
MAX_LOOP_COUNT = 2_147_483_647
CONFIDENCE = ("high", "medium", "low")
CANCEL_MODES = ("none", "swap", "cancel", "interrupt", "on_hit", "after_hit")
WUWA_ROTATION_BACKUP_FORMAT = "wuwa-rotation-planner-backup"
WUWA_ROTATION_BACKUP_VERSION = 1
TIMING_FIELDS = ("hit_start", "hit_end", "cancel_start", "lock_end", "recovery_end")
TIMING_FLAGS = ("preserve_damage", "preserve_buff", "off_field_after_swap")

ACTION_NAMES = {
    "attack": "普攻", "heavy": "重击", "skill": "共鸣技能", "forte": "共鸣回路",
    "liberation": "共鸣解放", "echo": "声骸技能", "intro": "变奏", "dodge": "闪避",
    "jump": "跳跃", "wait": "等待", "switch": "切人",
}

ACTION_ALIASES = {
    "普攻": "attack", "普通攻击": "attack", "平a": "attack",
    "重击": "heavy", "蓄力": "heavy", "长按普攻": "heavy",
    "技能": "skill", "共鸣技能": "skill", "e": "skill",
    "回路": "forte", "强化技能": "forte", "共鸣回路": "forte",
    "解放": "liberation", "大招": "liberation", "共鸣解放": "liberation",
    "r": "liberation", "声骸": "echo", "声骸技能": "echo", "q": "echo",
    "变奏": "intro", "变奏技": "intro", "入场": "intro",
    "闪避": "dodge", "闪": "dodge", "跳跃": "jump", "跳": "jump",
    "等待": "wait", "待机": "wait", "切人": "switch", "切换": "switch",
    "basic attack": "attack", "heavy attack": "heavy",
    "resonance skill": "skill", "resonance liberation": "liberation",
    "echo skill": "echo", "intro skill": "intro", "forte circuit": "forte",
}

DEFAULT_KEY = {
    "attack": "lmb", "heavy": "lmb_hold", "skill": "e", "forte": "lmb",
    "liberation": "r", "echo": "q", "intro": "none", "dodge": "shift",
    "jump": "space", "wait": "none", "switch": "none",
}
DEFAULT_DURATION = {
    "attack": 0.45, "heavy": 0.80, "skill": 0.80, "forte": 0.90,
    "liberation": 1.80, "echo": 0.80, "intro": 0.80, "dodge": 0.35,
    "jump": 0.35, "wait": 0.50, "switch": 0.35,
}
CSV_COLUMNS = (
    "order", "char_id", "slot", "op", "key", "label", "duration", "delay",
    "repeat", "hold", "cancel", "condition", "note", "confidence",
    *TIMING_FIELDS, *TIMING_FLAGS, "timeline_confidence", "id", "axis_settings",
)


class AxisError(ValueError):
    """The axis cannot be parsed or safely executed."""


@dataclass(frozen=True)
class AxisTimeline:
    hit_start: float | None = None
    hit_end: float | None = None
    cancel_start: float | None = None
    lock_end: float | None = None
    recovery_end: float | None = None
    preserve_damage: bool = False
    preserve_buff: bool = False
    off_field_after_swap: bool = False
    confidence: str = "low"

    def to_dict(self) -> dict[str, Any]:
        return {
            key: getattr(self, key)
            for key in (
                "hit_start", "hit_end", "cancel_start", "lock_end",
                "recovery_end", "preserve_damage", "preserve_buff",
                "off_field_after_swap", "confidence",
            )
        }


@dataclass(frozen=True)
class AxisStep:
    id: str
    char_id: str
    slot: int
    op: str
    key: str
    duration: float
    label: str = ""
    delay: float = 0.0
    repeat: int = 1
    hold: bool = False
    cancel: str = "none"
    condition: str | None = None
    note: str = ""
    confidence: str = "high"
    timeline: AxisTimeline | None = None

    def to_dict(self) -> dict[str, Any]:
        data = {
            "id": self.id, "char_id": self.char_id, "slot": self.slot,
            "op": self.op, "key": self.key, "label": self.label,
            "duration": self.duration, "delay": self.delay,
            "repeat": self.repeat, "hold": self.hold, "cancel": self.cancel,
            "condition": self.condition, "note": self.note,
            "confidence": self.confidence,
        }
        if self.timeline is not None:
            data["timeline"] = self.timeline.to_dict()
        return data


@dataclass
class CustomAxis:
    name: str
    team: list[str]
    steps: list[AxisStep]
    slots: list[int] = field(default_factory=list)
    loop_from: int | None = 0
    loop_count: int | None = None
    schema_version: int = SCHEMA_VERSION
    source: dict[str, Any] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "format": "wwguide-local-axis",
            "name": self.name,
            "team": list(self.team),
            "slots": list(self.slots),
            "loop_from": self.loop_from,
            "loop_count": self.loop_count,
            "source": dict(self.source),
            "metadata": dict(self.metadata),
            "warnings": list(self.warnings),
            "steps": [step.to_dict() for step in self.steps],
        }

    def to_json(self, *, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=indent) + "\n"

    def to_text(self) -> str:
        lines = [
            f"# wwguide-axis {self.schema_version}",
            f"name: {self.name}",
            "team: " + ", ".join(
                f"{cid}@{slot}" for cid, slot in zip(self.team, self.slots)),
            f"loop_from: {'none' if self.loop_from is None else self.loop_from}",
            "loop_count: " + (
                "infinite" if self.loop_count is None else str(self.loop_count)),
        ]
        if self.source or self.metadata or self.warnings:
            lines.append("# wwguide-extra " + json.dumps({
                "source": self.source, "metadata": self.metadata,
                "warnings": self.warnings,
            }, separators=(",", ":")))
        for index, step in enumerate(self.steps):
            fields = [
                f"op={step.op}", f"key={step.key}",
                f"duration={step.duration}", f"delay={step.delay}",
                f"repeat={step.repeat}", f"hold={int(step.hold)}",
                f"cancel={step.cancel}",
                f"condition={step.condition or 'none'}",
                f"confidence={step.confidence}",
            ]
            for name in ("id", "label", "note"):
                value = getattr(step, name)
                if not value:
                    continue
                if value.splitlines() != [value]:
                    fields.append(f"{name}_json={shlex.quote(json.dumps(value))}")
                else:
                    fields.append(f"{name}={shlex.quote(value)}")
            if step.timeline is not None:
                for name, value in step.timeline.to_dict().items():
                    if value is not None and value is not False:
                        fields.append(
                            f"tl_{name}={'1' if value is True else value}")
            lines.append(
                f"[{index}] {step.char_id}@{step.slot}: " + " ".join(fields))
        return "\n".join(lines) + "\n"

    @property
    def total_duration(self) -> float:
        return sum(
            (step.delay + step.duration) * step.repeat
            for step in self.steps)

    @property
    def inferred(self) -> bool:
        return any(step.confidence != "high" for step in self.steps)


def _number(value: Any, name: str, *, low: float, high: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise AxisError(f"{name} 必须是数字")
    if not low <= value <= high:
        raise AxisError(f"{name} 必须在 {low:g} 到 {high:g} 之间")
    return float(value)


def _integer(value: Any, name: str, *, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise AxisError(f"{name} 必须是整数")
    if value < low or value > high:
        raise AxisError(f"{name} 必须在 {low} 到 {high} 之间")
    return value


def _boolean(value: Any, name: str) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("true", "1", "yes", "on"):
            return True
        if text in ("false", "0", "no", "off", ""):
            return False
    raise AxisError(f"{name} 必须是 true/false")


def _normalize_op(value: str) -> str:
    text = str(value or "").strip().lower()
    if text in OPS:
        return text
    if text == "switch":
        return text
    return ACTION_ALIASES.get(text, text)


def _timeline_from(value: Any, prefix: str) -> AxisTimeline | None:
    if value is None:
        return None
    if not isinstance(value, dict):
        raise AxisError(f"{prefix} 必须是对象")
    unknown = set(value).difference(TIMING_FIELDS, TIMING_FLAGS, ("confidence",))
    if unknown:
        raise AxisError(f"{prefix} 未知字段：{', '.join(map(str, unknown))}")
    numbers: dict[str, float | None] = {}
    for name in TIMING_FIELDS:
        raw = value.get(name)
        numbers[name] = (
            None if raw in (None, "") else
            _number(raw, f"{prefix}.{name}", low=0.0, high=MAX_DURATION))
    if (numbers["hit_start"] is not None and numbers["hit_end"] is not None
            and numbers["hit_start"] > numbers["hit_end"]):
        raise AxisError(f"{prefix} 命中结束不能早于命中开始")
    if numbers["recovery_end"] is not None and any(
            numbers[name] is not None and numbers[name] > numbers["recovery_end"]
            for name in ("cancel_start", "lock_end")):
        raise AxisError(f"{prefix} 后摇结束不能早于可取消时间或锁定结束")
    confidence = str(value.get("confidence") or "low").lower()
    if confidence not in CONFIDENCE:
        raise AxisError(f"{prefix}.confidence 不支持：{confidence}")
    return AxisTimeline(
        **numbers,
        preserve_damage=_boolean(
            value.get("preserve_damage", False), f"{prefix}.preserve_damage"),
        preserve_buff=_boolean(
            value.get("preserve_buff", False), f"{prefix}.preserve_buff"),
        off_field_after_swap=_boolean(
            value.get("off_field_after_swap", False),
            f"{prefix}.off_field_after_swap"),
        confidence=confidence,
    )


def _step_from_dict(item: Any, index: int) -> AxisStep:
    if not isinstance(item, dict):
        raise AxisError(f"第 {index + 1} 步必须是对象")
    key = str(item.get("key") or "").strip().lower()
    hold = _boolean(item.get("hold", False), f"steps[{index}].hold")
    if key == "lmb_hold":
        key = "lmb"
        hold = True
    condition = item.get("condition")
    if condition in ("", "none", None):
        condition = None
    return AxisStep(
        id=str(item.get("id") or f"s{index + 1}"),
        char_id=str(item.get("char_id") or item.get("char") or "").strip(),
        slot=_integer(item.get("slot", -1), f"第 {index + 1} 步头像位", low=-1, high=2),
        op=_normalize_op(str(item.get("op") or "")),
        key=key,
        duration=_number(
            item.get("duration"), f"steps[{index}].duration",
            low=0.0, high=MAX_DURATION),
        label=str(item.get("label") or ""),
        delay=_number(
            item.get("delay", 0.0), f"steps[{index}].delay",
            low=0.0, high=MAX_DURATION),
        repeat=_integer(
            item.get("repeat", 1), f"steps[{index}].repeat",
            low=1, high=MAX_REPEAT),
        hold=hold,
        cancel=str(item.get("cancel") or "none").strip().lower(),
        condition=(None if condition is None
                   else str(condition).strip().lower()),
        note=str(item.get("note") or ""),
        confidence=str(item.get("confidence") or "high").strip().lower(),
        timeline=_timeline_from(item.get("timeline"), f"steps[{index}].timeline"),
    )


def validate_axis(axis: CustomAxis, roster: Roster | None = None) -> CustomAxis:
    """Normalize without changing a draft, regardless of where it came from."""
    if not isinstance(axis, CustomAxis):
        raise AxisError("需要一个自定义轴")
    if type(axis.schema_version) is not int or axis.schema_version not in SUPPORTED_VERSIONS:
        raise AxisError("不支持此轴版本")
    if not isinstance(axis.name, str) or not axis.name.strip():
        raise AxisError("轴名称不能为空")
    if len(axis.name.strip().splitlines()) != 1:
        raise AxisError("轴名称只能写一行")
    if not isinstance(axis.team, list) or not 1 <= len(axis.team) <= 3:
        raise AxisError("队伍需要 1 到 3 位角色")
    if any(not isinstance(item, str) or not re.fullmatch(r"[^\s,@:：]+", item)
           for item in axis.team):
        raise AxisError("角色编号不能为空，不能含空格、逗号、冒号或 @")
    if len(axis.team) != len(set(axis.team)):
        raise AxisError("队伍中不能有重复角色")
    if not isinstance(axis.slots, list):
        raise AxisError("头像位必须是列表")
    slots = list(axis.slots) or list(range(len(axis.team)))
    if len(slots) != len(axis.team):
        raise AxisError("头像位必须与队伍角色一一对应")
    for slot in slots:
        _integer(slot, "头像位", low=0, high=2)
    if len(slots) != len(set(slots)):
        raise AxisError("头像位不能重复")
    if roster is not None:
        for char_id in axis.team:
            if roster.get(char_id) is None:
                raise AxisError(f"角色库中找不到角色：{char_id}，请先在编辑器中更换角色")
    if not isinstance(axis.steps, list) or not axis.steps:
        raise AxisError("轴至少需要一个步骤")
    if axis.loop_from is not None:
        _integer(axis.loop_from, "循环起点（从 0 开始）", low=0, high=len(axis.steps) - 1)
    if axis.loop_count is not None:
        _integer(axis.loop_count, "总轮数", low=1, high=MAX_LOOP_COUNT)
    if not isinstance(axis.source, dict) or not isinstance(axis.metadata, dict):
        raise AxisError("source 和 metadata 必须是对象")
    if not isinstance(axis.warnings, list) or any(
            not isinstance(item, str) for item in axis.warnings):
        raise AxisError("warnings 必须是提示文本列表")
    try:
        json.dumps((axis.source, axis.metadata), allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise AxisError("轴来源和附加信息含有无法保存的数据") from exc
    seen_ids: set[str] = set()
    normalized: list[AxisStep] = []
    for index, step in enumerate(axis.steps):
        prefix = f"第 {index + 1} 步"
        if not isinstance(step, AxisStep):
            raise AxisError(f"{prefix} 必须是步骤对象")
        if not isinstance(step.id, str) or not step.id.strip() or step.id in seen_ids:
            raise AxisError(f"{prefix} 标识为空或重复")
        seen_ids.add(step.id)
        _integer(step.slot, f"{prefix} 头像位", low=-1, high=2)
        if step.char_id:
            if step.char_id not in axis.team:
                raise AxisError(f"{prefix} 角色不在当前队伍中：{step.char_id}")
            char_id = step.char_id
            slot = slots[axis.team.index(char_id)]
            if step.slot not in (-1, slot):
                raise AxisError(f"{prefix} 头像位与队伍不一致")
        elif step.slot in slots:
            slot = step.slot
            char_id = axis.team[slots.index(slot)]
        else:
            raise AxisError(f"{prefix} 必须给出有效的角色或头像位")
        duration = _number(step.duration, f"{prefix} 时长", low=0.0, high=MAX_DURATION)
        if duration <= 0.0:
            raise AxisError(f"{prefix} 时长必须大于 0 秒")
        delay = _number(step.delay, f"{prefix} 延迟", low=0.0, high=MAX_DURATION)
        _integer(step.repeat, f"{prefix} 重复次数", low=1, high=MAX_REPEAT)
        if step.op not in (*OPS, "switch"):
            raise AxisError(f"{prefix} 不支持的动作：{step.op}")
        if step.key not in KEYS:
            raise AxisError(f"{prefix} 不支持的按键：{step.key}")
        if step.cancel not in CANCEL_MODES:
            raise AxisError(f"{prefix} 不支持的取消方式：{step.cancel}")
        if step.condition is not None and step.condition not in UNTIL:
            raise AxisError(f"{prefix} 不支持的条件：{step.condition}")
        if step.confidence not in CONFIDENCE:
            raise AxisError(f"{prefix} 不支持的可信度：{step.confidence}")
        if not isinstance(step.label, str) or not isinstance(step.note, str):
            raise AxisError(f"{prefix} 显示名与备注必须是文本")
        hold = _boolean(step.hold, f"{prefix} 长按") or step.key == "lmb_hold"
        key = "lmb" if step.key == "lmb_hold" else step.key
        timeline = step.timeline
        if timeline is not None:
            if not isinstance(timeline, AxisTimeline):
                raise AxisError(f"{prefix} 时间窗必须是时间窗对象")
            timeline = _timeline_from(timeline.to_dict(), f"{prefix} 时间窗")
        normalized.append(replace(step, char_id=char_id, slot=slot, key=key,
                                  hold=hold, duration=duration, delay=delay,
                                  timeline=timeline))
    return CustomAxis(
        name=axis.name.strip(), team=list(axis.team), slots=slots,
        steps=normalized, loop_from=axis.loop_from, loop_count=axis.loop_count,
        schema_version=SCHEMA_VERSION, source=dict(axis.source),
        metadata=dict(axis.metadata), warnings=list(axis.warnings))


def step_sends_input(step: AxisStep) -> bool:
    return step.op == "switch" or (step.op not in ("wait", "intro") and step.key != "none")


def resolve_axis_duration(duration: float, timeline: AxisTimeline | ActionTimeline | None,
                          cancel: str, *, switching: bool, has_next: bool = True) -> float:
    """Use the same measured exit window for coaching and local playback."""
    from wwguide.engine.timeline import RELIABLE_CONFIDENCE, resolve_action_window

    if timeline is None or timeline.confidence not in RELIABLE_CONFIDENCE:
        return duration
    if isinstance(timeline, AxisTimeline):
        timeline = ActionTimeline(**timeline.to_dict())
    window = resolve_action_window(duration, timeline)
    if (not has_next or cancel not in CANCEL_MODES or cancel == "none"
            or (cancel == "swap" and not switching)):
        return window.normal
    earliest = window.switch if switching else window.chain
    if cancel in ("on_hit", "after_hit"):
        hit = timeline.hit_start if cancel == "on_hit" else timeline.hit_end
        return window.normal if hit is None else max(earliest, hit)
    return earliest


def validate_playable_axis(axis: CustomAxis, roster: Roster | None = None) -> CustomAxis:
    """Allow unfinished drafts to be edited while rejecting empty sessions."""
    normalized = validate_axis(axis, roster)
    if not any(step_sends_input(step) for step in normalized.steps):
        raise AxisError("整条轴只有等待或无按键占位，请先在「编辑轴」中补上动作和按键")
    if (normalized.loop_count is None and normalized.loop_from is not None
            and not any(step_sends_input(step)
                        for step in normalized.steps[normalized.loop_from:])):
        raise AxisError("循环部分只有等待，请调整循环起点或改为只执行一轮")
    return normalized


def _axis_from_v1(value: dict[str, Any]) -> CustomAxis:
    team = value.get("team", [])
    if isinstance(team, dict):
        team = [
            {"char_id": char_id, "slot": slot}
            for char_id, slot in team.items()
        ]
    ids: list[str] = []
    slots: list[int] = []
    if not isinstance(team, list):
        raise AxisError("team 必须是角色 id 列表")
    for item in team:
        if isinstance(item, str):
            ids.append(item.strip())
        elif isinstance(item, dict):
            ids.append(str(item.get("char_id") or item.get("char") or "").strip())
            if "slot" in item:
                slots.append(_integer(item["slot"], "头像位", low=0, high=2))
        else:
            raise AxisError("team 的每一项必须是角色 id 或 {char_id, slot}")
    if not slots:
        slots = list(range(len(ids)))
    if not isinstance(value.get("steps"), list):
        raise AxisError("steps 必须是动作列表")
    steps = [
        _step_from_dict(item, index)
        for index, item in enumerate(value.get("steps") or [])
    ]
    return CustomAxis(
        name=str(value.get("name") or "未命名轴"),
        team=ids, slots=slots, steps=steps,
        loop_from=value.get("loop_from", 0),
        loop_count=value.get("loop_count"),
        schema_version=SCHEMA_VERSION,
        source=value.get("source", {}),
        metadata=value.get("metadata", {}),
        warnings=value.get("warnings", []),
    )


def parse_axis(data: dict[str, Any] | str | CustomAxis, roster: Roster | None = None,
               *, allow_text: bool = True) -> CustomAxis:
    if isinstance(data, CustomAxis):
        return validate_axis(data, roster)
    if isinstance(data, str):
        stripped = data.lstrip("\ufeff").strip()
        if stripped.startswith("{"):
            try:
                value = json.loads(stripped)
            except json.JSONDecodeError as exc:
                raise AxisError(f"JSON 解析失败：{exc}") from exc
        elif allow_text:
            return parse_axis_text(stripped, roster)
        else:
            raise AxisError("需要 JSON 对象")
    else:
        value = data
    if not isinstance(value, dict):
        raise AxisError("轴必须是 JSON 对象")
    if value.get("format", "wwguide-local-axis") != "wwguide-local-axis":
        raise AxisError("此文件不是本地单轴，请从「导入轴」打开合集或社区备份")
    version = value.get("schema_version", SCHEMA_VERSION)
    if type(version) is not int or version not in SUPPORTED_VERSIONS:
        raise AxisError(f"不支持的轴版本 {version!r}；支持 1、2")
    if version == 1:
        axis = _axis_from_v1(value)
    else:
        raw_steps = value.get("steps")
        if not isinstance(raw_steps, list):
            raise AxisError("steps 必须是动作列表")
        team = value.get("team")
        if not isinstance(team, list) or not all(isinstance(item, str) for item in team):
            raise AxisError("team 必须是角色编号列表")
        axis = CustomAxis(
            name=value.get("name", "未命名轴"),
            team=[item.strip() for item in team],
            slots=value.get("slots", []),
            steps=[
                _step_from_dict(item, index)
                for index, item in enumerate(raw_steps)
            ],
            loop_from=value.get("loop_from", 0),
            loop_count=value.get("loop_count"),
            schema_version=SCHEMA_VERSION,
            source=value.get("source", {}),
            metadata=value.get("metadata", {}),
            warnings=value.get("warnings", []),
        )
    return validate_axis(axis, roster)


def _step_from_fields(fields: dict[str, str], index: int, char_id: str, slot: int) -> AxisStep:
    """Decode typed values shared by the editable text and spreadsheet formats."""
    values: dict[str, Any] = {"char_id": char_id, "slot": slot}
    timeline: dict[str, Any] = {}
    for name, value in fields.items():
        if name in ("id_json", "label_json", "note_json"):
            name = name[:-5]
            value = json.loads(value)
            if not isinstance(value, str):
                raise AxisError(f"{name} 必须是文本")
        if name in values:
            raise AxisError(f"重复字段：{name}")
        if name in ("duration", "delay"):
            values[name] = float(value.strip().removesuffix("s").removesuffix("S"))
        elif name == "repeat":
            values[name] = int(value)
        elif name in ("id", "op", "key", "label", "note", "confidence", "hold",
                      "cancel", "condition"):
            values[name] = value
        elif name.startswith("tl_"):
            attribute = name[3:]
            timeline[attribute] = float(value) if attribute in TIMING_FIELDS else value
        else:
            raise AxisError(f"不认识的字段：{name}")
    op = _normalize_op(values.get("op", ""))
    if op not in ACTION_NAMES:
        raise AxisError(f"不认识的动作：{op or '空白'}")
    values.setdefault("duration", DEFAULT_DURATION[op])
    values.setdefault("key", DEFAULT_KEY[op])
    if timeline:
        values["timeline"] = timeline
    return _step_from_dict(values, index)


def _text_fields(body: str) -> dict[str, str]:
    tokens = shlex.split(body, posix=True)
    if not tokens:
        raise AxisError("缺少动作")
    fields: dict[str, str] = {}
    if "=" not in tokens[0]:
        fields["op"] = tokens.pop(0)
    for token in tokens:
        match = re.fullmatch(r"(?:x|×)(\d+)", token, re.IGNORECASE)
        if match:
            name, value = "repeat", match.group(1)
        elif re.fullmatch(r"(?:\d+(?:\.\d+)?|\.\d+)[sS]", token):
            name, value = "duration", token[:-1]
        elif "=" in token:
            name, value = token.split("=", 1)
            name = name.strip().lower()
        elif ("label" not in fields and "op" in fields and
              not re.match(r"(?:[-+\d.]|[x×]\d)", token, re.IGNORECASE)):
            name, value = "label", token
        else:
            raise AxisError(f"请使用 字段=值 格式：{token}")
        if name in fields:
            raise AxisError(f"重复字段：{name}")
        fields[name] = value
    return fields


def parse_axis_text(text: str, roster: Roster | None = None) -> CustomAxis:
    name = "未命名轴"
    team: list[str] = []
    slots: list[int] = []
    declared_team = False
    loop_from: int | None = 0
    loop_count: int | None = None
    steps: list[AxisStep] = []
    extra: dict[str, Any] = {}

    def resolve_character(char_id: str) -> str:
        if not char_id:
            raise AxisError("缺少角色名")
        if roster is None:
            return char_id
        candidate = roster.get(char_id) or roster.by_name(char_id)
        if candidate is None:
            raise AxisError(f"角色不存在：{char_id}")
        return candidate.id

    for line_number, raw in enumerate(text.lstrip("\ufeff").splitlines(), 1):
        line = raw.strip()
        try:
            if line.startswith("# wwguide-extra "):
                extra = json.loads(line.removeprefix("# wwguide-extra "))
                if not isinstance(extra, dict):
                    raise AxisError("附加信息必须是对象")
                continue
            if line.startswith("# wwguide-axis "):
                if int(line.removeprefix("# wwguide-axis ")) not in SUPPORTED_VERSIONS:
                    raise AxisError("不支持此轴版本")
                continue
            if not line or line.startswith("#"):
                continue
            match = re.fullmatch(r"([^:：]*)[:：]\s*(.*)", line)
            if not match:
                raise AxisError("应写成「角色：动作 时长」或「字段：值」")
            who, body = match.group(1).strip(), match.group(2)
            if who == "name":
                name = body
                continue
            if who == "team":
                if declared_team or steps:
                    raise AxisError("队伍只需在动作前声明一次")
                declared_team = True
                for entry in re.split("[,，]", body):
                    member = re.fullmatch(r"(.+?)@(\d+)", entry.strip())
                    if not member:
                        raise AxisError("队伍应写成「角色编号@头像位」")
                    team.append(resolve_character(member.group(1).strip()))
                    slots.append(int(member.group(2)))
                continue
            if who == "loop_from":
                loop_from = None if body.lower() == "none" else int(body)
                continue
            if who == "loop_count":
                loop_count = None if body.lower() in ("infinite", "none", "无限") else int(body)
                continue
            bracket = re.fullmatch(r"\[(\d+)\]\s+([^@\s]+)@(\d+)", who)
            if bracket:
                if int(bracket.group(1)) != len(steps):
                    raise AxisError(f"步骤编号应为 {len(steps)}")
                char_id = resolve_character(bracket.group(2))
                slot = int(bracket.group(3))
            else:
                char_id = resolve_character(who or (steps[-1].char_id if steps else ""))
                slot = (slots[team.index(char_id)] if char_id in team else
                        next((number for number in range(3) if number not in slots), 3))
            if char_id not in team:
                if declared_team:
                    raise AxisError(f"角色不在已声明的队伍中：{char_id}")
                team.append(char_id)
                slots.append(slot)
            steps.append(_step_from_fields(_text_fields(body), len(steps), char_id, slot))
        except (ValueError, OverflowError) as exc:
            message = str(exc) if isinstance(exc, AxisError) else "请检查数值、引号和附加信息"
            raise AxisError(f"第 {line_number} 行：{message}") from exc
    return validate_axis(CustomAxis(
        name=name, team=team, slots=slots, steps=steps,
        loop_from=loop_from, loop_count=loop_count,
        source=extra.get("source", {}), metadata=extra.get("metadata", {}),
        warnings=extra.get("warnings", [])), roster)


def load_axis_file(path: str | Path, roster: Roster | None = None) -> CustomAxis:
    axes, warnings = load_axes_file(path, roster)
    if len(axes) != 1:
        raise AxisError("请先选择要使用的单条轴" if axes else "，".join(warnings))
    return validate_axis(axes[0], roster)


def _wuwa_character_slots(slots: Any) -> dict[int, str]:
    """Use HUD slotIndex even when the community website reorders its lanes."""
    if not isinstance(slots, list):
        raise AxisError("缺少角色栏位")
    members: dict[int, str] = {}
    seen: set[int] = set()
    for position, item in enumerate(slots):
        if item is None:
            continue
        if not isinstance(item, dict):
            raise AxisError("角色栏位格式错误")
        slot = _integer(item.get("slotIndex", position), "头像位", low=0, high=2)
        if slot in seen:
            raise AxisError("头像位重复")
        seen.add(slot)
        character = item.get("character")
        if character is None:
            continue
        if not isinstance(character, dict):
            raise AxisError("角色数据格式错误")
        char_id = str(character.get("id") or "").strip()
        if char_id:
            members[slot] = char_id
    if len(set(members.values())) != len(members):
        raise AxisError("多个人物栏位指向同一角色")
    return dict(sorted(members.items()))


def _wuwa_block_to_axis_step(block: Any, char_id: str, slot: int,
                             step_id: str) -> AxisStep:
    label = str(block.get("label") or "").strip() if isinstance(block, dict) else ""
    if not label:
        label = "未命名动作"
    # The planner's blocks are free-form labels, not semantic actions.  Only
    # use an exact alias (e.g. E, R, Q, dodge, basic attack); otherwise retain
    # the original text as a low-confidence wait-like placeholder rather than
    # inventing a key.  A wait does not send input and can be edited safely.
    normalized = _normalize_op(label)
    if normalized not in (*OPS, "switch"):
        normalized = "wait"
        key = "none"
        confidence = "low"
    else:
        key = DEFAULT_KEY.get(normalized, "none")
        confidence = "medium"
    return AxisStep(
        id=step_id, char_id=char_id, slot=slot, op=normalized, key=key,
        duration=DEFAULT_DURATION.get(normalized, 0.5), label=label,
        note="来自社区排轴站的自由文本块；动作和时长需人工校正",
        confidence=confidence,
    )


def community_backup_to_axes(payload: dict[str, Any], *,
                             roster: Roster | None = None
                             ) -> tuple[list[CustomAxis], list[str]]:
    """Convert Wuthering Waves Rotation Planner backup JSON to local axes.

    The community planner stores a team snapshot as a JSON string under
    ``wuwa-rotation-saved-teams`` inside an origin-independent backup.  Its
    blocks are visual text labels with no key/timing metadata, so imported
    steps are deliberately low confidence and remain editable before use.
    """
    if not isinstance(payload, dict):
        raise AxisError("社区排轴备份必须是 JSON 对象")
    if payload.get("format") != WUWA_ROTATION_BACKUP_FORMAT:
        raise AxisError(
            f"不是社区排轴备份（需要 format={WUWA_ROTATION_BACKUP_FORMAT}）")
    version = payload.get("version")
    if type(version) is not int or version != WUWA_ROTATION_BACKUP_VERSION:
        raise AxisError(f"不支持的社区排轴备份版本：{version!r}")
    data = payload.get("data")
    if not isinstance(data, dict):
        raise AxisError("社区排轴备份缺少 data 对象")
    raw_teams = data.get("wuwa-rotation-saved-teams")
    if raw_teams is None:
        return [], ["备份没有保存的队伍；可以继续导入当前队伍或其它来源"]
    try:
        teams = json.loads(raw_teams) if isinstance(raw_teams, str) else raw_teams
    except (TypeError, ValueError, RecursionError) as exc:
        raise AxisError(f"社区排轴备份的保存队伍不是有效 JSON：{exc}") from exc
    if not isinstance(teams, list):
        raise AxisError("社区排轴备份的保存队伍必须是数组")
    axes: list[CustomAxis] = []
    warnings: list[str] = []
    for team_index, team in enumerate(teams):
        if not isinstance(team, dict):
            warnings.append(f"第 {team_index + 1} 个保存队伍不是对象，已跳过")
            continue
        team_name = str(team.get("name") or f"社区队伍 {team_index + 1}")
        try:
            by_index = _wuwa_character_slots(team.get("slots"))
        except AxisError as exc:
            warnings.append(f"队伍 {team_name} 已跳过，{exc}")
            continue
        axes_payload = team.get("axes")
        if not isinstance(axes_payload, list):
            warnings.append(f"队伍 {team_name} 没有 axes 数组，已跳过")
            continue
        if not axes_payload:
            warnings.append(f"队伍 {team_index + 1}（{team_name}）没有轴")
        for axis_index, axis_data in enumerate(axes_payload):
            location = f"队伍 {team_index + 1}（{team_name}）第 {axis_index + 1} 条轴"
            if not isinstance(axis_data, dict):
                warnings.append(f"{location} 不是对象，已跳过")
                continue
            entries = axis_data.get("entries")
            if not isinstance(entries, list) or not entries:
                warnings.append(f"{location} 没有有效的动作块列表，已跳过")
                continue
            axis_name = f"{team_name} · {axis_data.get('name') or f'轴 {axis_index + 1}'}"
            if any(not isinstance(entry, dict) or type(entry.get("slotIndex")) is not int
                   or not 0 <= entry["slotIndex"] <= 2 for entry in entries):
                warnings.append(f"{location}（{axis_name}）含有无效的头像位，已跳过")
                continue
            members = dict(by_index)
            steps: list[AxisStep] = []
            for entry_index, entry in enumerate(entries):
                block = entry.get("block")
                slot_index = entry["slotIndex"]
                char_id = members.setdefault(slot_index, f"slot-{slot_index + 1}")
                steps.append(_wuwa_block_to_axis_step(
                    block, char_id, slot_index, f"s{entry_index + 1}"))
            axis_slots = sorted(members)
            axis_team = [members[slot] for slot in axis_slots]
            imported = CustomAxis(
                name=axis_name, team=axis_team, slots=axis_slots,
                steps=steps, loop_from=0,
                source={
                    "kind": "wuwa_rotation_planner_backup",
                    "team_id": str(team.get("id") or ""),
                    "axis_id": str(axis_data.get("id") or ""),
                    "team_number": team_index + 1,
                    "axis_number": axis_index + 1,
                },
                metadata={"requires_timing_review": True},
                warnings=[
                    "社区排轴站的区块只有自由文本，没有按键与时长；已按低置信度导入，使用前请校正",
                ],
            )
            try:
                imported = validate_axis(imported)
            except AxisError as exc:
                warnings.append(f"{location}（{axis_name}）已跳过，{exc}")
                continue
            if roster is not None:
                unknown = [char_id for char_id in axis_team
                           if roster.get(char_id) is None]
                if unknown:
                    imported.warnings.append(
                        "角色库中没有这些角色：" + "、".join(unknown)
                        + "；请先校正角色 id 后再执行")
            axes.append(imported)
    if not axes:
        warnings.append("备份里没有包含动作块的可导入轴")
    return axes, warnings


def _write_axis_bytes(path: Path, data: bytes, *, overwrite: bool = True) -> Path:
    """Publish a complete UTF-8 file or leave the previous one untouched."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if overwrite:
            os.replace(temporary, path)
        elif os.name == "nt":
            os.rename(temporary, path)
        else:
            os.link(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return path


def save_axis_file(axis: CustomAxis, path: str | Path, *,
                   text_format: bool | None = None, overwrite: bool = True) -> Path:
    file_path = Path(path)
    axis = validate_axis(axis)
    if text_format is None:
        text_format = file_path.suffix.lower() in (".txt", ".axis")
    if file_path.suffix.lower() == ".csv":
        data = axis_to_csv(axis).encode("utf-8-sig")
    else:
        data = (axis.to_text() if text_format else axis.to_json()).encode("utf-8")
    return _write_axis_bytes(file_path, data, overwrite=overwrite)


def save_axis_snapshot(axis: CustomAxis, directory: Path) -> Path:
    """Bind the normal and elevated session to the same immutable, selected axis."""
    data = validate_playable_axis(axis).to_json().encode("utf-8")
    target = directory / (hashlib.sha256(data).hexdigest() + ".json")
    try:
        return _write_axis_bytes(target, data, overwrite=False)
    except FileExistsError:
        if not target.is_symlink() and target.read_bytes() == data:
            return target
        raise AxisError("当前轴的启动副本已被改动，已取消启动以免加载错误内容") from None


def save_community_axes(axes: list[CustomAxis], path: str | Path, *,
                        overwrite: bool = True) -> Path:
    """Export local axes as a portable, multi-axis JSON bundle."""
    if not axes:
        raise AxisError("至少选择一条轴才能导出合集")
    payload = {
        "format": "wwguide-local-axis-bundle",
        "schema_version": SCHEMA_VERSION,
        "axes": [validate_axis(axis).to_dict() for axis in axes],
    }
    data = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    return _write_axis_bytes(Path(path), data, overwrite=overwrite)


def _read_axes_payload(path: str | Path) -> tuple[str, Any]:
    """Classify one read using the same format detection as import."""
    file_path = Path(path)
    try:
        text = file_path.read_bytes().decode("utf-8-sig")
    except UnicodeError as exc:
        raise AxisError("无法读取文字，请将轴文件另存为 UTF-8 编码") from exc
    except OSError as exc:
        raise AxisError(f"读取轴文件失败：{exc}") from exc
    ext = file_path.suffix.lower()
    if ext == ".csv":
        return "csv", text
    if ext not in (".json", ".backup") and not text.lstrip().startswith("{"):
        return "text", text
    try:
        payload = json.loads(text)
    except (ValueError, RecursionError) as exc:
        raise AxisError(f"JSON 解析失败：{exc}") from exc
    kind = payload.get("format") if isinstance(payload, dict) else None
    if kind == WUWA_ROTATION_BACKUP_FORMAT:
        return "community-backup", payload
    if kind == "wwguide-local-axis-bundle":
        return "local-bundle", payload
    return "json", payload


def _bundle_members(payload: dict[str, Any]) -> list:
    version = payload.get("schema_version", SCHEMA_VERSION)
    if type(version) is not int or version not in SUPPORTED_VERSIONS:
        raise AxisError(f"不支持的轴合集版本：{version!r}")
    raw_axes = payload.get("axes")
    if not isinstance(raw_axes, list) or not raw_axes:
        raise AxisError("本地轴合集至少需要一条轴")
    return raw_axes


def _parse_local_bundle(payload: dict[str, Any],
                        roster: Roster | None = None) -> list[CustomAxis]:
    axes = []
    for index, item in enumerate(_bundle_members(payload), 1):
        try:
            axes.append(parse_axis(item, roster, allow_text=False))
        except (AxisError, RecursionError, OverflowError) as exc:
            raise AxisError(f"合集中的第 {index} 条轴：{exc}") from exc
    return axes


def load_axes_file(path: str | Path, roster: Roster | None = None, *,
                   for_editing: bool = False) -> tuple[list[CustomAxis], list[str]]:
    """Load one axis, a local bundle, or a community planner backup."""
    kind, payload = _read_axes_payload(path)
    validation_roster = None if for_editing else roster
    if kind == "csv":
        axes = [parse_axis_csv(payload, validation_roster)]
    elif kind == "community-backup":
        return community_backup_to_axes(payload, roster=roster)
    elif kind == "local-bundle":
        axes = _parse_local_bundle(payload, validation_roster)
    elif kind == "json":
        axes = [parse_axis(payload, validation_roster, allow_text=False)]
    else:
        axes = [parse_axis_text(payload, validation_roster)]
    if for_editing and roster is not None:
        for axis in axes:
            unknown = [member for member in axis.team if roster.get(member) is None]
            if unknown:
                warning = "角色库中没有这些角色：" + "、".join(unknown) + "，请在编辑轴中更换角色"
                if warning not in axis.warnings:
                    axis.warnings.append(warning)
    return axes, []


def _spreadsheet_text(value: str) -> str:
    if (value.startswith(("'", "\t", "\n", "\r"))
            or value.lstrip().startswith(("=", "+", "-", "@"))):
        return "'" + value
    return value


def axis_to_csv(axis: CustomAxis) -> str:
    axis = validate_axis(axis)
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=CSV_COLUMNS)
    writer.writeheader()
    settings = axis.to_dict()
    settings.pop("steps")
    settings["csv_escaped"] = True
    for order, step in enumerate(axis.steps):
        row = step.to_dict()
        timeline = row.pop("timeline", None)
        row.update(order=order, hold=int(step.hold), condition=step.condition or "")
        if timeline is not None:
            for name, value in timeline.items():
                column = "timeline_confidence" if name == "confidence" else name
                row[column] = int(value) if isinstance(value, bool) else value
        if order == 0:
            row["axis_settings"] = json.dumps(settings, ensure_ascii=False, separators=(",", ":"))
        for name in ("char_id", "label", "note", "id"):
            row[name] = _spreadsheet_text(row[name])
        writer.writerow(row)
    return stream.getvalue()


def parse_axis_csv(text: str, roster: Roster | None = None) -> CustomAxis:
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff"), newline=""), strict=True)
    settings: dict[str, Any] = {}
    rows: dict[int, tuple[int, dict[str, str]]] = {}
    try:
        header = reader.fieldnames
        if not header or not {"char_id", "op", "duration"}.issubset(header):
            raise AxisError("CSV 表头至少需要 char_id、op、duration 三列")
        if len(set(header)) != len(header):
            raise AxisError("CSV 表头有重复列")
        for row in reader:
            line = reader.line_num
            if None in row:
                raise AxisError(f"CSV 第 {line} 行列数过多，请检查引号和逗号")
            if not any(value and value.strip() for value in row.values()):
                continue
            order = int(row["order"]) if "order" in header else len(rows)
            if order < 0 or order in rows:
                raise AxisError(f"CSV 第 {line} 行步骤编号重复或小于 0")
            if row.get("axis_settings"):
                if settings:
                    raise AxisError("CSV 只能包含一组轴设置")
                settings = json.loads(row["axis_settings"])
                if (not isinstance(settings, dict)
                        or settings.get("format") != "wwguide-local-axis"):
                    raise AxisError("CSV 中的轴设置无效")
            rows[order] = (line, row)
    except (csv.Error, ValueError, TypeError, RecursionError) as exc:
        if isinstance(exc, AxisError):
            raise
        raise AxisError(f"CSV 第 {reader.line_num} 行的步骤编号、轴设置或引号错误") from exc
    if not rows:
        raise AxisError("CSV 中没有动作")
    team: list[str] = []
    slots: list[int] = []
    steps: list[AxisStep] = []
    for order in sorted(rows):
        line, row = rows[order]
        if settings.get("csv_escaped") is True:
            for name in ("char_id", "label", "note", "id"):
                if row.get(name):
                    row[name] = row[name].removeprefix("'")
        char_id = (row.get("char_id") or "").strip()
        if not char_id or not row.get("duration"):
            raise AxisError(f"CSV 第 {line} 行缺少角色或动作时长")
        try:
            if row.get("slot"):
                slot = int(row["slot"])
            elif settings:
                slot = -1
            elif char_id in team:
                slot = slots[team.index(char_id)]
            else:
                slot = next((number for number in range(3) if number not in slots), 3)
            if char_id not in team:
                team.append(char_id)
                slots.append(slot)
            fields = {name: row[name] for name in (
                "id", "op", "key", "label", "duration", "delay", "repeat",
                "hold", "cancel", "condition", "note", "confidence") if row.get(name)}
            for name in (*TIMING_FIELDS, *TIMING_FLAGS):
                if row.get(name):
                    fields["tl_" + name] = row[name]
            if row.get("timeline_confidence"):
                fields["tl_confidence"] = row["timeline_confidence"]
            elif "timeline_confidence" not in row and any(
                    name.startswith("tl_") for name in fields):
                fields["tl_confidence"] = fields.get("confidence", "low")
            steps.append(_step_from_fields(fields, len(steps), char_id, slot))
        except (ValueError, OverflowError) as exc:
            message = str(exc) if isinstance(exc, AxisError) else "数值或格式错误"
            raise AxisError(f"CSV 第 {line} 行：{message}") from exc
    if settings:
        return parse_axis({**settings, "steps": [step.to_dict() for step in steps]}, roster)
    return validate_axis(CustomAxis(
        name="CSV 导入轴", team=team, slots=slots, steps=steps), roster)


def community_text_to_axis(
    text: str,
    *,
    roster: Roster | None = None,
    team: list[str] | None = None,
    default_char_id: str | None = None,
) -> CustomAxis:
    """Conservatively turn guide prose into editable steps.

    Unknown lines are preserved instead of guessed.  Every imported action is
    marked low confidence until a person or measured timeline calibrates it.
    """
    selected_team = list(team or ([default_char_id] if default_char_id else []))
    if roster is not None:
        normalized: list[str] = []
        for item in selected_team:
            char = roster.get(item) or roster.by_name(item)
            if char is not None:
                normalized.append(char.id)
        selected_team = normalized
    selected_slots = list(range(len(selected_team)))
    steps: list[AxisStep] = []
    unparsed: list[str] = []
    keyword_map = (
        ("resonance liberation", "liberation"), ("resonance skill", "skill"),
        ("echo skill", "echo"), ("intro skill", "intro"),
        ("basic attack", "attack"), ("charged attack", "heavy"),
        ("heavy attack", "heavy"), ("forte circuit", "forte"),
        ("ultimate", "liberation"), ("liberation", "liberation"),
        ("heavy", "heavy"), ("basic", "attack"), ("attack", "attack"),
        ("skill", "skill"), ("intro", "intro"), ("echo", "echo"),
        ("jump", "jump"), ("dodge", "dodge"), ("plunge", "heavy"),
        ("重击", "heavy"), ("普攻", "attack"), ("普通攻击", "attack"),
        ("共鸣解放", "liberation"), ("解放", "liberation"),
        ("共鸣技能", "skill"), ("技能", "skill"), ("声骸", "echo"),
        ("变奏", "intro"), ("跳跃", "jump"), ("闪避", "dodge"),
        ("等待", "wait"),
    )
    for raw in text.splitlines():
        original = raw.strip()
        if not original or original.startswith(("#", "//", "-")):
            continue
        if len(original) > 300:
            unparsed.append(original)
            continue
        lower = original.lower()
        char_id = default_char_id
        if roster is not None:
            for candidate in roster.all():
                names = (candidate.id, candidate.name_cn, candidate.name_en)
                if any(name and name.lower() in lower for name in names):
                    char_id = candidate.id
                    break
        op = next(
            (mapped for keyword, mapped in keyword_map if keyword in lower),
            None)
        if op is None:
            unparsed.append(original)
            continue
        actions_in_line = [
            mapped for keyword, mapped in keyword_map
            if keyword in lower
        ]
        distinct: list[str] = []
        for candidate in actions_in_line:
            if candidate not in distinct:
                distinct.append(candidate)
        if len(distinct) > 1:
            # A compact guide line often contains several actions.  Keep the
            # order of the keyword occurrences instead of collapsing to one.
            positions = []
            for keyword, mapped in keyword_map:
                start = 0
                while True:
                    at = lower.find(keyword, start)
                    if at < 0:
                        break
                    positions.append((at, len(keyword), mapped))
                    start = at + len(keyword)
            positions.sort(key=lambda item: (item[0], -item[1]))
            covered_until = -1
            for at, length, mapped in positions:
                if at < covered_until:
                    continue
                if char_id is None:
                    char_id = selected_team[0] if selected_team else "rover"
                if char_id not in selected_team:
                    selected_team.append(char_id)
                    selected_slots.append(len(selected_slots))
                duration = DEFAULT_DURATION.get(mapped, 0.5)
                steps.append(AxisStep(
                    id=f"s{len(steps) + 1}", char_id=char_id,
                    slot=selected_slots[selected_team.index(char_id)],
                    op=mapped, key=DEFAULT_KEY.get(mapped, "none"),
                    duration=duration, label=original[:120],
                    note="攻略文本推断，需实测校正", confidence="low"))
                covered_until = at + length
            continue
        if char_id is None:
            char_id = selected_team[0] if selected_team else "rover"
        if char_id not in selected_team:
            selected_team.append(char_id)
            selected_slots.append(len(selected_slots))
        duration_match = re.search(
            r"(?:duration\s*=\s*|@\s*|\()(\d+(?:\.\d+)?)\s*s\b",
            original, re.IGNORECASE)
        duration = (
            float(duration_match.group(1)) if duration_match
            else DEFAULT_DURATION.get(op, 0.5))
        steps.append(AxisStep(
            id=f"s{len(steps) + 1}", char_id=char_id,
            slot=selected_slots[selected_team.index(char_id)], op=op,
            key=DEFAULT_KEY.get(op, "none"), duration=duration,
            label=original[:120], note="攻略文本推断，需实测校正",
            confidence="low"))
    if not steps:
        raise AxisError("没有识别出任何动作；原文已保留供手工转换")
    warnings = [
        f"有 {len(unparsed)} 行未识别，已原样保留在 metadata.unparsed_lines",
        "动作时长来自攻略文字或粗略默认值，执行前请用实测时间校正",
    ]
    return validate_axis(CustomAxis(
        name="导入的攻略文本", team=selected_team, slots=selected_slots,
        steps=steps, source={"kind": "community_text", "raw_text": text},
        metadata={"unparsed_lines": unparsed, "requires_timing_review": True},
        warnings=warnings), roster)


def _condition(state, name: str | None) -> bool:
    if name == "con_full":
        return state.concerto_confidence >= 0.5 and state.concerto >= 0.98
    if name in ("forte_full", "forte_empty"):
        if state.forte is None or state.forte_confidence < 0.6:
            return False
        return state.forte >= 0.98 if name == "forte_full" else state.forte <= 0.02
    if name == "skill_ready":
        return state.skill_ready("resonance")
    if name == "lib_ready":
        return state.skill_ready("liberation")
    if name == "echo_ready":
        return state.skill_ready("echo")
    return False


class PassiveWaitOutcome(str, Enum):
    MATCHED = "matched"
    TIMEOUT = "timeout"


@dataclass
class PassiveWait:
    """Evaluate a passive condition against fresh frames for one step."""

    condition: str
    slot: int
    deadline: float
    _forte_peak: float = field(default=0.0, init=False)
    _empty_frames: int = field(default=0, init=False)

    def reset_streak(self) -> None:
        self._empty_frames = 0

    def poll(self, now: float, state: GameState | None = None) -> PassiveWaitOutcome | None:
        if now >= self.deadline:
            return PassiveWaitOutcome.TIMEOUT
        if state is None:
            return None
        if not state.input_visible or state.current_index != self.slot:
            self.reset_streak()
            return None
        if self.condition in ("forte_full", "forte_empty"):
            forte = state.forte
            if (not state.hud_visible or forte is None
                    or not 0.0 <= forte <= 1.0 or not 0.6 <= state.forte_confidence <= 1.0):
                self.reset_streak()
                return None
            if self.condition == "forte_full":
                return PassiveWaitOutcome.MATCHED if forte >= 0.98 else None
            self._forte_peak = max(self._forte_peak, forte)
            # Some ratio bars leave a small residual reading when empty.
            empty = forte <= 0.01 or (
                self._forte_peak >= 0.3 and forte <= self._forte_peak * 0.1)
            self._empty_frames = self._empty_frames + 1 if empty else 0
            if self._empty_frames >= 2:
                return PassiveWaitOutcome.MATCHED
            return None
        if (self.condition == "con_full" or state.hud_visible) and _condition(
                state, self.condition):
            return PassiveWaitOutcome.MATCHED
        return None


def axis_to_plan(axis: CustomAxis, roster: Roster | None = None) -> TeamPlan:
    """Expand repeated steps, keeping loop boundaries before the first delay."""
    axis = validate_axis(axis, roster)
    rounds = 1 if axis.loop_from is None else axis.loop_count
    plan = TeamPlan(
        team=list(axis.team), slots=list(axis.slots), warnings=list(axis.warnings),
        loop_from=0, loop_count=rounds, custom_axis=True)
    current: str | None = None
    last_actor = next((step.char_id for step in reversed(axis.steps)
                       if step_sends_input(step)), None)
    loop_entry = False
    for axis_index, step in enumerate(axis.steps):
        if axis_index == axis.loop_from:
            plan.loop_from = len(plan.steps)
            loop_entry = rounds != 1
        actor = step.char_id
        target = roster.display_name(actor) if roster is not None else actor
        label = step.label or ACTION_NAMES[step.op]
        for _ in range(step.repeat):
            if step.delay > 0:
                plan.steps.append(PlanStep(
                    kind=StepKind.WAIT, char_id=current,
                    label=f"动作前等待 {step.delay:g} 秒", duration=step.delay))
            if not step_sends_input(step):
                plan.steps.append(PlanStep(
                    kind=StepKind.WAIT, char_id=actor if step.condition else current,
                    label=label, note=step.note, duration=step.duration,
                    wait_condition=step.condition))
                continue
            needs_switch = ((current is not None and current != actor)
                            or (loop_entry and last_actor is not None and last_actor != actor))
            loop_entry = False
            if step.op == "switch" or needs_switch:
                explicit = step.op == "switch"
                plan.steps.append(PlanStep(
                    kind=StepKind.SWITCH,
                    char_id=(current if explicit or current not in (None, actor)
                             else last_actor),
                    to_char_id=actor, switch_key=str(step.slot + 1),
                    label=(step.label if explicit else "") or f"切到 {target}",
                    note=step.note if explicit else "",
                    duration=step.duration if explicit else DEFAULT_DURATION["switch"]))
            current = actor
            if step.op == "switch":
                continue
            timeline = (ActionTimeline(**step.timeline.to_dict())
                        if step.timeline is not None else None)
            action = Step(op=step.op, label=label, key=step.key,
                          duration=step.duration, until=step.condition,
                          count=1, note=step.note)
            plan.steps.append(PlanStep(
                kind=StepKind.ACTION, char_id=actor, action=action,
                label=label, note=step.note, duration=step.duration,
                timeline=timeline, hold=step.hold or step.op == "heavy",
                cancel=step.cancel))
    plan.cycle_time = sum(item.duration for item in plan.steps[plan.loop_from:])
    return plan


def new_axis(name: str, team: list[str], *, roster: Roster | None = None,
             slots: list[int] | None = None) -> CustomAxis:
    """Create a valid single-step draft axis ready for in-app editing."""
    if not team:
        raise AxisError("至少需要一个角色才能新建轴")
    axis = CustomAxis(
        name=name.strip() or "我的轴", team=list(team),
        slots=list(slots) if slots is not None else list(range(len(team))),
        steps=[AxisStep(
            id="s1", char_id=team[0], slot=-1, op="attack", key="lmb",
            duration=DEFAULT_DURATION["attack"], label="普攻",
            confidence="medium", note="新建草稿，请按实战核对动作和时长")],
        source={"kind": "manual_editor"})
    return validate_axis(axis, roster)


def remap_axis_team(axis: CustomAxis, replacements: dict[str, str], *,
                    roster: Roster | None = None) -> CustomAxis:
    """Replace actors simultaneously by ID without moving their physical slots.

    The result is a draft, so unmodified, unresolved actors can be fixed later.
    A supplied roster validates replacement IDs only.  The source stays intact.
    """
    draft = validate_axis(axis)
    if not isinstance(replacements, dict) or not replacements:
        raise AxisError("至少指定一个要更换的角色")
    for old, new in replacements.items():
        if not isinstance(old, str) or old not in draft.team:
            raise AxisError(f"原角色不在队伍中：{old}")
        if not isinstance(new, str) or not re.fullmatch(r"[^\s,@:：]+", new):
            raise AxisError(f"替换 {old} 时必须指定有效的角色 id")
        if roster is not None and roster.get(new) is None:
            raise AxisError(f"角色库中没有目标角色：{new}")
    team = [replacements.get(member, member) for member in draft.team]
    if len(set(team)) != len(team):
        raise AxisError("替换后的队伍中有重复角色；请一次指定全部要交换的角色")
    if roster is not None:
        before = [c for c in draft.team if roster.get(c) is None]
        after = [c for c in team if roster.get(c) is None]
        # Only clear the exact system diagnostic for the old roster; retain
        # manual/importer warnings and the original external provenance.
        prefix = "角色库中没有这些角色：" + "、".join(before)
        diagnostics = {prefix + "；请先校正角色 id 后再执行",
                       prefix + "，请在编辑轴中更换角色"}
        draft.warnings = [w for w in draft.warnings if w not in diagnostics]
        if after:
            draft.warnings.append("角色库中没有这些角色：" + "、".join(after)
                                  + "，请在编辑轴中更换角色")
    draft.team = team
    draft.steps = [replace(step, char_id=replacements.get(step.char_id, step.char_id))
                   for step in draft.steps]
    return validate_axis(draft)


def _next_step_id(steps: Iterable[AxisStep]) -> str:
    used = {step.id for step in steps}
    index = len(used) + 1
    while f"s{index}" in used:
        index += 1
    return f"s{index}"


def add_axis_step(axis: CustomAxis, *, op: str = "attack",
                  char_id: str | None = None,
                  roster: Roster | None = None) -> CustomAxis:
    """Append one step, defaulting to the first team member and sensible timing."""
    normalized = validate_axis(axis, roster)
    chosen = char_id or normalized.team[0]
    if chosen not in normalized.team:
        raise AxisError(f"角色不在当前队伍中：{chosen}")
    action = _normalize_op(op)
    if action not in (*OPS, "switch"):
        raise AxisError(f"不支持的动作：{op}")
    step = AxisStep(
        id=_next_step_id(normalized.steps), char_id=chosen,
        slot=normalized.slots[normalized.team.index(chosen)], op=action,
        key=DEFAULT_KEY.get(action, "none"),
        duration=DEFAULT_DURATION.get(action, 0.5),
        label=ACTION_NAMES[action], confidence="medium")
    normalized.steps.append(step)
    return validate_axis(normalized, roster)


def update_axis_step(axis: CustomAxis, index: int, changes: dict[str, Any], *,
                     roster: Roster | None = None) -> CustomAxis:
    """Return a validated axis with one step updated by field name."""
    normalized = validate_axis(axis, roster)
    if not 0 <= index < len(normalized.steps):
        raise AxisError("步骤编号超出范围")
    step = normalized.steps[index]
    allowed = {
        "char_id", "op", "key", "label", "duration", "delay", "repeat",
        "hold", "cancel", "condition", "note", "confidence", "timeline",
    }
    unknown = set(changes) - allowed
    if unknown:
        raise AxisError(f"不支持修改的字段：{', '.join(sorted(unknown))}")
    values = step.to_dict()
    values.update(changes)
    if "timeline" in changes and changes["timeline"] is not None:
        current = step.timeline.to_dict() if step.timeline is not None else {}
        if not isinstance(changes["timeline"], dict):
            raise AxisError("timeline 必须是对象或空值")
        values["timeline"] = {**current, **changes["timeline"]}
    if "op" in changes:
        action = _normalize_op(str(changes["op"]))
        values["op"] = action
        if action in ACTION_NAMES and action != step.op:
            if "key" not in changes:
                values["key"] = DEFAULT_KEY[action]
            if "hold" not in changes:
                values["hold"] = action == "heavy"
            if "label" not in changes and step.label in ("", step.op, ACTION_NAMES[step.op]):
                values["label"] = ACTION_NAMES[action]
            if "duration" not in changes and step.duration == DEFAULT_DURATION[step.op]:
                values["duration"] = DEFAULT_DURATION[action]
    if "condition" in changes and changes["condition"] in ("", "none", None):
        values["condition"] = None
    if "confidence" in changes:
        values["confidence"] = str(changes["confidence"]).strip().lower()
    updated = _step_from_dict(values, index)
    if updated.char_id and updated.char_id in normalized.team:
        updated = replace(
            updated, slot=normalized.slots[normalized.team.index(updated.char_id)])
    normalized.steps[index] = updated
    return validate_axis(normalized, roster)


def move_axis_step(axis: CustomAxis, index: int, offset: int, *,
                   roster: Roster | None = None) -> CustomAxis:
    """Move one step by offset while keeping its data and loop pointer valid."""
    normalized = validate_axis(axis, roster)
    target = index + offset
    if not (0 <= index < len(normalized.steps)
            and 0 <= target < len(normalized.steps)):
        raise AxisError("步骤无法移动到该位置")
    if target == index:
        return normalized
    anchor = normalized.steps[normalized.loop_from] if normalized.loop_from else None
    normalized.steps.insert(target, normalized.steps.pop(index))
    if anchor is not None:
        normalized.loop_from = normalized.steps.index(anchor)
    return validate_axis(normalized, roster)


def remove_axis_step(axis: CustomAxis, index: int, *,
                     roster: Roster | None = None) -> CustomAxis:
    """Remove a step and keep loop_from pointing at a valid step."""
    normalized = validate_axis(axis, roster)
    if len(normalized.steps) <= 1:
        raise AxisError("轴至少需要保留一个步骤")
    if not 0 <= index < len(normalized.steps):
        raise AxisError("步骤编号超出范围")
    normalized.steps.pop(index)
    if normalized.loop_from is not None:
        if index < normalized.loop_from:
            normalized.loop_from -= 1
        elif index == normalized.loop_from:
            normalized.loop_from = min(index, len(normalized.steps) - 1)
    return validate_axis(normalized, roster)


def update_axis_settings(axis: CustomAxis, *, name: str | None = None,
                         loop_from: int | None | str = ...,
                         loop_count: int | None | str = ...,
                         roster: Roster | None = None) -> CustomAxis:
    """Update axis-level settings and keep loop pointers valid."""
    normalized = validate_axis(axis, roster)
    if name is not None:
        normalized.name = name.strip()
    if loop_from is not ...:
        if loop_from in ("", None, "none", "None"):
            normalized.loop_from = None
        else:
            try:
                normalized.loop_from = int(loop_from) if isinstance(loop_from, str) else loop_from
            except (TypeError, ValueError) as exc:
                raise AxisError("loop_from 必须是步骤编号或 none") from exc
    if loop_count is not ...:
        if loop_count in ("", None, "infinite", "无限"):
            normalized.loop_count = None
        else:
            try:
                normalized.loop_count = int(loop_count) if isinstance(loop_count, str) else loop_count
            except (TypeError, ValueError) as exc:
                raise AxisError("loop_count 必须是正整数或 infinite") from exc
    return validate_axis(normalized, roster)


def axis_from_plan(plan: TeamPlan, *, name: str = "自动排轴") -> CustomAxis:
    steps: list[AxisStep] = []
    slots = {
        char_id: plan.slot_of(char_id) for char_id in plan.team
    }
    loop_from = 0
    for index, item in enumerate(plan.steps):
        if index == plan.loop_from:
            loop_from = len(steps)
        if item.kind is StepKind.SWITCH:
            target = item.to_char_id or item.char_id or ""
            if target not in plan.team:
                continue
            steps.append(AxisStep(
                id=f"s{len(steps) + 1}", char_id=target,
                slot=slots.get(target, 0), op="switch", key="none",
                duration=max(0.05, item.duration or 0.35),
                label=item.display, confidence="medium"))
        elif item.kind is StepKind.ACTION and item.action is not None:
            char_id = item.char_id or plan.team[0]
            action = item.action
            timeline = None
            if item.timeline is not None:
                timeline = AxisTimeline(**{
                    name: getattr(item.timeline, name)
                    for name in (*TIMING_FIELDS, *TIMING_FLAGS, "confidence")})
            steps.append(AxisStep(
                id=f"s{len(steps) + 1}", char_id=char_id,
                slot=slots.get(char_id, 0), op=action.op, key=action.key,
                duration=item.duration if item.duration > 0 else action.duration,
                label=action.label or item.label, condition=action.until,
                note=action.note, confidence="medium", timeline=timeline,
                hold=item.hold, cancel=item.cancel))
        elif item.kind is StepKind.WAIT:
            char_id = item.char_id or plan.team[0]
            condition = item.wait_condition if plan.custom_axis else None
            steps.append(AxisStep(
                id=f"s{len(steps) + 1}", char_id=char_id,
                slot=slots.get(char_id, 0), op="wait", key="none",
                duration=item.duration if condition else max(0.05, item.duration),
                label=item.display, condition=condition,
                confidence="medium"))
    return validate_axis(CustomAxis(
        name=name, team=list(plan.team), slots=list(plan.slots or []),
        steps=steps, loop_from=min(loop_from, max(0, len(steps) - 1)),
        loop_count=plan.loop_count,
        source={"kind": "auto_plan"}))


def _summarize_preflight(axis: CustomAxis, member: int, roster: Roster) -> dict:
    """Distinguish validation blockers from uncertain timing and placeholder actions."""
    unknown = [actor for actor in axis.team if roster.get(actor) is None]
    playable = sum(map(step_sends_input, axis.steps))
    blockers = []
    if unknown:
        blockers.append("角色库缺少：" + "、".join(unknown) + "；先校正阵容")
    try:
        validate_playable_axis(axis)
    except AxisError as exc:
        blockers.append(str(exc))
    community = axis.source.get("kind") == "wuwa_rotation_planner_backup"
    no_key = [
        n for n, step in enumerate(axis.steps, 1)
        if (not step_sends_input(step)
            and (step.op not in ("wait", "intro") or (community and step.confidence == "low")))
    ]
    estimated = [n for n, step in enumerate(axis.steps, 1)
                 if step.confidence != "high"]
    review = []
    if axis.metadata.get("requires_timing_review") is True:
        review.append("来自待校正的资料，动作和时长未实测")
    if no_key:
        review.append("有无按键动作或占位步骤")
    if estimated:
        review.append("有非高置信度步骤")
    return {
        "member": member, "name": axis.name,
        "status": "blocked" if blockers else "review" if review else "ready",
        "team": [{"id": actor, "hud_slot": slot + 1} for actor, slot in zip(axis.team, axis.slots)],
        "source_position": ({"team": axis.source.get("team_number"),
                             "axis": axis.source.get("axis_number")} if community else None),
        "step_count": len(axis.steps), "input_steps": playable,
        "no_input_review_steps": no_key, "estimated_steps": estimated,
        "loop_from_step": None if axis.loop_from is None else axis.loop_from + 1,
        "loop_count": axis.loop_count,
        "blockers": blockers, "review": review, "warnings": list(axis.warnings),
    }


def preflight_axis_file(path: str | Path, roster: Roster) -> dict:
    """Read-only report; malformed bundle members never hide later entries."""
    if not roster.chars:
        raise AxisError("未能载入本地角色库，无法核对角色，请检查 data/roster")
    rows: list[dict] = []
    report = {"file": str(path), "format": None, "members": rows,
              "warnings": [], "error": None, "status": "invalid"}
    try:
        kind, payload = _read_axes_payload(path)
        report["format"] = kind
        if kind == "local-bundle":
            for n, raw in enumerate(_bundle_members(payload), 1):
                try:
                    axis = parse_axis(raw, allow_text=False)
                except (AxisError, RecursionError, OverflowError) as exc:
                    rows.append({"member": n, "status": "invalid", "error": str(exc)})
                else:
                    rows.append(_summarize_preflight(axis, n, roster))
            if any(row["status"] == "invalid" for row in rows):
                report["error"] = "本地合集含损坏成员；正常导入不会静默跳过，请先修复这些成员"
        elif kind == "community-backup":
            axes, warnings = community_backup_to_axes(payload)
            rows.extend(_summarize_preflight(axis, n, roster)
                        for n, axis in enumerate(axes, 1))
            report["warnings"] = warnings
            if not rows:
                report["error"] = "社区备份没有可导入的轴"
        else:
            axis = (parse_axis_csv(payload) if kind == "csv" else
                    parse_axis_text(payload) if kind == "text" else
                    parse_axis(payload, allow_text=False))
            rows.append(_summarize_preflight(axis, 1, roster))
    except (AxisError, RecursionError, OverflowError) as exc:
        report["error"] = str(exc)
    if report["error"] or report["warnings"]:
        # Any failed or skipped member makes the *file* incomplete. Do not
        # confuse this with valid rows that only ask for a timing review.
        report["status"] = "invalid"
    elif any(row["status"] == "blocked" for row in rows):
        report["status"] = "blocked"
    elif any(row["status"] == "review" for row in rows):
        report["status"] = "review"
    else:
        report["status"] = "ready"
    return report


def _print_preflight(reports: list[dict]) -> None:
    statuses = {"ready": "离线条件通过", "review": "建议校正", "blocked": "不可执行",
                "invalid": "文件或成员有问题"}
    for report in reports:
        print(f"{report['file']}：{statuses[report['status']]}")
        if report["error"]:
            print(f"  错误：{report['error']}")
        for warning in report["warnings"]:
            print(f"  文件提示：{warning}")
        for row in report["members"]:
            if row["status"] == "invalid":
                print(f"  {row['member']}. 损坏｜{row['error']}")
                continue
            team = "、".join(f"{slot['id']}@{slot['hud_slot']}" for slot in row["team"])
            position = row["source_position"]
            location = (f"（备份队伍 {position['team']} / 轴 {position['axis']}）"
                        if position else "")
            print(f"  {row['member']}. {row['name']}{location}｜{statuses[row['status']]}｜"
                  f"{row['input_steps']}/{row['step_count']} 步含输入动作｜{team}")
            for reason in dict.fromkeys(row["blockers"] + row["review"] + row["warnings"]):
                print(f"     {reason}")
            for key, label in (("no_input_review_steps", "无按键/占位"),
                               ("estimated_steps", "估算或未核对时序")):
                positions = row[key]
                if positions:
                    listed = "、".join(map(str, positions[:12]))
                    rest = f"（共 {len(positions)} 步）" if len(positions) > 12 else ""
                    print(f"     {label}：第 {listed} 步{rest}")


def _resolve_target_id(roster: Roster, value: str) -> str:
    # IDs take precedence over display names. Never silently choose the first
    # of several characters with the same displayed alias.
    query = value.casefold()
    ids = [char.id for char in roster.chars.values() if char.id.casefold() == query]
    matches = ids or [char.id for char in roster.chars.values()
                      if query in {char.name_cn.casefold(), char.name_en.casefold()}]
    if not matches:
        raise AxisError(f"角色库中没有目标角色：{value}")
    if len(matches) > 1:
        raise AxisError(f"目标角色「{value}」不唯一，请指定 id：{'、'.join(sorted(matches))}")
    return matches[0]


def _parse_batch_replacements(specs: list[str], roster: Roster) -> dict[int, dict[str, str]]:
    changes: dict[int, dict[str, str]] = {}
    for spec in specs:
        member, which, rest = spec.partition(":")
        old, sep, new = rest.partition("=")
        member, old, new = member.strip(), old.strip(), new.strip()
        if not (which and sep and old and new and re.fullmatch(r"[0-9]{1,12}", member)
                and int(member) > 0):
            raise AxisError("--replace 格式为 成员号:旧ID=新ID（成员号从 1 开始）")
        index = int(member)
        group = changes.setdefault(index, {})
        if old in group:
            raise AxisError(f"第 {index} 条轴的原角色 {old} 被指定多次")
        try:
            group[old] = _resolve_target_id(roster, new)
        except AxisError as exc:
            raise AxisError(f"第 {index} 条轴：{exc}") from exc
    return changes


def remap_bundle_members(axes: list[CustomAxis], replacements: dict[int, dict[str, str]], *,
                         roster: Roster) -> list[CustomAxis]:
    """Apply all selected remaps or fail without changing any original member."""
    if not replacements:
        raise AxisError("至少指定一条要校正的轴")
    result = list(axes)
    errors = []
    for member, mapping in replacements.items():
        if type(member) is not int or not 1 <= member <= len(axes):
            errors.append(f"成员号 {member} 超出范围（1 到 {len(axes)}）")
            continue
        axis = axes[member - 1]
        try:
            repaired = remap_axis_team(axis, mapping, roster=roster)
            unknown = [actor for actor in repaired.team if roster.get(actor) is None]
            if unknown:
                raise AxisError("映射不完整，仍缺少角色：" + "、".join(unknown))
        except AxisError as exc:
            errors.append(f"第 {member} 条轴（{axis.name}）：{exc}")
        else:
            result[member - 1] = repaired
    if errors:
        raise AxisError("；".join(errors))
    return result


def _remap_batch_cli(args, roster: Roster) -> int:
    kind, payload = _read_axes_payload(args.input)
    if kind == "local-bundle":
        axes = _parse_local_bundle(payload)
    elif kind == "community-backup":
        axes, skipped = community_backup_to_axes(payload)
        if skipped:
            # Keeping only the successfully imported part would drop members.
            raise AxisError("社区备份不能完整转换，未写入。先用 preflight 检查："
                            + "；".join(skipped))
    else:
        raise AxisError("批量校正需要本地合集或社区备份；单条轴请使用 remap")
    changes = _parse_batch_replacements(args.replace, roster)
    result = remap_bundle_members(axes, changes, roster=roster)
    summary = []
    for index, (old, new) in enumerate(zip(axes, result), 1):
        row = _summarize_preflight(new, index, roster)
        row["selected"] = index in changes
        row["changes"] = [{"hud_slot": slot + 1, "from": original, "to": corrected}
                          for original, corrected, slot in zip(old.team, new.team, new.slots)
                          if original != corrected]
        if row["changes"]:
            row["review"].append("仅替换角色，原动作和时序需要重新核对")
            if row["status"] == "ready":
                row["status"] = "review"
        summary.append(row)
    if args.output:
        destination = Path(args.output)
        if destination.suffix.lower() != ".json":
            raise AxisError("新合集必须另存为 .json 文件")
        if Path(args.input).resolve() == destination.resolve():
            raise AxisError("输出必须是另一个文件，不能覆盖原始合集或社区备份")
        try:
            save_community_axes(result, destination, overwrite=False)
        except FileExistsError:
            raise AxisError(f"输出文件已存在，请换一个新文件名：{destination}") from None
    if args.json:
        print(json.dumps({"input": args.input, "output": args.output,
                          "written": bool(args.output), "members": summary},
                         ensure_ascii=False, indent=2))
    else:
        if args.output:
            print(f"已另存：{args.output}（{len(result)} 条轴；保留原文件）")
        else:
            print("只读预览（未写文件）；确认后加 --output 新合集.json")
        for row in summary:
            label = "已校正" if args.output else "将校正"
            if not row["selected"]:
                label = "保留"
            elif not row["changes"]:
                label = "角色无需更改"
            changes_text = "、".join(f"{item['from']} → {item['to']}（位 {item['hud_slot']}）"
                                     for item in row["changes"])
            checks = row["blockers"] + row["review"]
            print(f"  {row['member']}. {row['name']}｜{label}"
                  + (f"：{changes_text}" if changes_text else "")
                  + (f"｜复验：{'；'.join(checks)}" if checks else ""))
    return 0


def _same_json_value(old: Any, new: Any) -> bool:
    # Python treats True == 1; in preserved metadata they are not equivalent.
    if type(old) is not type(new):
        return False
    if isinstance(old, list):
        return len(old) == len(new) and all(_same_json_value(a, b) for a, b in zip(old, new))
    if isinstance(old, dict):
        return old.keys() == new.keys() and all(_same_json_value(v, new[k]) for k, v in old.items())
    return old == new


def _compare_fields(before: dict, after: dict, path: tuple = ()) -> list[dict]:
    """Keep missing distinct from null, and point to changed nested fields."""
    changes = []
    for key in sorted(before.keys() | after.keys(), key=str):
        at = [*path, str(key)]
        if key not in before:
            changes.append({"field": at, "change": "added", "after": after[key]})
        elif key not in after:
            changes.append({"field": at, "change": "removed", "before": before[key]})
        else:
            old, new = before[key], after[key]
            if isinstance(old, dict) and isinstance(new, dict):
                changes.extend(_compare_fields(old, new, tuple(at)))
            elif not _same_json_value(old, new):
                changes.append({"field": at, "change": "changed", "before": old, "after": new})
    return changes


def compare_axes(before: CustomAxis, after: CustomAxis) -> dict:
    """Compare the imported meaning, not whitespace, JSON key order or file format."""
    before, after = validate_axis(before), validate_axis(after)
    old_slots = dict(zip(before.slots, before.team))
    new_slots = dict(zip(after.slots, after.team))
    slots = [{"hud_slot": slot + 1, "before": old_slots.get(slot), "after": new_slots.get(slot)}
             for slot in sorted(old_slots.keys() | new_slots.keys())
             if old_slots.get(slot) != new_slots.get(slot)]
    old_steps = {step.id: (n, step) for n, step in enumerate(before.steps, 1)}
    new_steps = {step.id: (n, step) for n, step in enumerate(after.steps, 1)}
    old_shared = [key for key in old_steps if key in new_steps]
    new_shared = [key for key in new_steps if key in old_steps]
    removed = [{"id": key, "position": n, "step": step.to_dict()}
               for key, (n, step) in old_steps.items() if key not in new_steps]
    added = [{"id": key, "position": n, "step": step.to_dict()}
             for key, (n, step) in new_steps.items() if key not in old_steps]
    step_changes = []
    for key in old_shared:
        old_n, old = old_steps[key]
        new_n, new = new_steps[key]
        changes = _compare_fields(old.to_dict(), new.to_dict())
        if changes:
            step_changes.append({"id": key, "before_position": old_n, "after_position": new_n,
                                 "fields": changes})
    ignore = {"steps", "team", "slots", "schema_version", "format"}
    old_fields = {k: v for k, v in before.to_dict().items() if k not in ignore}
    new_fields = {k: v for k, v in after.to_dict().items() if k not in ignore}
    axis_changes = _compare_fields(old_fields, new_fields)
    # The same members may be stored in a different JSON array order. Only
    # physical slot assignments matter after validating each step's slot.
    order_changed = old_shared != new_shared
    identity_warnings = []
    if before.name != after.name:
        identity_warnings.append("轴名称不同；请核对是否选中了预期成员")
    for key, label in (("team_id", "来源队伍"), ("axis_id", "来源轴")):
        old, new = before.source.get(key), after.source.get(key)
        if old and new and old != new:
            identity_warnings.append(f"{label} ID 不同；请核对是否选错了成员")
    return {
        "identical": not (slots or removed or added or step_changes or axis_changes or order_changed),
        "slots": slots, "axis_fields": axis_changes, "steps_changed": step_changes,
        "steps_removed": removed, "steps_added": added, "relative_order_changed": order_changed,
        "step_order_before": list(old_steps), "step_order_after": list(new_steps),
        "identity_warnings": identity_warnings,
    }


def _compare_member(path: str, index: int | None, option: str) -> tuple[CustomAxis, int, list[str]]:
    try:
        axes, warnings = load_axes_file(path)
        if not axes:
            raise AxisError("没有可比较的轴")
        if index is None and len(axes) != 1:
            raise AxisError(f"包含 {len(axes)} 条轴；先用 list 查看，再指定 {option}")
        selected = 1 if index is None else index
        if not 1 <= selected <= len(axes):
            raise AxisError(f"{option} 必须介于 1 和 {len(axes)} 之间")
        return axes[selected - 1], selected, warnings
    except AxisError as exc:
        raise AxisError(f"{path}：{exc}") from exc


_COMPARE_LABELS = {
    "char_id": "角色 ID", "slot": "步内头像位（从 0 开始）", "op": "动作",
    "key": "按键", "duration": "时长（秒）", "delay": "动作前等待（秒）",
    "repeat": "重复", "hold": "长按", "cancel": "取消方式",
    "condition": "条件", "timeline": "时间窗", "loop_from": "循环起点（从 0 开始）",
    "loop_count": "循环轮数", "source": "来源", "metadata": "附加数据",
    "warnings": "提示", "name": "轴名称", "note": "备注",
    "label": "动作名称", "confidence": "可信度",
}


def _present_compare_value(change: dict, key: str) -> str:
    if key not in change:
        return "（缺失）"
    value = json.dumps(change[key], ensure_ascii=False, separators=(",", ":"))
    return value if len(value) <= 140 else value[:137] + "…"


def _print_compare(report: dict) -> None:
    for side, label in (("before", "原轴"), ("after", "对照轴")):
        info = report[side]
        print(f"{label}：{info['file']} · 第 {info['member']} 条「{info['name']}」")
        for warning in info["warnings"]:
            print(f"  来源文件提示：{warning}")
    print("已规范化：语义一致" if report["identical"] else "发现语义变化")
    for warning in report["identity_warnings"]:
        print(f"  请核对：{warning}")
    for slot in report["slots"]:
        print(f"  头像位 {slot['hud_slot']}：{slot['before'] or '空'} → {slot['after'] or '空'}")
    if report["relative_order_changed"]:
        print("  共同步骤的相对顺序发生变化")
        print("    原顺序：" + " → ".join(report["step_order_before"]))
        print("    新顺序：" + " → ".join(report["step_order_after"]))
    for group, verb in (("steps_removed", "删除"), ("steps_added", "新增")):
        for item in report[group]:
            step = item["step"]
            print(f"  {verb}第 {item['position']} 步 [{item['id']}]："
                  f"{step['char_id']} / {step['label'] or step['op']} / {step['key']}")
    for step in report["steps_changed"]:
        print(f"  步骤 [{step['id']}] 原第 {step['before_position']} 步 → 新第 {step['after_position']} 步")
        for change in step["fields"]:
            field, *parts = change["field"]
            name = ".".join([_COMPARE_LABELS.get(field, field), *parts])
            print(f"    {name}：{_present_compare_value(change, 'before')} → "
                  f"{_present_compare_value(change, 'after')}")
    for change in report["axis_fields"]:
        field, *parts = change["field"]
        name = ".".join([_COMPARE_LABELS.get(field, field), *parts])
        print(f"  {name}：{_present_compare_value(change, 'before')} → "
              f"{_present_compare_value(change, 'after')}")


def _compare_cli(args) -> int:
    before, old_index, old_warnings = _compare_member(args.before, args.index, "--index")
    after, new_index, new_warnings = _compare_member(args.after, args.against_index, "--against-index")
    report = compare_axes(before, after)
    report["before"] = {"file": args.before, "member": old_index, "name": before.name,
                        "warnings": old_warnings}
    report["after"] = {"file": args.after, "member": new_index, "name": after.name,
                       "warnings": new_warnings}
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        _print_compare(report)
    return 0 if report["identical"] and not (old_warnings or new_warnings) else 1


def _cli(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="校验、转换和导出鸣潮自定义轴")
    sub = parser.add_subparsers(dest="command", required=True)
    check = sub.add_parser("validate", help="校验并打印规范化 JSON")
    check.add_argument("input")
    convert = sub.add_parser("convert", help="把攻略文本转为可编辑轴")
    convert.add_argument("input")
    convert.add_argument("output")
    convert.add_argument("--char", help="攻略对应的角色 id")
    export = sub.add_parser("export", help="在 JSON、文本、CSV 之间导出")
    export.add_argument("input")
    export.add_argument("output")
    export.add_argument("--text", action="store_true", default=None)
    batch = sub.add_parser("export-batch", help="把多条轴导出为 JSON 合集")
    batch.add_argument("inputs", nargs="+")
    batch.add_argument("output")
    listing = sub.add_parser("list", help="列出轴编号、队伍、头像位、步数和待校正的角色")
    listing.add_argument("input")
    inspect = sub.add_parser("preflight", help="只读批量预检：逐条报告坏轴、待校正和不可执行原因")
    inspect.add_argument("inputs", nargs="+")
    inspect.add_argument("--json", action="store_true", help="以 JSON 输出诊断和完整步骤编号")
    remap = sub.add_parser("remap", help="校正队伍角色 id，保持头像位并另存单轴（不覆盖）")
    remap.add_argument("input")
    remap.add_argument("output")
    remaps = sub.add_parser("remap-batch", help="预览/另存一个合集的多条角色校正")
    remaps.add_argument("input")
    remaps.add_argument("--replace", action="append", required=True,
                        metavar="成员号:旧ID=新ID", help="可重复；成员号沿用预检编号")
    remaps.add_argument("--output", metavar="新合集.json", help="省略则只预览；不覆盖已有文件")
    remaps.add_argument("--json", action="store_true", help="输出逐成员映射与校正后预检")
    remap.add_argument("--replace", action="append", required=True, metavar="旧ID=新ID",
                       help="可重复；新角色可用本地 id、完整中文名或英文名")
    for command in (check, export, remap):
        command.add_argument("--index", type=int, metavar="N",
                             help="选择合集中的第 N 条轴，从 1 开始；用 list 查看")
    compare = sub.add_parser("compare", help="只读比较两条轴的槽位、动作、时间窗和附加信息")
    compare.add_argument("before", metavar="原轴文件")
    compare.add_argument("after", metavar="对照轴文件")
    compare.add_argument("--index", type=int, metavar="N", help="原合集的成员号，从 1 开始")
    compare.add_argument("--against-index", type=int, metavar="N",
                         help="对照合集的成员号，从 1 开始")
    compare.add_argument("--json", action="store_true", help="输出完整的逐字段报告")
    args = parser.parse_args(argv)
    if args.command == "compare":
        return _compare_cli(args)
    if args.command == "remap-batch":
        from wwguide.roster.loader import load_roster

        roster = load_roster()
        if not roster.chars:
            raise AxisError("未能载入本地角色库，无法核对角色，请检查 data/roster")
        return _remap_batch_cli(args, roster)
    if args.command == "preflight":
        from wwguide.roster.loader import load_roster

        roster = load_roster()
        reports = [preflight_axis_file(path, roster) for path in args.inputs]
        if args.json:
            print(json.dumps({"files": reports}, ensure_ascii=False, indent=2))
        else:
            _print_preflight(reports)
        severity = {"ready": 0, "review": 1, "blocked": 2, "invalid": 2}
        return max(severity[report["status"]] for report in reports)
    if args.command in {"list", "remap", "validate", "export"}:
        from wwguide.roster.loader import load_roster

        roster = load_roster() if args.command in {"list", "remap"} else None
        if roster is not None and not roster.chars:
            raise AxisError("未能载入本地角色库，无法核对角色，请检查 data/roster")
        axes, warnings = load_axes_file(args.input, roster, for_editing=True)
        for warning in warnings:
            print(f"提示：{warning}", file=sys.stderr)
        if not axes:
            raise AxisError("该文件没有可用的轴")
        if args.command == "list":
            for n, member in enumerate(axes, 1):
                team = "、".join(f"{c}@{slot + 1}" for c, slot in zip(member.team, member.slots))
                unknown = [c for c in member.team if roster.get(c) is None]
                hint = "；待校正：" + "、".join(unknown) if unknown else ""
                print(f"{n}. {member.name} | {len(member.steps)} 步 | 头像位（1–3）：{team}{hint}")
            return 0
        which = args.index if args.index is not None else 1
        if len(axes) != 1 and args.index is None:
            raise AxisError(f"文件含 {len(axes)} 条轴，请先用 list 查看，再用 --index 指定")
        if not 1 <= which <= len(axes):
            raise AxisError(f"--index 必须介于 1 与 {len(axes)} 之间")
        axis = axes[which - 1]
        if args.command == "validate":
            print(axis.to_json())
            return 0
        if args.command == "remap":
            changes = {}
            for item in args.replace:
                old, sep, new = item.partition("=")
                old, new = old.strip(), new.strip()
                if not sep or not old or not new or old in changes:
                    raise AxisError("--replace 需要不重复的 旧ID=新ID")
                member = roster.by_name(new)
                if member is None:
                    raise AxisError(f"角色库中没有目标角色：{new}")
                changes[old] = member.id
            fixed = remap_axis_team(axis, changes, roster=roster)
            save_axis_file(fixed, args.output, overwrite=False)
            print(f"已另存：{args.output}（{fixed.name}，{len(fixed.steps)} 步）")
            return 0
        if Path(args.input).resolve() == Path(args.output).resolve():
            raise AxisError("请指定不同的导出路径，以免覆盖原文件或合集")
        save_axis_file(axis, args.output, text_format=args.text)
        print(f"已导出：{args.output}")
        return 0
    if args.command == "convert":
        text = Path(args.input).read_text(encoding="utf-8-sig")
        axis = community_text_to_axis(text, default_char_id=args.char)
        save_axis_file(axis, args.output)
        print(f"已转换：{len(axis.steps)} 步，{len(axis.warnings)} 条警告")
        return 0
    if args.command == "export-batch":
        collected: list[CustomAxis] = []
        for source in args.inputs:
            axes, _warnings = load_axes_file(source)
            collected.extend(axes)
        save_community_axes(collected, args.output)
        print(f"已导出：{args.output}（{len(collected)} 条轴）")
        return 0
    raise AssertionError(f"unhandled axis command: {args.command}")


def main(argv: list[str] | None = None) -> int:
    """Run the offline axis CLI from Python or a packaged frontend."""
    try:
        return _cli(argv)
    except (AxisError, OSError, UnicodeError) as exc:
        print(f"轴处理失败：{exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
