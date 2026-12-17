"""策略层全角色覆盖：每个角色的每个动作都有可执行输入形状，不依赖逐个手写。"""

from pathlib import Path

import pytest

from wwguide.engine.policy import (CLICK_INTERVAL, CharacterPolicy,
                                   policy_for, register_policy)
from wwguide.planner.rotation import PlanStep, StepKind
from wwguide.roster.loader import load_roster

ROOT = Path(__file__).resolve().parents[1]
VALID_KINDS = {"none", "stream", "hold", "tap", "taps"}


@pytest.fixture(scope="module")
def roster():
    return load_roster(ROOT / "data" / "roster")


def _all_actions(roster):
    for char in roster.all():
        rotations = [char.rotation]
        if char.rotation_first:
            rotations.append(char.rotation_first)
        if char.rotation_alt:
            rotations.append(char.rotation_alt)
        for rotation in rotations:
            for action in rotation:
                yield char, action


def _action_pattern(char, action):
    step = PlanStep(kind=StepKind.ACTION, char_id=char.id,
                    action=action, label=action.label,
                    duration=action.duration)
    return policy_for(char.id).pattern_for(step)


def _has_hold_label(action):
    label = action.label or ""
    return any(word in label for word in ("长按", "按住"))


def _has_tap_label(action):
    label = action.label or ""
    return any(word in label for word in ("短按", "点按"))


def test_every_character_action_has_valid_input_pattern(roster):
    count = 0
    for char, action in _all_actions(roster):
        step = PlanStep(kind=StepKind.ACTION, char_id=char.id,
                        action=action, label=action.label,
                        duration=action.duration)
        pattern = policy_for(char.id).pattern_for(step)
        assert pattern.kind in VALID_KINDS, (char.id, action, pattern)
        if pattern.kind == "none":
            continue
        assert pattern.key, (char.id, action)
        count += 1
        if pattern.kind in ("stream", "hold"):
            assert pattern.duration > 0, (char.id, action, pattern)
        if pattern.kind == "taps":
            assert pattern.count >= 1
    assert count > 500


def test_every_character_duration_override_is_sane(roster):
    for char in roster.all():
        policy = policy_for(char.id)
        for action in char.rotation:
            step = PlanStep(kind=StepKind.ACTION, char_id=char.id,
                            action=action, label=action.label,
                            duration=action.duration)
            override = policy.duration_override(step, None, char)
            if override is not None:
                assert 0.05 <= override <= action.duration + 1e-9, (
                    char.id, action.label, override)


def test_jinhsi_forte_does_not_spam_e_for_whole_animation():
    from wwguide.roster.loader import Step

    step = PlanStep(kind=StepKind.ACTION, char_id="jinhsi", duration=1.2,
                    action=Step(op="forte", label="E 惊龙破空", key="e",
                                duration=1.2, until="forte_empty"))
    pattern = policy_for("jinhsi").pattern_for(step)
    assert pattern.kind == "stream"
    assert pattern.key == "e"
    assert pattern.duration <= 0.4


def test_all_forte_keys_use_short_window_or_taps():
    """所有角色的回路/强化 E/Q/R 不会连点满整个估算时长（防多充能技能多按）。"""
    from wwguide.roster.loader import Step

    single = PlanStep(kind=StepKind.ACTION, char_id="changli", duration=1.0,
                      action=Step(op="forte", label="E", key="e", duration=1.0))
    p1 = policy_for("changli").pattern_for(single)
    assert p1.kind == "stream" and p1.duration <= 0.35
    multi = PlanStep(kind=StepKind.ACTION, char_id="danjin", duration=1.0,
                     action=Step(op="forte", label="E x2", key="e",
                                 duration=1.0, count=2))
    p2 = policy_for("danjin").pattern_for(multi)
    assert p2.kind == "taps" and p2.count == 2 and p2.key == "e"


