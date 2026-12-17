import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from wwguide.engine.coach import CoachEngine, StepStatus
from wwguide.planner.rotation import PlanStep, StepKind, TeamPlan
from wwguide.roster.loader import Roster, Step
from wwguide.vision.state import GameState, SkillState


def skill(ready=False, cooling=False, conf=0.9):
    return SkillState(ready=ready, on_cooldown=cooling, confidence=conf)


def state(index=0, ready=True, cooling=False, hud=True, con=0.0):
    return GameState(
        hud_visible=hud,
        current_index=index,
        concerto=con,
        concerto_confidence=0.9 if con else 0.0,
        skills={k: skill(ready=ready, cooling=cooling)
                for k in ("resonance", "echo", "liberation")},
    )


def plan_of(steps, team=("a", "b")):
    return TeamPlan(team=list(team), steps=steps, loop_from=0)


def test_switch_step_detects_current_char():
    steps = [PlanStep(kind=StepKind.SWITCH, to_char_id="b", switch_key="2",
                      label="切到 B", duration=0.3)]
    engine = CoachEngine(plan=plan_of(steps), roster=Roster())
    engine.update(state(index=0))
    assert engine.current.index == 0
    engine.update(state(index=1))
    assert engine.current.index == 0  # 循环回到 0
    assert engine.loops == 1


def test_switch_step_uses_hud_slot():
    """头像位不是 0/1 时（自动识别只认出第 1、3 格），切人判定要按真实头像位。"""
    steps = [PlanStep(kind=StepKind.SWITCH, to_char_id="b", switch_key="3",
                      label="切到 B", duration=0.3)]
    plan = TeamPlan(team=["a", "b"], steps=steps, loop_from=0, slots=[0, 2])
    engine = CoachEngine(plan=plan, roster=Roster())
    engine.update(state(index=0))
    assert engine.current.index == 0
    engine.update(state(index=1))      # 第 2 格不是 B
    assert engine.current.index == 0
    engine.update(state(index=2))      # 第 3 格才是 B
    assert engine.loops == 1


def test_skill_step_advances_on_cooldown():
    action = Step(op="skill", label="E", key="e", duration=0.5)
    steps = [PlanStep(kind=StepKind.ACTION, char_id="a", action=action,
                      label="E", duration=0.5)]
    engine = CoachEngine(plan=plan_of(steps), roster=Roster())
    engine.update(state(ready=True))    # 记录基线：可用
    engine.update(state(ready=False, cooling=True))  # 变成冷却 → 完成
    assert engine.loops == 1


def test_attack_step_advances_on_time():
    action = Step(op="attack", label="普攻", key="lmb", duration=0.05)
    steps = [PlanStep(kind=StepKind.ACTION, char_id="a", action=action,
                      label="普攻", duration=0.05)]
    engine = CoachEngine(plan=plan_of(steps), roster=Roster())
    engine.update(state())
    import time
    time.sleep(0.06)
    engine.update(state())
    assert engine.loops == 1


def test_hud_hidden_blocks_progress():
    action = Step(op="attack", label="普攻", key="lmb", duration=0.01)
    steps = [PlanStep(kind=StepKind.ACTION, char_id="a", action=action,
                      label="普攻", duration=0.01)]
    engine = CoachEngine(plan=plan_of(steps), roster=Roster())
    import time
    time.sleep(0.02)
    progress = engine.update(state(hud=False))
    assert progress.index == 0
    assert "动画" in progress.warn


def test_skip_and_prev():
    steps = [
        PlanStep(kind=StepKind.ACTION, char_id="a",
                 action=Step(op="attack", label="1", key="lmb", duration=9),
                 label="1", duration=9),
        PlanStep(kind=StepKind.ACTION, char_id="b",
                 action=Step(op="attack", label="2", key="lmb", duration=9),
                 label="2", duration=9),
    ]
    engine = CoachEngine(plan=plan_of(steps), roster=Roster())
    engine.skip()
    assert engine.current.index == 1
    engine.prev_step()
    assert engine.current.index == 0
    engine.restart()
    assert engine.current.index == 0


def test_until_con_full():
    action = Step(op="wait", label="攒协奏", key="none", duration=5.0,
                  until="con_full")
    steps = [PlanStep(kind=StepKind.ACTION, char_id="a", action=action,
                      label="攒协奏", duration=5.0)]
    engine = CoachEngine(plan=plan_of(steps), roster=Roster())
    engine.update(state(con=0.5))
    assert engine.loops == 0
    engine.update(state(con=1.0))
    assert engine.loops == 1


def test_loop_wraps_to_loop_from():
    steps = [
        PlanStep(kind=StepKind.ACTION, char_id="a",
                 action=Step(op="attack", label="1", key="lmb", duration=0.01),
                 label="1", duration=0.01),
        PlanStep(kind=StepKind.ACTION, char_id="b",
                 action=Step(op="attack", label="2", key="lmb", duration=0.01),
                 label="2", duration=0.01),
        PlanStep(kind=StepKind.ACTION, char_id="a",
                 action=Step(op="attack", label="3", key="lmb", duration=0.01),
                 label="3", duration=0.01),
    ]
    plan = TeamPlan(team=["a", "b"], steps=steps, loop_from=1)
    engine = CoachEngine(plan=plan, roster=Roster())
    engine.skip()
    engine.skip()
    # 走完最后一步（index 2）后回到 loop_from=1，而不是 0
    assert engine.current.index == 2
    engine.skip()
    assert engine.current.index == 1
    assert engine.loops == 1


def test_upcoming_previews():
    steps = [PlanStep(kind=StepKind.ACTION, char_id="a",
                      action=Step(op="attack", label=str(i), key="lmb",
                                  duration=1), label=str(i), duration=1)
             for i in range(4)]
    engine = CoachEngine(plan=plan_of(steps), roster=Roster())
    assert len(engine.upcoming(3)) == 3


def test_hud_flicker_does_not_skip_switch():
    """HUD 短暂消失又恢复（入场动画）时，不能误判成切人成功。"""
    steps = [PlanStep(kind=StepKind.SWITCH, to_char_id="b", switch_key="2",
                      label="切到 B", duration=0.3)]
    engine = CoachEngine(plan=plan_of(steps), roster=Roster())
    for _ in range(3):
        engine.update(state(hud=False, index=-1))
    assert engine.current.index == 0
    assert engine.loops == 0


def test_unknown_current_char_does_not_advance():
    """认不出在场角色时不推进，而不是猜一个。"""
    steps = [PlanStep(kind=StepKind.SWITCH, to_char_id="b", switch_key="2",
                      label="切到 B", duration=0.3)]
    engine = CoachEngine(plan=plan_of(steps), roster=Roster())
    progress = engine.update(state(index=-1))
    assert progress.index == 0
    assert "识别不到" in progress.warn


def test_skill_already_on_cooldown_does_not_hang():
    """技能一开始就在冷却：直接跳过，不再等 1.2s 超时。"""
    action = Step(op="skill", label="E", key="e", duration=0.5)
    steps = [PlanStep(kind=StepKind.ACTION, char_id="a", action=action,
                      label="E", duration=0.5)]
    engine = CoachEngine(plan=plan_of(steps), roster=Roster())
    engine.update(state(ready=False, cooling=True))
    assert engine.loops == 1


def test_skill_unavailable_without_cooldown_still_waits():
    """图标既没亮也没读到冷却数字（识别不稳）时不要乱跳。"""
    action = Step(op="skill", label="E", key="e", duration=0.5)
    steps = [PlanStep(kind=StepKind.ACTION, char_id="a", action=action,
                      label="E", duration=0.5)]
    engine = CoachEngine(plan=plan_of(steps), roster=Roster())
    engine.update(state(ready=False, cooling=False))
    assert engine.loops == 0
    import time
    time.sleep(1.3)
    engine.update(state(ready=False, cooling=False))
    assert engine.loops == 1


