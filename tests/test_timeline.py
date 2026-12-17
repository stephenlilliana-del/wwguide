import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from wwguide.engine import timeline as timeline_module
from wwguide.engine.timeline import (ActionWindow, preserved_damage,
                                     resolve_action_window, timeline_for)
from wwguide.planner.planner import _build_cycle, _segments_for, plan_team
from wwguide.planner.rotation import ActionTimeline, PlanStep, StepKind
from wwguide.roster.loader import (Character, Roster, Skill, Step,
                                   load_roster)


def make_char(cid, role, rotation, *, buff=0.0):
    skills = {
        "resonance": Skill(name="E", cd=12),
        "liberation": Skill(name="R", cd=25, animation=2.0),
        "outro": Skill(name="延奏", buff_time=buff, scope="next_only"),
    }
    return Character(
        id=cid,
        name_cn=cid.upper(),
        name_en=cid.title(),
        element="fire",
        role=role,
        confidence="high",
        sources=["test"],
        skills=skills,
        rotation=rotation,
        field_time=sum(step.duration for step in rotation),
        concerto_per_rotation=100.0,
    )


def test_action_timeline_defaults_and_full_values():
    empty = ActionTimeline()
    assert empty.hit_start is None
    assert empty.hit_end is None
    assert empty.cancel_start is None
    assert empty.lock_end is None
    assert empty.recovery_end is None
    assert empty.off_field_after_swap is False
    assert empty.preserve_damage is False
    assert empty.preserve_buff is False
    assert empty.switch_cooldown is None
    assert empty.liberation_resets_switch_cd is False
    assert empty.confidence == "low"

    full = ActionTimeline(
        hit_start=0.2,
        hit_end=0.5,
        cancel_start=0.7,
        lock_end=0.8,
        recovery_end=1.0,
        off_field_after_swap=True,
        preserve_damage=True,
        preserve_buff=True,
        switch_cooldown=0.4,
        liberation_resets_switch_cd=True,
        confidence="high",
    )
    assert full.hit_start == 0.2
    assert full.hit_end == 0.5
    assert full.cancel_start == 0.7
    assert full.lock_end == 0.8
    assert full.recovery_end == 1.0
    assert full.off_field_after_swap is True
    assert full.preserve_damage is True
    assert full.preserve_buff is True
    assert full.switch_cooldown == 0.4
    assert full.liberation_resets_switch_cd is True
    assert full.confidence == "high"


def test_plan_step_keeps_old_constructor_compatible():
    action = Step(op="skill", label="E", key="e", duration=0.6)
    step = PlanStep(
        StepKind.ACTION,
        "main",
        None,
        None,
        action,
        "E",
        "",
        0.6,
    )
    assert step.kind is StepKind.ACTION
    assert step.action is action
    assert step.duration == 0.6
    assert step.timeline is None


def test_timeline_for_accepts_step_and_plan_step(monkeypatch):
    action = Step(
        op="liberation",
        label="解放",
        key="r",
        duration=1.8,
        until="animation",
    )
    expected = ActionTimeline(
        hit_start=0.3,
        cancel_start=1.2,
        off_field_after_swap=True,
        confidence="medium",
    )
    key = ("main", "liberation", "解放", "animation")
    monkeypatch.setitem(timeline_module._CALIBRATED_TIMELINES, key, expected)

    plan_step = PlanStep(
        kind=StepKind.ACTION,
        char_id="main",
        action=action,
        label=action.label,
        duration=action.duration,
    )
    assert timeline_for("main", action) is expected
    assert timeline_for("main", plan_step) is expected
    assert timeline_for("other", action) is None


def test_timeline_for_is_conservative_without_calibration():
    action = Step(op="attack", label="普攻", key="lmb", duration=0.5)
    switch = PlanStep(
        kind=StepKind.SWITCH,
        char_id="main",
        to_char_id="sub",
        switch_key="2",
        duration=0.3,
    )
    assert timeline_for("main", action) is None
    assert timeline_for("main", switch) is None
    assert timeline_for("main", None) is None


def test_build_cycle_attaches_timeline_slots_without_changing_axis():
    burst = [Step(
        op="liberation",
        label="爆发",
        key="r",
        duration=5.0,
        damage=1.0,
        concerto=100.0,
    )]
    main = make_char("main", "main_dps", burst)
    sub = make_char("sub", "sub_dps", burst, buff=20.0)

    plan = _build_cycle(_segments_for([sub, main], main), [sub, main])

    assert plan.cycle_time == pytest.approx(10.6)
    assert len(plan.steps) == 4
    assert [step.kind for step in plan.steps] == [
        StepKind.ACTION,
        StepKind.SWITCH,
        StepKind.ACTION,
        StepKind.SWITCH,
    ]
    assert all(step.timeline is None for step in plan.steps)
    assert plan._padded == 0.0
    assert plan.to_text().splitlines() == [
        " 1. [sub] 爆发",
        " 2. 切到 main [2]（延奏→变奏）",
        " 3. [main] 爆发",
        " 4. 切到 sub [1]（延奏→变奏）",
    ]


