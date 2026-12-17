"""战斗纯状态模型回归：留场轨、切人冷却与角色优先级。"""

from __future__ import annotations

import math

import pytest

from wwguide.combat.core import (CombatMember, LingerTrack,
                                 SwitchPriority, SwitchSelector)


def _member(
    char_id: str,
    index: int,
    role: str = "sub_dps",
    *,
    current: bool = False,
    buff_time: float = 0.0,
    last_switch_time: float = -1.0,
    last_switch_in_time: float = -1.0,
) -> CombatMember:
    return CombatMember(
        char_id=char_id,
        name=char_id,
        index=index,
        role=role,
        buff_time=buff_time,
        last_switch_time=last_switch_time,
        last_switch_in_time=last_switch_in_time,
        is_current=current,
    )


def test_linger_track_active_window_and_explicit_return_block():
    track = LingerTrack(
        char_id="lily",
        label="梦乡",
        mode="state",
        started_at=10.0,
        ends_at=20.0,
        return_block_until=15.0,
        return_ends_state=True,
    )

    assert not track.active(9.9)
    assert track.active(10.0)
    assert track.remaining(12.0) == pytest.approx(8.0)
    assert track.return_blocked(12.0)
    assert not track.return_blocked(15.0)
    # return_ends_state 表示回切的代价，不等于整个持续期内都禁止回切。
    assert not track.return_blocked(16.0)
    assert not track.active(20.0)
    assert not track.return_blocked(20.0)
    assert track.remaining(22.0) == 0.0


def test_linger_track_ciaccona_big_cartethyia_return_guard():
    track = LingerTrack(
        char_id="ciaccona",
        label="演绎",
        mode="state",
        started_at=0.0,
        ends_at=25.0,
        return_block_until=8.0,
        return_ends_state=True,
    )

    assert track.return_blocked(9.0, small_form=False)
    assert not track.return_blocked(9.0, small_form=True)
    assert not track.return_blocked(9.0, small_form=None)
    assert not track.return_blocked(25.0, small_form=False)


def test_time_helpers_reject_nan_timestamps():
    track = LingerTrack(
        char_id="x",
        label="state",
        mode="state",
        started_at=0.0,
        ends_at=math.nan,
    )
    member = _member("x", 0)
    member.last_switch_time = math.nan
    member.last_buff_time = math.nan
    member.buff_time = 10.0

    assert not track.active(1.0)
    assert not track.active(math.nan)
    assert track.remaining(math.nan) == 0.0
    assert not member.target_has_switch_cd(1.0)
    assert not member.has_buff(1.0)
    assert member.elapsed(1.0, math.nan) == 10000.0


def test_member_schedules_bounded_force_return_and_free_intro():
    member = _member("jinhsi", 0, "main_dps")

    assert member.schedule_must_return(
        10.0, duration=4.0, reason="乘岁凌霄", delay=1.0)
    assert not member.must_return_active(10.5)
    assert member.must_return_active(11.0)
    assert member.must_return_active(14.9)
    assert not member.must_return_active(15.0)
    assert member.must_return_reason == "乘岁凌霄"

    assert member.grant_free_intro(
        20.0, duration=5.0, source="confirmed_forte")
    assert member.free_intro_active(20.0)
    assert member.free_intro_active(24.99)
    assert not member.free_intro_active(25.0)

    member.clear_must_return()
    member.clear_free_intro()
    assert not member.must_return_active(11.0)
    assert not member.free_intro_active(21.0)
    assert not member.schedule_must_return(
        math.nan, duration=4.0)
    assert not member.grant_free_intro(
        1.0, duration=5.0, source="")


