"""Offline rotation practice. This module has no GUI, capture or input drivers.

The clock is supplied by the caller. Cues reference expanded plan steps, so an
inferred swap, repeated block or delay has the same order as in the coach.
Only expected actions and aggregate outcomes are retained, never typed text.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import math

from wwguide.planner.rotation import StepKind, TeamPlan
from wwguide.roster.loader import Roster


KEY_NAMES = {"e": "E", "q": "Q", "r": "R", "space": "空格", "shift": "Shift",
             "1": "1", "2": "2", "3": "3", "lmb": "左键", "rmb": "右键", "": "等待"}
CONDITIONS = {"con_full": "协奏满", "forte_full": "回路满", "forte_empty": "回路消耗完",
              "lib_ready": "解放就绪", "skill_ready": "技能就绪", "echo_ready": "声骸就绪"}
SPEEDS = (0.5, 0.75, 1.0, 1.25)
EXAMPLE_TEAM = ("jinhsi", "sanhua")
HOLD_SECONDS = 0.30
COUNTDOWN = 2.0


class Mode(Enum):
    LEARN = "逐步跟练"
    RHYTHM = "节奏挑战"
    WATCH = "只看演示"


class Phase(Enum):
    READY = "准备"
    RUNNING = "进行中"
    PAUSED = "已暂停"
    FINISHED = "本轮结束"


@dataclass(frozen=True)
class Cue:
    actor: str
    slot: int | None  # one-based HUD position, including gaps
    label: str
    key: str
    duration: float
    count: int = 1
    hold: bool = False
    note: str = ""
    condition: str = ""

    @property
    def key_name(self) -> str:
        return KEY_NAMES[self.key]

    @property
    def prompt(self) -> str:
        prefix = "长按 " if self.hold else ""
        times = f" ×{self.count}" if self.count > 1 else ""
        return f"{prefix}{self.key_name}{times}"


@dataclass(frozen=True)
class Track:
    team: tuple[str, ...]
    cues: tuple[Cue, ...]
    source: str
    lesson: str = ""
    guidance: str = ""
    reference: str = ""

    @property
    def duration(self) -> float:
        return sum(c.duration for c in self.cues)

    @classmethod
    def from_plan(cls, plan: TeamPlan, roster: Roster, *, source: str = "") -> Track:
        if not plan.steps:
            raise ValueError("没有可练习的步骤，请先选择阵容或导入轴。")
        cues = []
        for n, step in enumerate(plan.steps, 1):
            action = step.action
            key, count, hold, condition = "", 1, False, step.wait_condition
            who = step.char_id
            if step.kind == StepKind.SWITCH:
                who = step.to_char_id
                key = step.switch_key
                if key not in ("1", "2", "3"):
                    raise ValueError(f"第 {n} 步缺少有效的换人键。")
            elif step.kind == StepKind.ACTION and action:
                condition = action.until
                if action.key != "none" and action.op not in ("intro", "wait"):
                    key = "lmb" if action.key == "lmb_hold" else action.key
                    count = action.count
                    hold = (step.hold or action.key == "lmb_hold" or action.op == "heavy")
            if key not in KEY_NAMES or not isinstance(count, int) or count < 1:
                raise ValueError(f"第 {n} 步的按键或次数无效。")
            if not math.isfinite(step.duration) or step.duration < 0:
                raise ValueError(f"第 {n} 步的时长无效。")
            slot = plan.slot_of(who) if who else -1
            cues.append(Cue(
                actor=roster.display_name(who) if who else "等待",
                slot=slot + 1 if slot >= 0 else None,
                label=step.display or KEY_NAMES[key], key=key,
                duration=step.duration, count=count, hold=hold, note=step.note,
                condition=CONDITIONS.get(condition, "")))
        return cls(tuple(roster.display_name(cid) for cid in plan.team), tuple(cues),
                   source or ("自定义轴" if plan.custom_axis else "手选阵容"))

    @classmethod
    def example(cls, roster: Roster) -> Track:
        from wwguide.planner.planner import plan_team

        if any(roster.get(cid) is None for cid in EXAMPLE_TEAM):
            raise ValueError("示例需要今汐和散华。请先选择本机已有的角色。")
        return cls.from_plan(plan_team(list(EXAMPLE_TEAM), roster), roster, source="内置示例")


@dataclass
class Outcome:
    """Per step, not per frame. Misses count windows with no correct press."""

    correct: int = 0
    first_try: int = 0
    wrong: int = 0
    missed: int = 0

    @property
    def errors(self) -> int:
        return self.wrong + self.missed


class Practice:
    """One bounded pass over an inclusive, zero-based range.

    Learn waits for the correct input and checks a short hold gesture. Rhythm
    accepts one onset per beat (multi-hit steps divide their window evenly).
    Watch and passive steps do not contribute to the score. The cursor follows
    cumulative elapsed time so UI jitter never shifts the rest of the track.
    """

    def __init__(self, track: Track, mode: Mode = Mode.LEARN, speed: float = 1.0,
                 *, first: int = 0, last: int | None = None):
        self.track = track
        self.first = first
        self.last = len(track.cues) - 1 if last is None else last
        if not 0 <= self.first <= self.last < len(track.cues):
            raise ValueError("请在时间线内选择起止步骤。")
        if speed not in SPEEDS or not isinstance(mode, Mode):
            raise ValueError("跟练模式或速度无效。")
        self.mode, self.speed = mode, speed
        self.results = [Outcome() for _ in track.cues]
        self._total = (0 if mode == Mode.WATCH else sum(
            c.count for c in track.cues[first:self.last+1] if c.key))
        self.index = self.first
        self.beat = 0
        self.phase = Phase.READY
        self.streak = self.best_streak = 0
        self.elapsed = 0.0
        self.countdown = 0.0
        self._last_tick = 0.0
        self._hold_start: float | None = None
        self._answered = self._retried = False
        self.feedback = ""

    @property
    def cue(self) -> Cue:
        return self.track.cues[self.index]

    @property
    def total(self) -> int:
        return self._total

    @property
    def summary(self) -> Outcome:
        return Outcome(*(sum(getattr(item, stat) for item in self.results)
                         for stat in ("correct", "first_try", "wrong", "missed")))

    @property
    def holding(self) -> bool:
        return self._hold_start is not None

    @property
    def interval(self) -> float:
        return max(0.001, self.cue.duration / self.speed / self.cue.count)

    @property
    def progress(self) -> float:
        if self.phase == Phase.FINISHED:
            return 1.0
        if self.mode == Mode.LEARN and self.cue.key:
            if self._hold_start is not None:
                return min(1.0, (self.elapsed - self._hold_start) / HOLD_SECONDS)
            return 0.0
        return min(1.0, self.elapsed / self.interval)

    def start(self, now: float) -> None:
        if self.phase not in (Phase.READY, Phase.PAUSED):
            return
        if self.phase == Phase.READY and self.mode == Mode.RHYTHM:
            self.countdown = COUNTDOWN
        self.phase = Phase.RUNNING
        self._last_tick = now
        self.feedback = ""

    def pause(self, now: float) -> None:
        self.tick(now)
        if self.phase == Phase.RUNNING:
            self.phase = Phase.PAUSED
            self._hold_start = None

    def tick(self, now: float) -> None:
        if self.phase != Phase.RUNNING:
            return
        delta = max(0.0, now - self._last_tick)
        self._last_tick = max(now, self._last_tick)
        if self.countdown:
            consumed = min(delta, self.countdown)
            self.countdown -= consumed
            delta -= consumed
        self.elapsed += delta
        while self.phase == Phase.RUNNING:
            if self.mode == Mode.LEARN and self.cue.key:
                break
            if self.elapsed + 1e-9 < self.interval:
                break
            self.elapsed = max(0.0, self.elapsed - self.interval)
            if self.mode == Mode.RHYTHM and self.cue.key and not self._answered:
                self.results[self.index].missed += 1
                self.streak = 0
                self.feedback = f"漏按 {self.cue.key_name}"
            self._advance()

    def _advance(self) -> None:
        self._answered = self._retried = False
        self._hold_start = None
        if self.beat + 1 < self.cue.count:
            self.beat += 1
        elif self.index < self.last:
            self.index += 1
            self.beat = 0
        else:
            self.phase = Phase.FINISHED

    def press(self, key: str, now: float) -> None:
        """Accept a recognized local press. The UI suppresses OS key repeats."""
        self.tick(now)
        if (self.phase != Phase.RUNNING or self.countdown or self.mode == Mode.WATCH
                or self._answered or self.holding or not self.cue.key or not key or key not in KEY_NAMES):
            return
        if key != self.cue.key:
            self._wrong(f"再试一次 · 请按 {self.cue.key_name}")
        elif self.mode == Mode.LEARN and self.cue.hold:
            self._hold_start = self.elapsed
            self.feedback = "保持按住，进度满后松开"
        else:
            self._correct()

    def release(self, key: str, now: float) -> None:
        self.tick(now)
        if not self.holding or key != self.cue.key:
            return
        if self.progress + 1e-9 < 1.0:
            self._hold_start = None
            self._wrong("松开太早 · 再按住 0.3 秒")
        else:
            self._correct()

    def _wrong(self, message: str) -> None:
        self.results[self.index].wrong += 1
        self._retried = True
        self.streak = 0
        self.feedback = message

    def _correct(self) -> None:
        result = self.results[self.index]
        result.correct += 1
        if not self._retried:
            result.first_try += 1
            self.streak += 1
            self.best_streak = max(self.best_streak, self.streak)
        self.feedback = f"{self.cue.key_name} 正确" if not self._retried else "已纠正"
        if self.mode == Mode.LEARN:
            self.elapsed = 0.0
            self._advance()
        else:
            self._answered = True

    def review_range(self) -> tuple[int, int] | None:
        """Include the lead-in and follow-through of the most difficult step."""
        worst = max(range(self.first, self.last + 1), key=lambda i: self.results[i].errors)
        if self.results[worst].errors:
            return max(self.first, worst - 1), min(self.last, worst + 1)
        return None