def test_plan_team_remains_compatible_with_optional_timeline():
    burst = [Step(
        op="liberation",
        label="爆发",
        key="r",
        duration=5.0,
        damage=1.0,
        concerto=100.0,
    )]
    main = make_char("main", "main_dps", burst)
    sub = make_char("sub", "sub_dps", burst, buff=20.0)
    plan = plan_team(
        ["main", "sub"],
        Roster(chars={main.id: main, sub.id: sub}),
    )
    assert plan.steps
    assert plan.cycle_time > 0
    assert all(step.timeline is None for step in plan.steps)


def test_calibrated_timelines_match_roster_actions_exactly():
    roster = load_roster(Path(__file__).resolve().parents[1] / "data" / "roster")
    expected = {
        ("sanhua", "skill", "E 朔雪永冻", None),
        ("sanhua", "liberation", "R 焦瞑冻土", None),
        ("camellya", "skill", "E 红椿盛绽", None),
        ("camellya", "forte", "E 一日花", None),
        ("camellya", "intro", "变奏技（自动）", None),
        ("cartethyia", "intro", "变奏技（自动）", None),
        ("cartethyia", "skill", "E 此剑以人之名", None),
        ("cartethyia", "attack", "空中攻击 下落", None),
        ("carlotta", "forte", "E 暴力美学", None),
        ("carlotta", "skill", "E 示我璀璨", None),
        ("carlotta", "forte", "按住左键 末路见行", None),
        ("carlotta", "forte", "R 致死以终", None),
    }
    assert set(timeline_module._CALIBRATED_TIMELINES) == expected

    roster_keys = {
        (char.id, step.op, step.label, step.until)
        for char in roster.chars.values()
        for step in char.rotation
    }
    assert expected <= roster_keys


def test_calibrated_constraints_and_protection_flags():
    timelines = timeline_module._CALIBRATED_TIMELINES
    for key, timeline in timelines.items():
        assert timeline.confidence in ("medium", "high"), key
        assert timeline.preserve_buff is False, key
        if timeline.hit_start is not None and timeline.hit_end is not None:
            assert timeline.hit_start <= timeline.hit_end, key
        if timeline.cancel_start is not None:
            assert timeline.cancel_start >= 0, key
        if timeline.lock_end is not None:
            assert timeline.lock_end >= 0, key

    cart = timelines[("cartethyia", "intro", "变奏技（自动）", None)]
    assert cart.preserve_damage is True
    assert cart.off_field_after_swap is True
    carlotta = timelines[("carlotta", "forte", "E 暴力美学", None)]
    assert carlotta.preserve_damage is True
    assert carlotta.off_field_after_swap is False
    protected = {
        ("cartethyia", "intro", "变奏技（自动）", None),
        ("carlotta", "forte", "E 暴力美学", None),
    }
    assert {key for key, timeline in timelines.items()
            if timeline.preserve_damage} == protected
    assert {key for key, timeline in timelines.items()
            if timeline.off_field_after_swap} == {
                ("cartethyia", "intro", "变奏技（自动）", None)}


@pytest.mark.parametrize("confidence", ["low", "", "unknown"])
def test_resolve_action_window_falls_back_without_reliable_timeline(
        confidence):
    assert resolve_action_window(0.7, None) == ActionWindow(0.7, 0.7, 0.7)
    low = ActionTimeline(
        hit_start=0.1,
        hit_end=0.8,
        cancel_start=0.4,
        lock_end=0.2,
        preserve_damage=True,
        confidence=confidence,
    )
    assert resolve_action_window(0.7, low) == ActionWindow(0.7, 0.7, 0.7)


def test_resolve_action_window_keeps_hit_end_above_duration():
    timeline = ActionTimeline(
        hit_start=0.5,
        hit_end=1.2,
        cancel_start=0.8,
        lock_end=0.8,
        preserve_damage=True,
        off_field_after_swap=True,
        confidence="medium",
    )
    assert resolve_action_window(0.8, timeline) == ActionWindow(
        normal=1.2,
        chain=1.2,
        switch=0.8,
    )

    no_off_field = ActionTimeline(
        hit_start=0.5,
        hit_end=1.2,
        cancel_start=0.8,
        lock_end=0.8,
        preserve_damage=True,
        confidence="medium",
    )
    assert resolve_action_window(0.8, no_off_field) == ActionWindow(
        normal=1.2,
        chain=1.2,
        switch=1.2,
    )


