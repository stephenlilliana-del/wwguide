"""角色库加载与校验。

校验规则和 data/roster/SCHEMA.md 一致；不合规的文件被跳过并记录原因，
不让一份坏数据把整个程序带崩。
"""

from __future__ import annotations

import json
import math
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ELEMENTS = ("spectro", "electric", "fire", "ice", "wind", "havoc")
ROLES = ("main_dps", "sub_dps", "healer", "support")
CONFIDENCE = ("high", "medium", "low")
OPS = ("attack", "heavy", "skill", "forte", "liberation", "echo",
       "intro", "dodge", "jump", "wait")
KEYS = ("lmb", "lmb_hold", "rmb", "e", "q", "r", "space", "shift", "none")
UNTIL = ("forte_full", "forte_empty", "con_full", "skill_ready",
         "lib_ready", "echo_ready")

# 延奏语义：增益在"被增益的角色切走"时是否还在
#   next_only —— 切人即掉（散华/灯灯/莫特斐/鉴心/桃祈/丹瑾/秋水…）
#   on_field  —— 绑"登场角色"，不随切人消失（卡提希娅/夏空/菲比）
#   team      —— 全队，不随切人消失（维里奈/漂泊者·气动）
OUTRO_SCOPES = ("next_only", "on_field", "team")

# 协奏回复量默认值（点）。有页面实测值的动作在 rotation 里写 "concerto" 覆盖。
#   普攻整套 5 段约 20~25 → 每段 4.5；解放 20；变奏 10；空中 1；
#   声骸技能倾向 0（[DISPUTED]）；普通闪避取消后摇不回复，极限闪避 +10 需显式写。
#   skill / forte 页面多数有实测值，没有时用 10 当估计值。
DEFAULT_CONCERTO = {
    "attack": 4.5,
    "heavy": 4.5,
    "skill": 10.0,
    "forte": 10.0,
    "liberation": 20.0,
    "echo": 0.0,
    "intro": 10.0,
    "dodge": 0.0,
    "jump": 1.0,
    "wait": 0.0,
}
CONCERTO_MAX = 100.0

def _default_data_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent / "data"
    return Path(__file__).resolve().parents[2] / "data"


DEFAULT_DATA_DIR = _default_data_dir()


class RosterError(Exception):
    """角色数据不合规。"""


@dataclass(frozen=True)
class Step:
    """rotation 里的一个动作。"""

    op: str
    label: str
    key: str
    duration: float
    until: str | None = None
    count: int = 1
    damage: float = 0.0
    optional: bool = False
    note: str = ""
    concerto: float | None = None   # 这一步回复的协奏点数（页面实测值；缺省按 op 估）


@dataclass(frozen=True)
class Skill:
    name: str
    desc: str = ""
    cd: float = 0.0
    animation: float = 0.0
    buff_time: float = 0.0
    scope: str = "next_only"        # 延奏语义，见 OUTRO_SCOPES


@dataclass
class Character:
    """一个角色的全部数据。"""

    id: str
    name_cn: str
    name_en: str
    element: str
    role: str
    confidence: str
    sources: list[str]
    skills: dict[str, Skill]
    rotation: list[Step]
    field_time: float
    concerto_per_rotation: float
    notes: str = ""
    chain_notes: list[str] = field(default_factory=list)
    rotation_alt: list[Step] | None = None
    double_intro: bool = False                      # 这轮要吃两次变奏
    rotation_first: list[Step] | None = None        # 第一次入场（短轴）
    free_outro: bool = False                        # 放过同奏触发动作后切人不要求协奏打满（今汐）
    free_outro_cd: float = 0.0                      # 同奏隔多少秒才能再拿一次（0 = 不限）
    handoff_after_liberation: bool = False          # 解放后立刻切人，不插普攻垫刀

    @property
    def display(self) -> str:
        return self.name_cn or self.name_en

    @property
    def outro_buff_time(self) -> float:
        return self.skills["outro"].buff_time if "outro" in self.skills else 0.0

    @property
    def outro_scope(self) -> str:
        """延奏语义：next_only / on_field / team。"""
        if "outro" not in self.skills:
            return "next_only"
        return self.skills["outro"].scope or "next_only"

    @property
    def liberation_animation(self) -> float:
        return self.skills["liberation"].animation if "liberation" in self.skills else 0.0

    @property
    def estimated_concerto(self) -> float:
        """按 rotation 里各步的协奏回复量估出的协奏充能比例（0~1）。"""
        return min(1.0, estimate_concerto(self.rotation) / CONCERTO_MAX)

    def is_main_dps(self) -> bool:
        return self.role == "main_dps"


def step_concerto(step: Step) -> float:
    """一步回复多少协奏点数：有实测值用实测值，否则按 op 的默认值估。"""
    if step.concerto is not None:
        return step.concerto
    base = DEFAULT_CONCERTO.get(step.op, 0.0)
    if step.op in ("attack", "heavy"):
        return base * max(1, step.count)
    return base


