"""战斗任务层回归：技能确认、解放恢复、切人新帧确认与留场轨。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from wwguide.combat.task import CombatTask
from wwguide.roster.loader import Character, Roster, Skill
from wwguide.vision.state import GameState, SkillState


def _character(char_id: str, role: str, buff_time: float = 0.0) -> Character:
    return Character(
        id=char_id,
        name_cn=char_id,
        name_en=char_id,
        element="wind",
        role=role,
        confidence="high",
        sources=["test"],
        skills={
            "resonance": Skill(name="E", cd=8.0),
            "echo": Skill(name="Q", cd=20.0),
            "liberation": Skill(name="R", cd=25.0, animation=1.0),
            "outro": Skill(name="延奏", buff_time=buff_time),
        },
        rotation=[],
        field_time=0.0,
        concerto_per_rotation=100.0,
    )


def _roster() -> Roster:
    return Roster(chars={
        "alpha": _character("alpha", "main_dps"),
        "beta": _character("beta", "sub_dps", buff_time=20.0),
        "gamma": _character("gamma", "healer"),
        "ciaccona": _character("ciaccona", "sub_dps"),
        "lily": _character("lily", "healer"),
    })


def _state(
    *,
    ready: tuple[str, ...] = (),
    cooldown: tuple[str, ...] = (),
    current_index: int = 0,
    hud_visible: bool = True,
    party_visible: bool | None = None,
    concerto: float = 0.0,
    concerto_confidence: float = 0.0,
) -> GameState:
    ready_set = set(ready)
    cooldown_set = set(cooldown)
    skills = {
        name: SkillState(
            ready=name in ready_set,
            on_cooldown=name in cooldown_set,
            confidence=1.0,
        )
        for name in ("resonance", "echo", "liberation")
    }
    return GameState(
        hud_visible=hud_visible,
        party_visible=(hud_visible if party_visible is None else party_visible),
        current_index=current_index,
        concerto=concerto,
        concerto_confidence=concerto_confidence,
        skills=skills,
    )


class FakeSession:
    def __init__(self, state: GameState | None, *, clock: float = 100.0) -> None:
        self._clock = float(clock)
        self.running = True
        self.active = True
        self.team_generation = 0
        self.input_generation = 0
        self._revision = 0
        self._last_input_revision = 0
        self._frame = None
        self.pending: list[GameState] = []
        self.statuses: list[dict] = []
        self.events: list[tuple[str, dict]] = []
        self.tap_calls: list[str] = []
        self.hold_calls: list[tuple[str, float]] = []
        self.on_tap = None
        self.on_wait = None
        if state is not None:
            self.push(state)

    @property
    def last_input_revision(self) -> int:
        return self._last_input_revision

    def now(self) -> float:
        return self._clock

    def advance(self, seconds: float) -> None:
        self._clock += max(0.0, float(seconds))

    def revision(self) -> int:
        return self._revision

    def latest(self):
        return self._frame

    def push(self, state: GameState):
        self._revision += 1
        self._frame = SimpleNamespace(
            state=state,
            revision=self._revision,
            at=self._clock,
            team_generation=self.team_generation,
        )
        return self._frame

    def set_status(self, **kwargs) -> None:
        self.statuses.append(kwargs)

    def _notify_event(self, kind: str, **data) -> None:
        self.events.append((kind, dict(data)))

    def sleep(self, seconds: float) -> bool:
        if not self.running:
            return False
        if not self.active:
            return False
        self.advance(seconds)
        return True

    def wait_next(
        self,
        after_revision: int,
        timeout: float = 0.5,
        *,
        require_control: bool = False,
    ):
        if self.on_wait is not None:
            self.on_wait()
        if not self.running:
            return None
        if self.pending:
            return self.push(self.pending.pop(0))
        self.advance(timeout)
        return None

    def tap(
        self,
        key: str,
        hold: float = 0.02,
        *,
        require_control: bool = True,
        expected_generation: int | None = None,
    ) -> bool:
        if (expected_generation is not None
                and expected_generation != self.input_generation):
            return False
        self.tap_calls.append(key)
        if not self.running or not self.active:
            return False
        if self.on_tap is not None:
            outcome = self.on_tap(key)
            if outcome is False:
                return False
        self._last_input_revision = self._revision
        self.advance(hold)
        return True

    def hold(
        self,
        key: str,
        duration: float,
        *,
        until=None,
        require_control: bool = True,
    ) -> bool:
        self.hold_calls.append((key, float(duration)))
        self.advance(duration)
        return True


def _task(session: FakeSession, team: tuple[str, ...] = ("alpha", "beta", "gamma")):
    return CombatTask(
        session,
        team_ids=list(team),
        slots=list(range(len(team))),
        roster=_roster(),
        team_generation=session.team_generation,
    )


def test_click_skill_confirms_cooldown_after_successful_send():
    session = FakeSession(_state(ready=("resonance",)))
    session.pending.append(_state(cooldown=("resonance",)))
    task = _task(session)

    result = task.click_skill(
        "alpha", "resonance", "e", timeout=1.0)

    assert session.tap_calls == ["e"]
    assert result.clicked is True
    assert result.confirmed is True
    assert result.aborted is False
    assert result.animation_detected is False
    assert result.duration == pytest.approx(0.02)


def test_click_skill_does_not_claim_already_cooling_or_wrong_character():
    cooling = FakeSession(_state(cooldown=("resonance",), current_index=0))
    result = _task(cooling).click_skill("alpha", "resonance", "e", timeout=1.0)
    assert result.clicked is False
    assert result.confirmed is False
    assert result.reason == "already_on_cooldown"
    assert cooling.tap_calls == []

    wrong = FakeSession(_state(ready=("resonance",), current_index=1))
    result = _task(wrong).click_skill("alpha", "resonance", "e", timeout=1.0)
    assert result.clicked is False
    assert result.aborted is False
    assert result.reason == "not_current"
    assert wrong.tap_calls == []


def test_click_skill_without_visual_confirmation_is_bounded():
    session = FakeSession(_state(ready=("resonance",)))
    task = _task(session)

    result = task.click_skill(
        "alpha", "resonance", "e", timeout=0.3)

    assert result.clicked is True
    assert result.confirmed is False
    assert result.reason == "not_confirmed_timeout"
    assert session.tap_calls
    assert session.now() - 100.0 >= 0.3


def test_click_skill_aborts_when_team_changes_after_send():
    session = FakeSession(_state(ready=("resonance",)))
    task = _task(session)

    def change_team(_key):
        session.team_generation += 1
        return True

    session.on_tap = change_team

    result = task.click_skill("alpha", "resonance", "e", timeout=1.0)

    assert result.clicked is True
    assert result.aborted is True
    assert result.reason == "team_changed"
    assert session.tap_calls == ["e"]


def test_click_skill_hidden_ui_alone_is_not_confirmation():
    session = FakeSession(_state(ready=("resonance",)))
    session.pending.append(_state(
        hud_visible=False, party_visible=False, current_index=-1))
    task = _task(session)

    result = task.click_skill(
        "alpha", "resonance", "e", timeout=0.3)

    assert result.clicked is True
    assert result.confirmed is False
    assert result.animation_detected is True
    assert result.reason == "not_confirmed_timeout"
    assert session.tap_calls == ["e"]


def test_click_skill_aborts_when_hidden_frame_shows_external_switch():
    session = FakeSession(_state(ready=("resonance",)))
    session.pending.append(_state(
        hud_visible=False, party_visible=False, current_index=1))
    task = _task(session)

    result = task.click_skill(
        "alpha", "resonance", "e", timeout=1.0)

    assert result.clicked is True
    assert result.confirmed is False
    assert result.aborted is True
    assert result.reason == "current_changed"


def test_single_tap_skill_confirms_without_retrying():
    session = FakeSession(_state(ready=("resonance",)))
    session.pending.append(_state(cooldown=("resonance",)))
    task = _task(session)

    result = task.single_tap_skill(
        "alpha", "resonance", "e", timeout=1.0)

    assert session.tap_calls == ["e"]
    assert result.clicked is True
    assert result.confirmed is True
    assert result.reason == "confirmed"
    assert result.duration == pytest.approx(0.02)


def test_single_tap_skill_reports_unconfirmed_timeout_as_sent_once():
    session = FakeSession(_state(ready=("resonance",)))
    task = _task(session)

    result = task.single_tap_skill(
        "alpha", "resonance", "e", timeout=0.3)

    assert session.tap_calls == ["e"]
    assert result.clicked is True
    assert result.confirmed is False
    assert result.reason == "not_confirmed_timeout"
    assert session.now() - 100.0 == pytest.approx(0.3)


def test_single_tap_skill_does_not_send_to_wrong_character():
    session = FakeSession(_state(
        ready=("resonance",), current_index=1))
    task = _task(session)

    result = task.single_tap_skill(
        "alpha", "resonance", "e", timeout=1.0)

    assert session.tap_calls == []
    assert result.clicked is False
    assert result.confirmed is False
    assert result.reason == "not_current"


def test_single_tap_skill_aborts_after_input_generation_changes():
    session = FakeSession(_state(ready=("resonance",)))
    task = _task(session)

    def invalidate_on_tap(_key):
        session.input_generation += 1
        return True

    session.on_tap = invalidate_on_tap

    result = task.single_tap_skill(
        "alpha", "resonance", "e", timeout=1.0)

    assert session.tap_calls == ["e"]
    assert result.clicked is True
    assert result.aborted is True
    assert result.confirmed is False
    assert result.reason == "input_invalidated"


def test_single_tap_skill_rejects_external_switch_animation_as_confirmation():
    session = FakeSession(_state(ready=("resonance",)))
    session.pending.append(_state(
        hud_visible=False, party_visible=False, current_index=1))
    task = _task(session)

    result = task.single_tap_skill(
        "alpha", "resonance", "e", timeout=1.0)

    assert session.tap_calls == ["e"]
    assert result.clicked is True
    assert result.confirmed is False
    assert result.aborted is True
    assert result.reason == "current_changed"


def test_single_tap_skill_records_party_visible_hidden_hud_animation():
    session = FakeSession(_state(ready=("resonance",)))
    session.pending.append(_state(
        hud_visible=False, party_visible=True, current_index=0))
    task = _task(session)

    result = task.single_tap_skill(
        "alpha", "resonance", "e", timeout=0.3)

    assert session.tap_calls == ["e"]
    assert result.clicked is True
    assert result.confirmed is False
    assert result.animation_detected is True
    assert result.animation_frames == 1
    assert result.aborted is False


def test_single_tap_skill_counts_distinct_animation_frames():
    session = FakeSession(_state(ready=("resonance",)))
    session.pending.extend([
        _state(hud_visible=False, party_visible=True, current_index=0),
        _state(hud_visible=False, party_visible=True, current_index=0),
    ])
    task = _task(session)

    result = task.single_tap_skill(
        "alpha", "resonance", "e", timeout=0.3)

    assert result.animation_detected is True
    assert result.animation_frames == 2


def test_single_tap_skill_does_not_join_separate_hud_flickers():
    session = FakeSession(_state(ready=("resonance",)))
    session.pending.extend([
        _state(hud_visible=False, party_visible=True, current_index=0),
        _state(ready=("resonance",)),
        _state(hud_visible=False, party_visible=True, current_index=0),
    ])
    task = _task(session)

    result = task.single_tap_skill(
        "alpha", "resonance", "e", timeout=0.3)

    assert result.animation_detected is True
    assert result.animation_frames == 1


def test_click_liberation_single_tap_confirms_special_control_interface():
    session = FakeSession(_state(ready=("liberation",)))
    session.pending.append(_state(
        hud_visible=False,
        party_visible=True,
        current_index=0,
    ))
    task = _task(session)

    result = task.click_liberation(
        "alpha", single_tap=True, wait_recovery=True, timeout=1.0)

    assert session.tap_calls == ["r"]
    assert result.clicked is True
    assert result.confirmed is True
    assert result.animation_detected is False
    assert result.aborted is False


def test_click_liberation_waits_for_hidden_animation_and_recovery():
    session = FakeSession(_state(ready=("liberation",)))
    session.pending.extend([
        _state(hud_visible=False, party_visible=False, current_index=-1),
        _state(cooldown=("liberation",), current_index=0),
    ])
    task = _task(session)

    result = task.click_liberation(
        "alpha", single_tap=True, wait_recovery=True, timeout=1.0)

    assert session.tap_calls == ["r"]
    assert result.clicked is True
    assert result.confirmed is True
    assert result.animation_detected is True
    assert result.aborted is False


def test_click_liberation_rejects_recovery_frame_from_other_character():
    session = FakeSession(_state(ready=("liberation",)))
    session.pending.extend([
        _state(hud_visible=False, party_visible=False, current_index=-1),
        _state(cooldown=("liberation",), current_index=1),
    ])
    task = _task(session)

    result = task.click_liberation(
        "alpha", single_tap=True, wait_recovery=True, timeout=1.0)

    assert result.clicked is True
    assert result.confirmed is False
    assert result.animation_detected is True
    assert result.aborted is True
    assert result.reason == "current_changed"


def test_click_liberation_no_recovery_returns_after_animation_starts():
    session = FakeSession(_state(ready=("liberation",)))
    session.pending.append(
        _state(hud_visible=False, party_visible=False, current_index=-1))
    task = _task(session)

    result = task.click_liberation(
        "alpha", single_tap=False, wait_recovery=False, timeout=1.0)

    assert session.tap_calls == ["r"]
    assert result.confirmed is False
    assert result.animation_detected is True
    assert result.reason == "animation_unconfirmed"


def test_click_liberation_single_tap_never_retries_and_times_out_bounded():
    session = FakeSession(_state(ready=("liberation",)))
    task = _task(session)

    result = task.click_liberation(
        "alpha", single_tap=True, wait_recovery=True, timeout=0.3)

    assert session.tap_calls == ["r"]
    assert result.clicked is True
    assert result.confirmed is False
    assert result.reason == "not_confirmed_timeout"
    assert session.now() - 100.0 >= 0.3


def test_click_liberation_aborts_recovery_on_team_change():
    session = FakeSession(_state(ready=("liberation",)))
    session.pending.append(
        _state(hud_visible=False, party_visible=False, current_index=-1))
    task = _task(session)
    waits = {"count": 0}

    def change_on_second_wait():
        waits["count"] += 1
        if waits["count"] == 2:
            session.team_generation += 1

    session.on_wait = change_on_second_wait

    result = task.click_liberation(
        "alpha", single_tap=True, wait_recovery=True, timeout=1.0)

    assert result.clicked is True
    assert result.animation_detected is True
    assert result.aborted is True
    assert result.reason == "team_changed"
    assert session.tap_calls == ["r"]


def test_click_liberation_does_not_cast_when_already_on_cooldown():
    session = FakeSession(_state(cooldown=("liberation",)))
    task = _task(session)

    result = task.click_liberation("alpha", single_tap=True)

    assert result.clicked is False
    assert result.confirmed is False
    assert result.reason == "already_on_cooldown"
    assert session.tap_calls == []


def test_switch_next_requires_post_send_frame_showing_target():
    session = FakeSession(_state(current_index=0))
    session.pending.extend([
        _state(current_index=0),
        _state(current_index=1),
    ])
    task = _task(session)

    assert task.switch_next("alpha") is True

    assert session.tap_calls == ["2"]
    alpha = task.member("alpha")
    beta = task.member("beta")
    assert beta.is_current is True
    assert alpha.last_switch_time == pytest.approx(session.now())


def test_switch_next_rejects_stale_frame_that_already_shows_target():
    session = FakeSession(_state(current_index=1))
    task = _task(session)

    assert task.switch_next("alpha") is False

    assert session.tap_calls == []
    assert task.member("beta").is_current is True
    assert task.member("alpha").last_switch_time >= 0


def test_switch_next_external_third_character_aborts_and_realigns():
    session = FakeSession(_state(current_index=0))
    session.pending.append(_state(current_index=2))
    task = _task(session)

    assert task.switch_next("alpha") is False

    assert session.tap_calls == ["2"]
    assert task.member("gamma").is_current is True
    assert task.member("beta").is_current is False
    assert task.member("alpha").last_switch_time >= 0
    assert "external_switch" in session.statuses[-1]["note"]


def test_switch_next_does_not_press_when_all_targets_are_cooling():
    session = FakeSession(_state(current_index=0))
    task = _task(session)
    now = session.now()
    task.member("beta").last_switch_time = now - 0.2
    task.member("gamma").last_switch_time = now - 0.2

    assert task.switch_next("alpha") is False

    assert session.tap_calls == []
    assert session.statuses[-1]["note"] == "all_targets_on_switch_cd"


def test_switch_next_never_sends_while_control_interface_is_hidden():
    session = FakeSession(_state(
        current_index=-1, hud_visible=False, party_visible=False))
    task = _task(session)

    assert task.switch_next("alpha") is False
    assert session.tap_calls == []
    assert session.now() - 100.0 < 8.5


def test_switch_timeout_uses_wall_clock_when_battle_clock_is_frozen():
    class FrozenBattleClockSession(FakeSession):
        def __init__(self, state: GameState) -> None:
            super().__init__(state, clock=100.0)
            self.wall = 100.0
            self.transient_clears = 0

        def now(self) -> float:
            return 100.0

        def wall_now(self) -> float:
            return self.wall

        def sleep(self, seconds: float) -> bool:
            self.wall += max(0.0, float(seconds))
            return True

        def wait_next(self, after_revision, timeout=0.5, **kwargs):
            self.wall += max(0.0, float(timeout))
            return None

        def clear_transient_pause(self) -> None:
            self.transient_clears += 1

    session = FrozenBattleClockSession(_state(current_index=0))
    task = _task(session)

    assert task.switch_next("alpha") is False

    assert session.wall - 100.0 == pytest.approx(8.0, abs=0.15)
    assert session.transient_clears >= 1


def test_single_tap_liberation_stops_waiting_after_short_confirm_window():
    session = FakeSession(_state(ready=("liberation",)))
    task = _task(session)

    result = task.click_liberation(
        "alpha",
        single_tap=True,
        confirm_timeout=0.5,
    )

    assert session.tap_calls == ["r"]
    assert result.clicked is True
    assert result.confirmed is False
    assert result.reason == "single_tap_unconfirmed"
    assert session.now() - 100.0 < 1.0


def test_tick_reports_unknown_current_character_instead_of_silent_wait():
    session = FakeSession(_state(
        hud_visible=True, party_visible=True, current_index=-1))
    waits = 0

    def stop_after_watchdog():
        nonlocal waits
        waits += 1
        if waits >= 10:
            session.running = False

    session.on_wait = stop_after_watchdog
    task = _task(session)

    task.tick()

    watchdog = [data for kind, data in session.events if kind == "watchdog"]
    assert watchdog
    assert watchdog[-1]["reason"] == "current_unknown"
    assert session.statuses[-1]["action"] == "等待识别前台角色"


def test_switch_next_free_intro_bypasses_concerto_and_consumes_grant():
    session = FakeSession(_state(
        current_index=0, concerto=0.0, concerto_confidence=1.0))
    session.pending.extend([
        _state(current_index=0),
        _state(current_index=1),
    ])
    task = _task(session)

    assert task.grant_free_intro(
        "alpha", duration=5.0, source="confirmed_forte")
    assert task.switch_next("alpha") is True

    alpha = task.member("alpha")
    beta = task.member("beta")
    assert not alpha.free_intro_active(session.now())
    assert beta.has_intro is True
    switch_events = [
        data for kind, data in session.events
        if kind == "switch" and data.get("confirmed")
    ]
    assert switch_events[-1]["intro_source"] == "free_intro"
    assert session.statuses[-1]["note"] == "同奏入场"


def test_switch_next_force_return_wins_and_clears_after_entry():
    session = FakeSession(_state(current_index=0))
    session.pending.extend([
        _state(current_index=0),
        _state(current_index=1),
    ])
    task = _task(session)

    assert task.schedule_force_return(
        "beta", duration=5.0, reason="乘岁凌霄待续")
    assert task.switch_next("alpha") is True

    assert not task.member("beta").must_return_active(session.now())
    switch_events = [
        data for kind, data in session.events
        if kind == "switch" and data.get("confirmed")
    ]
    assert switch_events[-1]["to_id"] == "beta"
    assert switch_events[-1]["decision"] == "priority_400"


def test_external_switch_consumes_unused_free_intro_grant():
    session = FakeSession(_state(current_index=0))
    session.pending.append(_state(current_index=2))
    task = _task(session)

    assert task.grant_free_intro(
        "alpha", duration=5.0, source="confirmed_forte")
    assert task.switch_next("alpha") is False
    assert not task.member("alpha").free_intro_active(session.now())
    assert task.member("gamma").is_current is True


def test_switch_next_does_not_send_after_free_intro_window_expires():
    session = FakeSession(_state(
        current_index=0, hud_visible=False, party_visible=False))
    task = _task(session)

    assert task.grant_free_intro(
        "alpha", duration=5.0, source="confirmed_forte")
    assert task.switch_next("alpha") is False

    assert session.tap_calls == []
    assert session.now() - 100.0 == pytest.approx(5.0, abs=0.08)
    switch_events = [
        data for kind, data in session.events
        if kind == "switch" and not data.get("confirmed")
    ]
    assert switch_events[-1]["reason"] == "free_intro_expired"


def test_record_linger_replaces_same_label_and_prunes_expired_recital():
    session = FakeSession(_state(current_index=0))
    task = _task(session, team=("alpha", "ciaccona", "lily"))
    first = task.record_linger(
        "ciaccona",
        label="演绎",
        mode="state",
        duration=10.0,
        return_block=4.0,
        return_ends_state=True,
        events=("auto-note",),
    )
    assert first.started_at == pytest.approx(100.0)

    session.advance(2.0)
    second = task.record_linger(
        "ciaccona",
        label="演绎",
        mode="state",
        duration=20.0,
        return_block=8.0,
        return_ends_state=True,
        events=("auto-note",),
    )
    assert len(task.tracks) == 1
    assert task.tracks[0] is second
    assert second.ends_at == pytest.approx(122.0)
    assert task.member("ciaccona").recital_started_at == pytest.approx(102.0)
    assert task.member("ciaccona").recital_return_block_until == pytest.approx(110.0)

    session.advance(25.0)
    task.record_linger(
        "lily",
        label="梦乡",
        mode="state",
        duration=5.0,
        return_block=2.0,
    )
    assert all(track.char_id != "ciaccona" for track in task.tracks)
    assert task.member("ciaccona").recital_started_at == -1.0
    assert task.member("ciaccona").recital_return_block_until == -1.0
    linger_events = [
        data for kind, data in session.events if kind == "linger"]
    assert len(linger_events) == 3
    assert linger_events[-1]["duration_ms"] == 5000.0
    assert linger_events[-1]["return_block_ms"] == 2000.0


def test_skill_confirmation_emits_one_bounded_cast_event():
    session = FakeSession(_state(ready=("resonance",)))
    session.pending.append(_state(cooldown=("resonance",)))
    task = _task(session)

    task.click_skill("alpha", "resonance", "e", timeout=1.0)

    casts = [data for kind, data in session.events if kind == "cast"]
    assert len(casts) == 1
    assert casts[0]["char_id"] == "alpha"
    assert casts[0]["skill"] == "resonance"
    assert casts[0]["confirmed"] is True
    assert casts[0]["duration_ms"] == pytest.approx(20.0)


def test_tick_clears_script_state_when_perform_raises():
    session = FakeSession(_state(current_index=0))
    task = _task(session)
    called = {"count": 0}

    class BoomScript:
        def perform(self):
            called["count"] += 1
            raise RuntimeError("boom")

    task._script_for = lambda _member: BoomScript()

    with pytest.raises(RuntimeError, match="boom"):
        task.tick()

    assert called["count"] == 1
    assert task._active_script_id is None
    assert task._script is None
    performs = [
        data for kind, data in session.events if kind == "perform"]
    assert len(performs) == 1
    assert performs[0]["char_id"] == "alpha"
    assert performs[0]["ok"] is False
    assert performs[0]["error"] == "RuntimeError"


def test_tick_does_not_run_after_team_generation_changes():
    session = FakeSession(_state(current_index=0))
    task = _task(session)
    called = {"count": 0}

    class Script:
        def perform(self):
            called["count"] += 1

    task._script_for = lambda _member: Script()
    session.team_generation += 1

    task.tick()

    assert called["count"] == 0


def test_tick_manual_switch_consumes_free_intro_and_clears_force_return():
    session = FakeSession(_state(current_index=0))
    task = _task(session)
    task.member("alpha").is_current = True
    task.grant_free_intro(
        "alpha", duration=5.0, source="confirmed_forte")
    task.schedule_force_return(
        "beta", duration=5.0, reason="manual_return")
    session.push(_state(current_index=1))

    class Script:
        def perform(self):
            pass

    task._script_for = lambda _member: Script()
    task.tick()

    alpha = task.member("alpha")
    beta = task.member("beta")
    assert alpha.is_current is False
    assert beta.is_current is True
    assert not alpha.free_intro_active(session.now())
    assert not beta.must_return_active(session.now())


def test_tick_retries_failed_handoff_without_rerunning_rotation():
    session = FakeSession(_state(current_index=0))
    task = _task(session)
    called = {"count": 0}

    class Script:
        def perform(self):
            called["count"] += 1

    task._script_for = lambda _member: Script()
    now = session.now()
    task.member("beta").last_switch_time = now - 0.2
    task.member("gamma").last_switch_time = now - 0.2

    task.tick()
    task.tick()

    assert called["count"] == 1
    assert task._handoff_pending == "alpha"
    assert session.statuses[-1]["note"] == "all_targets_on_switch_cd"
