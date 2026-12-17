"""Opt-in bridge from the local combat session to RL transition logs.

The bridge never sends input.  It observes the session status/events produced
by the local battle stack and records state, chosen action, reward hints and
terminal flags.  Live policies can be evaluated separately before any input
adapter is enabled.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
import re
import time
from typing import Any

from wwguide.rl.features import TransitionRecorder, encode_game_state
from wwguide.rl.actions import normalize_action
from wwguide.vision.state import GameState


@dataclass
class BridgeStats:
    records: int = 0
    last_action: str = ""
    last_reward: float = 0.0


def status_action(text: str) -> str | None:
    """Map a local script status label to the common RL action vocabulary."""
    value = str(text or "").strip().lower()
    direct = normalize_action(value)
    if direct is not None:
        return direct
    if any(token in value for token in ("普攻", "普通攻击")):
        return "attack"
    if any(token in value for token in ("重击", "蓄力")):
        return "heavy"
    if "闪避" in value:
        return "dodge"
    if any(token in value for token in ("切人", "切换", "交棒", "回切", "留场")):
        return "switch_next"
    if any(token in value for token in ("声骸", "echo")):
        return "echo"
    if any(token in value for token in ("解放", "大招", "共鸣解放")) or re.search(
            r"(^|[^a-z])r([^a-z]|$)", value):
        return "liberation"
    if any(token in value for token in ("共鸣技能", "技能", "e1", "e2", "单发")):
        return "skill"
    if re.search(r"(^|[^a-z])e([^a-z]|$)", value):
        return "skill"
    if any(token in value for token in ("等待", "待命", "识别", "暂停", "观察")):
        return "wait"
    return None


class CombatTransitionBridge:
    def __init__(self, recorder: TransitionRecorder, *, team_ids=None) -> None:
        self.recorder = recorder
        self.team_ids = list(team_ids or [])
        self.stats = BridgeStats()
        self._last_observe_at = float("-inf")
        self._last_hint_observe_at = float("-inf")
        self._last_state: GameState | None = None
        self._last_action: str = ""

    def set_team(self, team_ids) -> None:
        self.team_ids = list(team_ids or [])

    def observe_local_input(self, event: dict, *, slots: list[int]) -> bool:
        from wwguide.rl.demo import HEAVY_HOLD_SECONDS, HUMAN_KEY_ACTIONS

        state = event.get("state")
        source = event.get("source")
        key = event.get("key")
        held = float(event.get("hold_seconds", 0))
        if (source not in ("local_plan", "local_axis") or not self.team_ids
                or list(event.get("team") or []) != self.team_ids
                or not math.isfinite(held) or held < 0
                or not getattr(state, "input_visible", False)
                or len(slots) != len(self.team_ids) or state.current_index not in slots):
            return False
        action = HUMAN_KEY_ACTIONS.get(key)
        if key == "lshift":
            action = "dodge"
        if key == "lmb":
            action = "heavy" if held >= HEAVY_HOLD_SECONDS or event.get("op") == "heavy" else "attack"
        if not action:
            return False
        if key in ("1", "2", "3"):
            target = int(key) - 1
            if target == state.current_index or target not in slots:
                return False
        self.recorder.record_state(
            state, action, 0.0, team_ids=self.team_ids, slots=slots,
            metadata={"source": source, "key": key, "held_ms": round(held * 1000, 1),
                      "current_char": self.team_ids[slots.index(state.current_index)],
                      "revision": event.get("revision"), "has_reward": False})
        self.stats.records += 1
        self.stats.last_action = action
        self.stats.last_reward = 0.0
        return True

    def observe(
        self,
        state: GameState,
        *,
        action: str = "wait",
        reward: float = 0.0,
        done: bool = False,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        self.recorder.record_state(
            state, action, reward, done=done, team_ids=self.team_ids,
            metadata=metadata)
        self.stats.records += 1
        self.stats.last_action = str(action)
        self.stats.last_reward = float(reward)

    def _reward_for(self, state: GameState, action: str) -> float:
        reward = -0.02 if action == "wait" else 0.03
        if self._last_state is not None:
            previous = self._last_state
            if (self._last_action == "skill"
                    and previous.skill_ready("resonance")
                    and state.skill_on_cooldown("resonance")):
                reward += 0.8
            elif (self._last_action == "echo"
                    and previous.skill_ready("echo")
                    and state.skill_on_cooldown("echo")):
                reward += 0.8
            elif (self._last_action == "liberation"
                    and previous.skill_ready("liberation")
                    and state.skill_on_cooldown("liberation")):
                reward += 1.0
            elif (self._last_action == "switch_next"
                    and state.current_index != previous.current_index):
                reward += 0.5
            elif (self._last_action == "attack"
                    and state.current_index != previous.current_index):
                reward -= 0.05
        if action in ("skill", "echo", "liberation") and not {
                "skill": state.skill_ready("resonance"),
                "echo": state.skill_ready("echo"),
                "liberation": state.skill_ready("liberation"),
        }[action]:
            reward -= 0.25
        return reward

    def _record_sample(
        self,
        state: GameState,
        action: str,
        *,
        min_interval: float = 0.12,
        now: float | None = None,
        metadata: dict[str, Any] | None = None,
        reward: float | None = None,
        update_history: bool = True,
        update_throttle: bool = True,
    ) -> bool:
        if not getattr(state, "input_visible", False):
            return False
        timestamp = time.monotonic() if now is None else float(now)
        if (update_throttle
                and timestamp - self._last_observe_at
                < max(0.0, float(min_interval))):
            return False
        normalized = normalize_action(action)
        if normalized is None:
            return False
        reward_value = self._reward_for(state, normalized) if reward is None else float(reward)
        details = {"source": "live"}
        details.update(metadata or {})
        self.observe(state, action=normalized, reward=reward_value, metadata=details)
        if update_throttle:
            self._last_observe_at = timestamp
        if update_history:
            self._last_state = state
            self._last_action = normalized
        return True

    def observe_visual(
        self,
        state: GameState,
        session,
        *,
        min_interval: float = 0.12,
        now: float | None = None,
    ) -> bool:
        """Record a throttled, read-only decision sample from the live loop."""
        active = getattr(session, "active", True)
        if callable(active):
            active = active()
        running = getattr(session, "running", True)
        if callable(running):
            running = running()
        # A paused or stopped script still exposes its last status label.
        # Treating that stale plan as an executed action would poison training.
        if not active or not running:
            return False
        status = session.status()
        action = status_action(getattr(status, "action", ""))
        if action is None:
            return False
        return self._record_sample(
            state,
            action,
            min_interval=min_interval,
            now=now,
            metadata={
                "raw_action": str(getattr(status, "action", "") or ""),
                "current_char": getattr(status, "current_char", ""),
                "tracks": len(getattr(status, "tracks", []) or []),
                "revision": getattr(getattr(session, "latest", lambda: None)(),
                                    "revision", None),
            },
        )

    def observe_plan_step(self, state: GameState, step, *, now: float | None = None,
                          min_interval: float = 0.12) -> bool:
        """Record the hint-mode plan action without changing the coach engine."""
        from wwguide.planner.rotation import StepKind

        kind = getattr(step, "kind", None)
        if kind is StepKind.SWITCH:
            action = "switch_next"
        elif kind is StepKind.ACTION:
            action_obj = getattr(step, "action", None)
            action = normalize_action(getattr(action_obj, "op", ""))
        else:
            action = "wait"
        if action is None:
            action = "wait"
        timestamp = time.monotonic() if now is None else float(now)
        if (timestamp - self._last_hint_observe_at
                < max(0.0, float(min_interval))):
            return False
        recorded = self._record_sample(
            state, action, min_interval=0.0, now=now,
            metadata={
                "source": "hint_unverified",
                "step_label": str(getattr(step, "display", "") or ""),
            },
            reward=0.0,
            update_history=False,
            update_throttle=False,
        )
        if recorded:
            self._last_hint_observe_at = timestamp
        return recorded

    def observe_session(self, session, *, reward: float = 0.0,
                        done: bool = False) -> bool:
        """Record the latest local session view if it is reliable."""
        active = getattr(session, "active", True)
        if callable(active):
            active = active()
        running = getattr(session, "running", True)
        if callable(running):
            running = running()
        if not active or not running:
            return False
        latest = getattr(session, "latest", lambda: None)()
        if latest is None:
            return False
        state = getattr(latest, "state", None)
        if state is None:
            return False
        status = session.status()
        raw_action = str(getattr(status, "action", "wait") or "wait")
        action = (
            raw_action if normalize_action(raw_action) is not None
            else (status_action(raw_action) or "wait")
        )
        self.observe(
            state,
            action=action,
            reward=reward,
            done=done,
            metadata={
                "source": "live",
                "current_char": getattr(status, "current_char", ""),
                "tracks": len(getattr(status, "tracks", []) or []),
            },
        )
        return True
