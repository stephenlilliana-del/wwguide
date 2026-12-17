"""方向 B 的纯状态模型：动态切人、后台留场轨与角色优先级。

切人策略和冻结时钟参考 ok-ww 的战斗层（AGPL-3.0），再补上本项目的
后台留场轨与回切约束。这里不依赖 Tk、截屏或真实输入，便于离线测试。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import IntEnum
import math
from typing import Callable

MAX_SUPPORT_CHAIN_WITHOUT_INTRO = 1
HEALER_FULL_CON_SWITCH_LOCKOUT = 16.0
SWITCH_COOLDOWN = 1.0
CIACCONA_RECITAL_DURATION = 32.0


def _finite(value: float) -> bool:
    return isinstance(value, (int, float)) and math.isfinite(value)


class SwitchPriority(IntEnum):
    NO = 0
    LOW = 100
    NORMAL = 200
    HIGH = 300
    MUST = 400


@dataclass
class LingerTrack:
    """一个动作切人后仍继续存在的时间轨。

    ``mode`` 区分本体留场（body）、独立实体（entity）和纯状态（state）。
    ``return_ends_state`` 表示主动切回会提前终止持续状态，例如夏空演绎。
    """

    char_id: str
    label: str
    mode: str
    started_at: float
    ends_at: float
    return_block_until: float = 0.0
    return_ends_state: bool = False
    confidence: str = "medium"
    source: str = ""
    events: tuple[str, ...] = field(default_factory=tuple)

    def active(self, now: float) -> bool:
        if (not _finite(now) or not _finite(self.started_at)
                or not _finite(self.ends_at)):
            return False
        return self.started_at <= now < self.ends_at

    def return_blocked(self, now: float, *, small_form: bool | None = None) -> bool:
        if not self.active(now):
            return False
        if (_finite(self.return_block_until)
                and now < self.return_block_until):
            return True
        # 夏空配卡提希娅：卡提希娅处于大卡形态时提前切回夏空会结束演绎，
        # 跟随 ok-ww 的约束，等大卡结束变回小卡后再考虑回场。
        if (self.return_ends_state and self.char_id == "ciaccona"
                and small_form is False):
            return True
        return False

    def remaining(self, now: float) -> float:
        if not _finite(now):
            return 0.0
        return max(0.0, self.ends_at - now)


@dataclass
class CombatMember:
    """一个上场角色的战斗态；字段语义对齐 ok-ww 的 BaseChar。"""

    char_id: str
    name: str
    index: int
    role: str
    buff_time: float = 0.0
    last_switch_time: float = -1.0
    last_switch_in_time: float = -1.0
    last_full_con_switch_time: float = -1.0
    last_buff_time: float = -1.0
    has_intro: bool = False
    has_sub_dps_intro: bool = False
    is_current: bool = False
    form_small: bool = True
    recital_started_at: float = -1.0
    recital_return_block_until: float = -1.0
    must_return_after: float = -1.0
    must_return_until: float = -1.0
    must_return_reason: str = ""
    free_intro_until: float = -1.0
    free_intro_source: str = ""
    extra: dict[str, float | bool | str] = field(default_factory=dict)

    @property
    def is_main_dps(self) -> bool:
        return self.role == "main_dps"

    @property
    def is_sub_dps(self) -> bool:
        return self.role == "sub_dps"

    @property
    def is_healer(self) -> bool:
        # support 含盾辅/治疗辅助，沿用 ok-ww 的 healer 分支承担“可提前收手”。
        return self.role in ("healer", "support")

    def elapsed(self, now: float, stamp: float, *, intro: bool = False) -> float:
        if not _finite(now) or not _finite(stamp) or stamp < 0:
            return 10000.0
        if not intro:
            return max(0.0, now - stamp)
        # 入场冻结由运行器打在 last_switch_in_time 上，扣除方式在运行器中处理。
        return max(0.0, now - stamp)

    def has_buff(self, now: float) -> bool:
        return (_finite(self.buff_time) and self.buff_time > 0
                and _finite(self.last_buff_time) and self.last_buff_time >= 0
                and self.elapsed(now, self.last_buff_time) < self.buff_time)

    def buff_remaining(self, now: float) -> float:
        if not self.has_buff(now):
            return 0.0
        return max(0.0, self.buff_time
                   - self.elapsed(now, self.last_buff_time))

    def healer_full_con_locked(self, now: float) -> bool:
        return (self.is_healer and _finite(self.last_full_con_switch_time)
                and self.last_full_con_switch_time >= 0
                and self.elapsed(now, self.last_full_con_switch_time)
                < HEALER_FULL_CON_SWITCH_LOCKOUT)

    def target_has_switch_cd(self, now: float) -> bool:
        return (_finite(self.last_switch_time)
                and self.last_switch_time >= 0
                and self.elapsed(now, self.last_switch_time) <= SWITCH_COOLDOWN)

    def must_return_active(self, now: float) -> bool:
        return (
            _finite(now)
            and _finite(self.must_return_after)
            and _finite(self.must_return_until)
            and 0 <= self.must_return_after < self.must_return_until
            and self.must_return_after <= now < self.must_return_until
        )

    def schedule_must_return(
        self,
        now: float,
        *,
        duration: float,
        reason: str = "",
        delay: float = 0.0,
    ) -> bool:
        if (not _finite(now) or not _finite(duration)
                or not _finite(delay) or duration <= 0 or delay < 0):
            return False
        after = now + delay
        self.must_return_after = after
        self.must_return_until = after + duration
        self.must_return_reason = str(reason)
        return True

    def clear_must_return(self) -> None:
        self.must_return_after = -1.0
        self.must_return_until = -1.0
        self.must_return_reason = ""

    def free_intro_active(self, now: float) -> bool:
        return (
            _finite(now)
            and _finite(self.free_intro_until)
            and self.free_intro_until > now
            and bool(self.free_intro_source)
        )

    def grant_free_intro(
        self,
        now: float,
        *,
        duration: float,
        source: str,
    ) -> bool:
        if (not _finite(now) or not _finite(duration)
                or duration <= 0 or not str(source)):
            return False
        self.free_intro_until = now + duration
        self.free_intro_source = str(source)
        return True

    def clear_free_intro(self) -> None:
        self.free_intro_until = -1.0
        self.free_intro_source = ""


@dataclass(frozen=True)
class SwitchDecision:
    target_id: str
    has_intro: bool
    reason: str


class SwitchSelector:
    """移植 ok-ww 的动态切人规则，并叠加上后台轨的回切锁。"""

    def __init__(
        self,
        members: list[CombatMember],
        tracks: list[LingerTrack],
        now: Callable[[], float],
    ) -> None:
        self.members = members
        self.tracks = tracks
        self.now = now
        self.support_chain_without_intro = 0

    def _member(self, char_id: str) -> CombatMember | None:
        return next((m for m in self.members if m.char_id == char_id), None)

    def _small_cartethyia(self) -> bool | None:
        cart = self._member("cartethyia")
        if cart is None:
            return None
        if not cart.form_small:
            return False
        now = self.now()
        if any(
            track.char_id == "cartethyia" and track.active(now)
            for track in self.tracks
        ):
            return False
        return True

    def _cartethyia_big(self, now: float) -> bool:
        cart = self._member("cartethyia")
        if cart is None:
            return False
        if not cart.form_small:
            return True
        return any(
            track.char_id == "cartethyia" and track.active(now)
            for track in self.tracks
        )

    def _must_return_due(self, target: CombatMember, now: float) -> bool:
        return (
            target.must_return_active(now)
            or (target.char_id == "cartethyia"
                and self._cartethyia_big(now))
        )

    def target_priority(
        self,
        target: CombatMember,
        current: CombatMember,
        has_intro: bool,
    ) -> SwitchPriority:
        priority = SwitchPriority.NORMAL
        now = self.now()

        # 夏空：演绎持续期间切回会提前结束状态。后台轨覆盖完整 32 秒；
        # 这里保留仅设置 recital_started_at 的兼容路径，避免旧调用提前回切。
        if target.char_id == "ciaccona" and target.recital_started_at >= 0:
            blocked_until = max(
                target.recital_return_block_until,
                target.recital_started_at + CIACCONA_RECITAL_DURATION,
            )
            if now < blocked_until:
                return SwitchPriority.NO

        # 显式强制回场窗口与卡提希娅大卡形态共用 MUST 优先级。
        if self._must_return_due(target, now):
            priority = SwitchPriority.MUST

        for track in self.tracks:
            if track.char_id != target.char_id:
                continue
            if track.return_blocked(now, small_form=self._small_cartethyia()):
                return SwitchPriority.NO
        return priority

    def _oldest(self, chars: list[CombatMember]) -> CombatMember | None:
        if not chars:
            return None
        return min(chars, key=lambda c: (c.last_switch_in_time, c.index))

    def _unbuffed_support(
        self, candidates: list[CombatMember], *, allow_healer: bool = True
    ) -> CombatMember | None:
        now = self.now()
        roles = ("is_healer", "is_sub_dps") if allow_healer else ("is_sub_dps",)
        for role in roles:
            target = self._oldest([
                c for c in candidates
                if getattr(c, role) and c.buff_time > 0 and not c.has_buff(now)
            ])
            if target is not None:
                return target
        return None

    def _lowest_buff_remaining(
        self, candidates: list[CombatMember]
    ) -> CombatMember | None:
        now = self.now()
        buffers = [c for c in candidates
                   if not c.is_main_dps and c.buff_time > 0]
        if not buffers:
            return None
        return min(buffers, key=lambda c: (
            c.buff_remaining(now), c.last_switch_in_time, c.index))

    def _choose_intro_target(
        self, candidates: list[CombatMember], current: CombatMember
    ) -> CombatMember | None:
        target = self._unbuffed_support(candidates)
        if target is not None:
            return target
        now = self.now()
        for role in ("is_main_dps", "is_sub_dps", "is_healer"):
            target = self._oldest([
                c for c in candidates
                if getattr(c, role)
                and not (c.is_main_dps and c.has_buff(now))
            ])
            if target is not None:
                return target
        # 候选都已带过 buff 时，宁可把变奏交给最久未入场的队友，也不能把
        # “当前角色”当目标；后者会让 switch_next 原地等自己并永久空转。
        return self._oldest(candidates)

    def choose(
        self,
        current: CombatMember,
        *,
        has_intro: bool,
        target_low_con: bool = False,
    ) -> SwitchDecision:
        now = self.now()
        candidates = [m for m in self.members if m is not current]
        if not candidates:
            return SwitchDecision(current.char_id, has_intro, "only_member")

        prioritized: list[tuple[SwitchPriority, CombatMember]] = []
        locked_healers: list[CombatMember] = []
        blocked_must: list[CombatMember] = []
        for candidate in candidates:
            must_due = self._must_return_due(candidate, now)
            priority = self.target_priority(candidate, current, has_intro)
            if candidate.healer_full_con_locked(now):
                if priority > SwitchPriority.NO:
                    locked_healers.append(candidate)
                priority = SwitchPriority.NO
            if priority > SwitchPriority.NO:
                prioritized.append((priority, candidate))
            elif must_due:
                blocked_must.append(candidate)

        if blocked_must and all(
            priority < SwitchPriority.MUST for priority, _ in prioritized
        ):
            return SwitchDecision(
                current.char_id, has_intro, "must_target_blocked")

        if not prioritized:
            ready_locked_healers = [
                c for c in locked_healers if not c.target_has_switch_cd(now)]
            if ready_locked_healers and (not current.is_healer or has_intro):
                target = min(ready_locked_healers, key=lambda c: (
                    HEALER_FULL_CON_SWITCH_LOCKOUT
                    - c.elapsed(now, c.last_full_con_switch_time),
                    c.last_switch_in_time, c.index))
                return SwitchDecision(
                    target.char_id, has_intro, "healer_lockout_fallback")
            return SwitchDecision(
                current.char_id, has_intro, "all_targets_locked")

        highest = max(priority for priority, _ in prioritized)
        candidates = [c for p, c in prioritized if p == highest]
        if has_intro:
            if highest >= SwitchPriority.MUST:
                target = self._oldest(candidates) or current
                return SwitchDecision(
                    target.char_id, has_intro, f"priority_{int(highest)}")
            target = self._choose_intro_target(candidates, current) or current
            return SwitchDecision(target.char_id, has_intro, "intro_role_order")

        ready_candidates = [
            c for c in candidates if not c.target_has_switch_cd(now)]
        if not ready_candidates:
            if highest >= SwitchPriority.MUST:
                return SwitchDecision(
                    current.char_id, has_intro,
                    "must_target_on_switch_cd")
            return SwitchDecision(
                current.char_id, has_intro, "all_targets_on_switch_cd")
        candidates = ready_candidates
        if highest >= SwitchPriority.MUST:
            target = self._oldest(candidates) or current
            return SwitchDecision(
                target.char_id, has_intro,
                f"priority_{int(highest)}")

        chain_limited = (
            not current.is_main_dps
            and self.support_chain_without_intro
            >= MAX_SUPPORT_CHAIN_WITHOUT_INTRO
        )

        if current.is_main_dps:
            target = self._lowest_buff_remaining(candidates)
            if target is not None:
                return SwitchDecision(
                    target.char_id, has_intro, "lowest_support_buff_remaining")

        if chain_limited:
            main = self._oldest([c for c in candidates if c.is_main_dps])
            if main is not None:
                return SwitchDecision(
                    main.char_id, has_intro, "support_chain_limit_return")

        if not current.is_main_dps and current.buff_time > 0:
            unbuffed = self._oldest([
                c for c in candidates
                if not c.is_main_dps and c.buff_time > 0
                and not c.has_buff(now)
            ])
            if unbuffed is not None:
                return SwitchDecision(
                    unbuffed.char_id, has_intro, "buff_unbuffed_support")

        if current.is_sub_dps or current.is_healer:
            main = self._oldest([c for c in candidates if c.is_main_dps])
            if main is not None:
                return SwitchDecision(
                    main.char_id, has_intro, "support_buffs_return_main")

        unbuffed = self._unbuffed_support(candidates)
        if unbuffed is not None:
            return SwitchDecision(
                unbuffed.char_id, has_intro, "unbuffed_support_first")
        main = self._oldest([c for c in candidates if c.is_main_dps])
        target = main or self._oldest(candidates) or current
        return SwitchDecision(target.char_id, has_intro, "fallback_role_order")

    def record_switch(
        self,
        current: CombatMember,
        target: CombatMember,
        *,
        has_intro: bool,
    ) -> None:
        if has_intro or current.is_main_dps or target.is_main_dps:
            self.support_chain_without_intro = 0
        else:
            self.support_chain_without_intro += 1

    @staticmethod
    def switch_out(
        current: CombatMember, target: CombatMember, *, now: float,
        has_intro: bool, intro_source: str = "",
    ) -> None:
        current.last_switch_time = now
        current.is_current = False
        current.has_intro = False
        current.has_sub_dps_intro = False
        current.clear_free_intro()
        if has_intro:
            spends_concerto = intro_source != "free_intro"
            if current.is_healer and spends_concerto:
                current.last_full_con_switch_time = now
            if current.buff_time > 0:
                current.last_buff_time = now
        target.is_current = True
        target.last_switch_in_time = now
        target.has_intro = has_intro
        target.has_sub_dps_intro = has_intro and current.is_sub_dps
        target.clear_must_return()
