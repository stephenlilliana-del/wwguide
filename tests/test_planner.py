import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from wwguide.planner.planner import explain, plan_team
from wwguide.planner.rotation import StepKind
from wwguide.roster.loader import Character, Roster, Skill, Step


def make_char(cid, role, *, buff=0.0, con=1.0, rot=None, element="fire",
              scope="next_only", double_intro=False, rot_first=None,
              free_outro=False, free_outro_cd=0.0):
    rotation = rot or [
        Step(op="skill", label="E", key="e", duration=0.6, damage=0.3),
        Step(op="attack", label="普攻", key="lmb", duration=1.0, damage=0.7),
    ]
    skills = {
        "resonance": Skill(name="E", cd=12),
        "liberation": Skill(name="R", cd=25, animation=2.0),
        "outro": Skill(name="延奏", buff_time=buff, scope=scope),
    }
    return Character(
        id=cid, name_cn=cid.upper(), name_en=cid.title(), element=element,
        role=role, confidence="high", sources=["x"], skills=skills,
        rotation=rotation, field_time=sum(s.duration for s in rotation),
        concerto_per_rotation=con,
        double_intro=double_intro, rotation_first=rot_first,
        free_outro=free_outro, free_outro_cd=free_outro_cd,
    )


def roster_of(*chars):
    return Roster(chars={c.id: c for c in chars})


def test_two_char_team_orders():
    main = make_char("main", "main_dps")
    sub = make_char("sub", "sub_dps", buff=20)
    plan = plan_team(["main", "sub"], roster_of(main, sub))
    assert plan.steps
    assert plan.cycle_time > 0
    # 辅助先铺垫、主输出后爆发的顺序得分应更高
    actions = [s for s in plan.steps if s.kind is StepKind.ACTION]
    first_sub = next(i for i, s in enumerate(actions) if s.char_id == "sub")
    first_main = next(i for i, s in enumerate(actions) if s.char_id == "main")
    assert first_sub < first_main


def test_switch_steps_present():
    main = make_char("main", "main_dps")
    sub = make_char("sub", "sub_dps", buff=15)
    plan = plan_team(["main", "sub"], roster_of(main, sub))
    switches = [s for s in plan.steps if s.kind is StepKind.SWITCH]
    assert switches
    for step in switches:
        assert step.switch_key in ("1", "2", "3")
        assert step.to_char_id in ("main", "sub")
    # 闭环：切人目标覆盖全部角色，每人恰好切出一次
    assert {s.to_char_id for s in switches} == {"main", "sub"}
    assert len(switches) == len(plan.team)


def test_three_char_team():
    main = make_char("main", "main_dps")
    sub = make_char("sub", "sub_dps", buff=18)
    heal = make_char("heal", "healer", buff=28)
    plan = plan_team(["main", "sub", "heal"], roster_of(main, sub, heal))
    assert len(plan.team) == 3
    ids = {s.char_id for s in plan.steps if s.kind is StepKind.ACTION}
    assert ids == {"main", "sub", "heal"}
    assert plan.loop_from < len(plan.steps)


def test_missing_char_warns():
    plan = plan_team(["ghost", "main"], roster_of(make_char("main", "main_dps")))
    assert plan.warnings
    assert "ghost" in plan.warnings[0]


def test_empty_team_warns():
    """空队伍不能崩，给一句说明就行。"""
    plan = plan_team([], roster_of(make_char("main", "main_dps")))
    assert not plan.steps
    assert any("队伍为空" in w for w in plan.warnings)


def test_duplicate_char_warns():
    """同一个角色出现两次：切人会切到自己，排不出来。"""
    main = make_char("main", "main_dps")
    plan = plan_team(["main", "main"], roster_of(main))
    assert not plan.steps
    assert any("重复角色" in w for w in plan.warnings)