def test_resolve_action_window_separates_chain_cancel_and_switch_lock():
    sanhua = ActionTimeline(
        hit_start=0.0,
        hit_end=0.2,
        lock_end=0.317,
        cancel_start=0.433,
        confidence="medium",
    )
    assert resolve_action_window(0.82, sanhua) == ActionWindow(
        normal=0.82,
        chain=0.433,
        switch=0.317,
    )

    camellya = ActionTimeline(
        hit_start=0.683,
        hit_end=0.883,
        cancel_start=1.2,
        lock_end=1.417,
        confidence="medium",
    )
    assert resolve_action_window(1.18, camellya) == ActionWindow(
        normal=1.417,
        chain=1.2,
        switch=1.417,
    )


def test_resolve_action_window_preserve_buff_blocks_all_early_exits():
    timeline = ActionTimeline(
        hit_start=0.1,
        hit_end=0.4,
        cancel_start=0.5,
        lock_end=0.3,
        preserve_buff=True,
        off_field_after_swap=True,
        confidence="high",
    )
    assert resolve_action_window(1.0, timeline) == ActionWindow(1.0, 1.0, 1.0)


def test_resolve_action_window_requires_hit_end_unless_off_field_swap():
    timeline = ActionTimeline(
        cancel_start=0.4,
        lock_end=0.2,
        preserve_damage=True,
        confidence="high",
    )
    assert resolve_action_window(2.0, timeline) == ActionWindow(2.0, 2.0, 2.0)

    off_field = ActionTimeline(
        cancel_start=0.4,
        lock_end=0.2,
        preserve_damage=True,
        off_field_after_swap=True,
        confidence="high",
    )
    assert resolve_action_window(2.0, off_field) == ActionWindow(
        normal=2.0,
        chain=2.0,
        switch=0.2,
    )


def test_resolve_action_window_without_cancel_stays_conservative():
    timeline = ActionTimeline(lock_end=0.3, confidence="high")
    assert resolve_action_window(1.0, timeline) == ActionWindow(1.0, 1.0, 1.0)


def test_resolve_action_window_ignores_unverified_recovery_end():
    timeline = ActionTimeline(
        recovery_end=3.0,
        cancel_start=0.4,
        lock_end=0.2,
        confidence="medium",
    )
    assert resolve_action_window(1.0, timeline) == ActionWindow(
        normal=1.0,
        chain=0.4,
        switch=0.2,
    )


def test_calibrated_real_actions_expose_expected_windows():
    cart = timeline_for(
        "cartethyia",
        Step(op="intro", label="变奏技（自动）", key="none", duration=0.88),
    )
    assert resolve_action_window(0.88, cart) == ActionWindow(
        normal=1.183,
        chain=1.183,
        switch=0.883,
    )

    carlotta = timeline_for(
        "carlotta",
        Step(op="forte", label="E 暴力美学", key="e", duration=0.6),
    )
    assert resolve_action_window(0.6, carlotta) == ActionWindow(
        normal=0.783,
        chain=0.783,
        switch=0.783,
    )


@pytest.mark.parametrize("exit_time,expected", [
    (0.1, 0.0),
    (0.2, 0.0),
    (0.6, 0.5),
    (1.0, 1.0),
    (1.2, 1.0),
])
def test_preserved_damage_prorates_inside_hit_window(exit_time, expected):
    timeline = ActionTimeline(
        hit_start=0.2,
        hit_end=1.0,
        confidence="high",
    )
    assert preserved_damage(
        100.0,
        exit_time=exit_time,
        timeline=timeline,
        switching=False,
    ) == pytest.approx(100.0 * expected)


def test_preserved_damage_keeps_full_for_off_field_swap_and_uncalibrated():
    timeline = ActionTimeline(
        hit_start=0.2,
        hit_end=1.0,
        off_field_after_swap=True,
        confidence="high",
    )
    assert preserved_damage(
        100.0,
        exit_time=0.3,
        timeline=timeline,
        switching=True,
    ) == pytest.approx(100.0)
    assert preserved_damage(
        100.0,
        exit_time=0.3,
        timeline=timeline,
        switching=False,
    ) == pytest.approx(12.5)
    assert preserved_damage(
        100.0,
        exit_time=0.1,
        timeline=None,
        switching=False,
    ) == pytest.approx(100.0)