def test_roster_hold_tap_matrix_matches_action_semantics(roster):
    """角色库中的显式长按、短按和 until 语义应与策略输出一致。"""
    checked = {
        "lmb_hold": 0,
        "until_lmb_rmb": 0,
        "hold_keyed": 0,
        "tap_lmb_rmb": 0,
        "tap_keyed": 0,
    }
    for char, action in _all_actions(roster):
        pattern = _action_pattern(char, action)

        if action.key == "lmb_hold":
            assert pattern.kind == "hold", (char.id, action.label, pattern)
            assert pattern.key == "lmb", (char.id, action.label, pattern)
            assert pattern.duration >= max(action.duration, 0.1), (
                char.id, action.label, pattern)
            if action.until:
                assert pattern.duration >= max(action.duration * 3,
                                               action.duration + 2.0), (
                    char.id, action.label, pattern)
            checked["lmb_hold"] += 1
            continue

        if action.key in ("lmb", "rmb") and action.until:
            assert pattern.kind == "stream", (char.id, action.label, pattern)
            assert pattern.key == action.key, (char.id, action.label, pattern)
            assert pattern.duration >= max(action.duration, 0.1), (
                char.id, action.label, pattern)
            checked["until_lmb_rmb"] += 1

        if _has_hold_label(action):
            assert pattern.kind == "hold", (char.id, action.label, pattern)
            assert pattern.key == action.key, (char.id, action.label, pattern)
            assert pattern.duration >= max(action.duration, 0.1), (
                char.id, action.label, pattern)
            if action.until:
                assert pattern.duration >= max(action.duration * 3,
                                               action.duration + 2.0), (
                    char.id, action.label, pattern)
            checked["hold_keyed"] += 1
            continue

        if _has_tap_label(action):
            assert pattern.kind == "tap", (char.id, action.label, pattern)
            assert pattern.key == action.key, (char.id, action.label, pattern)
            if action.key in ("lmb", "rmb"):
                checked["tap_lmb_rmb"] += 1
            else:
                checked["tap_keyed"] += 1

    assert checked["lmb_hold"] > 0
    assert checked["until_lmb_rmb"] > 0
    assert checked["hold_keyed"] > 0
    assert checked["tap_lmb_rmb"] > 0
    assert checked["tap_keyed"] > 0


def test_qingxiao_holds_every_lmb_hold_action(roster):
    qingxiao = roster.get("qingxiao")
    assert qingxiao is not None
    lmb_hold_actions = [action for action in qingxiao.rotation
                        if action.key == "lmb_hold"]
    assert len(lmb_hold_actions) == 11
    for action in lmb_hold_actions:
        pattern = _action_pattern(qingxiao, action)
        assert pattern.kind == "hold", (action.label, pattern)
        assert pattern.key == "lmb", (action.label, pattern)
    until_actions = [action for action in lmb_hold_actions if action.until]
    assert len(until_actions) == 2
    for action in until_actions:
        pattern = _action_pattern(qingxiao, action)
        assert pattern.duration >= max(action.duration * 3,
                                       action.duration + 2.0), (
            action.label, pattern)


def test_lingyang_until_attack_stays_stream_not_hold(roster):
    lingyang = roster.get("lingyang")
    assert lingyang is not None
    actions = [action for action in lingyang.rotation
               if action.op == "attack" and action.key == "lmb"
               and action.until == "forte_empty"]
    assert len(actions) == 1
    action = actions[0]
    pattern = _action_pattern(lingyang, action)
    assert pattern.kind == "stream", (action.label, pattern)
    assert pattern.key == "lmb", (action.label, pattern)
    assert pattern.duration >= action.duration, (action.label, pattern)