@pytest.mark.parametrize("slots,reason", [
    ([0, 3], "超出范围"),
    ([-1, 0], "超出范围"),
    ([1, 1], "重复"),
    ([2], "不一致"),
])
def test_bad_slots_warn(slots, reason):
    """头像位越界 / 重复 / 数量不符时要报错，不能让切人键取错或直接崩。"""
    main = make_char("main", "main_dps")
    sub = make_char("sub", "sub_dps", buff=20)
    plan = plan_team(["main", "sub"], roster_of(main, sub), slots=slots)
    assert not plan.steps
    assert any(reason in w for w in plan.warnings)


def test_team_elements_follow_slots():
    """协奏环按头像位取元素色相：头像位和队伍顺序不一致时不能按队伍顺序填。"""
    from types import SimpleNamespace

    from wwguide.app import App

    main = make_char("main", "main_dps", element="ice")
    sub = make_char("sub", "sub_dps", element="fire")
    plan = plan_team(["main", "sub"], roster_of(main, sub), slots=[2, 0])
    fake = SimpleNamespace(plan=plan, roster=roster_of(main, sub))
    assert App._team_elements(fake) == ["fire", "", "ice"]


def test_single_char_plan():
    """单通：一个人打完自己的轴，不切人、不垫刀。"""
    main = make_char("main", "main_dps")
    plan = plan_team(["main"], roster_of(main))
    assert plan.steps
    assert all(s.kind is StepKind.ACTION for s in plan.steps)
    assert not any(s.action and s.action.until == "con_full" for s in plan.steps)
    assert plan.team == ["main"]
    assert plan.slots == [0]


def test_single_char_ignores_double_intro():
    """单通时没有队友可切，双变奏排不出来也不该报错。"""
    first = [Step(op="attack", label="垫一刀", key="lmb", duration=0.5, damage=0.1)]
    main = make_char("main", "main_dps", double_intro=True, rot_first=first)
    plan = plan_team(["main"], roster_of(main))
    assert plan.steps
    assert not plan.warnings


def test_single_char_free_outro_has_no_switch():
    """单通没有切人：有同奏冷却也不该排成两轮、更不该冒出切人步骤。"""
    rot = [Step(op="liberation", label="R", key="r", duration=1.0, damage=1.0,
                concerto=20)]
    main = make_char("main", "main_dps", rot=rot, free_outro=True,
                     free_outro_cd=2)
    plan = plan_team(["main"], roster_of(main))
    assert plan.steps
    assert all(s.kind is StepKind.ACTION for s in plan.steps)
    assert not plan.warnings


def test_single_char_drops_intro():
    """单通没有切人，变奏技不该出现在轴里。"""
    main = make_char("main", "main_dps", rot=[
        Step(op="intro", label="变奏技", key="none", duration=0.8,
             damage=0.1, concerto=10),
        Step(op="skill", label="E", key="e", duration=0.6, damage=0.9),
    ])
    plan = plan_team(["main"], roster_of(main))
    assert plan.steps
    assert all(s.action is None or s.action.op != "intro" for s in plan.steps)
    assert abs(plan.cycle_time - 0.6) < 1e-6


def test_free_outro_skips_padding():
    """标了 free_outro 的角色把解放放在末尾，切人不要求协奏打满，也不插垫刀。"""
    rot = [
        Step(op="attack", label="普攻", key="lmb", duration=0.5, damage=0.4),
        Step(op="liberation", label="R", key="r", duration=1.0, damage=0.6,
             concerto=20),
    ]
    sub = make_char("sub", "sub_dps", buff=20)
    plain = make_char("main", "main_dps", rot=rot)
    free = make_char("main", "main_dps", rot=rot, free_outro=True)

    def pads_of(plan):
        return [s for s in plan.steps
                if s.action and s.action.until == "con_full"
                and s.char_id == "main"]

    plan_plain = plan_team(["main", "sub"], roster_of(plain, sub))
    plan_free = plan_team(["main", "sub"], roster_of(free, sub))
    assert pads_of(plan_plain)          # 没标 free_outro：要垫刀
    assert not pads_of(plan_free)       # 标了：放了解放就不用垫
    switch = next(s for s in plan_free.steps
                  if s.kind is StepKind.SWITCH and s.char_id == "main")
    assert switch.intro                # 下一位照样有变奏


