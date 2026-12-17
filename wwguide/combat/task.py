"""B 方向战斗任务：单前台执行角色脚本，切人后登记后台留场轨。"""

from __future__ import annotations

from dataclasses import dataclass

from wwguide.combat.core import (CombatMember, LingerTrack, SwitchPriority,
                                 SwitchSelector)
from wwguide.roster.loader import Roster
from wwguide.vision.state import GameState


SWITCH_TIMEOUT = 8.0
SKILL_RETRY_TIMEOUT = 2.0
LIBERATION_TIMEOUT = 7.0
DEFAULT_FREE_INTRO_WINDOW = 5.0


@dataclass
class SkillCastResult:
    clicked: bool
    duration: float
    animation_detected: bool = False
    animation_frames: int = 0
    confirmed: bool = False
    aborted: bool = False
    reason: str = ""


class CombatTask:
    """供角色脚本调用的轻量任务适配器。

    同一时刻只有一个前台角色执行 ``perform``。旧角色动作是否继续，由游戏
    按输入确认点继续执行；这里不并发发键，只记录它在后台的持续轨道。
    """

    def __init__(
        self,
        session,
        *,
        team_ids: list[str],
        slots: list[int],
        roster: Roster,
        team_generation: int | None = None,
    ) -> None:
        self.session = session
        self.team_ids = list(team_ids)
        self.slots = list(slots)
        self.roster = roster
        self.team_generation = (
            self._read_session_value("team_generation", 0)
            if team_generation is None else int(team_generation)
        )
        self.members: list[CombatMember] = []
        for position, char_id in enumerate(self.team_ids):
            char = roster.get(char_id)
            slot = self.slots[position] if position < len(self.slots) else position
            self.members.append(CombatMember(
                char_id=char_id,
                name=char.display if char else char_id,
                index=slot,
                role=char.role if char else "main_dps",
                buff_time=char.outro_buff_time if char else 0.0,
            ))
        self.tracks: list[LingerTrack] = []
        self.selector = SwitchSelector(
            self.members, self.tracks, self.session.now)
        self._active_script_id: str | None = None
        self._script = None
        self._handoff_pending: str | None = None
        self._current_unknown_since: float | None = None
        self._unknown_status_shown = False

    # ---- 基础查询 ----

    def _read_session_value(self, name: str, default=None):
        value = getattr(self.session, name, default)
        return value() if callable(value) else value

    def _session_running(self) -> bool:
        if hasattr(self.session, "running"):
            return bool(self._read_session_value("running", False))
        if hasattr(self.session, "_running"):
            return bool(self.session._running)
        return True

    def _session_revision(self, fallback: int = 0) -> int:
        value = self._read_session_value("revision", None)
        if value is not None:
            return int(value)
        view = self.session.latest()
        return int(view.revision) if view is not None else int(fallback)

    def _input_baseline(self, fallback: int) -> int:
        value = getattr(self.session, "last_input_revision", None)
        if value is not None:
            return int(value() if callable(value) else value)
        return self._session_revision(fallback)

    def _team_still_current(self) -> bool:
        if not self._session_running():
            return False
        current = self._read_session_value("team_generation", None)
        return current is None or int(current) == self.team_generation

    def _operation_valid(self) -> bool:
        return self._team_still_current()

    def _input_generation(self) -> int | None:
        value = getattr(self.session, "input_generation", None)
        if value is None:
            return None
        return int(value() if callable(value) else value)

    def _input_generation_valid(self, generation: int | None) -> bool:
        return (
            generation is None
            or self._input_generation() == generation
        )

    def _tap_bound(self, key: str, generation: int | None) -> bool:
        if generation is None:
            return bool(self.session.tap(key))
        return bool(self.session.tap(key, expected_generation=generation))

    def _abort_reason(self) -> str:
        if not self._session_running():
            return "stopped"
        if not self._team_still_current():
            return "team_changed"
        return ""

    def now(self) -> float:
        return self.session.now()

    def _wall_now(self) -> float:
        """动作端到端上限使用墙钟，不随自动暂停被冻结。"""
        getter = getattr(self.session, "wall_now", None)
        if callable(getter):
            return float(getter())
        return float(self.now())

    def _clear_transient_pause(self) -> None:
        clearer = getattr(self.session, "clear_transient_pause", None)
        if callable(clearer):
            try:
                clearer()
            except Exception:
                pass

    def member(self, char_id: str | None) -> CombatMember | None:
        return next((m for m in self.members if m.char_id == char_id), None)

    def current_member(self, view=None) -> CombatMember | None:
        latest = view or self.session.latest()
        if latest is None:
            return None
        slot = latest.state.current_index
        return next((m for m in self.members if m.index == slot), None)

    def state(self) -> GameState | None:
        view = self.session.latest()
        return None if view is None else view.state

    def _set_status(self, action: str, member: CombatMember | None = None,
                    note: str = "") -> None:
        now = self.now()
        self._prune_tracks(now)
        tracks = [
            (track.char_id, track.label, track.remaining(now),
             track.return_ends_state)
            for track in self.tracks if track.active(now)
        ]
        self.session.set_status(
            action=action,
            current_char=(member.name if member else ""),
            tracks=tracks,
            note=note,
        )

    def _notify_event(self, kind: str, **data) -> None:
        notifier = getattr(self.session, "_notify_event", None)
        if notifier is None:
            return
        try:
            notifier(kind, **data)
        except Exception:
            pass

    # ---- 后台轨 ----

    def _prune_tracks(self, now: float) -> None:
        self.tracks[:] = [track for track in self.tracks if track.active(now)]
        for member in self.members:
            if (member.recital_started_at >= 0
                    and not any(t.char_id == member.char_id
                                and t.active(now) for t in self.tracks)):
                member.recital_started_at = -1.0
                member.recital_return_block_until = -1.0
            if (member.must_return_until >= 0
                    and now >= member.must_return_until):
                member.clear_must_return()
            if (member.free_intro_until >= 0
                    and now >= member.free_intro_until):
                member.clear_free_intro()

    def schedule_force_return(
        self,
        char_id: str,
        *,
        duration: float,
        reason: str = "",
        delay: float = 0.0,
    ) -> bool:
        if not self._operation_valid():
            return False
        member = self.member(char_id)
        if member is None:
            return False
        now = self.now()
        if not member.schedule_must_return(
                now, duration=duration, reason=reason, delay=delay):
            return False
        self._notify_event(
            "force_return",
            char_id=char_id,
            delay_ms=max(0.0, float(delay)) * 1000.0,
            duration_ms=max(0.0, float(duration)) * 1000.0,
            reason=reason,
        )
        return True

    def clear_force_return(self, char_id: str) -> bool:
        member = self.member(char_id)
        if member is None:
            return False
        member.clear_must_return()
        return True

    def grant_free_intro(
        self,
        char_id: str,
        *,
        duration: float = DEFAULT_FREE_INTRO_WINDOW,
        source: str,
    ) -> bool:
        if not self._operation_valid():
            return False
        member = self.member(char_id)
        if member is None:
            return False
        now = self.now()
        if not member.grant_free_intro(
                now, duration=duration, source=source):
            return False
        self._notify_event(
            "free_intro",
            char_id=char_id,
            duration_ms=max(0.0, float(duration)) * 1000.0,
            source=source,
            granted=True,
        )
        return True

    def record_linger(
        self,
        char_id: str,
        *,
        label: str,
        mode: str,
        duration: float,
        return_block: float = 0.0,
        return_ends_state: bool = False,
        confidence: str = "medium",
        source: str = "",
        events: tuple[str, ...] = (),
    ) -> LingerTrack:
        now = self.now()
        self._prune_tracks(now)
        block = max(0.0, float(return_block))
        track = LingerTrack(
            char_id=char_id,
            label=label,
            mode=mode,
            started_at=now,
            ends_at=now + max(0.0, float(duration)),
            return_block_until=now + block,
            return_ends_state=return_ends_state,
            confidence=confidence,
            source=source,
            events=tuple(events),
        )
        self.tracks[:] = [
            item for item in self.tracks
            if not (item.char_id == char_id and item.label == label)
        ]
        self.tracks.append(track)
        if char_id == "ciaccona":
            member = self.member(char_id)
            if member is not None:
                member.recital_started_at = now
                member.recital_return_block_until = (
                    now + max(block, 8.0))
        self._set_status(f"留场：{label}", self.member(char_id))
        self._notify_event(
            "linger",
            char_id=char_id,
            label=label,
            mode=mode,
            duration_ms=max(0.0, float(duration)) * 1000.0,
            return_block_ms=block * 1000.0,
            return_ends_state=bool(return_ends_state),
            confidence=confidence,
        )
        return track

    # ---- 技能输入 ----

    def _matches_current(self, char_id: str, view=None) -> bool:
        member = self.current_member(view)
        return bool(member and member.char_id == char_id)

    def click_skill(
        self,
        char_id: str,
        skill: str,
        key: str,
        *,
        timeout: float = SKILL_RETRY_TIMEOUT,
    ) -> SkillCastResult:
        """点击并确认技能状态变化；只在当前角色仍是脚本所属角色时发送。"""
        deadline = self._wall_now() + max(0.0, float(timeout))
        input_generation = self._input_generation()
        first_click: float | None = None
        last_click: float | None = None
        sent_any = False
        confirmed = False
        aborted = False
        animation_detected = False
        reason = ""
        while True:
            if not self._operation_valid():
                aborted = sent_any
                reason = self._abort_reason()
                break
            if not self._input_generation_valid(input_generation):
                aborted = sent_any
                reason = "input_invalidated"
                break
            view = self.session.latest()
            now = self.now()
            wall_now = self._wall_now()
            if view is None:
                if wall_now >= deadline:
                    break
                self.session.sleep(0.02)
                continue
            state = view.state
            if state.input_visible:
                if (state.current_index >= 0
                        and not self._matches_current(char_id, view)):
                    aborted = sent_any
                    reason = "current_changed" if sent_any else "not_current"
                    break
                if state.skill_on_cooldown(skill):
                    if sent_any:
                        confirmed = True
                    else:
                        reason = "already_on_cooldown"
                    break
                if not state.skill_ready(skill):
                    if sent_any:
                        confirmed = True
                    else:
                        reason = "skill_not_ready"
                    break
                if last_click is None or now - last_click >= 0.1:
                    if self._tap_bound(key, input_generation):
                        sent_any = True
                        if first_click is None:
                            first_click = now
                        last_click = now
                    elif not self._operation_valid():
                        aborted = sent_any
                        reason = self._abort_reason()
                        break
                    elif not self._input_generation_valid(input_generation):
                        aborted = sent_any
                        reason = "input_invalidated"
                        break
            elif sent_any:
                if (state.current_index >= 0
                        and not self._matches_current(char_id, view)):
                    aborted = True
                    reason = "current_changed"
                    break
                animation_detected = True
                if wall_now >= deadline:
                    break
                self.session.wait_next(view.revision, 0.08)
                continue
            if wall_now >= deadline:
                break
            self.session.wait_next(view.revision, 0.08)
        duration = (
            0.0 if first_click is None
            else max(0.0, self.now() - first_click)
        )
        if sent_any and not confirmed and not aborted and not reason:
            reason = "not_confirmed_timeout"
        if not sent_any and not reason:
            reason = "timeout"
        result = SkillCastResult(
            clicked=sent_any,
            duration=duration,
            animation_detected=animation_detected,
            confirmed=confirmed,
            aborted=aborted,
            reason=reason,
        )
        if not result.confirmed or result.aborted:
            self._clear_transient_pause()
        self._notify_event(
            "cast",
            char_id=char_id,
            skill=skill,
            key=key,
            clicked=result.clicked,
            confirmed=result.confirmed,
            animation_detected=result.animation_detected,
            aborted=result.aborted,
            reason=result.reason,
            duration_ms=result.duration * 1000.0,
        )
        return result

    def single_tap_skill(
        self,
        char_id: str,
        skill: str,
        key: str,
        *,
        timeout: float = 2.0,
    ) -> SkillCastResult:
        """只发送一次技能，并在有界窗口内观察冷却或动画证据。

        适合按下后图标仍可能保持可用的形态转换技。``clicked`` 只表示输入已
        发送；``confirmed`` 只有看到技能退出可用状态或进入动画后才为真，
        超时时绝不补按成第二次。``animation_frames`` 记录连续不同帧中
        HUD 保持隐藏的最大帧数，单帧闪烁不会满足该计数。
        """
        deadline = self._wall_now() + max(0.0, float(timeout))
        input_generation = self._input_generation()
        view = None
        while True:
            if not self._operation_valid():
                reason = self._abort_reason()
                break
            if not self._input_generation_valid(input_generation):
                reason = "input_invalidated"
                break
            view = self.session.latest()
            if view is not None:
                break
            if self._wall_now() >= deadline:
                reason = "timeout"
                break
            self.session.sleep(0.02)
        else:
            reason = "timeout"

        if view is None:
            result = SkillCastResult(
                clicked=False,
                duration=0.0,
                confirmed=False,
                aborted=reason == "input_invalidated",
                reason=reason or "timeout",
            )
            self._notify_cast(char_id, skill, key, result)
            return result

        state = view.state
        if (not state.input_visible
                or (state.current_index >= 0
                    and not self._matches_current(char_id, view))):
            reason = (
                "control_not_visible"
                if not state.input_visible else "not_current")
            result = SkillCastResult(
                clicked=False,
                duration=0.0,
                confirmed=False,
                aborted=False,
                reason=reason,
            )
            self._notify_cast(char_id, skill, key, result)
            return result
        if state.skill_on_cooldown(skill):
            result = SkillCastResult(
                clicked=False,
                duration=0.0,
                confirmed=False,
                aborted=False,
                reason="already_on_cooldown",
            )
            self._notify_cast(char_id, skill, key, result)
            return result
        if not state.hud_visible or not state.skill_ready(skill):
            result = SkillCastResult(
                clicked=False,
                duration=0.0,
                confirmed=False,
                aborted=False,
                reason="skill_not_ready",
            )
            self._notify_cast(char_id, skill, key, result)
            return result

        started_at = self.now()
        sent = self._tap_bound(key, input_generation)
        if not sent:
            if not self._operation_valid():
                reason = self._abort_reason()
                aborted = False
            elif not self._input_generation_valid(input_generation):
                reason = "input_invalidated"
                aborted = False
            else:
                reason = "send_failed"
                aborted = False
            result = SkillCastResult(
                clicked=False,
                duration=0.0,
                confirmed=False,
                aborted=aborted,
                reason=reason,
            )
            self._notify_cast(char_id, skill, key, result)
            return result

        first_click = started_at
        send_baseline = self._input_baseline(view.revision)
        confirmed = False
        animation_detected = False
        animation_frames = 0
        consecutive_animation_frames = 0
        last_animation_revision = -1
        aborted = False
        reason = ""
        while True:
            if not self._operation_valid():
                aborted = True
                reason = self._abort_reason()
                break
            if not self._input_generation_valid(input_generation):
                aborted = True
                reason = "input_invalidated"
                break
            view = self.session.latest()
            now = self.now()
            wall_now = self._wall_now()
            if view is not None and view.revision > send_baseline:
                state = view.state
                if (state.current_index >= 0
                        and not self._matches_current(char_id, view)):
                    aborted = True
                    reason = "current_changed"
                    break
                if not state.hud_visible:
                    animation_detected = True
                    if view.revision != last_animation_revision:
                        consecutive_animation_frames += 1
                        animation_frames = max(
                            animation_frames,
                            consecutive_animation_frames,
                        )
                        last_animation_revision = view.revision
                elif (state.input_visible
                      and (state.skill_on_cooldown(skill)
                        or (state.hud_visible
                            and not state.skill_ready(skill)))):
                    confirmed = True
                    break
                elif state.hud_visible:
                    consecutive_animation_frames = 0
                    last_animation_revision = -1
            if wall_now >= deadline:
                reason = "not_confirmed_timeout"
                break
            remaining = max(0.0, deadline - wall_now)
            after_revision = view.revision if view is not None else send_baseline
            self.session.wait_next(
                after_revision, min(0.08, remaining))

        result = SkillCastResult(
            clicked=True,
            duration=max(0.0, self.now() - first_click),
            animation_detected=animation_detected,
            animation_frames=animation_frames,
            confirmed=confirmed,
            aborted=aborted,
            reason=(
                reason
                or ("confirmed" if confirmed else "single_tap_unconfirmed")
            ),
        )
        if not result.confirmed or result.aborted:
            self._clear_transient_pause()
        self._notify_cast(char_id, skill, key, result)
        return result

    def _notify_cast(
        self,
        char_id: str,
        skill: str,
        key: str,
        result: SkillCastResult,
    ) -> None:
        self._notify_event(
            "cast",
            char_id=char_id,
            skill=skill,
            key=key,
            clicked=result.clicked,
            confirmed=result.confirmed,
            animation_detected=result.animation_detected,
            animation_frames=result.animation_frames,
            aborted=result.aborted,
            reason=result.reason,
            duration_ms=result.duration * 1000.0,
        )

    def click_echo(self, char_id: str, *, timeout: float = 1.0) -> bool:
        state = self.state()
        if (state is None or not state.hud_visible
                or not state.skill_ready("echo")):
            return False
        return self.click_skill(
            char_id, "echo", "q", timeout=timeout).confirmed

    def click_liberation(
        self,
        char_id: str,
        *,
        single_tap: bool = False,
        wait_recovery: bool = True,
        timeout: float = LIBERATION_TIMEOUT,
        confirm_timeout: float | None = None,
    ) -> SkillCastResult:
        """释放解放并等待动画恢复。

        普通角色在图标进入冷却前每 0.1s 补按；夏空/莉莉等会因再次按 R
        改变状态的技能传 ``single_tap=True``，按下一次后绝不重发。
        """
        deadline = self._wall_now() + max(0.0, float(timeout))
        input_generation = self._input_generation()
        first_click: float | None = None
        first_wall: float | None = None
        last_click: float | None = None
        sent_any = False
        send_baseline: int | None = None
        confirmed = False
        aborted = False
        animation_detected = False
        awaiting_recovery = False
        reason = ""
        while True:
            if not self._operation_valid():
                aborted = sent_any
                reason = self._abort_reason()
                break
            if not self._input_generation_valid(input_generation):
                aborted = sent_any
                reason = "input_invalidated"
                break
            view = self.session.latest()
            now = self.now()
            wall_now = self._wall_now()
            if view is None:
                if wall_now >= deadline:
                    break
                self.session.sleep(0.02)
                continue
            state = view.state
            if (sent_any and send_baseline is not None
                    and view.revision <= send_baseline):
                if (single_tap and confirm_timeout is not None
                        and first_wall is not None
                        and wall_now - first_wall >= confirm_timeout
                        and state.input_visible and state.hud_visible
                        and state.skill_ready("liberation")):
                    reason = "single_tap_unconfirmed"
                    break
                if wall_now >= deadline:
                    break
                self.session.wait_next(view.revision, 0.1)
                continue
            if not sent_any:
                if state.input_visible and state.hud_visible:
                    if state.skill_on_cooldown("liberation"):
                        reason = "already_on_cooldown"
                        break
                    if not state.skill_ready("liberation"):
                        reason = "skill_not_ready"
                        break
                    if last_click is None or now - last_click >= 0.1:
                        if self._tap_bound("r", input_generation):
                            sent_any = True
                            first_click = now
                            first_wall = wall_now
                            last_click = now
                            send_baseline = self._input_baseline(view.revision)
                            self._set_status("R 解放", self.member(char_id))
                        elif not self._operation_valid():
                            reason = self._abort_reason()
                            break
                        elif not self._input_generation_valid(input_generation):
                            reason = "input_invalidated"
                            break
                elif not state.input_visible and wall_now >= deadline:
                    reason = "control_not_visible"
                    break
            else:
                if state.input_visible:
                    if (state.current_index >= 0
                            and not self._matches_current(char_id, view)):
                        aborted = True
                        reason = "current_changed"
                        break
                    if awaiting_recovery:
                        if not confirmed:
                            if not state.hud_visible:
                                confirmed = True
                            elif (state.skill_on_cooldown("liberation")
                                  or not state.skill_ready("liberation")):
                                confirmed = True
                        break
                    if state.hud_visible:
                        if (state.skill_on_cooldown("liberation")
                                or not state.skill_ready("liberation")):
                            confirmed = True
                            break
                        if (not single_tap
                                and (last_click is None
                                     or now - last_click >= 0.1)):
                            if self._tap_bound("r", input_generation):
                                last_click = now
                                send_baseline = self._input_baseline(
                                    view.revision)
                            elif not self._operation_valid():
                                aborted = True
                                reason = self._abort_reason()
                                break
                            elif not self._input_generation_valid(
                                    input_generation):
                                aborted = True
                                reason = "input_invalidated"
                                break
                    else:
                        # 角色专属界面（如夏空演绎头像栏）：已经可确认释放并交棒。
                        confirmed = True
                        break
                else:
                    animation_detected = True
                    awaiting_recovery = True
                    if not wait_recovery:
                        reason = "animation_unconfirmed"
                        break
            if (sent_any and single_tap and confirm_timeout is not None
                    and first_wall is not None
                    and wall_now - first_wall >= confirm_timeout
                    and state.input_visible and state.hud_visible
                    and state.skill_ready("liberation")):
                # 单发技能被受击/硬直吞掉时，技能图标会恢复可用且不会再补按。
                # 与其空等 7 秒，不如尽早明确失败并让脚本安全交棒。
                reason = "single_tap_unconfirmed"
                break
            if wall_now >= deadline:
                break
            self.session.wait_next(view.revision, 0.1)
        duration = (
            0.0 if first_click is None
            else max(0.0, self.now() - first_click)
        )
        if sent_any and not confirmed and not aborted and not reason:
            reason = "not_confirmed_timeout"
        if not sent_any and not reason:
            reason = "timeout"
        result = SkillCastResult(
            clicked=sent_any,
            duration=duration,
            animation_detected=animation_detected,
            confirmed=confirmed,
            aborted=aborted,
            reason=reason,
        )
        if not result.confirmed or result.aborted:
            self._clear_transient_pause()
        self._notify_event(
            "cast",
            char_id=char_id,
            skill="liberation",
            key="r",
            clicked=result.clicked,
            confirmed=result.confirmed,
            animation_detected=result.animation_detected,
            aborted=result.aborted,
            reason=result.reason,
            duration_ms=result.duration * 1000.0,
        )
        return result

    # ---- 动态切人 ----

    def _align_external_switch(
        self, previous: CombatMember, observed: CombatMember,
    ) -> None:
        if previous is observed:
            return
        self.selector.switch_out(
            previous, observed, now=self.now(), has_intro=False)

    def switch_next(
        self,
        current_id: str | None = None,
        *,
        free_intro: bool = False,
    ) -> bool:
        if not self._operation_valid():
            return False
        current = self.member(current_id)
        if current is None:
            return False
        self._prune_tracks(self.now())
        view = self.session.latest()
        if view is not None and view.state.input_visible:
            observed = self.current_member(view)
            if (observed is not None and observed is not current
                    and view.state.current_index >= 0):
                self._align_external_switch(current, observed)
                self._set_status(
                    "前台角色已变化", observed, note="external_switch")
                return False
        now = self.now()
        free_intro_requested = bool(
            free_intro or current.free_intro_active(now))
        if free_intro and not current.free_intro_active(now):
            current.grant_free_intro(
                now,
                duration=DEFAULT_FREE_INTRO_WINDOW,
                source="script",
            )
            free_intro_requested = True
        con = 0.0
        if (not free_intro_requested
                and view is not None
                and view.state.current_index == current.index
                and view.state.concerto_confidence >= 0.5):
            con = view.state.concerto
            if 0.8 < con < 0.98:
                self.session.sleep(0.05)
                if not self._operation_valid():
                    return False
                view = self.session.latest()
                if (view is not None
                        and view.state.current_index == current.index
                        and view.state.concerto_confidence >= 0.5):
                    con = view.state.concerto
        has_intro = free_intro_requested or con >= 0.98
        intro_source = (
            "free_intro" if free_intro_requested
            else "concerto" if has_intro
            else ""
        )
        decision = self.selector.choose(
            current, has_intro=has_intro)
        target = self.member(decision.target_id)
        if target is None or target is current:
            if decision.reason == "only_member":
                self._handoff_pending = None
            self._set_status(
                "等待可切人目标", current,
                note=decision.reason)
            self._clear_transient_pause()
            self.session.sleep(0.1)
            return False

        self._set_status(
            f"切到 {target.name}", current,
            note=decision.reason)
        switch_started = self.now()
        key = str(target.index + 1)
        deadline = self._wall_now() + SWITCH_TIMEOUT
        initial_revision = (
            view.revision if view is not None
            else self._session_revision()
        )
        sent_any = False
        send_baseline: int | None = None
        last_send: float | None = None
        switched = False
        aborted = False
        reason = ""
        while self._operation_valid():
            view = self.session.latest()
            now = self.now()
            wall_now = self._wall_now()
            if view is None:
                if wall_now >= deadline:
                    break
                self.session.sleep(0.05)
                continue
            state = view.state
            if not sent_any:
                if (view.revision > initial_revision
                        and state.input_visible
                        and state.current_index >= 0):
                    if state.current_index == target.index:
                        self._align_external_switch(current, target)
                        aborted = True
                        reason = "already_switched_externally"
                        break
                    if state.current_index != current.index:
                        observed = self.current_member(view)
                        if observed is not None:
                            self._align_external_switch(current, observed)
                        aborted = True
                        reason = "external_switch"
                        break
            elif (send_baseline is not None
                    and view.revision > send_baseline
                    and state.input_visible):
                if state.current_index == target.index:
                    switched = True
                    break
                if (state.current_index >= 0
                        and state.current_index != current.index):
                    observed = self.current_member(view)
                    if observed is not None and observed is not target:
                        self._align_external_switch(current, observed)
                        aborted = True
                        reason = "external_switch"
                        break
            if (intro_source == "free_intro"
                    and not current.free_intro_active(now)):
                aborted = sent_any
                reason = "free_intro_expired"
                break
            if (state.input_visible
                    and (last_send is None or now - last_send >= 0.1)):
                if self.session.tap(key):
                    sent_any = True
                    send_baseline = self._input_baseline(view.revision)
                    last_send = now
                elif not self._operation_valid():
                    aborted = True
                    reason = self._abort_reason()
                    break
            if wall_now >= deadline:
                break
            self.session.wait_next(view.revision, 0.08)

        if not switched:
            if not self._operation_valid():
                aborted = True
                reason = self._abort_reason()
            if aborted:
                note = reason or "aborted"
                observed = self.current_member()
                self._set_status("切人中止", observed or current, note=note)
            else:
                self._set_status(
                    "切人未确认", current,
                    note=reason or "timeout")
            self._notify_event(
                "switch",
                from_id=current.char_id,
                to_id=target.char_id,
                confirmed=False,
                aborted=aborted,
                decision=decision.reason,
                reason=reason or "timeout",
                duration_ms=max(0.0, self.now() - switch_started) * 1000.0,
            )
            self._clear_transient_pause()
            return False

        switch_at = self.now()
        self.selector.record_switch(current, target, has_intro=has_intro)
        self.selector.switch_out(
            current, target, now=switch_at, has_intro=has_intro,
            intro_source=intro_source)
        self._handoff_pending = None
        self._set_status(
            f"入场：{target.name}", target,
            note=(
                "同奏入场" if intro_source == "free_intro"
                else "变奏入场" if intro_source == "concerto"
                else decision.reason
            ))
        self._notify_event(
            "switch",
            from_id=current.char_id,
            to_id=target.char_id,
            confirmed=True,
            aborted=False,
            decision=decision.reason,
            intro_source=intro_source,
            reason="",
            duration_ms=max(0.0, switch_at - switch_started) * 1000.0,
        )
        return True

    # ---- 主循环 ----

    def _script_for(self, member: CombatMember):
        from wwguide.combat.scripts import script_for

        return script_for(self, member)

    def tick(self) -> None:
        """等待稳定的前台角色，执行其 ``perform``，结束后动态切人。"""
        if not self._operation_valid():
            return
        while self._operation_valid():
            if not bool(self._read_session_value("active", True)):
                wait_active = getattr(self.session, "wait_active", None)
                if callable(wait_active):
                    if not wait_active():
                        return
                    continue
                if not self.session.sleep(0.05):
                    return
                continue
            view = self.session.latest()
            if view is not None:
                view_generation = getattr(view, "team_generation", None)
                if (view_generation is not None
                        and int(view_generation) != self.team_generation):
                    if not self.session.sleep(0.05):
                        return
                    continue
                if view.state.input_visible:
                    current = self.current_member(view)
                    if current is not None:
                        self._current_unknown_since = None
                        self._unknown_status_shown = False
                        previous = next((
                            member for member in self.members
                            if member.is_current and member is not current
                        ), None)
                        if previous is not None:
                            self._align_external_switch(previous, current)
                        elif not any(
                                member.is_current for member in self.members):
                            current.is_current = True
                        if self._handoff_pending is not None:
                            if self._handoff_pending != current.char_id:
                                self._handoff_pending = None
                            else:
                                if not self.switch_next(current.char_id):
                                    return
                                if self._handoff_pending is None:
                                    return
                        if self._active_script_id != current.char_id:
                            script = self._script_for(current)
                            for member in self.members:
                                member.is_current = member is current
                            self._script = script
                            self._active_script_id = current.char_id
                        script = self._script
                        perform_started = self.now()
                        perform_ok = False
                        perform_error = ""
                        perform_attempted = False
                        executed_id = current.char_id
                        try:
                            if script is None:
                                return
                            perform_attempted = True
                            script.perform()
                            perform_ok = True
                        except Exception as exc:
                            perform_error = type(exc).__name__
                            raise
                        finally:
                            if perform_attempted:
                                self._notify_event(
                                    "perform",
                                    char_id=executed_id,
                                    ok=perform_ok,
                                    error=perform_error,
                                    duration_ms=max(
                                        0.0,
                                        self.now() - perform_started,
                                    ) * 1000.0,
                                )
                            self._active_script_id = None
                            self._script = None
                        observed = self.current_member()
                        if (len(self.members) > 1
                                and observed is not None
                                and observed.char_id == executed_id
                                and self._operation_valid()):
                            self._handoff_pending = executed_id
                        return
                else:
                    now = self.now()
                    if self._current_unknown_since is None:
                        self._current_unknown_since = now
                    unknown_for = now - self._current_unknown_since
                    if unknown_for >= 0.8 and not self._unknown_status_shown:
                        visible = bool(
                            view.state.hud_visible
                            or view.state.party_visible)
                        reason = (
                            "current_unknown" if visible else "hud_hidden")
                        action = (
                            "等待识别前台角色"
                            if visible else "等待战斗画面")
                        self._set_status(action, note=reason)
                        self._clear_transient_pause()
                        self._notify_event(
                            "watchdog",
                            reason=reason,
                            current_index=view.state.current_index,
                            hud_visible=view.state.hud_visible,
                            party_visible=view.state.party_visible,
                            seconds=unknown_for,
                        )
                        self._unknown_status_shown = True
            if view is None:
                self.session.sleep(0.05)
            else:
                self.session.wait_next(view.revision, 0.1)