def test_hold_skill_waits_for_policy_window(monkeypatch):
    """长按技能按下即进冷却时，教练不能早于策略按住窗口推进。"""
    from wwguide.engine import policy as policy_mod
    from wwguide.engine.policy import CharacterPolicy, InputPattern

    class HoldPolicy(CharacterPolicy):
        def pattern_for(self, step):
            return InputPattern("hold", "e", 0.8)

    monkeypatch.setitem(policy_mod.POLICY_REGISTRY, "a", HoldPolicy())
    action = Step(op="skill", label="长按 E", key="e", duration=0.2)
    steps = [PlanStep(kind=StepKind.ACTION, char_id="a", action=action,
                      label="长按 E", duration=0.2)]
    engine = CoachEngine(plan=plan_of(steps), roster=Roster())
    assert engine.current.timeout >= 0.8
    engine.update(state(ready=True))
    engine.update(state(ready=False, cooling=True))
    assert engine.loops == 0
    engine.current.started_at -= 0.85
    engine.current.attempt_started_at -= 0.85
    engine.update(state(ready=False, cooling=True))
    assert engine.loops == 1


def test_used_skill_waits_for_recovery_before_confirming_next_use(monkeypatch):
    from wwguide.engine import policy as policy_mod
    from wwguide.engine.policy import CharacterPolicy, InputPattern

    class HoldPolicy(CharacterPolicy):
        def pattern_for(self, step):
            return InputPattern("hold", "e", 0.8)

    monkeypatch.setitem(policy_mod.POLICY_REGISTRY, "a", HoldPolicy())
    action = Step(op="skill", label="长按 E", key="e", duration=0.2)
    steps = [PlanStep(kind=StepKind.ACTION, char_id="a", action=action,
                      label="长按 E", duration=0.2)]
    engine = CoachEngine(plan=plan_of(steps), roster=Roster())
    engine._skill_used.add(("a", "resonance"))
    engine.current.started_at -= 1.0
    progress = engine.update(state(ready=False, cooling=True))
    assert progress.index == 0
    assert "等待恢复" in progress.hint
    progress = engine.update(state(ready=True))
    assert progress.attempts == 1
    assert engine.current.index == 0
    engine.update(state(ready=False, cooling=True))
    assert engine.current.index == 0
    engine.current.attempt_started_at -= 0.85
    engine.update(state(ready=False, cooling=True))
    assert engine.loops == 1


def test_repeated_hold_skill_waits_for_retry_window(monkeypatch):
    from wwguide.engine import policy as policy_mod
    from wwguide.engine.policy import CharacterPolicy, InputPattern

    class HoldPolicy(CharacterPolicy):
        def pattern_for(self, step):
            return InputPattern("hold", "e", 0.8)

    monkeypatch.setitem(policy_mod.POLICY_REGISTRY, "a", HoldPolicy())
    action = Step(op="skill", label="长按 E", key="e", duration=0.2)
    steps = [PlanStep(kind=StepKind.ACTION, char_id="a", action=action,
                      label="长按 E", duration=0.2)]
    engine = CoachEngine(plan=plan_of(steps), roster=Roster())
    engine._skill_used.add(("a", "resonance"))
    engine.current.started_at -= 1.0
    engine.update(state(ready=False, cooling=True))
    progress = engine.update(state(ready=True))
    assert progress.attempts == 1
    engine.update(state(ready=False, cooling=True))
    assert engine.loops == 0
    engine.current.attempt_started_at -= 0.85
    engine.update(state(ready=False, cooling=True))
    assert engine.loops == 1


def test_skill_baseline_recovers_from_unknown_to_ready():
    action = Step(op="skill", label="E", key="e", duration=0.5)
    steps = [PlanStep(kind=StepKind.ACTION, char_id="a", action=action,
                      label="E", duration=0.5)]
    engine = CoachEngine(plan=plan_of(steps), roster=Roster())
    engine.update(state(ready=False, cooling=False))
    engine.update(state(ready=True, cooling=False))
    engine.update(state(ready=False, cooling=True))
    assert engine.loops == 1


def test_skill_timeout_does_not_mark_unconfirmed_skill_used():
    action = Step(op="skill", label="E", key="e", duration=0.5)
    steps = [PlanStep(kind=StepKind.ACTION, char_id="a", action=action,
                      label="E", duration=0.5)]
    engine = CoachEngine(plan=plan_of(steps), roster=Roster())
    engine.update(state(ready=True))
    engine.current.started_at -= 2.0
    engine.update(state(ready=True))
    assert engine.loops == 1
    assert ("a", "resonance") not in engine._skill_used


def test_unknown_cooldown_timeout_does_not_mark_skill_used():
    action = Step(op="skill", label="E", key="e", duration=0.5)
    steps = [PlanStep(kind=StepKind.ACTION, char_id="a", action=action,
                      label="E", duration=0.5)]
    engine = CoachEngine(plan=plan_of(steps), roster=Roster())
    engine.update(state(ready=False, cooling=False))
    engine.update(state(ready=False, cooling=True))
    engine.current.started_at -= 2.0
    engine.update(state(ready=False, cooling=True))
    assert engine.loops == 1
    assert ("a", "resonance") not in engine._skill_used


def test_skill_used_survives_navigation_and_clears_on_restart():
    action = Step(op="skill", label="E", key="e", duration=0.5)
    steps = [
        PlanStep(kind=StepKind.ACTION, char_id="a", action=action,
                 label="E", duration=0.5),
        PlanStep(kind=StepKind.ACTION, char_id="b",
                 action=Step(op="attack", label="普攻", key="lmb",
                             duration=0.5), label="普攻", duration=0.5),
    ]
    engine = CoachEngine(plan=plan_of(steps), roster=Roster())
    engine.update(state(ready=True))
    engine.update(state(ready=False, cooling=True))
    assert ("a", "resonance") in engine._skill_used
    engine.prev_step()
    assert ("a", "resonance") in engine._skill_used
    engine.skip()
    assert ("a", "resonance") in engine._skill_used
    engine.restart()
    assert not engine._skill_used


def test_hold_skill_without_until_waits_policy_window(monkeypatch):
    from wwguide.engine import policy as policy_mod
    from wwguide.engine.policy import CharacterPolicy, InputPattern

    class HoldPolicy(CharacterPolicy):
        def pattern_for(self, step):
            return InputPattern("hold", "e", 1.2)

    monkeypatch.setitem(policy_mod.POLICY_REGISTRY, "a", HoldPolicy())
    action = Step(op="forte", label="长按 E", key="e", duration=0.2)
    steps = [PlanStep(kind=StepKind.ACTION, char_id="a", action=action,
                      label="长按 E", duration=0.2)]
    engine = CoachEngine(plan=plan_of(steps), roster=Roster())
    engine.update(state(ready=True))
    engine.current.started_at -= 0.5
    engine.update(state())
    assert engine.loops == 0
    engine.current.started_at -= 0.8
    engine.update(state())
    assert engine.loops == 1