def test_selector_prioritizes_force_return_and_reports_unavailable_target():
    now = 100.0
    current = _member("alpha", 0, "sub_dps", current=True)
    jinhsi = _member("jinhsi", 1, "main_dps")
    healer = _member("healer", 2, "healer")
    jinhsi.schedule_must_return(now, duration=5.0)
    selector = SwitchSelector(
        [current, jinhsi, healer], [], lambda: now)

    decision = selector.choose(current, has_intro=False)
    assert decision.target_id == "jinhsi"
    assert decision.reason == f"priority_{int(SwitchPriority.MUST)}"

    jinhsi.last_switch_time = now - 0.2
    cooling = selector.choose(current, has_intro=False)
    assert cooling.target_id == "alpha"
    assert cooling.reason == "must_target_on_switch_cd"

    jinhsi.last_switch_time = -1.0
    tracks = [LingerTrack(
        char_id="jinhsi",
        label="锁定",
        mode="state",
        started_at=99.0,
        ends_at=106.0,
        return_block_until=106.0,
    )]
    blocked_selector = SwitchSelector(
        [current, jinhsi, healer], tracks, lambda: now)
    blocked = blocked_selector.choose(current, has_intro=False)
    assert blocked.target_id == "alpha"
    assert blocked.reason == "must_target_blocked"


def test_selector_returns_current_when_all_targets_are_on_switch_cooldown():
    now = 100.0
    current = _member("main", 0, "main_dps", current=True)
    beta = _member("beta", 1, "sub_dps", last_switch_time=99.5)
    gamma = _member("gamma", 2, "healer", last_switch_time=99.8)
    selector = SwitchSelector([current, beta, gamma], [], lambda: now)

    decision = selector.choose(current, has_intro=False)

    assert decision.target_id == "main"
    assert decision.reason == "all_targets_on_switch_cd"


def test_selector_skips_cooling_candidate_and_picks_ready_one():
    now = 100.0
    current = _member("main", 0, "main_dps", current=True)
    beta = _member(
        "beta", 1, "sub_dps", buff_time=20.0, last_switch_time=99.9,
        last_switch_in_time=90.0,
    )
    gamma = _member(
        "gamma", 2, "healer", buff_time=20.0, last_switch_time=90.0,
        last_switch_in_time=95.0,
    )
    selector = SwitchSelector([current, beta, gamma], [], lambda: now)

    decision = selector.choose(current, has_intro=False)

    assert decision.target_id == "gamma"
    assert decision.reason == "lowest_support_buff_remaining"


def test_selector_support_chain_limit_returns_main_dps():
    current = _member("support", 0, "sub_dps", current=True)
    main = _member("main", 1, "main_dps")
    healer = _member("healer", 2, "healer")
    selector = SwitchSelector([current, main, healer], [], lambda: 10.0)
    selector.support_chain_without_intro = 1

    decision = selector.choose(current, has_intro=False)

    assert decision.target_id == "main"
    assert decision.reason == "support_chain_limit_return"


def test_selector_healer_lockout_fallback_respects_switch_cooldown():
    now = 100.0
    current = _member("main", 0, "main_dps", current=True)
    healer = _member("healer", 1, "healer")
    healer.last_full_con_switch_time = 99.0
    selector = SwitchSelector([current, healer], [], lambda: now)

    fallback = selector.choose(current, has_intro=False)
    assert fallback.target_id == "healer"
    assert fallback.reason == "healer_lockout_fallback"

    healer.last_switch_time = 99.5
    cooling = selector.choose(current, has_intro=False)
    assert cooling.target_id == "main"
    assert cooling.reason == "all_targets_locked"

    healer.last_switch_time = 90.0
    recovered = selector.choose(current, has_intro=False)
    assert recovered.target_id == "healer"
    assert recovered.reason == "healer_lockout_fallback"


def test_selector_cartethyia_big_form_and_ciaccona_recital_priority():
    now = 12.0
    current = _member("main", 0, "main_dps", current=True)
    cart = _member("cartethyia", 1, "main_dps")
    cart.form_small = False
    ciaccona = _member("ciaccona", 2, "sub_dps")
    ciaccona.recital_started_at = 10.0
    ciaccona.recital_return_block_until = 18.0
    selector = SwitchSelector([current, cart, ciaccona], [], lambda: now)

    assert selector.target_priority(
        cart, current, has_intro=False) == SwitchPriority.MUST
    assert selector.target_priority(
        ciaccona, current, has_intro=False) == SwitchPriority.NO
    decision = selector.choose(current, has_intro=True)
    assert decision.target_id == "cartethyia"
    assert decision.reason == f"priority_{int(SwitchPriority.MUST)}"


