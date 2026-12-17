"""Observation adapters for real-game recording and simulator training.

The simulator and the live vision state have different observability: the
game HUD does not expose boss HP or every energy value.  Keep the live
encoder explicit instead of pretending those values are known.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import threading
import time
import uuid
from pathlib import Path
from typing import Any

import numpy as np

from wwguide.rl.actions import normalize_action
from wwguide.vision.state import GameState


SKILL_NAMES = ("resonance", "echo", "liberation")
LIVE_OBSERVATION_DIM = 21
_FLOAT32_MAX = float(np.finfo(np.float32).max)


def encode_game_state(state: GameState, team_ids: list[str] | None = None,
                      slots: list[int] | None = None) -> np.ndarray:
    """Encode the local vision state without inventing unseen fields.

    Layout (21):
      hud, party, current one-hot (3), concerto, concerto confidence,
      forte, forte confidence, 3 skills * (ready, cooldown, confidence),
      3 team-present flags.
    """
    current = int(state.current_index)
    current_onehot = [0.0, 0.0, 0.0]
    if 0 <= current < 3:
        current_onehot[current] = 1.0
    values = [
        float(bool(state.hud_visible)),
        float(bool(state.party_visible)),
        *current_onehot,
        float(np.clip(state.concerto, 0.0, 1.0)),
        float(np.clip(state.concerto_confidence, 0.0, 1.0)),
        float(np.clip(state.forte or 0.0, 0.0, 1.0)),
        float(np.clip(state.forte_confidence, 0.0, 1.0)),
    ]
    for name in SKILL_NAMES:
        skill = state.skills.get(name)
        values.extend([
            float(bool(skill and skill.ready)),
            float(bool(skill and skill.on_cooldown)),
            float(np.clip(skill.confidence if skill else 0.0, 0.0, 1.0)),
        ])
    present = range(len(team_ids or [])) if slots is None else slots
    values.extend(float(index in present) for index in range(3))
    return np.asarray(values, dtype=np.float32)


@dataclass
class RecordedTransition:
    observation: list[float]
    action: str
    reward: float
    done: bool
    step: int
    timestamp: float
    metadata: dict[str, Any]


class TransitionRecorder:
    """Thread-safe JSONL recorder usable by a live vision loop or tests.

    A transition is only a supervised/offline-RL sample; it never sends input
    to the game by itself.
    """

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._step = self._existing_steps()
        # One recorder instance represents one recording session.  Keeping a
        # stable id in every row lets training split whole sessions instead of
        # leaking adjacent frames from one match into both train and validation.
        self.session_id = uuid.uuid4().hex

    def _existing_steps(self) -> int:
        try:
            with self.path.open(encoding="utf-8-sig", errors="replace") as handle:
                last_step = 0
                self._needs_newline = False
                for line in handle:
                    self._needs_newline = not line.endswith("\n")
                    if not line.strip():
                        continue
                    try:
                        raw = json.loads(line)
                    except (ValueError, RecursionError):
                        continue
                    if isinstance(raw, dict) and type(raw.get("step")) is int:
                        last_step = max(last_step, raw["step"])
                return last_step
        except FileNotFoundError:
            self._needs_newline = False
            return 0

    def record_state(
        self,
        state: GameState,
        action: str,
        reward: float,
        *,
        done: bool = False,
        team_ids: list[str] | None = None,
        slots: list[int] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> RecordedTransition:
        observation = encode_game_state(state, team_ids, slots)
        row_metadata = dict(metadata or {})
        if slots is not None:
            row_metadata["slots"] = list(slots)
        row_metadata.setdefault("team", list(team_ids or []))
        return self.record(
            observation, action, reward, done=done, metadata=row_metadata)

    def record(
        self,
        observation: list[float] | np.ndarray,
        action: str,
        reward: float,
        *,
        done: bool = False,
        metadata: dict[str, Any] | None = None,
    ) -> RecordedTransition:
        values = [float(item) for item in np.asarray(observation).reshape(-1)]
        normalized_action = normalize_action(action)
        if len(values) != LIVE_OBSERVATION_DIM:
            raise ValueError(
                f"实时观测应为 {LIVE_OBSERVATION_DIM} 维，实际 {len(values)} 维")
        if not all(np.isfinite(value) and abs(value) <= _FLOAT32_MAX for value in values):
            raise ValueError("实时观测包含 NaN 或无穷大")
        if normalized_action is None:
            raise ValueError(f"未知实时动作：{action}")
        reward_value = float(reward)
        if not np.isfinite(reward_value):
            raise ValueError("奖励必须是有限数值")
        if reward_value < -1000.0 or reward_value > 1000.0:
            raise ValueError("奖励超出合理范围 [-1000, 1000]")
        if metadata is not None and not isinstance(metadata, dict):
            raise ValueError("metadata 必须是字典")
        with self._lock:
            row_metadata = dict(metadata or {})
            row_metadata.setdefault("session_id", self.session_id)
            item = RecordedTransition(
                observation=values,
                action=normalized_action,
                reward=reward_value,
                done=bool(done),
                step=self._step + 1,
                timestamp=time.time(),
                metadata=row_metadata,
            )
            line = json.dumps(vars(item), ensure_ascii=False, allow_nan=False)
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(("\n" if self._needs_newline else "") + line + "\n")
            self._needs_newline = False
            self._step = item.step
            return item

    def load(self, *, strict: bool = True) -> list[RecordedTransition]:
        if not self.path.exists():
            return []
        return read_transitions(self.path, strict=strict)[0]


def read_transitions(path: str | Path, *, strict: bool = True) -> tuple[list[RecordedTransition], int]:
    """Read JSONL once without initializing a writer. Count malformed nonblank rows."""
    result: list[RecordedTransition] = []
    invalid = 0
    with Path(path).open(encoding="utf-8-sig", errors="replace") as handle:
        for line_number, line in enumerate(handle, start=1):
            if not line.strip():
                continue
            try:
                raw = json.loads(line)
                if not isinstance(raw, dict):
                    raise ValueError("记录不是 JSON 对象")
                if (type(raw["step"]) is not int or raw["step"] < 0
                        or type(raw["timestamp"]) not in (int, float)
                        or not np.isfinite(float(raw["timestamp"]))
                        or type(raw.get("done", False)) is not bool
                        or type(raw["reward"]) not in (int, float)
                        or not isinstance(raw["observation"], list)):
                    raise ValueError("记录字段格式或时间无效")
                observation = [
                    float(v) for v in raw["observation"]]
                if len(observation) != LIVE_OBSERVATION_DIM:
                    raise ValueError(
                        f"观测维度应为 {LIVE_OBSERVATION_DIM}，实际 {len(observation)}")
                if not all(np.isfinite(v) and abs(v) <= _FLOAT32_MAX for v in observation):
                    raise ValueError("观测包含 NaN 或无穷大")
                action = normalize_action(raw["action"])
                if action is None:
                    raise ValueError(f"未知动作：{raw['action']}")
                reward = float(raw["reward"])
                if not np.isfinite(reward) or abs(reward) > 1000:
                    raise ValueError("奖励不是有限数值")
                metadata = raw.get("metadata", {})
                if not isinstance(metadata, dict):
                    raise ValueError("metadata 不是对象")
                result.append(RecordedTransition(
                    observation=observation,
                    action=action,
                    reward=reward,
                    done=bool(raw.get("done", False)),
                    step=int(raw["step"]),
                    timestamp=float(raw["timestamp"]),
                    metadata=dict(metadata),
                ))
            except (KeyError, TypeError, ValueError, OverflowError, RecursionError) as exc:
                if strict:
                    raise ValueError(
                        f"录制文件第 {line_number} 行损坏：{exc}") from exc
                invalid += 1
    return result, invalid
