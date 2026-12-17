"""Deterministic, lightweight combat simulator for early RL experiments.

It models cooldowns, energy, concerto, switching, boss telegraphs and rewards
using the project's roster.  It is deliberately not a frame-perfect copy of
the game; it is a reproducible training ground before sim-to-real tuning.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
import random

import numpy as np

from wwguide.rl.actions import SIM_ACTION_COUNT, SIM_ACTION_NAMES
from wwguide.roster.loader import Character, Roster, load_roster


SIM_OBSERVATION_DIM = 33
TEAM_SIZE = 3


@dataclass
class SimConfig:
    max_time: float = 60.0
    boss_hp: float = 2200.0
    player_hp: float = 100.0
    boss_attack_damage: float = 8.0
    boss_attack_min: float = 2.6
    boss_attack_max: float = 4.4
    boss_windup: float = 0.65
    dodge_invulnerability: float = 0.45
    switch_cooldown: float = 1.0
    attack_damage: float = 18.0
    heavy_damage: float = 28.0
    skill_damage: float = 40.0
    liberation_damage: float = 75.0
    echo_damage: float = 25.0


@dataclass
class _Member:
    char_id: str
    name: str
    role: str
    hp: float
    energy: float = 0.0
    concerto: float = 0.0
    skill_cd: float = 0.0
    lib_cd: float = 0.0
    echo_cd: float = 0.0
    switch_cd: float = 0.0


class CombatEnv:
    """Small Gym-style environment with no third-party RL dependency."""

    action_names = SIM_ACTION_NAMES

    def __init__(
        self,
        roster: Roster | None = None,
        team_ids: list[str] | None = None,
        config: SimConfig | None = None,
        seed: int = 0,
    ) -> None:
        self.roster = roster or load_roster()
        self.config = config or SimConfig()
        if not all(math.isfinite(value) for value in vars(self.config).values()):
            raise ValueError("仿真器参数必须为有限数值")
        if self.config.max_time <= 0 or self.config.boss_hp <= 0:
            raise ValueError("仿真器 max_time 和 boss_hp 必须大于 0")
        if self.config.player_hp <= 0 or self.config.boss_attack_damage < 0:
            raise ValueError("仿真器 player_hp 必须大于 0，伤害不能为负")
        if self.config.boss_attack_min <= 0 or self.config.boss_attack_max < self.config.boss_attack_min:
            raise ValueError("Boss 攻击间隔配置无效")
        if self.config.boss_windup < 0 or self.config.dodge_invulnerability < 0:
            raise ValueError("Boss 前摇与闪避无敌时间不能为负")
        self.rng = random.Random(seed)
        self.team_ids = list(self._default_team() if team_ids is None else team_ids)
        if not self.team_ids:
            raise ValueError("RL 环境至少需要一个角色")
        if len(self.team_ids) > TEAM_SIZE or len(set(self.team_ids)) != len(self.team_ids):
            raise ValueError("仿真队伍最多三人且不能重复")
        for char_id in self.team_ids:
            if self.roster.get(char_id) is None:
                raise ValueError(f"角色库中找不到 RL 队伍角色：{char_id}")
        self.reset(seed=seed)

    def _default_team(self) -> list[str]:
        available = [char.id for char in self.roster.all()]
        preferred = ["jinhsi", "changli", "sanhua"]
        return [char for char in preferred if char in available][:3] or available[:3]

    @property
    def observation_dim(self) -> int:
        return SIM_OBSERVATION_DIM

    @property
    def action_count(self) -> int:
        return SIM_ACTION_COUNT

    def reset(self, *, seed: int | None = None) -> tuple[np.ndarray, dict]:
        if seed is not None:
            self.rng.seed(int(seed))
        self.elapsed = 0.0
        self.boss_hp = float(self.config.boss_hp)
        self.boss_timer = self.rng.uniform(
            self.config.boss_attack_min, self.config.boss_attack_max)
        self.boss_windup_left = 0.0
        self._invulnerable_left = 0.0
        self.current = 0
        self.members: list[_Member] = []
        for char_id in self.team_ids:
            char = self.roster.get(char_id)
            self.members.append(_Member(
                char_id=char_id,
                name=char.display if char else char_id,
                role=char.role if char else "main_dps",
                hp=float(self.config.player_hp),
            ))
        return self.observe(), self._info()

    def action_mask(self) -> np.ndarray:
        mask = np.ones(SIM_ACTION_COUNT, dtype=np.float32)
        member = self.members[self.current]
        mask[2] = float(member.skill_cd <= 0.0)
        mask[3] = float(member.lib_cd <= 0.0 and member.energy >= 100.0)
        mask[4] = float(member.echo_cd <= 0.0)
        mask[5] = float(len(self.members) > 1 and member.switch_cd <= 0.0)
        return mask

    def step(self, action: int | str) -> tuple[np.ndarray, float, bool, bool, dict]:
        if isinstance(action, str):
            action = SIM_ACTION_NAMES.index(action)
        action = int(action)
        if action < 0 or action >= SIM_ACTION_COUNT:
            raise ValueError(f"未知动作：{action}")
        mask = self.action_mask()
        valid = bool(mask[action] > 0.5)
        member = self.members[self.current]
        info: dict = {"action": SIM_ACTION_NAMES[action], "valid": valid}
        if not valid:
            reward = -0.08
            self._advance(0.05)
            info.update({"invalid": True, "damage": 0.0})
            terminated = self.boss_hp <= 0.0 or member.hp <= 0.0
            truncated = not terminated and self.elapsed >= self.config.max_time
            if member.hp <= 0.0:
                reward -= 5.0
            elif truncated:
                reward -= 1.0
            return self.observe(), reward, terminated, truncated, self._info(**info)

        damage = 0.0
        duration = 0.25
        if action == 0:
            damage = self.config.attack_damage * self._role_scale(member)
            duration = 0.35
            member.energy += 10.0
            member.concerto += 5.0
        elif action == 1:
            damage = self.config.heavy_damage * self._role_scale(member)
            duration = 0.65
            member.energy += 15.0
            member.concerto += 8.0
        elif action == 2:
            damage = self.config.skill_damage * self._role_scale(member)
            duration = 0.70
            member.skill_cd = self._cooldown(member.char_id, "resonance", 8.0)
            member.energy += 20.0
            member.concerto += 12.0
        elif action == 3:
            damage = self.config.liberation_damage * self._role_scale(member)
            duration = 1.60
            member.lib_cd = self._cooldown(member.char_id, "liberation", 20.0)
            member.energy = max(0.0, member.energy - 100.0)
            member.concerto += 20.0
        elif action == 4:
            damage = self.config.echo_damage * self._role_scale(member)
            duration = 0.75
            member.echo_cd = 8.0
            member.energy += 10.0
            member.concerto += 5.0
        elif action == 5:
            duration = 0.30
            self.current = (self.current + 1) % len(self.members)
            self.members[self.current].switch_cd = self.config.switch_cooldown
        elif action == 6:
            duration = 0.35
            self._invulnerable_left = max(
                self._invulnerable_left,
                float(self.config.dodge_invulnerability),
            )
        else:
            duration = 0.50

        member.energy = min(100.0, member.energy)
        member.concerto = min(100.0, member.concerto)
        self.boss_hp = max(0.0, self.boss_hp - damage)
        info["damage"] = damage
        reward = damage / 100.0
        reward -= 0.001 * duration
        evaded = self._advance(duration)
        if evaded:
            info["dodged"] = True
            reward += 0.15

        if self.boss_hp <= 0.0:
            reward += 20.0
            terminated = True
        elif any(item.hp <= 0.0 for item in self.members):
            reward -= 5.0
            terminated = True
        else:
            terminated = False
        truncated = (not terminated) and self.elapsed >= self.config.max_time
        if truncated:
            reward -= 1.0
        return self.observe(), float(reward), terminated, truncated, self._info(**info)

    def _role_scale(self, member: _Member) -> float:
        return {
            "main_dps": 1.15, "sub_dps": 1.0, "healer": 0.8, "support": 0.85,
        }.get(member.role, 1.0)

    def _cooldown(self, char_id: str, skill: str, default: float) -> float:
        char = self.roster.get(char_id)
        if char is None or skill not in char.skills:
            return default
        value = float(char.skills[skill].cd or default)
        return max(1.0, value)

    def _advance(self, seconds: float) -> bool:
        dt = max(0.0, float(seconds))
        evaded = False
        self.elapsed += dt
        for item in self.members:
            item.skill_cd = max(0.0, item.skill_cd - dt)
            item.lib_cd = max(0.0, item.lib_cd - dt)
            item.echo_cd = max(0.0, item.echo_cd - dt)
            item.switch_cd = max(0.0, item.switch_cd - dt)
        # A long action can span both the start and end of a windup.
        # Charge only the time up to each hit, then advance the next timer.
        remaining = dt
        while remaining > 0:
            before = remaining
            if self.boss_windup_left <= 0:
                if self.boss_timer > remaining:
                    self.boss_timer -= remaining
                    break
                remaining -= self.boss_timer
                self.boss_timer = 0.0
                self.boss_windup_left = self.config.boss_windup
            if self.boss_windup_left > remaining:
                self.boss_windup_left -= remaining
                break
            remaining -= self.boss_windup_left
            self.boss_windup_left = 0.0
            if remaining == before:
                raise ValueError("Boss 攻击间隔低于仿真计时精度")
            hit_time = dt - remaining
            if self._invulnerable_left > 0 and hit_time <= self._invulnerable_left:
                evaded = True
            else:
                target = self.members[self.current]
                target.hp = max(0.0, target.hp - self.config.boss_attack_damage)
                if target.hp <= 0.0:
                    break
            self.boss_timer = self.rng.uniform(
                self.config.boss_attack_min, self.config.boss_attack_max)
        self._invulnerable_left = max(0.0, self._invulnerable_left - dt)
        return evaded

    def observe(self) -> np.ndarray:
        cfg = self.config
        values: list[float] = [
            self.boss_hp / cfg.boss_hp,
            self.elapsed / cfg.max_time,
            self.members[self.current].hp / cfg.player_hp,
        ]
        current_onehot = [0.0] * TEAM_SIZE
        current_onehot[self.current] = 1.0
        values.extend(current_onehot)
        values.extend([
            self.boss_windup_left / cfg.boss_windup if cfg.boss_windup else 0.0,
            max(0.0, self.boss_timer) / max(0.01, cfg.boss_attack_max),
            self.members[self.current].concerto / 100.0,
        ])
        for index in range(TEAM_SIZE):
            if index < len(self.members):
                item = self.members[index]
                values.extend([
                    1.0,
                    float(index == self.current),
                    item.hp / cfg.player_hp,
                    item.energy / 100.0,
                    item.concerto / 100.0,
                    item.skill_cd / 8.0,
                    item.lib_cd / 20.0,
                    item.echo_cd / 8.0,
                ])
            else:
                values.extend([0.0] * 8)
        return np.asarray(values[:SIM_OBSERVATION_DIM], dtype=np.float32)

    def _info(self, **extra: object) -> dict:
        result = {
            "time": self.elapsed,
            "boss_hp": self.boss_hp,
            "player_hp": self.members[self.current].hp,
            "current_char": self.members[self.current].char_id,
            "current_index": self.current,
            "won": self.boss_hp <= 0.0,
        }
        result.update(extra)
        return result