def _free_outro_team(cd):
    """主输出把解放放在末尾、靠同奏出延奏；队友一发解放就把协奏打满。"""
    rot = [
        Step(op="attack", label="普攻", key="lmb", duration=0.5, damage=0.4),
        Step(op="liberation", label="R", key="r", duration=1.0, damage=0.6,
             concerto=20),
    ]
    main = make_char("main", "main_dps", rot=rot, free_outro=True,
                     free_outro_cd=cd)
    sub = make_char("sub", "sub_dps", buff=20, rot=[
        Step(op="liberation", label="R", key="r", duration=1.0, damage=1.0,
             concerto=100),
    ])
    plan = plan_team(["main", "sub"], roster_of(main, sub))
    switches = [s for s in plan.steps
                if s.kind is StepKind.SWITCH and s.char_id == "main"]
    pads = [s for s in plan.steps if s.action and s.action.until == "con_full"
            and s.char_id == "main"]
    return plan, switches, pads


def test_free_outro_cooldown_within_cycle():
    """冷却比一轮循环短：同奏每轮都能拿，轴还是一轮、不垫刀。"""
    plan, switches, pads = _free_outro_team(cd=2)
    assert len(switches) == 1
    assert not pads
    assert switches[0].intro


def test_free_outro_cooldown_longer_than_cycle():
    """冷却比一轮循环长：同奏一轮有一轮没有，轴按两轮一循环排，没有同奏的那轮垫刀。"""
    plan, switches, pads = _free_outro_team(cd=5)
    assert len(switches) == 2
    assert len(pads) == 1
    assert all(s.intro for s in switches)
    assert any("同奏" in w for w in plan.warnings)


def test_free_outro_cooldown_same_actions_stay_one_round():
    """同奏一轮有一轮没有、但两轮按键一样时，轴仍按一轮排，只在提示里说明。"""
    rot = [Step(op="liberation", label="R", key="r", duration=1.0, damage=1.0,
                concerto=60)]
    main = make_char("main", "main_dps", rot=rot, free_outro=True,
                     free_outro_cd=4)
    sub = make_char("sub", "sub_dps", buff=20, rot=[
        Step(op="liberation", label="R", key="r", duration=1.0, damage=1.0,
             concerto=100),
    ])
    plan = plan_team(["main", "sub"], roster_of(main, sub))
    switches = [s for s in plan.steps
                if s.kind is StepKind.SWITCH and s.char_id == "main"]
    pads = [s for s in plan.steps if s.action and s.action.until == "con_full"
            and s.char_id == "main"]
    assert len(switches) == 1          # 两轮按键一样，不翻倍
    assert not pads                    # 没有同奏的那轮协奏本来就满
    assert any("同奏" in w for w in plan.warnings)


def test_free_outro_keeps_concerto():
    """用同奏触发延奏不消耗协奏条：下一轮入场时条还在，不会掉回 0。"""
    from wwguide.planner.planner import _segments_for, _steady_occs

    rot = [Step(op="liberation", label="R", key="r", duration=1.0, damage=1.0,
                concerto=60)]
    main = make_char("main", "main_dps", rot=rot, free_outro=True,
                     free_outro_cd=1)
    sub = make_char("sub", "sub_dps", buff=20)
    occs, note = _steady_occs(_segments_for([sub, main], main), [main, sub])
    assert note == ""
    assert occs[-1].seg.char.id == "main"
    assert occs[-1].after == pytest.approx(1.0)   # 两轮攒满后一直留着
    assert not occs[-1].pad