def test_hold_skill_with_until_completes_on_condition(monkeypatch):
    from wwguide.engine import policy as policy_mod
    from wwguide.engine.policy import CharacterPolicy, InputPattern

    class HoldPolicy(CharacterPolicy):
        def pattern_for(self, step):
            return InputPattern("hold", "e", 3.0)

    monkeypatch.setitem(policy_mod.POLICY_REGISTRY, "a", HoldPolicy())
    action = Step(op="skill", label="长按 E", key="e", duration=0.5,
                  until="forte_empty")
    steps = [PlanStep(kind=StepKind.ACTION, char_id="a", action=action,
                      label="长按 E", duration=0.5)]
    engine = CoachEngine(plan=plan_of(steps), roster=Roster())
    assert engine.current.timeout == 3.0

    def st(forte):
        return GameState(hud_visible=True, current_index=0, forte=forte,
                         forte_confidence=0.9,
                         skills={k: skill(ready=False, cooling=True)
                                 for k in ("resonance", "echo", "liberation")})

    engine.update(st(1.0))
    engine.update(st(0.0))
    assert engine.loops == 0
    engine.update(st(0.0))
    assert engine.loops == 1
    assert ("a", "resonance") in engine._skill_used


def test_used_hold_skill_timeout_keeps_cooldown_margin(monkeypatch):
    from wwguide.engine import policy as policy_mod
    from wwguide.engine.policy import CharacterPolicy, InputPattern

    class HoldPolicy(CharacterPolicy):
        def pattern_for(self, step):
            return InputPattern("hold", "e", 2.5)

    monkeypatch.setitem(policy_mod.POLICY_REGISTRY, "a", HoldPolicy())
    action = Step(op="skill", label="长按 E", key="e", duration=0.5,
                  until="forte_empty")
    steps = [PlanStep(kind=StepKind.ACTION, char_id="a", action=action,
                      label="长按 E", duration=0.5)]
    engine = CoachEngine(plan=plan_of(steps), roster=Roster())
    engine.skip()
    assert engine.loops == 1
    assert ("a", "resonance") in engine._skill_used
    assert engine.current.timeout >= 8.0 + 2.5


def test_hold_skill_until_timeout_does_not_mark_skill_used(monkeypatch):
    from wwguide.engine import policy as policy_mod
    from wwguide.engine.policy import CharacterPolicy, InputPattern

    class HoldPolicy(CharacterPolicy):
        def pattern_for(self, step):
            return InputPattern("hold", "e", 2.5)

    monkeypatch.setitem(policy_mod.POLICY_REGISTRY, "a", HoldPolicy())
    action = Step(op="skill", label="长按 E", key="e", duration=0.5,
                  until="forte_empty")
    steps = [PlanStep(kind=StepKind.ACTION, char_id="a", action=action,
                      label="长按 E", duration=0.5)]
    engine = CoachEngine(plan=plan_of(steps), roster=Roster())
    engine.update(state())
    engine.current.started_at -= 3.0
    engine.update(state())
    assert engine.loops == 1
    assert ("a", "resonance") not in engine._skill_used


def test_hold_skill_with_until_waits_for_safe_window(monkeypatch):
    from wwguide.engine import policy as policy_mod
    from wwguide.engine.policy import CharacterPolicy, InputPattern

    class HoldPolicy(CharacterPolicy):
        def pattern_for(self, step):
            return InputPattern("hold", "e", 2.0)

    monkeypatch.setitem(policy_mod.POLICY_REGISTRY, "a", HoldPolicy())
    action = Step(op="skill", label="长按 E", key="e", duration=0.5,
                  until="forte_empty")
    steps = [PlanStep(kind=StepKind.ACTION, char_id="a", action=action,
                      label="长按 E", duration=0.5)]
    engine = CoachEngine(plan=plan_of(steps), roster=Roster())

    def st(forte):
        return GameState(hud_visible=True, current_index=0, forte=forte,
                         forte_confidence=0.9,
                         skills={k: skill(ready=False, cooling=True)
                                 for k in ("resonance", "echo", "liberation")})

    engine.update(st(1.0))
    engine.current.started_at -= 0.8
    engine.update(st(1.0))
    assert engine.loops == 0
    engine.current.started_at -= 1.3
    progress = engine.update(st(1.0))
    assert progress.index == 0
    assert engine.loops == 1
    assert "超时" in engine.current.warn


def test_timeout_sets_warning():
    action = Step(op="skill", label="E", key="e", duration=0.5)
    steps = [PlanStep(kind=StepKind.ACTION, char_id="a", action=action,
                      label="E", duration=0.5)]
    engine = CoachEngine(plan=plan_of(steps), roster=Roster())
    engine.update(state(ready=True))
    import time
    time.sleep(2.7)   # 超过默认超时（max(0.5*3, 0.5+2) = 2.5s）
    progress = engine.update(state(ready=True))   # 一直可用 = 玩家没按
    # 技能类步骤超时后会自动推进到下一步（回到 index 0，loops +1）
    assert engine.loops == 1


def test_liberation_stuck_shows_landing_hint():
    action = Step(op="liberation", label="R 解放", key="r", duration=1.5)
    steps = [PlanStep(kind=StepKind.ACTION, char_id="a", action=action,
                      label="R 解放", duration=1.5)]
    engine = CoachEngine(plan=plan_of(steps), roster=Roster())
    engine.update(state(ready=True))
    import time
    time.sleep(0.4)
    progress = engine.update(state(ready=True))
    assert "下落" in progress.hint


def test_forte_empty_uses_character_reading(monkeypatch):
    """有可靠的回路条读数时，forte_empty 由画面读数提前判定，不按估算时长硬等。"""
    from wwguide.vision.state import GameState

    action = Step(op="forte", label="按住左键 末路见行", key="lmb_hold",
                  duration=1.3, until="forte_empty")
    steps = [PlanStep(kind=StepKind.ACTION, char_id="carlotta",
                      action=action, label="末路见行", duration=1.3)]
    engine = CoachEngine(plan=plan_of(steps, team=("carlotta", "b")),
                         roster=Roster())

    def st(forte):
        return GameState(hud_visible=True, current_index=0,
                         concerto_confidence=0.9, forte=forte,
                         forte_confidence=0.8,
                         skills={k: skill() for k in
                                 ("resonance", "echo", "liberation")})

    engine.update(st(1.0))            # 基线：有回路
    assert engine.loops == 0
    engine.update(st(0.0))            # 第一帧读到空：再确认一帧防抖
    assert engine.loops == 0
    engine.update(st(0.0))            # 连续两帧为空 → 完成
    assert engine.loops == 1


def test_forte_empty_waits_for_reading_past_estimated_duration():
    """读数可靠时，长按动作要等回路条真的读空，不按估算时长截断。"""
    action = Step(op="forte", label="末路见行", key="lmb_hold",
                  duration=0.05, until="forte_empty")
    steps = [PlanStep(kind=StepKind.ACTION, char_id="a", action=action,
                      label="末路见行", duration=0.05)]
    engine = CoachEngine(plan=plan_of(steps), roster=Roster())

    def st(forte):
        return GameState(hud_visible=True, current_index=0, forte=forte,
                         forte_confidence=0.8,
                         skills={k: skill() for k in
                                 ("resonance", "echo", "liberation")})

    engine.update(st(1.0))            # 基线：有回路（满）
    import time
    time.sleep(0.08)                  # 超过估算时长 0.05s
    engine.update(st(0.5))            # 条还没空 → 不推进
    assert engine.loops == 0
    engine.update(st(0.0))            # 第一帧读空
    assert engine.loops == 0
    engine.update(st(0.0))            # 连续两帧读空 → 完成
    assert engine.loops == 1


