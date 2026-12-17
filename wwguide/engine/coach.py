"""教练引擎。

只观察画面，不发送任何输入。推进依据：
- 切人：识别到当前在场角色变成目标角色；
- 技能：识别到对应图标从"可用"变成"冷却中"；
- 普攻/重击/无条件等待：按轴上的时长计时（到点即推进）；
- 自定义轴条件等待：满足条件提前推进，到达等待上限则继续下一步；
- until 条件：识别到指定状态达成。

识别不可靠时（HUD 消失、置信度低）无法确认画面条件。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from wwguide.custom_axis import PassiveWait, PassiveWaitOutcome
from wwguide.engine.policy import InputPattern, policy_for
from wwguide.engine.timeline import (RELIABLE_CONFIDENCE,
                                     resolve_action_window, timeline_for)
from wwguide.planner.rotation import (ActionTimeline, PlanStep, StepKind,
                                      TeamPlan)
from wwguide.roster.loader import Roster
from wwguide.vision.state import GameState

# 技能图标名与 op 的对应
OP_TO_SKILL = {"skill": "resonance", "echo": "echo", "liberation": "liberation"}
# 按了技能键后图标一直还是亮的（被前摇/动画吞掉或带充能的技能）：不要死等十几秒
SKILL_READY_TIMEOUT = 1.8
# 用户提前切走/合轴时，偏差持续这么久就跟随实际在场角色重新对齐下一步
FOLLOW_DELAY = 0.25
# 切人前最后一段普攻的后摇可以交给切人后的动画继续演（合轴）：提前这么久放行切人
SWITCH_CANCEL_TAIL = 0.25
MAX_HUD_FREEZE = 7.0


class StepStatus(str, Enum):
    ACTIVE = "active"      # 正在做
    DONE = "done"          # 判定完成
    TIMEOUT = "timeout"    # 超时未检测到（提示玩家手动确认）


@dataclass(frozen=True)
class _StepRuntime:
    """进入步骤时一次性解析出的静态数据，避免逐帧重复查策略和名单。"""

    policy: Any
    pattern: Any
    next_step: PlanStep | None
    char: Any
    duration_override: float | None
    tail_cancel: bool
    next_is_fragile: bool
    timeline: ActionTimeline | None
    owner_slot: int


@dataclass
class StepProgress:
    """当前这一步的进度。"""

    index: int
    step: PlanStep
    started_at: float
    attempt_started_at: float = 0.0
    status: StepStatus = StepStatus.ACTIVE
    elapsed: float = 0.0
    hint: str = ""             # 第二行提示
    warn: str = ""             # 警告（例如识别不到）
    armed: bool = True         # 是否处于"等待检测"状态
    timeout: float = 0.0       # 0 表示不超时
    attempts: int = 0          # 同一提示步骤的输入重试代次


@dataclass
class CoachEngine:
    """按轴推进的教练。"""

    plan: TeamPlan
    roster: Roster
    index: int = 0
    started_at: float = field(default_factory=time.time)
    _progress: StepProgress | None = None
    _baseline: dict[str, bool] = field(default_factory=dict)
    _loops: int = 0
    follow_user: bool = True          # 提示模式下跟随用户提前切人/合轴
    _frozen_since: float | None = None
    _deviation_since: float | None = None
    _hidden_exhausted: bool = False
    _tail_cancel: bool = False
    _skill_used: set[tuple[str, str]] = field(default_factory=set)
    _runtime: _StepRuntime | None = None
    _passive_wait: PassiveWait | None = field(default=None, init=False)
    last_wait_outcome: PassiveWaitOutcome | None = field(default=None, init=False)
    finished: bool = field(default=False, init=False)

    def __post_init__(self) -> None:
        if not self.plan.steps:
            raise ValueError("轴为空")
        if not 0 <= self.plan.loop_from < len(self.plan.steps):
            raise ValueError("轴的循环起点超出范围")
        if self.plan.loop_count is not None and self.plan.loop_count < 1:
            raise ValueError("循环次数至少为 1")
        self._enter(self.index)

    # ---- 状态查询 ----

    @property
    def current(self) -> StepProgress:
        assert self._progress is not None
        return self._progress

    @property
    def loops(self) -> int:
        return self._loops

    def _following(self, index: int, count: int):
        if self.finished:
            return
        loops = self._loops
        for _ in range(count):
            index += 1
            if index == len(self.plan.steps):
                loops += 1
                if self.plan.loop_count is not None and loops >= self.plan.loop_count:
                    return
                index = self.plan.loop_from
            yield index, loops > self._loops

    def upcoming(self, count: int = 3) -> list[PlanStep]:
        """后面几步（用于预览）。"""
        return [self.plan.steps[i] for i, _ in self._following(self.index, count)]

    # ---- 推进 ----

    def _enter(self, index: int) -> None:
        self.index = index % len(self.plan.steps)
        step = self.plan.steps[self.index]
        started_at = time.time()
        self._progress = StepProgress(
            index=self.index, step=step, started_at=started_at,
            attempt_started_at=started_at)
        self._baseline = {}
        self._passive_wait = None
        self._frozen_since = None
        self._deviation_since = None
        self._hidden_exhausted = False
        policy = policy_for(step.char_id)
        pattern = policy.pattern_for(step)
        nxt = self._peek_next(self.index)
        char = self.roster.get(step.char_id) if step.char_id else None
        if self.plan.custom_axis:
            timeline = step.timeline if (step.timeline and
                step.timeline.confidence in RELIABLE_CONFIDENCE) else None
            tail_cancel = False
            if step.action:
                key = step.action.key
                hold = step.hold or key == "lmb_hold"
                pattern = InputPattern("hold" if hold else "tap",
                                       "lmb" if key == "lmb_hold" else key,
                                       step.action.duration if hold else 0.0)
        else:
            timeline = self._effective_timeline(step)
            tail_cancel = policy.can_cancel_tail(step, nxt)
        self._tail_cancel = tail_cancel
        self._runtime = _StepRuntime(
            policy=policy,
            pattern=pattern,
            next_step=nxt,
            char=char,
            duration_override=(None if self.plan.custom_axis else
                               policy.duration_override(step, nxt, char)),
            tail_cancel=tail_cancel,
            next_is_fragile=self._is_fragile_step(nxt),
            timeline=timeline,
            owner_slot=self._slot_of(step.char_id),
        )
        if step.kind is StepKind.ACTION and step.action:
            action = step.action
            if action.op in OP_TO_SKILL:
                self._progress.timeout = max(action.duration * 2,
                                             SKILL_READY_TIMEOUT)
                skill = OP_TO_SKILL[action.op]
                if (step.char_id or "", skill) in self._skill_used:
                    cooldown = self._skill_cooldown(step, skill)
                    input_window = max(action.duration, pattern.duration)
                    self._progress.timeout = max(
                        self._progress.timeout, cooldown + input_window)
            else:
                self._progress.timeout = max(action.duration * 3,
                                             action.duration + 2.0)
            if pattern.kind == "hold":
                self._progress.timeout = max(self._progress.timeout,
                                             pattern.duration)
            if timeline is not None:
                self._progress.timeout = max(
                    self._progress.timeout,
                    self._exit_time(action.duration))
            if action.note:
                self._progress.hint = action.note
        elif step.kind is StepKind.SWITCH:
            self._progress.timeout = 6.0
            self._progress.hint = f"按 {step.switch_key} 切人"
        else:
            self._progress.hint = step.note or step.display
            if self.plan.custom_axis and step.kind is StepKind.WAIT and step.wait_condition:
                self._passive_wait = PassiveWait(
                    step.wait_condition, self._runtime.owner_slot, started_at + step.duration)
                self._progress.timeout = step.duration
        self._progress.armed = True

    def _skill_cooldown(self, step: PlanStep, skill: str) -> float:
        char = self._runtime.char if self._runtime is not None else (
            self.roster.get(step.char_id) if step.char_id else None)
        if char is None:
            return 8.0
        item = char.skills.get(skill)
        if item is None or item.cd <= 0:
            return 8.0
        return item.cd

    def _mark_skill_used(self, step: PlanStep) -> None:
        if step.kind is not StepKind.ACTION or step.action is None:
            return
        skill = OP_TO_SKILL.get(step.action.op)
        if skill:
            self._skill_used.add((step.char_id or "", skill))

    @staticmethod
    def _effective_timeline(step: PlanStep) -> ActionTimeline | None:
        """取可用于自动推进的时间轴；低置信度一律视作未标定。"""
        timeline = step.timeline
        if timeline is None and step.char_id:
            timeline = timeline_for(step.char_id, step)
        if timeline is None or timeline.confidence not in RELIABLE_CONFIDENCE:
            return None
        return timeline

    def _exit_mode(self, step: PlanStep) -> str:
        """按紧接着的轴步骤选择安全退出语义。"""
        if self.plan.custom_axis:
            return {"swap": "switch", "none": "normal"}.get(step.cancel, "chain")
        runtime = self._runtime
        nxt = runtime.next_step if runtime is not None else None
        if nxt is None:
            if (len(self.plan.steps) == 1
                    and step.kind is StepKind.ACTION
                    and step.char_id):
                return "chain"
            return "normal"
        if nxt.kind is StepKind.SWITCH and nxt.char_id == step.char_id:
            return "switch"
        if nxt.kind is StepKind.ACTION and nxt.char_id == step.char_id:
            return "chain"
        return "normal"

    def _exit_time(self, action_duration: float, *,
                   mode: str | None = None) -> float:
        runtime = self._runtime
        if runtime is None or runtime.timeline is None:
            return max(0.05, action_duration)
        if mode is None:
            step = self.current.step
            mode = self._exit_mode(step)
        window = resolve_action_window(action_duration, runtime.timeline)
        return getattr(window, mode)

    def _allows_early_switch(self, elapsed: float) -> bool:
        runtime = self._runtime
        if runtime is None or runtime.timeline is None:
            return True
        step = self.current.step
        return elapsed >= self._exit_time(
            step.action.duration if step.action else 0.0,
            mode="switch",
        )

    def _allows_finish(self, elapsed: float,
                       action_duration: float) -> bool:
        runtime = self._runtime
        if runtime is None or runtime.timeline is None:
            return True
        return elapsed >= self._exit_time(action_duration)

    def next_step(self) -> None:
        """推进到下一步（循环播放）。"""
        if self.finished:
            return
        total = len(self.plan.steps)
        nxt = self.index + 1
        if nxt >= total:
            self._loops += 1
            if self.plan.loop_count is not None and self._loops >= self.plan.loop_count:
                self.finished = True
                self.current.status = StepStatus.DONE
                self.current.warn = ""
                self.current.hint = "练习完成，按 F6 重新开始"
                return
            nxt = self.plan.loop_from
        self._enter(nxt)

    def prev_step(self) -> None:
        """回退一步（手滑了点错时用）。"""
        if self.finished or (self.index == self.plan.loop_from and self._loops):
            self.finished = False
            self._loops -= 1
            self._enter(len(self.plan.steps) - 1)
        else:
            self._enter(max(0, self.index - 1))

    def restart(self) -> None:
        self.finished = False
        self._loops = 0
        self.last_wait_outcome = None
        self._skill_used.clear()
        self._enter(0)

    def skip(self) -> None:
        """玩家手动确认这一步做完了。"""
        if self.finished:
            return
        if self._progress:
            self._progress.status = StepStatus.DONE
            self._mark_skill_used(self._progress.step)
        self.next_step()

    def adjust_paused(self, seconds: float) -> None:
        """把外部暂停时长从步骤、输入窗口和冻结起点中统一扣除。"""
        if seconds <= 0 or self._progress is None:
            return
        self._progress.started_at += seconds
        self._progress.attempt_started_at += seconds
        if self._passive_wait is not None:
            self._passive_wait.deadline += seconds
            self._passive_wait.reset_streak()
        if self._frozen_since is not None:
            self._frozen_since += seconds

    # ---- 每帧更新 ----

    def update(self, state: GameState) -> StepProgress:
        """喂一帧状态，返回当前进度（可能已推进）。"""
        progress = self.current
        if self.finished:
            return progress
        now = time.time()

        if self._passive_wait is not None:
            progress.elapsed = now - progress.started_at
            outcome = self._passive_wait.poll(now, state)
            if outcome is not None:
                self.last_wait_outcome = outcome
                progress.status = StepStatus.DONE
                self.next_step()
                if outcome is PassiveWaitOutcome.TIMEOUT:
                    self.current.warn = "上一步条件等待超时，已继续"
            return self.current

        if not state.control_visible:
            # 过场动画只冻结有限时间；特殊界面识别失败不能永久锁死。
            if self._frozen_since is None and not self._hidden_exhausted:
                self._frozen_since = now
            if (not self._hidden_exhausted
                    and self._frozen_since is not None
                    and now - self._frozen_since < MAX_HUD_FREEZE):
                progress.warn = "技能动画中，等待画面恢复"
                return progress
            if not self._hidden_exhausted:
                if self._frozen_since is not None:
                    self.adjust_paused(
                        min(now - self._frozen_since, MAX_HUD_FREEZE))
                self._hidden_exhausted = True
                self._frozen_since = None
                progress.warn = "长时间未恢复完整画面，按超时兜底"
        else:
            if self._frozen_since is not None:
                self.adjust_paused(now - self._frozen_since)
                self._frozen_since = None
            self._hidden_exhausted = False
        progress.elapsed = now - progress.started_at
        action_elapsed = now - progress.attempt_started_at
        if (progress.warn
                and (progress.warn.startswith("技能动画")
                     or progress.warn.startswith("长时间未恢复"))):
            progress.warn = ""

        step = progress.step
        done = False

        if step.kind in (StepKind.WAIT, StepKind.NOTE):
            done = progress.elapsed >= max(0, step.duration)
        elif step.kind is StepKind.SWITCH:
            if state.current_index >= 0:
                target = self._index_of(step.to_char_id)
                done = target is not None and state.current_index == target
                if not done and progress.elapsed > progress.timeout:
                    progress.warn = "没检测到切人成功，再按一次或按跳过"
            else:
                progress.warn = "识别不到在场角色"

        elif step.kind is StepKind.ACTION and step.action:
            action = step.action
            skill_name = OP_TO_SKILL.get(action.op)
            runtime = self._runtime
            assert runtime is not None
            pattern = runtime.pattern

            if skill_name:
                if not state.hud_visible:
                    done = runtime.policy.confirm_without_hud(step, action_elapsed)
                    if self.plan.custom_axis and pattern.kind == "hold":
                        done = done and action_elapsed >= pattern.duration
                    if done:
                        progress.status = StepStatus.DONE
                        self._mark_skill_used(step)
                        self.next_step()
                        return self.current
                    if progress.timeout and progress.elapsed > progress.timeout:
                        progress.status = StepStatus.DONE
                        self.next_step()
                        self.current.warn = "上一步超时，已自动跳过"
                        return self.current
                    return progress
                initial_cooling = (
                    skill_name not in self._baseline
                    and state.skill_on_cooldown(skill_name)
                    and (step.char_id or "", skill_name) not in self._skill_used)
                if pattern.kind == "hold" and action.until:
                    done = self._detect_until(
                        state, action.until, progress,
                        action_elapsed=action_elapsed)
                    if done and not self._allows_finish(
                            action_elapsed, action.duration):
                        done = False
                else:
                    fired_key = f"{skill_name}:fired"
                    was_fired = bool(self._baseline.get(fired_key))
                    done = self._detect_skill_used(
                        state, skill_name, progress)
                    if not was_fired and self._baseline.get(fired_key):
                        action_elapsed = 0.0
                    if done and not self._allows_finish(
                            action_elapsed, action.duration):
                        done = False
                    if done and pattern.kind == "hold":
                        needed = max(pattern.duration, 0.05)
                        if (not initial_cooling
                                and action_elapsed < needed):
                            done = False
                    elif done and runtime.next_is_fragile:
                        done = action_elapsed >= self._exit_time(
                            action.duration)
            elif action.until:
                done = self._detect_until(state, action.until, progress)
                if done and not self._allows_finish(
                        progress.elapsed, action.duration):
                    done = False
            else:
                nxt = runtime.next_step
                needed = action.duration
                if runtime.timeline is None:
                    override = runtime.duration_override
                    if override is not None:
                        needed = max(0.05, override)
                    elif pattern.kind == "hold":
                        needed = max(pattern.duration, 0.05)
                    elif (not self.plan.custom_axis and action.op == "intro" and nxt is not None
                          and nxt.kind is StepKind.ACTION
                          and nxt.action is not None
                          and (nxt.action.op in OP_TO_SKILL
                               or nxt.action.key in ("e", "q", "r"))):
                        needed = min(needed, 0.45)
                    if runtime.tail_cancel:
                        needed = max(0.05, needed - SWITCH_CANCEL_TAIL)
                else:
                    needed = self._exit_time(action.duration)
                    if pattern.kind == "hold":
                        needed = max(needed, pattern.duration)
                if progress.elapsed >= needed:
                    done = True

            if (not done and action.op == "liberation"
                    and progress.elapsed > 0.35):
                # 滞空时解放按不出来：提示先左键下落攻击落地
                progress.hint = "按不出解放时先按左键下落攻击落地，再按 R"
            timeout = progress.timeout
            if runtime.timeline is not None:
                timeout = max(
                    timeout, self._exit_time(action.duration))
                progress.timeout = timeout
            if not done and timeout and progress.elapsed > timeout:
                progress.status = StepStatus.TIMEOUT
                if not progress.warn:
                    progress.warn = "没检测到完成，按跳过或检查键位"
                if step.kind is StepKind.ACTION and step.action:
                    progress.status = StepStatus.DONE
                    self.next_step()
                    self.current.warn = "上一步超时，已自动跳过"
                    return self.current

        if done:
            progress.status = StepStatus.DONE
            self._mark_skill_used(step)
            self.next_step()
            return self.current
        timing_elapsed = (
            action_elapsed
            if (step.kind is StepKind.ACTION and step.action
                and step.action.op in OP_TO_SKILL)
            else progress.elapsed
        )
        if self.plan.custom_axis:
            return progress
        if self._try_early_switch(state, progress, timing_elapsed):
            return self.current
        if self.follow_user and self._follow_user(state, now):
            return self.current
        return progress

    def _try_early_switch(self, state: GameState, progress: StepProgress,
                          action_elapsed: float) -> bool:
        """协奏满了：治疗/辅助等可按策略提前收手，直接跳到这个角色的切人步骤。"""
        step = progress.step
        if step.kind is not StepKind.ACTION or not step.char_id:
            return False
        runtime = self._runtime
        assert runtime is not None
        owner = runtime.owner_slot
        if owner < 0 or state.current_index != owner:
            return False
        char = runtime.char
        policy = runtime.policy
        nxt = runtime.next_step
        if not policy.can_early_switch(step, state, char, nxt):
            return False
        target = self._find_switch_index(step.char_id)
        if target is None:
            return False
        if not self._allows_early_switch(action_elapsed):
            return False
        index, wrapped = target
        if index == self.index:
            return False
        if wrapped:
            self._loops += 1
        self._enter(index)
        self.current.hint = "协奏已满，提前收手切人"
        return True

    def _find_switch_index(self, char_id: str):
        """从当前步骤往后找同一角色段落的切人步骤；跨过别的角色则说明不在本段。"""
        total = len(self.plan.steps)
        seen: set[int] = set()
        for nxt, wrapped_any in self._following(self.index, total):
            if nxt in seen or nxt == self.index:
                break
            seen.add(nxt)
            step = self.plan.steps[nxt]
            if step.kind is StepKind.SWITCH and step.char_id == char_id:
                return nxt, wrapped_any
            if step.char_id and step.char_id != char_id:
                return None
        return None

    # ---- 跟随用户实际操作（合轴/提前切人）----

    def _next_is_fragile(self, index: int) -> bool:
        """下一步是不是“只发一次、按早会丢”的动作（跳跃/闪避/长按/回路键）。

        下一步是连点/重发的普攻、技能、切人时，提前推进没问题（游戏会让新动作
        打断旧动作，或按键重发能等到窗口）；上面这几类在游戏里没有/几乎没有
        输入缓存，提前按就浪费掉了。
        """
        return self._is_fragile_step(self._peek_next(index))

    @staticmethod
    def _is_fragile_step(nxt: PlanStep | None) -> bool:
        if nxt is None or nxt.action is None or nxt.kind is not StepKind.ACTION:
            return False
        pattern = policy_for(nxt.char_id).pattern_for(nxt)
        if pattern.kind in ("tap", "taps", "hold"):
            return True
        return nxt.action.op == "forte" and pattern.kind == "stream" \
            and pattern.duration <= 0.5

    def _peek_next(self, index: int) -> PlanStep | None:
        return next((self.plan.steps[i] for i, _ in self._following(index, 1)
                     if i != index), None)

    def _can_cancel_tail(self, index: int, step: PlanStep) -> bool:
        """普攻后摇能否被下一步取消（由角色策略决定，默认切人/接技能可取消）。"""
        nxt = self._peek_next(index)
        return policy_for(step.char_id).can_cancel_tail(step, nxt)

    def _owner_slot(self, step: PlanStep) -> int:
        """这一步是给哪个头像位上的人做的；找不到返回 -1。"""
        if step.kind not in (StepKind.ACTION, StepKind.SWITCH):
            return -1
        return self._slot_of(step.char_id)

    def _slot_of(self, char_id: str | None) -> int:
        slot = self._index_of(char_id)
        return slot if slot is not None else -1

    def _follow_user(self, state: GameState, now: float) -> bool:
        runtime = self._runtime
        owner = runtime.owner_slot if runtime is not None else -1
        current = state.current_index
        if owner < 0 or current < 0 or current == owner:
            self._deviation_since = None
            return False
        if self._deviation_since is None:
            self._deviation_since = now
            return False
        if now - self._deviation_since < FOLLOW_DELAY:
            return False
        target = self._find_step_for_slot(current)
        if target is None:
            return False
        index, wrapped = target
        if index == self.index:
            return False
        if wrapped:
            self._loops += 1
        self._enter(index)
        self.current.hint = "已跟随你切到的角色"
        return True

    def _find_step_for_slot(self, slot: int):
        """从当前步骤往后找（含跨循环）属于该头像位角色的下一步。"""
        total = len(self.plan.steps)
        if total == 0:
            return None
        seen: set[int] = set()
        for nxt, wrapped_any in self._following(self.index, total):
            if nxt in seen or nxt == self.index:
                break
            seen.add(nxt)
            if self._owner_slot(self.plan.steps[nxt]) == slot:
                return nxt, wrapped_any
        return None

    def _index_of(self, char_id: str | None) -> int | None:
        if char_id is None:
            return None
        slot = self.plan.slot_of(char_id)
        return slot if slot >= 0 else None

    def _detect_skill_used(self, state: GameState, skill: str,
                           progress: StepProgress) -> bool:
        """技能是否已被按下：图标从可用变成冷却。"""
        ready = state.skill_ready(skill)
        cooling = state.skill_on_cooldown(skill)
        key = (progress.step.char_id or "", skill)
        already_used = key in self._skill_used
        if skill not in self._baseline:
            self._baseline[skill] = ready
            if not ready:
                if cooling:
                    confirmed_key = f"{skill}:confirmed"
                    if self._baseline.get(confirmed_key):
                        return True
                    if already_used:
                        progress.hint = progress.hint or "技能冷却中，等待恢复"
                        return False
                    self._skill_used.add(key)
                    self._baseline[confirmed_key] = True
                    self._baseline[f"{skill}:fired"] = True
                    progress.attempt_started_at = time.time()
                    return True
                progress.hint = progress.hint or "技能当前不可用"
                progress.timeout = min(progress.timeout, 1.2) if progress.timeout else 1.2
            return False
        if ready:
            if not self._baseline[skill]:
                self._baseline[skill] = True
                progress.attempts += 1
                progress.attempt_started_at = time.time()
                progress.hint = ""
            return False
        if self._baseline[skill] and cooling:
            fired_key = f"{skill}:fired"
            if not self._baseline.get(fired_key):
                self._baseline[fired_key] = True
                progress.attempt_started_at = time.time()
            self._skill_used.add(key)
            return True
        if cooling and not self._baseline[skill]:
            if self._baseline.get(f"{skill}:confirmed"):
                return True
            limit = progress.timeout if progress.timeout else 1.2
            if not already_used and progress.elapsed >= limit:
                progress.warn = "技能还在冷却，自动跳过"
                return False
            return False
        return False

    def _detect_until(self, state: GameState, until: str,
                      progress: StepProgress, *,
                      action_elapsed: float | None = None) -> bool:
        """按 until 条件判定。"""
        elapsed = (progress.elapsed if action_elapsed is None
                   else action_elapsed)
        runtime = self._runtime
        pattern = (runtime.pattern if runtime is not None
                   else policy_for(progress.step.char_id).pattern_for(
                       progress.step))
        is_hold = pattern.kind == "hold"
        if until == "con_full":
            if state.concerto_confidence >= 0.5:
                return state.concerto >= 0.98
            action = progress.step.action
            return bool(
                not is_hold and action
                and elapsed >= action.duration)
        if until == "skill_ready":
            return state.skill_ready("resonance")
        if until == "lib_ready":
            return state.skill_ready("liberation")
        if until == "echo_ready":
            return state.skill_ready("echo")
        if until in ("forte_full", "forte_empty"):
            action = progress.step.action
            usable = state.forte is not None and state.forte_confidence >= 0.6
            if usable:
                if until == "forte_empty":
                    if "forte" not in self._baseline:
                        self._baseline["forte"] = state.forte > 0.01
                        self._baseline["forte_zero"] = 0
                        self._baseline["forte_peak"] = state.forte
                    else:
                        self._baseline["forte_peak"] = max(
                            float(self._baseline.get("forte_peak", 0.0) or 0.0),
                            state.forte)
                    if self._baseline["forte"]:
                        peak = float(self._baseline.get("forte_peak", 0.0) or 0.0)
                        # 绝对阈值 0.01；读不到 0 的带噪比例条按相对峰值判定
                        empty = (state.forte <= 0.01
                                 or (peak >= 0.3 and state.forte <= peak * 0.1))
                        if empty:
                            # 连续两帧读到空才判定，防单帧抖动误松手
                            self._baseline["forte_zero"] = (
                                self._baseline.get("forte_zero", 0) + 1)
                            if self._baseline["forte_zero"] >= 2:
                                return True
                        else:
                            self._baseline["forte_zero"] = 0
                        # 读数可靠时一直等到真的读空：按估算时长硬停会把长按动作
                        # 截断（如珂莱塔的末路见行）；等太久由超时兜底自动跳过
                        return False
                else:
                    return state.forte >= 0.98
            return bool(
                not is_hold and action
                and elapsed >= action.duration)
        return False