def test_free_outro_trigger_must_be_last_action():
    """解放后面还有普通动作时，不能提前用同奏切人，仍要垫到协奏满。"""
    from wwguide.planner.planner import (_has_free_trigger, _segments_for,
                                         _steady_occs)

    rot = [
        Step(op="liberation", label="R", key="r", duration=1.0, damage=0.6,
             concerto=20),
        Step(op="attack", label="普攻", key="lmb", duration=0.5, damage=0.4),
    ]
    main = make_char("main", "main_dps", rot=rot, free_outro=True,
                     free_outro_cd=1)
    sub = make_char("sub", "sub_dps", buff=20)
    segments = _segments_for([sub, main], main)
    main_seg = next(seg for seg in segments if seg.char.id == "main")
    assert not _has_free_trigger(main_seg, main_seg.steps)

    occs, _note = _steady_occs(segments, [main, sub])
    main_occ = next(occ for occ in occs if occ.seg.char.id == "main")
    assert main_occ.pad


def test_two_char_team():
    main = make_char("main", "main_dps")
    sub = make_char("sub", "sub_dps", buff=20)
    plan = plan_team(["main", "sub"], roster_of(main, sub))
    switches = [s for s in plan.steps if s.kind is StepKind.SWITCH]
    assert switches


def test_slots_follow_hud_positions():
    """自动识别只认出头像位 1 和 3 时，切人键要按 2 和 4 算（不是 1 和 2）。"""
    main = make_char("main", "main_dps")
    sub = make_char("sub", "sub_dps", buff=20)
    plan = plan_team(["main", "sub"], roster_of(main, sub), slots=[0, 2])
    assert plan.slots == [0, 2]
    for step in plan.steps:
        if step.kind is StepKind.SWITCH:
            expected = "1" if step.to_char_id == "main" else "3"
            assert step.switch_key == expected


def test_no_outro_buff_not_marked():
    main = make_char("main", "main_dps")
    sub = make_char("sub", "sub_dps", buff=0)
    plan = plan_team(["main", "sub"], roster_of(main, sub))
    switches = [s for s in plan.steps if s.kind is StepKind.SWITCH]
    assert all(not s.outro for s in switches)


def test_explain_text():
    main = make_char("main", "main_dps")
    sub = make_char("sub", "sub_dps", buff=20)
    roster = roster_of(main, sub)
    text = explain(plan_team(["main", "sub"], roster), roster)
    assert "切到" in text
    assert "循环时长" in text


def test_switch_key_uses_team_slot():
    """切人键按队伍站位（--team / HUD 顺序）算，不是按上场顺序算。"""
    main = make_char("main", "main_dps")
    sub = make_char("sub", "sub_dps", buff=20)
    plan = plan_team(["main", "sub"], roster_of(main, sub))
    switches = [s for s in plan.steps if s.kind is StepKind.SWITCH]
    assert switches
    for step in switches:
        expected = "1" if step.to_char_id == "main" else "2"
        assert step.switch_key == expected


def test_outro_scope_next_only_truncates():
    """切人即掉的延奏，在被增益的角色切走时就没了；全队延奏不会。"""
    from wwguide.planner.planner import _build_cycle, _segments_for

    long_rot = [Step(op="liberation", label="爆发", key="r", duration=5.0,
                     damage=1.0, concerto=100.0)]   # 一次打满协奏，不垫刀
    main = make_char("main", "main_dps", rot=long_rot)
    sub_next = make_char("sub", "sub_dps", buff=30, scope="next_only")
    sub_team = make_char("sub", "sub_dps", buff=30, scope="team")

    plan_next = _build_cycle(_segments_for([sub_next, main], main),
                             [sub_next, main])
    plan_team = _build_cycle(_segments_for([sub_team, main], main),
                             [sub_team, main])

    dur_next = plan_next._buffs[0][2] - plan_next._buffs[0][1]
    dur_team = plan_team._buffs[0][2] - plan_team._buffs[0][1]
    assert dur_next == pytest.approx(5.0)   # 被主输出切走时截断
    assert dur_team == pytest.approx(30.0)