def test_forte_empty_accepts_noisy_ratio_bar():
    """比例条读不到绝对 0（有噪声）时按相对峰值判空。"""
    action = Step(op="attack", label="蔓舞 4", key="lmb_hold",
                  duration=2.0, until="forte_empty")
    steps = [PlanStep(kind=StepKind.ACTION, char_id="camellya", action=action,
                      label="蔓舞 4", duration=2.0)]
    engine = CoachEngine(plan=plan_of(steps, team=("camellya", "b")),
                         roster=Roster())

    def st(forte):
        return GameState(hud_visible=True, current_index=0, forte=forte,
                         forte_confidence=0.7,
                         skills={k: skill() for k in
                                 ("resonance", "echo", "liberation")})

    engine.update(st(0.9))
    assert engine.loops == 0
    engine.update(st(0.05))           # 0.05 <= 0.9*0.1 → 算空（第一帧）
    assert engine.loops == 0
    engine.update(st(0.05))           # 连续两帧 → 完成
    assert engine.loops == 1


def test_forte_empty_hold_uses_safe_timeout_without_reading():
    action = Step(op="forte", label="重击", key="lmb_hold",
                  duration=0.05, until="forte_empty")
    steps = [PlanStep(kind=StepKind.ACTION, char_id="a", action=action,
                      label="重击", duration=0.05)]
    engine = CoachEngine(plan=plan_of(steps), roster=Roster())
    engine.update(state())
    engine.current.started_at -= 2.1
    engine.update(state())
    assert engine.loops == 1
    assert "超时" in engine.current.warn


def test_until_con_full_falls_back_to_duration_when_ring_unreadable():
    """协奏环读不出来（置信度 0）时，垫刀按估算时长结束，不等到超时。"""
    action = Step(op="wait", label="普攻垫到协奏满", key="lmb", duration=0.05,
                  until="con_full")
    steps = [PlanStep(kind=StepKind.ACTION, char_id="a", action=action,
                      label="垫刀", duration=0.05)]
    engine = CoachEngine(plan=plan_of(steps), roster=Roster())
    engine.update(state(con=0.0))          # 置信度 0，且没满
    assert engine.current.index == 0
    import time
    time.sleep(0.06)
    engine.update(state(con=0.0))          # 估算时长到了 → 推进
    assert engine.loops == 1
    assert engine.current.warn == ""


def test_skill_waits_before_fragile_tap_next_step():
    """技能进冷却后，若下一步是跳跃这类单发输入，要等本步时长过完再推进（防按在动画锁里被吞）。"""
    skill_step = PlanStep(kind=StepKind.ACTION, char_id="a",
                          action=Step(op="skill", label="E 示我璀璨", key="e",
                                      duration=1.5),
                          label="E 示我璀璨", duration=1.5)
    jump_step = PlanStep(kind=StepKind.ACTION, char_id="a",
                         action=Step(op="jump", label="空格 跳跃", key="space",
                                     duration=0.3),
                         label="空格 跳跃", duration=0.3)
    engine = CoachEngine(plan=plan_of([skill_step, jump_step]), roster=Roster())
    engine.update(state(ready=True))
    progress = engine.update(state(ready=False, cooling=True))
    assert progress.index == 0
    engine.current.started_at -= 1.6
    engine.current.attempt_started_at -= 1.6
    progress = engine.update(state(ready=False, cooling=True))
    assert progress.index == 1


def test_repeated_skill_waits_before_fragile_step_after_recovery():
    skill_step = PlanStep(kind=StepKind.ACTION, char_id="a",
                          action=Step(op="skill", label="E", key="e",
                                      duration=1.5),
                          label="E", duration=1.5)
    jump_step = PlanStep(kind=StepKind.ACTION, char_id="a",
                         action=Step(op="jump", label="空格 跳跃", key="space",
                                     duration=0.3),
                         label="空格 跳跃", duration=0.3)
    engine = CoachEngine(plan=plan_of([skill_step, jump_step]), roster=Roster())
    engine._skill_used.add(("a", "resonance"))
    engine.current.started_at -= 1.0
    engine.update(state(ready=False, cooling=True))
    progress = engine.update(state(ready=True))
    assert progress.attempts == 1
    progress = engine.update(state(ready=False, cooling=True))
    assert progress.index == 0
    assert progress.elapsed >= 1.0
    engine.current.attempt_started_at -= 1.6
    progress = engine.update(state(ready=False, cooling=True))
    assert progress.index == 1


def test_skill_advances_early_before_streamed_attack():
    """下一步是连点普攻（会重发）时，技能一进冷却就提前推进，不等满时长。"""
    skill_step = PlanStep(kind=StepKind.ACTION, char_id="a",
                          action=Step(op="skill", label="E", key="e",
                                      duration=1.5),
                          label="E", duration=1.5)
    attack_step = PlanStep(kind=StepKind.ACTION, char_id="a",
                           action=Step(op="attack", label="普攻", key="lmb",
                                       duration=0.4),
                           label="普攻", duration=0.4)
    engine = CoachEngine(plan=plan_of([skill_step, attack_step]), roster=Roster())
    engine.update(state(ready=True))
    progress = engine.update(state(ready=False, cooling=True))
    assert progress.index == 1


def test_until_step_auto_advances_on_timeout():
    """until 步骤一直检测不到（例如图标读数坏了）时超时自动推进，不能卡死整个轴。"""
    action = Step(op="wait", label="等解放", key="none", duration=0.5,
                  until="lib_ready")
    steps = [
        PlanStep(kind=StepKind.ACTION, char_id="a", action=action,
                 label="等解放", duration=0.5),
        PlanStep(kind=StepKind.ACTION, char_id="a",
                 action=Step(op="attack", label="普攻", key="lmb", duration=0.05),
                 label="普攻", duration=0.05),
    ]
    engine = CoachEngine(plan=plan_of(steps), roster=Roster())
    engine.update(state(ready=False))      # 解放一直不可用 → until 不成立
    assert engine.current.index == 0
    engine.current.started_at -= 3.0       # 超过超时 max(0.5*3, 0.5+2)=2.5s
    progress = engine.update(state(ready=False))
    assert progress.index == 1
    assert "超时" in progress.warn


def test_empty_plan_rejected():
    with pytest.raises(ValueError):
        CoachEngine(plan=TeamPlan(team=["a"], steps=[]), roster=Roster())


def test_hud_hidden_time_does_not_count_toward_duration():
    """HUD 消失（大招/入场动画）期间步骤计时冻结，恢复后不能立刻超时推进。"""
    action = Step(op="attack", label="普攻", key="lmb", duration=0.2)
    steps = [PlanStep(kind=StepKind.ACTION, char_id="a", action=action,
                      label="普攻", duration=0.2)]
    engine = CoachEngine(plan=plan_of(steps), roster=Roster())
    engine.update(state(hud=True))
    import time
    time.sleep(0.08)
    engine.update(state(hud=False, index=-1))    # 动画开始，冻结计时
    time.sleep(0.12)
    engine.update(state(hud=False, index=-1))
    engine.update(state(hud=True))
    assert engine.loops == 0                     # 冻结的 0.12s 不能计入 0.2s 时长
    time.sleep(0.15)
    engine.update(state(hud=True))
    assert engine.loops == 1


def test_follow_user_switch_reanchors_next_step():
    """用户提前切到别的角色（合轴）持续一小会儿后，下一步提示要跟到新角色身上。"""
    steps = [
        PlanStep(kind=StepKind.ACTION, char_id="a",
                 action=Step(op="attack", label="A 的普攻", key="lmb", duration=9),
                 label="A 的普攻", duration=9),
        PlanStep(kind=StepKind.ACTION, char_id="b",
                 action=Step(op="attack", label="B 的普攻", key="lmb", duration=9),
                 label="B 的普攻", duration=9),
    ]
    engine = CoachEngine(plan=plan_of(steps), roster=Roster())
    engine.update(state(index=1))                # 第一次发现偏离：先记时间
    assert engine.current.index == 0
    import time
    time.sleep(0.3)
    progress = engine.update(state(index=1))
    assert progress.index == 1
    assert progress.hint == "已跟随你切到的角色"