def test_special_policies_match_roster_hold_tap_examples(roster):
    expected = {
        "augusta": ("长按 R 赫日威临", "hold", "r"),
        "suoming": ("按住 E 刻心念", "hold", "e"),
        "rover-electro": ("E 超负荷（短按）", "tap", "e"),
        "lumi": ("短按闪避 进疾奔", "tap", "shift"),
        "chixia": ("轰轰", "tap", "lmb"),
        "xiangli-yao": ("解裂重构", "tap", "lmb"),
        "zhezhi": ("构形", "tap", "lmb"),
    }
    found = {}
    for char, action in _all_actions(roster):
        if char.id not in expected:
            continue
        label, kind, key = expected[char.id]
        if label not in action.label:
            continue
        pattern = _action_pattern(char, action)
        assert pattern.kind == kind, (char.id, action.label, pattern)
        assert pattern.key == key, (char.id, action.label, pattern)
        if char.id == "suoming":
            assert pattern.duration >= action.duration * 3
        found[char.id] = True
    assert set(found) == set(expected)


@pytest.mark.parametrize(
    ("char_id", "label", "op", "key", "expected_kind"),
    [
        ("chixia", "长按 E 咔咔压制", "forte", "q", "hold"),
        ("chixia", "普攻 轰轰", "forte", "rmb", "tap"),
        ("xiangli-yao", "空中攻击 解裂重构", "forte", "e", "tap"),
        ("zhezhi", "普攻 重击·构形", "heavy", "q", "tap"),
    ],
)
def test_special_policies_follow_action_key(
        char_id, label, op, key, expected_kind):
    """专属策略只覆盖输入形状，改键后应沿用角色数据中的动作键位。"""
    from wwguide.roster.loader import Step

    action = Step(op=op, label=label, key=key, duration=0.8)
    pattern = _action_pattern(type("Character", (), {"id": char_id})(),
                              action)
    assert pattern.kind == expected_kind
    assert pattern.key == key


@pytest.mark.parametrize(
    ("op", "key", "label"),
    [
        ("attack", "lmb", "短按左键 旋切"),
        ("attack", "rmb", "点按右键 追击"),
        ("skill", "e", "短按 E 收尾"),
        ("forte", "r", "短按 R 连段"),
    ],
)
def test_explicit_tap_preserves_multiple_action_count(op, key, label):
    from wwguide.roster.loader import Step

    action = Step(op=op, label=label, key=key, duration=0.6, count=3)
    pattern = _action_pattern(type("Character", (), {"id": "test"})(),
                              action)
    assert pattern.kind == "taps"
    assert pattern.key == key
    assert pattern.count == 3
    assert pattern.duration == 0.6
    assert pattern.interval == pytest.approx(CLICK_INTERVAL * 2)


def test_multiple_taps_extend_too_short_action_window():
    from wwguide.roster.loader import Step

    action = Step(op="attack", label="短按左键 连段", key="lmb",
                  duration=0.05, count=3)
    pattern = _action_pattern(type("Character", (), {"id": "test"})(),
                              action)
    assert pattern.kind == "taps"
    assert pattern.duration == pytest.approx(
        (pattern.count - 1) * CLICK_INTERVAL + 0.05)
    assert pattern.interval == pytest.approx(CLICK_INTERVAL)


def test_lmb_hold_until_holds_until_step_changes():
    """按住等回路条读空（until）时，按住窗口给满，等教练推进再松手。"""
    from wwguide.roster.loader import Step

    step = PlanStep(kind=StepKind.ACTION, char_id="carlotta", duration=1.3,
                    action=Step(op="forte", label="末路见行", key="lmb_hold",
                                duration=1.3, until="forte_empty"))
    pattern = policy_for("carlotta").pattern_for(step)
    assert pattern.kind == "hold" and pattern.key == "lmb"
    assert pattern.duration >= 3.9


def test_parallel_registration_overrides_only_that_character():
    class Custom(CharacterPolicy):
        def pattern_for(self, step):
            from wwguide.engine.policy import InputPattern
            return InputPattern("tap", "q")

    register_policy("__test_char__", Custom())
    from wwguide.engine.policy import POLICY_REGISTRY
    try:
        step = PlanStep(kind=StepKind.SWITCH, char_id="__test_char__",
                        switch_key="1")
        assert policy_for("__test_char__").pattern_for(step).key == "q"
        assert policy_for("nonexistent").pattern_for(step).key == "1"
    finally:
        POLICY_REGISTRY.pop("__test_char__", None)