@pytest.mark.parametrize("scope,expected_end", [
    ("next_only", 10.3),
    ("team", 25.3),
])
def test_outro_window_starts_when_target_enters(scope, expected_end):
    """延奏从目标角色入场时生效；切人即掉的延奏仍在该角色离场时截断。"""
    from wwguide.planner.planner import _build_cycle, _segments_for

    five_seconds = [Step(op="liberation", label="爆发", key="r", duration=5.0,
                         damage=1.0, concerto=100.0)]
    main = make_char("main", "main_dps", rot=five_seconds)
    sub = make_char("sub", "sub_dps", buff=20, scope=scope, rot=five_seconds)

    plan = _build_cycle(_segments_for([sub, main], main), [sub, main])

    target_start, target_end = plan._seg_times[1]
    assert target_start == pytest.approx(5.3)
    assert target_end == pytest.approx(10.3)
    assert plan._buffs[0][1] == pytest.approx(target_start)
    assert plan._buffs[0][2] == pytest.approx(expected_end)


def test_trigger_time_uses_action_start():
    """同奏在按下触发动作那一刻拿到，而不是动作播完才拿到。"""
    from wwguide.planner.planner import _trigger_time

    assert _trigger_time([
        Step(op="liberation", label="R", key="r", duration=2.0),
    ]) == pytest.approx(0.0)
    assert _trigger_time([
        Step(op="attack", label="普攻", key="lmb", duration=1.5),
        Step(op="liberation", label="R", key="r", duration=2.0),
        Step(op="attack", label="普攻", key="lmb", duration=0.5),
    ]) == pytest.approx(1.5)


def test_double_intro_segments():
    """一轮吃两次变奏：主输出出现两次，第一次用短轴，第二次用完整轴。"""
    from wwguide.planner.planner import (_build_cycle, _double_orders,
                                         _segments_for)

    first = [Step(op="attack", label="垫一刀", key="lmb", duration=0.5,
                  damage=0.1)]
    main = make_char("main", "main_dps", double_intro=True, rot_first=first)
    sub = make_char("sub", "sub_dps", buff=20)

    orders = _double_orders([sub], main)
    assert orders
    assert all(sum(1 for c in o if c.id == "main") == 2 for o in orders)

    segments = _segments_for(orders[0], main)
    assert [s.char.id for s in segments] == ["sub", "main", "sub", "main"]
    assert segments[0].burst is False
    assert segments[-1].burst is True          # 主输出最后一次入场才是爆发段
    assert segments[1].steps is first

    plan = _build_cycle(segments, [main, sub])
    switches = [s for s in plan.steps if s.kind is StepKind.SWITCH]
    assert sum(1 for s in switches if s.to_char_id == "main") == 2
    # 切到主输出那两次都带变奏（队友先把协奏打满）
    assert all(s.intro for s in switches if s.to_char_id == "main")
    # 主输出第一次入场是短轴，不要求把协奏打满，所以切出去那次可能没有变奏
    first_out = next(s for s in switches if s.char_id == "main")
    assert first_out.intro is False


def test_no_intro_step_when_switch_has_no_concerto():
    """协奏没满就切人时不会触发变奏技：那一步不能排进轴里，协奏也不能算它。"""
    from wwguide.planner.planner import _build_cycle, _segments_for

    # 短轴只回 10 点协奏 → 切出去时没满 → 下一位入场没有变奏技
    first = [Step(op="intro", label="变奏技", key="none", duration=0.8,
                  damage=0.1, concerto=10),
             Step(op="attack", label="垫一刀", key="lmb", duration=0.5,
                  damage=0.1, concerto=10)]
    main = make_char("main", "main_dps", double_intro=True, rot_first=first,
                     rot=[Step(op="attack", label="普攻", key="lmb",
                               duration=1.0, damage=1.0, concerto=100)])
    sub = make_char("sub", "sub_dps", buff=20, rot=[
        Step(op="intro", label="变奏技", key="none", duration=0.8,
             damage=0.1, concerto=10),
        Step(op="attack", label="普攻", key="lmb", duration=1.0, damage=0.9,
             concerto=100),
    ])

    plan = _build_cycle(_segments_for([sub, main, sub, main], main),
                        [main, sub])
    switches = [s for s in plan.steps if s.kind is StepKind.SWITCH]
    first_out = next(s for s in switches if s.char_id == "main")   # 短轴那次
    assert first_out.intro is False

    # 紧跟在那次切人后面的那一段不能有变奏技
    index = plan.steps.index(first_out)
    following = plan.steps[index + 1]
    assert following.kind is StepKind.ACTION
    assert following.action.op != "intro"
    # 第二次入场（前面队友打满了）照样有变奏技
    assert any(s.action and s.action.op == "intro" for s in plan.steps)