def test_last_attack_before_switch_cancels_tail():
    """切人前最后一段普攻可以提前结束（后摇由切人动画接手，合轴）。"""
    attack = PlanStep(kind=StepKind.ACTION, char_id="a",
                      action=Step(op="attack", label="普攻", key="lmb", duration=0.5),
                      label="普攻", duration=0.5)
    switch = PlanStep(kind=StepKind.SWITCH, char_id="a", to_char_id="b",
                      switch_key="2", label="切到 B", duration=0.3)
    engine = CoachEngine(plan=plan_of([attack, switch]), roster=Roster())
    import time
    time.sleep(0.32)                 # 超过 0.5-0.25=0.25，但还没到原本的 0.5s
    engine.update(state(index=0))
    assert engine.current.index == 1  # 已经进入切人步骤


def test_attack_before_skill_cancels_tail():
    """普攻后摇可以用下一个技能取消（合轴），不用等满估算时长。"""
    attack = PlanStep(kind=StepKind.ACTION, char_id="a",
                      action=Step(op="attack", label="普攻", key="lmb", duration=0.5),
                      label="普攻", duration=0.5)
    skill_step = PlanStep(kind=StepKind.ACTION, char_id="a",
                          action=Step(op="skill", label="E", key="e", duration=0.5),
                          label="E", duration=0.5)
    engine = CoachEngine(plan=plan_of([attack, skill_step]), roster=Roster())
    import time
    time.sleep(0.32)
    engine.update(state(index=0))
    assert engine.current.index == 1


def _roster_with_role(role: str):
    from wwguide.roster.loader import Character, Roster
    char = Character(id="a", name_cn="甲", name_en="A", element="wind",
                     role=role, confidence="high", sources=[], skills={},
                     rotation=[], field_time=1.0, concerto_per_rotation=1.0)
    return Roster(chars={"a": char})


def _early_switch_plan():
    return plan_of([
        PlanStep(kind=StepKind.ACTION, char_id="a",
                 action=Step(op="attack", label="A 动作", key="lmb", duration=9),
                 label="A 动作", duration=9),
        PlanStep(kind=StepKind.SWITCH, char_id="a", to_char_id="b",
                 switch_key="2", label="切到 B", duration=0.3),
    ])


def test_support_healer_early_switch_on_full_concerto():
    """治疗/辅助协奏满了就提前收手去切人（维里奈/白芷这类策略）。"""
    engine = CoachEngine(plan=_early_switch_plan(),
                         roster=_roster_with_role("healer"))
    progress = engine.update(state(index=0, con=1.0))
    assert progress.index == 1
    assert progress.hint == "协奏已满，提前收手切人"


def test_main_dps_does_not_early_switch_on_full_concerto():
    """主输出默认打完自己的动作，不因协奏满就提前切走。"""
    engine = CoachEngine(plan=_early_switch_plan(),
                         roster=_roster_with_role("main_dps"))
    progress = engine.update(state(index=0, con=1.0))
    assert progress.index == 0


def test_character_policy_can_override_early_switch(monkeypatch):
    """按角色注册策略可以覆盖默认行为（方向 B 接入口）。"""
    from wwguide.engine import policy as policy_mod
    from wwguide.engine.policy import CharacterPolicy

    class AggressivePolicy(CharacterPolicy):
        def can_early_switch(self, step, state, char, next_step=None):
            return state.concerto >= 0.9

    monkeypatch.setitem(policy_mod.POLICY_REGISTRY, "a", AggressivePolicy())
    engine = CoachEngine(plan=_early_switch_plan(),
                         roster=_roster_with_role("main_dps"))
    progress = engine.update(state(index=0, con=1.0))
    assert progress.index == 1


def test_intro_before_skill_shortened():
    """入场后接技能时不用等满入场时长（技能键会自动重试）。"""
    intro = PlanStep(kind=StepKind.ACTION, char_id="a",
                     action=Step(op="intro", label="变奏", key="none", duration=0.9),
                     label="变奏", duration=0.9)
    skill = PlanStep(kind=StepKind.ACTION, char_id="a",
                     action=Step(op="skill", label="E", key="e", duration=0.5),
                     label="E", duration=0.5)
    engine = CoachEngine(plan=plan_of([intro, skill]), roster=Roster())
    import time
    time.sleep(0.5)
    engine.update(state(index=0))
    assert engine.current.index == 1


def test_verina_policy_shortens_attacks():
    from wwguide.engine.policy import POLICY_REGISTRY, VerinaPolicy
    from wwguide.roster.loader import Character

    assert isinstance(POLICY_REGISTRY.get("verina"), VerinaPolicy)
    char = Character(id="verina", name_cn="维里奈", name_en="Verina",
                     element="spectro", role="healer", confidence="high",
                     sources=[], skills={}, rotation=[], field_time=6.5,
                     concerto_per_rotation=1.0)
    attack = PlanStep(kind=StepKind.ACTION, char_id="verina",
                      action=Step(op="attack", label="空中攻击", key="lmb",
                                  duration=0.8), label="空中攻击", duration=0.8)
    engine = CoachEngine(plan=plan_of([attack, attack], team=("verina", "b")),
                         roster=Roster(chars={"verina": char}))
    # 策略把 0.8s 的空中攻击压到 0.55s；第一下后接同类攻击不能提前取消后摇
    import time
    time.sleep(0.6)
    engine.update(state(index=0))
    assert engine.current.index == 1


def test_all_roles_covered_by_policy_rules():
    """所有角色定位都走同一套策略规则，不需要逐个角色补。"""
    from wwguide.engine.policy import CharacterPolicy

    policy = CharacterPolicy()

    class Char:
        def __init__(self, role, buff=0.0):
            self.role = role
            self.outro_buff_time = buff

    full = state(index=0, con=1.0)
    step = PlanStep(kind=StepKind.ACTION, char_id="x", label="x", duration=1.0)
    switch = PlanStep(kind=StepKind.SWITCH, char_id="x", to_char_id="b",
                      label="切人", duration=0.3)
    assert policy.can_early_switch(step, full, Char("healer"))
    assert policy.can_early_switch(step, full, Char("support"))
    assert policy.can_early_switch(step, full, Char("sub_dps", buff=14), switch)
    # 副输出后面还有动作（不是马上切人）时不提前跳过
    assert not policy.can_early_switch(step, full, Char("sub_dps", buff=14), step)
    assert not policy.can_early_switch(step, full, Char("sub_dps", buff=0), switch)
    assert not policy.can_early_switch(step, full, Char("main_dps", buff=20), switch)
    attack = Step(op="attack", label="a", key="lmb", duration=0.8)
    astep = PlanStep(kind=StepKind.ACTION, char_id="x", action=attack,
                     label="a", duration=0.8)
    assert policy.duration_override(astep, None, Char("healer")) == 0.55
    assert policy.duration_override(astep, None, Char("main_dps")) is None


def test_sanhua_policy_early_switch_on_full_concerto():
    """散华协奏满了就切人，不再把第二次纯伤害引爆打完。"""
    from wwguide.engine.policy import POLICY_REGISTRY, SanhuaPolicy
    from wwguide.roster.loader import Character, Roster

    assert isinstance(POLICY_REGISTRY.get("sanhua"), SanhuaPolicy)
    char = Character(id="sanhua", name_cn="散华", name_en="Sanhua",
                     element="ice", role="sub_dps", confidence="high",
                     sources=[], skills={}, rotation=[], field_time=3.0,
                     concerto_per_rotation=1.0)
    steps = [
        PlanStep(kind=StepKind.ACTION, char_id="sanhua",
                 action=Step(op="forte", label="第二次引爆", key="lmb_hold",
                             duration=1.8), label="第二次引爆", duration=1.8),
        PlanStep(kind=StepKind.SWITCH, char_id="sanhua", to_char_id="b",
                 switch_key="2", label="切到 B", duration=0.3),
    ]
    engine = CoachEngine(plan=TeamPlan(team=["sanhua", "b"], steps=steps),
                         roster=Roster(chars={"sanhua": char}))
    progress = engine.update(state(index=0, con=1.0))
    assert progress.index == 1