def estimate_concerto(steps: list[Step]) -> float:
    """一套轴回复的协奏点数（可能超过 100）。"""
    return sum(step_concerto(step) for step in steps)


def _as_float(value: Any, where: str, field_name: str) -> float:
    """JSON 里的数字字段转 float；类型不对时报 RosterError（别让 ValueError 逃出去）。"""
    try:
        number = float(value)
        if isinstance(value, bool) or not math.isfinite(number):
            raise ValueError
        return number
    except (TypeError, ValueError, OverflowError) as exc:
        raise RosterError(f"{where}: {field_name} 不是数字（{value!r}）") from exc


def _as_int(value: Any, where: str, field_name: str) -> int:
    try:
        if isinstance(value, bool) or (isinstance(value, float) and not value.is_integer()):
            raise ValueError
        return int(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise RosterError(f"{where}: {field_name} 不是整数（{value!r}）") from exc


def _as_list(value: Any, where: str, field_name: str) -> list:
    if not isinstance(value, list):
        raise RosterError(f"{where}: {field_name} 必须是数组（{value!r}）")
    return value


def _as_optional_float(value: Any, where: str, field_name: str) -> float:
    """可省略的数字字段：null 视为没写（0.0），其它值必须能转成 float。"""
    if value is None:
        return 0.0
    return _as_float(value, where, field_name)


def _step_from(raw: dict[str, Any], where: str) -> Step:
    if not isinstance(raw, dict):
        raise RosterError(f"{where}: 动作必须是对象")
    for key in ("op", "label", "key", "duration"):
        if key not in raw:
            raise RosterError(f"{where}: 动作缺少字段 {key}")
    if raw["op"] not in OPS:
        raise RosterError(f"{where}: 未知 op {raw['op']!r}")
    if raw["key"] not in KEYS:
        raise RosterError(f"{where}: 未知 key {raw['key']!r}")
    until = raw.get("until")
    if until is not None and until not in UNTIL:
        raise RosterError(f"{where}: 未知 until {until!r}")
    duration = _as_float(raw["duration"], where, "duration")
    if duration < 0:
        raise RosterError(f"{where}: duration 为负")
    concerto = raw.get("concerto")
    if concerto is not None:
        concerto = _as_float(concerto, where, "concerto")
        if concerto < 0:
            raise RosterError(f"{where}: concerto 为负")
    count = _as_int(raw.get("count", 1), where, "count")
    if count < 1:
        raise RosterError(f"{where}: count 必须 ≥ 1（现在 {count}）")
    damage = _as_float(raw.get("damage", 0.0), where, "damage")
    if damage < 0:
        raise RosterError(f"{where}: damage 不能为负（现在 {damage}）")
    return Step(
        op=raw["op"],
        label=str(raw["label"]),
        key=raw["key"],
        duration=duration,
        until=until,
        count=count,
        damage=damage,
        optional=bool(raw.get("optional", False)),
        note=str(raw.get("note", "")),
        concerto=concerto,
    )


def parse_character(raw: dict[str, Any], where: str = "<dict>") -> Character:
    """把一份 JSON 字典校验并转成 Character。"""
    if not isinstance(raw, dict):
        raise RosterError(f"{where}: 顶层必须是对象")
    required = ("id", "name_cn", "name_en", "element", "role", "confidence",
                "sources", "skills", "rotation", "field_time",
                "concerto_per_rotation")
    for key in required:
        if key not in raw:
            raise RosterError(f"{where}: 缺少必填字段 {key}")

    if raw["element"] not in ELEMENTS:
        raise RosterError(f"{where}: 未知 element {raw['element']!r}")
    if raw["role"] not in ROLES:
        raise RosterError(f"{where}: 未知 role {raw['role']!r}")
    if raw["confidence"] not in CONFIDENCE:
        raise RosterError(f"{where}: 未知 confidence {raw['confidence']!r}")
    if not isinstance(raw["sources"], list) or not raw["sources"]:
        raise RosterError(f"{where}: sources 必须是非空数组")

    skills: dict[str, Skill] = {}
    raw_skills = raw["skills"]
    if not isinstance(raw_skills, dict):
        raise RosterError(f"{where}: skills 必须是对象")
    for name, body in raw_skills.items():
        if not isinstance(body, dict):
            raise RosterError(f"{where}: skills.{name} 必须是对象")
        scope = str(body.get("scope", "next_only"))
        if scope not in OUTRO_SCOPES:
            raise RosterError(f"{where}: skills.{name}.scope 未知 {scope!r}")
        where_skill = f"{where}: skills.{name}"
        skills[name] = Skill(
            name=str(body.get("name", name)),
            desc=str(body.get("desc", "")),
            cd=_as_optional_float(body.get("cd"), where_skill, "cd"),
            animation=_as_optional_float(body.get("animation"),
                                         where_skill, "animation"),
            buff_time=_as_optional_float(body.get("buff_time"),
                                         where_skill, "buff_time"),
            scope=scope,
        )

    raw_rotation = raw["rotation"]
    if not isinstance(raw_rotation, list) or not raw_rotation:
        raise RosterError(f"{where}: rotation 必须是非空数组")
    rotation = [_step_from(item, f"{where}: rotation[{i}]")
                for i, item in enumerate(raw_rotation)]

    def _optional_steps(key: str) -> list[Step] | None:
        """rotation_alt / rotation_first：写了就得是数组（空数组当没写）。"""
        if raw.get(key) is None:
            return None
        items = _as_list(raw[key], where, key)
        if not items:
            return None
        return [_step_from(item, f"{where}: {key}[{i}]")
                for i, item in enumerate(items)]

    rotation_alt = _optional_steps("rotation_alt")
    double_intro = bool(raw.get("double_intro", False))
    rotation_first = _optional_steps("rotation_first")
    if double_intro and not rotation_first:
        raise RosterError(f"{where}: double_intro 为 true 时必须给 rotation_first")

    concerto = _as_float(raw["concerto_per_rotation"], where,
                         "concerto_per_rotation")
    if not 0.0 <= concerto <= 1.0:
        raise RosterError(f"{where}: concerto_per_rotation 必须在 0~1")

    free_outro = bool(raw.get("free_outro", False))
    free_outro_cd = _as_optional_float(raw.get("free_outro_cd"), where,
                                       "free_outro_cd")
    if free_outro_cd < 0:
        raise RosterError(f"{where}: free_outro_cd 为负")
    if free_outro_cd > 0 and not free_outro:
        raise RosterError(f"{where}: free_outro_cd > 0 时必须写 free_outro: true")
    handoff_after_liberation = bool(
        raw.get("handoff_after_liberation", False))

    field_time = _as_float(raw["field_time"], where, "field_time")
    if field_time < 0:
        raise RosterError(f"{where}: field_time 不能为负（现在 {field_time}）")

    return Character(
        id=str(raw["id"]),
        name_cn=str(raw["name_cn"]),
        name_en=str(raw["name_en"]),
        element=raw["element"],
        role=raw["role"],
        confidence=raw["confidence"],
        sources=[str(s) for s in raw["sources"]],
        skills=skills,
        rotation=rotation,
        field_time=field_time,
        concerto_per_rotation=concerto,
        notes=str(raw.get("notes", "")),
        chain_notes=[str(s) for s in _as_list(raw.get("chain_notes", []),
                                              where, "chain_notes")],
        rotation_alt=rotation_alt,
        double_intro=double_intro,
        rotation_first=rotation_first,
        free_outro=free_outro,
        free_outro_cd=free_outro_cd,
        handoff_after_liberation=handoff_after_liberation,
    )


def load_character(path: Path) -> Character:
    """加载单个角色文件。"""
    with path.open("r", encoding="utf-8") as handle:
        raw = json.load(handle)
    char = parse_character(raw, where=path.name)
    if char.id != path.stem:
        raise RosterError(f"{path.name}: id {char.id!r} 与文件名不一致")
    return char


@dataclass
class Roster:
    """整个角色库。"""

    chars: dict[str, Character] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)

    def get(self, char_id: str) -> Character | None:
        return self.chars.get(char_id)

    def all(self) -> list[Character]:
        return sorted(self.chars.values(), key=lambda c: c.id)

    def by_name(self, text: str) -> Character | None:
        """按中文名 / 英文名 / id 查，忽略大小写。"""
        needle = text.strip().lower()
        for char in self.chars.values():
            if needle in (char.id.lower(), char.name_cn.lower(), char.name_en.lower()):
                return char
        return None

    def display_name(self, char_id: str) -> str:
        char = self.get(char_id)
        return char.display if char else char_id


def load_roster(roster_dir: Path | None = None) -> Roster:
    """扫描目录加载全部角色；坏文件记进 errors，不抛异常。"""
    directory = Path(roster_dir) if roster_dir else DEFAULT_DATA_DIR / "roster"
    roster = Roster()
    if not directory.is_dir():
        roster.errors.append(f"角色目录不存在: {directory}")
        return roster
    for path in sorted(directory.glob("*.json")):
        try:
            char = load_character(path)
        except (OSError, json.JSONDecodeError, RosterError,
                TypeError, ValueError) as exc:
            message = str(exc)
            # parse_character 的报错已经带了文件名，别再重复一遍
            roster.errors.append(message if message.startswith(path.name)
                                 else f"{path.name}: {message}")
            continue
        if char.id in roster.chars:
            roster.errors.append(f"{path.name}: id {char.id!r} 重复")
            continue
        roster.chars[char.id] = char
    return roster