def test_double_intro_plan_warns():
    """主输出两次入场时，轴上要有提示。"""
    from wwguide.planner.planner import _build_cycle, _segments_for

    first = [Step(op="attack", label="垫一刀", key="lmb", duration=0.5,
                  damage=0.1)]
    main = make_char("main", "main_dps", double_intro=True, rot_first=first)
    sub = make_char("sub", "sub_dps", buff=20)
    plan = _build_cycle(_segments_for([sub, main, sub, main], main),
                        [main, sub])
    assert sum(1 for s in plan.steps
               if s.kind is StepKind.SWITCH and s.to_char_id == "main") == 2


def test_concerto_padding_step_added():
    """这套轴打不满协奏时，切人前要补一段"普攻垫到协奏满"。"""
    main = make_char("main", "main_dps")
    sub = make_char("sub", "sub_dps", buff=20)
    plan = plan_team(["main", "sub"], roster_of(main, sub))
    pads = [s for s in plan.steps
            if s.kind is StepKind.ACTION and s.action
            and s.action.until == "con_full"]
    assert pads


def test_four_char_team_warns():
    chars = [make_char(f"c{i}", "sub_dps") for i in range(4)]
    plan = plan_team([c.id for c in chars], roster_of(*chars))
    assert any("最多 3 人" in w for w in plan.warnings)
    assert len(plan.team) == 3


def test_score_counts_both_unrolled_cycles_for_buff_waste():
    """两轮展开的延奏增益要与两轮展开的主输出窗口对齐。"""
    from wwguide.planner.planner import _score
    from wwguide.planner.rotation import TeamPlan

    main = make_char("main", "main_dps")
    sub = make_char("sub", "sub_dps", buff=20)
    plan = TeamPlan(team=["main", "sub"])
    plan.cycle_time = 12.0
    plan._seg_times = [(0.0, 1.0), (1.3, 11.7)]
    plan._segments = [("sub", False, 1.0), ("main", True, 10.0)]
    plan._burst = (1.3, 11.7)
    plan._buffs = [("sub", 1.3, 11.7)]

    _score_value, reasons = _score(plan, main, [main, sub])
    assert not any("被浪费" in reason for reason in reasons)


def _calibrate(monkeypatch, char_id, action, timeline):
    from wwguide.engine import timeline as timeline_module

    key = (char_id, action.op, action.label, action.until)
    monkeypatch.setitem(timeline_module._CALIBRATED_TIMELINES, key, timeline)


def test_effective_step_times_use_chain_switch_and_pad_contexts(monkeypatch):
    from wwguide.engine.timeline import ActionTimeline, timeline_for
    from wwguide.planner.planner import _effective_step_times, _segments_for

    action = Step(op="forte", label="E 窗口", key="e", duration=0.8,
                  damage=10.0, concerto=100.0)
    _calibrate(monkeypatch, "main", action, ActionTimeline(
        hit_start=0.2,
        hit_end=1.0,
        cancel_start=0.8,
        lock_end=0.5,
        preserve_damage=True,
        off_field_after_swap=True,
        confidence="medium",
    ))
    main = make_char("main", "main_dps", rot=[action])
    segment = _segments_for([main], main)[0]

    single = _effective_step_times(
        segment, [action], multi=False, padded=False)
    switched = _effective_step_times(
        segment, [action], multi=True, padded=False)
    padded = _effective_step_times(
        segment, [action], multi=True, padded=True)

    assert single[0][1] == pytest.approx(1.0)
    assert switched[0][1] == pytest.approx(0.5)
    assert padded[0][1] == pytest.approx(1.0)
    assert single[0][3] == "chain"
    assert switched[0][3] == "switch"
    assert padded[0][3] == "chain"
    assert timeline_for("main", action) is not None