def test_attack_before_jump_or_dodge_cancels_tail():
    """普攻后摇也能用跳跃/闪避取消（合轴）。"""
    from wwguide.engine.policy import CharacterPolicy

    policy = CharacterPolicy()
    attack = PlanStep(kind=StepKind.ACTION, char_id="a",
                      action=Step(op="attack", label="普攻", key="lmb", duration=0.6),
                      label="普攻", duration=0.6)
    jump = PlanStep(kind=StepKind.ACTION, char_id="a",
                    action=Step(op="jump", label="跳", key="space", duration=0.3),
                    label="跳", duration=0.3)
    dodge = PlanStep(kind=StepKind.ACTION, char_id="a",
                     action=Step(op="dodge", label="闪避", key="shift", duration=0.3),
                     label="闪避", duration=0.3)
    assert policy.can_cancel_tail(attack, jump)
    assert policy.can_cancel_tail(attack, dodge)


def test_follow_user_ignores_brief_wrong_frame():
    steps = [
        PlanStep(kind=StepKind.ACTION, char_id="a",
                 action=Step(op="attack", label="A 的普攻", key="lmb", duration=9),
                 label="A 的普攻", duration=9),
        PlanStep(kind=StepKind.ACTION, char_id="b",
                 action=Step(op="attack", label="B 的普攻", key="lmb", duration=9),
                 label="B 的普攻", duration=9),
    ]
    engine = CoachEngine(plan=plan_of(steps), roster=Roster())
    progress = engine.update(state(index=1))
    assert progress.index == 0           # 单帧误读不重排


def test_low_confidence_timeline_keeps_uncalibrated_behavior():
    from wwguide.planner.rotation import ActionTimeline

    timeline = ActionTimeline(lock_end=9.0, cancel_start=9.0,
                              confidence="low")
    action = PlanStep(
        kind=StepKind.ACTION, char_id="a",
        action=Step(op="attack", label="A 动作", key="lmb", duration=9),
        label="A 动作", duration=9, timeline=timeline)
    switch = PlanStep(kind=StepKind.SWITCH, char_id="a", to_char_id="b",
                      switch_key="2", label="切到 B", duration=0.3)
    engine = CoachEngine(plan=plan_of([action, switch]),
                         roster=_roster_with_role("healer"))
    progress = engine.update(state(index=0, con=1.0))
    assert progress.index == 1
    assert progress.hint == "协奏已满，提前收手切人"


def test_timeline_lock_end_blocks_action_finish_and_has_no_tail_fallback():
    from wwguide.planner.rotation import ActionTimeline

    action = PlanStep(
        kind=StepKind.ACTION, char_id="a",
        action=Step(op="attack", label="普攻", key="lmb", duration=0.5),
        label="普攻", duration=0.5,
        timeline=ActionTimeline(lock_end=1.0, confidence="high"))
    switch = PlanStep(kind=StepKind.SWITCH, char_id="a", to_char_id="b",
                      switch_key="2", label="切到 B", duration=0.3)
    engine = CoachEngine(plan=plan_of([action, switch]), roster=Roster())
    engine.current.started_at -= 0.32
    assert engine.update(state(index=0)).index == 0
    engine.current.started_at -= 0.8
    assert engine.update(state(index=0)).index == 1


def test_timeline_separates_switch_lock_from_chain_cancel():
    from wwguide.planner.rotation import ActionTimeline

    action = PlanStep(
        kind=StepKind.ACTION, char_id="a",
        action=Step(op="attack", label="普攻", key="lmb", duration=2.0),
        label="普攻", duration=2.0,
        timeline=ActionTimeline(lock_end=0.2, cancel_start=0.6,
                                confidence="high"))
    switch = PlanStep(kind=StepKind.SWITCH, char_id="a", to_char_id="b",
                      switch_key="2", label="切到 B", duration=0.3)
    switched = CoachEngine(plan=plan_of([action, switch]), roster=Roster())
    switched.current.started_at -= 0.15
    assert switched.update(state(index=0)).index == 0
    switched.current.started_at -= 0.1
    assert switched.update(state(index=0)).index == 1

    chained = CoachEngine(
        plan=plan_of([action, PlanStep(
            kind=StepKind.ACTION, char_id="a",
            action=Step(op="attack", label="普攻 2", key="lmb",
                        duration=1.0),
            label="普攻 2", duration=1.0)]),
        roster=Roster(),
    )
    chained.current.started_at -= 0.4
    assert chained.update(state(index=0)).index == 0
    chained.current.started_at -= 0.25
    assert chained.update(state(index=0)).index == 1


def test_timeline_preserve_constraints_block_tail_cancel():
    from wwguide.planner.rotation import ActionTimeline

    def engine_with(timeline):
        action = PlanStep(
            kind=StepKind.ACTION, char_id="a",
            action=Step(op="attack", label="普攻", key="lmb", duration=2.0),
            label="普攻", duration=2.0, timeline=timeline)
        switch = PlanStep(kind=StepKind.SWITCH, char_id="a", to_char_id="b",
                          switch_key="2", label="切到 B", duration=0.3)
        return CoachEngine(plan=plan_of([action, switch]), roster=Roster())

    damage = engine_with(ActionTimeline(
        lock_end=0.2, cancel_start=0.4, preserve_damage=True,
        confidence="high"))
    damage.current.started_at -= 0.6
    assert damage.update(state(index=0)).index == 0

    off_field = engine_with(ActionTimeline(
        lock_end=0.2, cancel_start=0.4, preserve_damage=True,
        off_field_after_swap=True, confidence="high"))
    off_field.current.started_at -= 0.6
    assert off_field.update(state(index=0)).index == 1

    buff = engine_with(ActionTimeline(
        lock_end=0.2, cancel_start=0.4, preserve_buff=True,
        off_field_after_swap=True, confidence="high"))
    buff.current.started_at -= 0.6
    assert buff.update(state(index=0)).index == 0
    buff.current.started_at -= 1.5
    assert buff.update(state(index=0)).index == 1


def test_timeline_skill_finish_waits_for_lock_end():
    from wwguide.planner.rotation import ActionTimeline

    action = PlanStep(
        kind=StepKind.ACTION, char_id="a",
        action=Step(op="skill", label="E", key="e", duration=0.5),
        label="E", duration=0.5,
        timeline=ActionTimeline(lock_end=1.0, confidence="high"))
    engine = CoachEngine(plan=plan_of([action]), roster=Roster())
    engine.update(state(ready=True))
    assert engine.update(state(ready=False, cooling=True)).index == 0
    engine.current.started_at -= 0.6
    engine.current.attempt_started_at -= 0.6
    assert engine.update(state(ready=False, cooling=True)).index == 0
    engine.current.started_at -= 0.5
    engine.current.attempt_started_at -= 0.5
    engine.update(state(ready=False, cooling=True))
    assert engine.loops == 1