def test_selector_blocks_ciaccona_for_full_recital_duration():
    now = 40.0
    current = _member("main", 0, "main_dps", current=True)
    ciaccona = _member("ciaccona", 2, "sub_dps")
    ciaccona.recital_started_at = 10.0
    ciaccona.recital_return_block_until = 18.0
    selector = SwitchSelector(
        [current, ciaccona], [], lambda: now)

    assert selector.target_priority(
        ciaccona, current, has_intro=False) == SwitchPriority.NO

    now = 42.1
    assert selector.target_priority(
        ciaccona, current, has_intro=False) != SwitchPriority.NO


def test_intro_selector_never_falls_back_to_current_character():
    now = 30.0
    ciaccona = _member("ciaccona", 0, "sub_dps", current=True)
    cart = _member("cartethyia", 1, "main_dps", buff_time=20.0)
    cart.last_buff_time = 20.0
    rover = _member("rover-aero", 2, "support")
    rover.last_full_con_switch_time = 29.0
    selector = SwitchSelector(
        [ciaccona, cart, rover], [], lambda: now)

    decision = selector.choose(ciaccona, has_intro=True)

    assert decision.target_id == "cartethyia"
    assert decision.target_id != ciaccona.char_id
    assert decision.reason == "intro_role_order"


def test_active_cartethyia_form_track_counts_as_big_form_without_mutation():
    now = 12.0
    current = _member("main", 0, "main_dps", current=True)
    cart = _member("cartethyia", 1, "main_dps")
    ciaccona = _member("ciaccona", 2, "sub_dps")
    ciaccona.recital_started_at = 2.0
    ciaccona.recital_return_block_until = 10.0
    tracks = [LingerTrack(
        char_id="cartethyia",
        label="芙露德莉斯·显化",
        mode="state",
        started_at=9.0,
        ends_at=21.0,
    )]
    selector = SwitchSelector(
        [current, cart, ciaccona], tracks, lambda: now)

    assert cart.form_small is True
    assert selector.target_priority(
        ciaccona, current, has_intro=False) == SwitchPriority.NO


def test_record_switch_and_switch_out_update_cooldown_and_buffs():
    current = _member(
        "healer", 0, "healer", current=True, buff_time=20.0,
        last_switch_in_time=1.0,
    )
    target = _member(
        "sub", 1, "sub_dps", last_switch_in_time=2.0,
    )
    selector = SwitchSelector([current, target], [], lambda: 10.0)

    selector.record_switch(current, target, has_intro=True)
    assert selector.support_chain_without_intro == 0
    selector.switch_out(current, target, now=10.0, has_intro=True)

    assert current.last_switch_time == 10.0
    assert current.last_full_con_switch_time == 10.0
    assert current.last_buff_time == 10.0
    assert current.is_current is False
    assert target.is_current is True
    assert target.last_switch_in_time == 10.0
    assert target.has_intro is True
    assert target.has_sub_dps_intro is False

    selector.record_switch(current, target, has_intro=False)
    assert selector.support_chain_without_intro == 1
    selector.record_switch(current, target, has_intro=True)
    assert selector.support_chain_without_intro == 0


def test_switch_out_clears_return_window_and_free_intro_avoids_healer_lock():
    now = 10.0
    healer = _member(
        "healer", 0, "healer", current=True, buff_time=20.0)
    target = _member("main", 1, "main_dps")
    healer.grant_free_intro(
        now, duration=5.0, source="approved_forte")
    target.schedule_must_return(now, duration=5.0)
    selector = SwitchSelector([healer, target], [], lambda: now)

    selector.switch_out(
        healer, target, now=now, has_intro=True,
        intro_source="free_intro")

    assert not healer.free_intro_active(now)
    assert healer.last_full_con_switch_time == -1.0
    assert not target.must_return_active(now)