def test_single_char_cycle_wraps_with_chain_not_off_field_switch(monkeypatch):
    from wwguide.engine.timeline import ActionTimeline

    action = Step(op="forte", label="E 窗口", key="e", duration=0.8,
                  damage=10.0, concerto=100.0)
    _calibrate(monkeypatch, "main", action, ActionTimeline(
        hit_start=0.2,
        hit_end=1.0,
        cancel_start=0.8,
        lock_end=0.5,
        preserve_damage=True,
        off_field_after_swap=True,
        confidence="medium",
    ))
    main = make_char("main", "main_dps", rot=[action])
    plan = plan_team(["main"], roster_of(main))

    assert len(plan.steps) == 1
    assert plan.steps[0].duration == pytest.approx(1.0)
    assert plan.cycle_time == pytest.approx(1.0)


def test_build_cycle_scores_effective_switch_damage(monkeypatch):
    from wwguide.engine.timeline import ActionTimeline
    from wwguide.planner.planner import (_build_cycle, _score,
                                         _segments_for)

    main_action = Step(op="forte", label="E 窗口", key="e", duration=2.0,
                       damage=10.0, concerto=100.0)
    sub_action = Step(op="attack", label="普攻", key="lmb", duration=2.0,
                      damage=5.0, concerto=100.0)
    _calibrate(monkeypatch, "main", main_action, ActionTimeline(
        hit_start=0.2,
        hit_end=1.0,
        cancel_start=0.5,
        lock_end=0.4,
        confidence="high",
    ))
    main = make_char("main", "main_dps", rot=[main_action])
    sub = make_char("sub", "sub_dps", rot=[sub_action], buff=10)
    team = [main, sub]
    plan = _build_cycle(_segments_for(team, main), team)

    assert plan.steps[0].duration == pytest.approx(0.4)
    assert plan.cycle_time == pytest.approx(0.4 + 0.3 + 2.0 + 0.3)
    assert plan._segments[0] == ("main", True, pytest.approx(2.5))
    assert plan._segments[1] == ("sub", False, pytest.approx(5.0))

    effective_score, _ = _score(plan, main, team)
    plan._segments[0] = ("main", True, 10.0)
    raw_score, _ = _score(plan, main, team)
    assert effective_score < raw_score


def test_build_cycle_off_field_switch_keeps_full_damage(monkeypatch):
    from wwguide.engine.timeline import ActionTimeline
    from wwguide.planner.planner import _build_cycle, _segments_for

    action = Step(op="forte", label="E 窗口", key="e", duration=0.8,
                  damage=10.0, concerto=100.0)
    _calibrate(monkeypatch, "main", action, ActionTimeline(
        hit_start=0.2,
        hit_end=1.0,
        cancel_start=0.8,
        lock_end=0.5,
        preserve_damage=True,
        off_field_after_swap=True,
        confidence="medium",
    ))
    main = make_char("main", "main_dps", rot=[action])
    sub = make_char("sub", "sub_dps", rot=[
        Step(op="attack", label="普攻", key="lmb", duration=1.0,
             damage=1.0, concerto=100.0),
    ])
    plan = _build_cycle(_segments_for([main, sub], main), [main, sub])

    assert plan.steps[0].duration == pytest.approx(0.5)
    assert plan._segments[0] == ("main", True, pytest.approx(10.0))
    assert plan.cycle_time == pytest.approx(0.5 + 0.3 + 1.0 + 0.3)