def test_timeline_lock_end_blocks_until_condition_and_timeout():
    from wwguide.planner.rotation import ActionTimeline

    action = Step(op="wait", label="等协奏", key="none", duration=0.5,
                  until="con_full")
    step = PlanStep(
        kind=StepKind.ACTION, char_id="a", action=action,
        label="等协奏", duration=0.5,
        timeline=ActionTimeline(lock_end=1.0, confidence="high"))
    engine = CoachEngine(plan=plan_of([step]), roster=Roster())
    engine.current.timeout = 0.5
    engine.current.started_at -= 0.8
    progress = engine.update(state(index=0, con=1.0))
    assert progress.index == 0
    engine.current.started_at -= 0.3
    engine.update(state(index=0, con=1.0))
    assert engine.loops == 1

    timed = CoachEngine(plan=plan_of([PlanStep(
        kind=StepKind.ACTION, char_id="a",
        action=Step(op="wait", label="等解放", key="none", duration=0.5,
                    until="lib_ready"),
        label="等解放", duration=0.5,
        timeline=ActionTimeline(lock_end=2.0, confidence="high"))]),
        roster=Roster())
    timed.current.timeout = 0.5
    timed.current.started_at -= 1.0
    assert timed.update(state(index=0, ready=False)).index == 0
    timed.current.started_at -= 1.1
    progress = timed.update(state(index=0, ready=False))
    assert progress.index == 0
    assert "超时" in progress.warn


def test_timeline_early_switch_respects_lock_end_and_cancel_window(
        monkeypatch):
    from wwguide.engine import policy as policy_mod
    from wwguide.engine.policy import CharacterPolicy
    from wwguide.planner.rotation import ActionTimeline

    class AggressivePolicy(CharacterPolicy):
        def can_early_switch(self, step, state, char, next_step=None):
            return state.concerto >= 0.9

    monkeypatch.setitem(policy_mod.POLICY_REGISTRY, "a", AggressivePolicy())

    def engine_with(timeline):
        steps = [
            PlanStep(kind=StepKind.ACTION, char_id="a",
                     action=Step(op="attack", label="A 动作", key="lmb",
                                 duration=9),
                     label="A 动作", duration=9, timeline=timeline),
            PlanStep(kind=StepKind.SWITCH, char_id="a", to_char_id="b",
                     switch_key="2", label="切到 B", duration=0.3),
        ]
        return CoachEngine(plan=plan_of(steps),
                           roster=_roster_with_role("main_dps"))

    locked = engine_with(ActionTimeline(
        lock_end=2.0, cancel_start=0.4, confidence="high"))
    locked.current.started_at -= 0.2
    assert locked.update(state(index=0, con=1.0)).index == 0
    locked.current.started_at -= 1.9
    assert locked.update(state(index=0, con=1.0)).index == 1

    no_cancel = engine_with(ActionTimeline(
        lock_end=0.2, confidence="high"))
    no_cancel.current.started_at -= 1.0
    assert no_cancel.update(state(index=0, con=1.0)).index == 0

    preserved = engine_with(ActionTimeline(
        lock_end=0.2, cancel_start=0.4, preserve_damage=True,
        confidence="high"))
    preserved.current.started_at -= 1.0
    assert preserved.update(state(index=0, con=1.0)).index == 0

    off_field = engine_with(ActionTimeline(
        lock_end=0.2, cancel_start=0.4, preserve_damage=True,
        off_field_after_swap=True, confidence="high"))
    off_field.current.started_at -= 0.6
    assert off_field.update(state(index=0, con=1.0)).index == 1


def test_timeline_off_field_non_swap_waits_for_hit_end():
    from wwguide.planner.rotation import ActionTimeline

    timeline = ActionTimeline(
        hit_start=0.1,
        hit_end=1.2,
        cancel_start=0.8,
        lock_end=0.8,
        preserve_damage=True,
        off_field_after_swap=True,
        confidence="medium",
    )
    skill = PlanStep(
        kind=StepKind.ACTION, char_id="a",
        action=Step(op="skill", label="E", key="e", duration=0.8),
        label="E", duration=0.8, timeline=timeline)
    follow = PlanStep(
        kind=StepKind.ACTION, char_id="a",
        action=Step(op="attack", label="普攻", key="lmb", duration=0.5),
        label="普攻", duration=0.5)
    engine = CoachEngine(plan=plan_of([skill, follow]), roster=Roster())
    engine.update(state(ready=True))
    assert engine.update(state(ready=False, cooling=True)).index == 0
    engine.current.started_at -= 0.9
    engine.current.attempt_started_at -= 0.9
    assert engine.update(state(ready=False, cooling=True)).index == 0
    engine.current.started_at -= 0.35
    engine.current.attempt_started_at -= 0.35
    assert engine.update(state(ready=False, cooling=True)).index == 1

    switch = PlanStep(kind=StepKind.SWITCH, char_id="a", to_char_id="b",
                      switch_key="2", label="切到 B", duration=0.3)
    direct = CoachEngine(plan=plan_of([skill, switch]), roster=Roster())
    direct.update(state(ready=True))
    assert direct.update(state(ready=False, cooling=True)).index == 0
    direct.current.started_at -= 0.85
    direct.current.attempt_started_at -= 0.85
    assert direct.update(state(ready=False, cooling=True)).index == 1


def test_timeline_hit_end_blocks_until_condition_and_timeout():
    from wwguide.planner.rotation import ActionTimeline

    timeline = ActionTimeline(
        hit_start=0.1,
        hit_end=1.2,
        cancel_start=0.8,
        lock_end=0.5,
        preserve_damage=True,
        confidence="medium",
    )
    action = Step(op="wait", label="等解放", key="none", duration=0.5,
                  until="lib_ready")
    step = PlanStep(
        kind=StepKind.ACTION, char_id="a", action=action,
        label="等解放", duration=0.5, timeline=timeline)

    conditioned = CoachEngine(plan=plan_of([step]), roster=Roster())
    conditioned.current.started_at -= 0.8
    assert conditioned.update(state(ready=True)).index == 0
    conditioned.current.started_at -= 0.45
    conditioned.update(state(ready=True))
    assert conditioned.loops == 1

    timed = CoachEngine(plan=plan_of([step]), roster=Roster())
    timed.current.timeout = 0.5
    timed.update(state(ready=False))
    timed.current.started_at -= 0.8
    progress = timed.update(state(ready=False))
    assert progress.index == 0
    assert timed.current.timeout >= 1.2
    timed.current.started_at -= 0.45
    progress = timed.update(state(ready=False))
    assert progress.index == 0
    assert "超时" in progress.warn


def test_timeline_until_condition_uses_switch_window_for_off_field():
    from wwguide.planner.rotation import ActionTimeline

    action = Step(op="wait", label="等解放", key="none", duration=0.8,
                  until="lib_ready")
    step = PlanStep(
        kind=StepKind.ACTION, char_id="a", action=action,
        label="等解放", duration=0.8,
        timeline=ActionTimeline(
            hit_start=0.1,
            hit_end=1.2,
            cancel_start=0.8,
            lock_end=0.8,
            preserve_damage=True,
            off_field_after_swap=True,
            confidence="medium",
        ))
    switch = PlanStep(kind=StepKind.SWITCH, char_id="a", to_char_id="b",
                      switch_key="2", label="切到 B", duration=0.3)
    engine = CoachEngine(plan=plan_of([step, switch]), roster=Roster())
    engine.current.started_at -= 0.6
    assert engine.update(state(index=0, ready=True)).index == 0
    engine.current.started_at -= 0.25
    assert engine.update(state(index=0, ready=True)).index == 1