def test_build_cycle_waits_for_preserved_hit_end_above_duration(monkeypatch):
    from wwguide.engine.timeline import ActionTimeline
    from wwguide.planner.planner import _build_cycle, _segments_for

    action = Step(op="forte", label="E 窗口", key="e", duration=0.6,
                  damage=10.0, concerto=100.0)
    _calibrate(monkeypatch, "main", action, ActionTimeline(
        hit_start=0.2,
        hit_end=1.0,
        cancel_start=0.8,
        lock_end=0.8,
        preserve_damage=True,
        confidence="medium",
    ))
    main = make_char("main", "main_dps", rot=[action])
    sub = make_char("sub", "sub_dps", rot=[
        Step(op="attack", label="普攻", key="lmb", duration=1.0,
             damage=1.0, concerto=100.0),
    ])
    plan = _build_cycle(_segments_for([main, sub], main), [main, sub])

    assert plan.steps[0].duration == pytest.approx(1.0)
    assert plan._segments[0] == ("main", True, pytest.approx(10.0))
    assert plan.cycle_time == pytest.approx(1.0 + 0.3 + 1.0 + 0.3)


def test_trigger_time_uses_calibrated_chain_window(monkeypatch):
    from wwguide.engine.timeline import ActionTimeline
    from wwguide.planner.planner import _trigger_time

    first = Step(op="attack", label="普攻", key="lmb", duration=1.5)
    liberation = Step(op="liberation", label="R", key="r", duration=1.0)
    _calibrate(monkeypatch, "main", first, ActionTimeline(
        cancel_start=0.5,
        lock_end=0.2,
        confidence="high",
    ))
    assert _trigger_time([first, liberation], "main") == pytest.approx(0.5)


def test_build_cycle_orders_action_then_pad_then_switch():
    from wwguide.planner.planner import _build_cycle, _segments_for

    main = make_char("main", "main_dps", con=0.5, rot=[
        Step(op="attack", label="主输出普攻", key="lmb", duration=2.0,
             damage=10.0, concerto=50.0),
    ])
    sub = make_char("sub", "sub_dps", con=0.5, buff=10, rot=[
        Step(op="attack", label="副输出普攻", key="lmb", duration=2.0,
             damage=5.0, concerto=50.0),
    ])
    plan = _build_cycle(_segments_for([main, sub], main), [main, sub])

    assert [step.kind for step in plan.steps] == [
        StepKind.ACTION,
        StepKind.ACTION,
        StepKind.SWITCH,
        StepKind.ACTION,
        StepKind.ACTION,
        StepKind.SWITCH,
    ]
    assert plan.steps[1].action.until == "con_full"
    assert plan.steps[4].action.until == "con_full"
    assert plan.steps[0].duration == pytest.approx(2.0)
    assert plan.steps[1].duration == pytest.approx(4.4)
    assert plan._seg_times[0] == pytest.approx((0.0, 6.4))
    assert plan._seg_times[1] == pytest.approx((6.7, 13.1))
    assert plan.cycle_time == pytest.approx(13.4)


def test_single_char_only_intro_does_not_fall_back_to_field_time():
    main = make_char("main", "main_dps", rot=[
        Step(op="intro", label="变奏技", key="none", duration=0.8,
             damage=0.1, concerto=10.0),
    ])
    plan = plan_team(["main"], roster_of(main))

    assert plan.steps == []
    assert plan.cycle_time == pytest.approx(0.0)


def test_low_confidence_calibration_keeps_legacy_durations(monkeypatch):
    from wwguide.engine.timeline import ActionTimeline

    first = Step(op="attack", label="一", key="lmb", duration=1.0,
                 damage=1.0, concerto=100.0)
    second = Step(op="attack", label="二", key="lmb", duration=2.0,
                  damage=1.0, concerto=100.0)
    low = ActionTimeline(
        hit_end=5.0,
        cancel_start=0.2,
        lock_end=0.1,
        preserve_damage=True,
        confidence="low",
    )
    _calibrate(monkeypatch, "main", first, low)
    _calibrate(monkeypatch, "main", second, low)
    main = make_char("main", "main_dps", rot=[first, second])
    plan = plan_team(["main"], roster_of(main))

    assert [step.duration for step in plan.steps] == [1.0, 2.0]
    assert plan.cycle_time == pytest.approx(3.0)