def test_timeline_combined_buff_and_damage_protection_blocks_early_switch():
    from wwguide.planner.rotation import ActionTimeline

    action = Step(op="wait", label="等解放", key="none", duration=1.0,
                  until="lib_ready")
    step = PlanStep(
        kind=StepKind.ACTION, char_id="a", action=action,
        label="等解放", duration=1.0,
        timeline=ActionTimeline(
            hit_start=0.1,
            hit_end=0.8,
            cancel_start=0.4,
            lock_end=0.2,
            preserve_damage=True,
            preserve_buff=True,
            off_field_after_swap=True,
            confidence="medium",
        ))
    switch = PlanStep(kind=StepKind.SWITCH, char_id="a", to_char_id="b",
                      switch_key="2", label="切到 B", duration=0.3)
    engine = CoachEngine(
        plan=plan_of([step, switch]),
        roster=_roster_with_role("healer"),
    )
    engine.current.started_at -= 0.6
    progress = engine.update(state(index=0, con=1.0, ready=False))
    assert progress.index == 0
    engine.current.started_at -= 0.45
    progress = engine.update(state(index=0, con=1.0, ready=False))
    assert progress.index == 1
    assert progress.hint == "协奏已满，提前收手切人"


def test_skill_cooldown_recovery_restarts_action_window_clock():
    from wwguide.planner.rotation import ActionTimeline

    skill = PlanStep(
        kind=StepKind.ACTION, char_id="a",
        action=Step(op="skill", label="E", key="e", duration=0.5),
        label="E", duration=0.5,
        timeline=ActionTimeline(
            cancel_start=0.8,
            lock_end=0.4,
            confidence="high",
        ))
    follow = PlanStep(
        kind=StepKind.ACTION, char_id="a",
        action=Step(op="attack", label="普攻", key="lmb", duration=0.5),
        label="普攻", duration=0.5)
    engine = CoachEngine(plan=plan_of([skill, follow]), roster=Roster())
    engine._skill_used.add(("a", "resonance"))
    engine.current.started_at -= 1.0
    progress = engine.update(state(ready=False, cooling=True))
    assert progress.index == 0
    assert "等待恢复" in progress.hint

    engine.update(state(ready=True))
    progress = engine.update(state(ready=False, cooling=True))
    assert progress.index == 0
    engine.current.started_at -= 0.85
    engine.current.attempt_started_at -= 0.85
    progress = engine.update(state(ready=False, cooling=True))
    assert progress.index == 1


def test_timeline_single_step_loop_uses_chain_window():
    from wwguide.planner.rotation import ActionTimeline

    step = PlanStep(
        kind=StepKind.ACTION, char_id="a",
        action=Step(op="attack", label="普攻", key="lmb", duration=0.8),
        label="普攻", duration=0.8,
        timeline=ActionTimeline(
            lock_end=0.4,
            cancel_start=0.5,
            confidence="high",
        ))
    engine = CoachEngine(plan=plan_of([step]), roster=Roster())
    engine.current.started_at -= 0.45
    engine.update(state(index=0))
    assert engine.loops == 0
    engine.current.started_at -= 0.1
    engine.update(state(index=0))
    assert engine.loops == 1


def test_runtime_caches_policy_pattern_timeline_and_roster(monkeypatch):
    from wwguide.engine import coach as coach_mod
    from wwguide.engine.policy import CharacterPolicy

    class CountingPolicy(CharacterPolicy):
        def __init__(self):
            self.pattern_calls = 0
            self.override_calls = 0

        def pattern_for(self, step):
            self.pattern_calls += 1
            return super().pattern_for(step)

        def duration_override(self, step, next_step, char=None):
            self.override_calls += 1
            return super().duration_override(step, next_step, char)

    class CountingRoster:
        def __init__(self):
            self.calls = 0

        def get(self, char_id):
            self.calls += 1
            return None

    policy = CountingPolicy()
    roster = CountingRoster()
    policy_calls = 0
    timeline_calls = 0
    real_timeline_for = coach_mod.timeline_for

    def counting_policy_for(char_id):
        nonlocal policy_calls
        policy_calls += 1
        return policy

    def counting_timeline_for(char_id, step):
        nonlocal timeline_calls
        timeline_calls += 1
        return real_timeline_for(char_id, step)

    monkeypatch.setattr(coach_mod, "policy_for", counting_policy_for)
    monkeypatch.setattr(coach_mod, "timeline_for", counting_timeline_for)
    steps = [
        PlanStep(kind=StepKind.ACTION, char_id="a",
                 action=Step(op="attack", label="A", key="lmb", duration=9),
                 label="A", duration=9),
        PlanStep(kind=StepKind.SWITCH, char_id="a", to_char_id="b",
                 switch_key="2", label="切到 B", duration=0.3),
    ]
    engine = CoachEngine(plan=plan_of(steps), roster=roster)
    for _ in range(5):
        engine.update(state(index=0))
    assert policy_calls == 1
    assert timeline_calls == 1
    assert roster.calls == 1
    assert policy.pattern_calls == 1
    assert policy.override_calls == 1


# ---- 真实帧集成：视觉读出来的状态直接喂教练 ----

FRAMES = Path(__file__).resolve().parents[1] / "data" / "frames"
ON_FIELD_FRAME = {"carlotta": "fight_start_carlotta",
                  "sanhua": "fight_switch_sanhua",
                  "verina": "fight_switch_verina"}


def _real_state(name):
    from wwguide.vision.image_io import read_image
    from wwguide.vision.layout import Layout
    from wwguide.vision.state import read_frame

    path = FRAMES / f"{name}.png"
    if not path.is_file():
        pytest.skip("没有真实帧")
    frame = read_image(path)
    layout = Layout(frame.shape[1], frame.shape[0])
    return read_frame(frame, layout)


@pytest.fixture(scope="module")
def real_roster():
    from wwguide.roster.loader import load_roster

    return load_roster(Path(__file__).resolve().parents[1] / "data" / "roster")


def _first_switch_engine(roster):
    """排出真实队伍的轴，并把教练手动跳到第一个切人步骤。"""
    from wwguide.planner.planner import plan_team

    plan = plan_team(["carlotta", "sanhua", "verina"], roster)
    engine = CoachEngine(plan=plan, roster=roster)
    for _ in range(len(plan.steps)):
        if plan.steps[engine.index].kind is StepKind.SWITCH:
            return plan, engine
        engine.skip()
    pytest.fail("轴里没有切人步骤")


def test_coach_switch_detected_from_real_frame(real_roster):
    """轴走到切人步骤时，喂一张"目标已在场"的真实帧，教练要自动推进。"""
    plan, engine = _first_switch_engine(real_roster)
    switch_index = engine.index
    target = plan.steps[switch_index].to_char_id
    state = _real_state(ON_FIELD_FRAME[target])
    assert state.current_index >= 0
    progress = engine.update(state)
    assert progress.index != switch_index


def test_coach_switch_not_detected_from_wrong_frame(real_roster):
    """喂一张"别的角色在场"的真实帧，不能推进。"""
    plan, engine = _first_switch_engine(real_roster)
    switch_index = engine.index
    target = plan.steps[switch_index].to_char_id
    other = next(cid for cid in ON_FIELD_FRAME if cid != target)
    progress = engine.update(_real_state(ON_FIELD_FRAME[other]))
    assert progress.index == switch_index


def test_coach_skill_cooldown_from_real_frame():
    """真实帧里技能图标从可用变成冷却：教练要认出来并推进。"""
    action = Step(op="skill", label="E", key="e", duration=0.5)
    steps = [PlanStep(kind=StepKind.ACTION, char_id="verina", action=action,
                      label="E", duration=0.5)]
    engine = CoachEngine(plan=plan_of(steps, team=("verina",)), roster=Roster())
    engine.update(_real_state("fight_switch_verina"))   # 基线：E 可用
    engine.update(_real_state("fight_skill_cd"))        # E 已进冷却 → 完成
    assert engine.loops == 1
