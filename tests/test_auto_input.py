"""自动打出的回归：按步骤发键、长按、连点、暂停与恢复（全部用假输入器，不真的发键）。"""

import threading
import time
from dataclasses import replace

import wwguide.auto_input as auto_input_module
from wwguide.auto_input import AutoPlayer
from wwguide.planner.rotation import PlanStep, StepKind
from wwguide.roster.loader import Step


def test_key_table_supports_ciaccona_light_dot_hold():
    assert auto_input_module.KEY_VK["a"] == 0x41


class FakeSender:
    def __init__(self):
        self.events = []
        self.pressed = set()
        self.last_error = ""
        self.fail_down = False

    def down(self, name):
        if self.fail_down:
            self.last_error = "系统拒绝发送模拟输入（错误码 5）"
            return False
        self.events.append(("down", name))
        self.pressed.add(name)
        return True

    def up(self, name):
        self.events.append(("up", name))
        self.pressed.discard(name)
        return True

    def release_all(self):
        for name in list(self.pressed):
            self.up(name)


class FakeGuard:
    def __init__(self, ok=True):
        self.ok = ok

    def check(self):
        return self.ok, "" if self.ok else "游戏窗口不在前台"

    def focus(self):
        return True


def _action_step(op="attack", **kwargs) -> PlanStep:
    return PlanStep(kind=StepKind.ACTION, char_id="jinhsi",
                    action=Step(op=op, label="动作", **kwargs))


def _wait_until(predicate, timeout=1.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


def _downs(sender):
    return [e for e in sender.events if e[0] == "down"]


def _run_step(step, hud_visible=True, guard=None, sender=None, wait=0.25):
    sender = sender or FakeSender()
    guard = guard or FakeGuard()
    player = AutoPlayer(sender=sender, guard=guard)
    player.start()
    player.set_context(("t", 0), step, hud_visible)
    time.sleep(wait)
    player.stop()
    return sender, player


def test_switch_taps_number_key():
    step = PlanStep(kind=StepKind.SWITCH, to_char_id="jinhsi", switch_key="2")
    sender, _ = _run_step(step, wait=0.2)
    assert ("down", "2") in sender.events
    assert ("up", "2") in sender.events
    assert not sender.pressed


def test_hold_presses_and_releases_mouse():
    step = _action_step(key="lmb_hold", duration=0.15)
    sender, _ = _run_step(step, wait=0.3)
    assert sender.events == [("down", "lmb"), ("up", "lmb")]


def test_count_taps_repeatedly():
    step = _action_step(key="lmb", duration=0.15, count=3)
    sender, _ = _run_step(step, wait=0.45)
    assert len(_downs(sender)) == 3
    assert len(sender.events) == 6


def test_until_con_full_keeps_tapping_until_step_changes():
    step = _action_step(key="lmb", duration=0.2, count=10)
    until_step = PlanStep(kind=StepKind.ACTION, char_id="jinhsi",
                          action=replace(step.action, until="con_full"))
    sender = FakeSender()
    player = AutoPlayer(sender=sender, guard=FakeGuard())
    player.start()
    player.set_context(("t", 0), until_step, True)
    assert _wait_until(lambda: len(_downs(sender)) >= 2)
    player.set_context(("t", 1), PlanStep(kind=StepKind.NOTE), True)
    assert _wait_until(lambda: not sender.pressed)
    count_after_change = len(_downs(sender))
    time.sleep(0.25)
    assert len(_downs(sender)) == count_after_change
    player.stop()
    assert not sender.pressed


def test_none_key_sends_nothing():
    step = _action_step(op="wait", key="none", duration=0.1)
    sender, _ = _run_step(step, wait=0.2)
    assert sender.events == []


def test_intro_clicks_to_cancel_landing():
    """入场动画（key none）期间连点左键取消落地/预输入，而不是完全不动。"""
    step = _action_step(op="intro", key="none", duration=0.3)
    sender, _ = _run_step(step, wait=0.45)
    downs = _downs(sender)
    assert len(downs) >= 2
    assert all(name == "lmb" for _, name in downs)


def test_intro_keeps_clicking_through_long_intro():
    """入场较长且下一步不是技能时，连点要覆盖整个入场窗口。"""
    step = _action_step(op="intro", key="none", duration=0.7)
    sender, _ = _run_step(step, wait=0.5)
    assert len(_downs(sender)) >= 4


def test_no_input_while_hud_hidden():
    step = PlanStep(kind=StepKind.SWITCH, to_char_id="jinhsi", switch_key="1")
    sender, _ = _run_step(step, hud_visible=False, wait=0.2)
    assert sender.events == []


def test_pause_when_game_not_foreground_then_resume():
    step = PlanStep(kind=StepKind.SWITCH, to_char_id="jinhsi", switch_key="3")
    guard = FakeGuard(ok=False)
    sender = FakeSender()
    player = AutoPlayer(sender=sender, guard=guard)
    player.start()
    player.set_context(("t", 0), step, True)
    time.sleep(0.2)
    assert sender.events == []
    assert "不在前台" in player.pause_reason
    guard.ok = True
    assert _wait_until(lambda: ("down", "3") in sender.events)
    assert _wait_until(lambda: player.pause_reason == "")
    player.stop()
    assert not sender.pressed


def test_sender_error_reported():
    step = PlanStep(kind=StepKind.SWITCH, to_char_id="jinhsi", switch_key="1")
    sender = FakeSender()
    sender.fail_down = True
    player = AutoPlayer(sender=sender, guard=FakeGuard())
    player.start()
    player.set_context(("t", 0), step, True)
    assert _wait_until(lambda: "系统拒绝" in player.pause_reason)
    player.stop()
    assert sender.events == []


def test_starts_paused_until_toggled():
    sender = FakeSender()
    player = AutoPlayer(sender=sender, guard=FakeGuard())
    player.set_active(False)
    player.start()
    step = PlanStep(kind=StepKind.SWITCH, to_char_id="jinhsi", switch_key="1")
    player.set_context(("t", 0), step, True)
    time.sleep(0.15)
    assert sender.events == []
    assert player.active is False
    assert player.toggle_active() is True
    assert _wait_until(lambda: ("down", "1") in sender.events)
    assert player.toggle_active() is False
    assert player.active is False
    player.stop()
    assert not sender.pressed


def test_skill_retries_until_step_advances():
    """技能键要每 0.1s 左右重发（防被前摇/动画吞掉），而不是只按一次。"""
    step = _action_step(op="skill", key="e", duration=0.8)
    sender, _ = _run_step(step, wait=0.42)
    downs = _downs(sender)
    assert len(downs) >= 3
    assert all(name == "e" for _, name in downs)
    assert not sender.pressed


def test_attack_uses_click_stream():
    """普攻在动作窗口内连续点击（约 0.1s 一次），而不是一步只点一下。"""
    step = _action_step(key="lmb", duration=0.45)
    sender, _ = _run_step(step, wait=0.6)
    downs = _downs(sender)
    assert len(downs) >= 4
    assert all(name == "lmb" for _, name in downs)


def test_switch_repeats_until_step_changes():
    """切人键也要重发，而不是按一次就等超时。"""
    step = PlanStep(kind=StepKind.SWITCH, char_id="a", to_char_id="b",
                    switch_key="2")
    sender = FakeSender()
    player = AutoPlayer(sender=sender, guard=FakeGuard())
    player.start()
    player.set_context(("t", 0), step, True)
    assert _wait_until(lambda: len(_downs(sender)) >= 3, timeout=0.8)
    player.set_context(("t", 1), PlanStep(kind=StepKind.NOTE), True)
    assert _wait_until(lambda: not sender.pressed)
    player.stop()


def test_character_policy_override():
    """按角色注册专属策略后，这个角色走自己的输入形状（方向 B 接入口）。"""
    from wwguide.engine.policy import CharacterPolicy, InputPattern

    class CustomPolicy(CharacterPolicy):
        def pattern_for(self, step):
            return InputPattern("tap", "q")

    step = PlanStep(kind=StepKind.ACTION, char_id="jinhsi",
                    action=Step(op="attack", label="动作", key="lmb",
                                duration=0.2))
    sender = FakeSender()
    player = AutoPlayer(
        sender=sender, guard=FakeGuard(),
        policy_for=lambda cid: CustomPolicy() if cid == "jinhsi"
        else CharacterPolicy())
    player.start()
    player.set_context(("t", 0), step, True)
    assert _wait_until(lambda: ("down", "q") in sender.events)
    player.stop()
    assert ("up", "q") in sender.events
    assert not sender.pressed


def test_liberation_interleaves_plunge_landing_click():
    """解放按不出来（滞空）时，穿插左键下落攻击落地再继续按 R。"""
    from wwguide.roster.loader import Step

    step = PlanStep(kind=StepKind.ACTION, char_id="carlotta", duration=1.5,
                    action=Step(op="liberation", label="R 解放", key="r",
                                duration=1.5))
    sender, _ = _run_step(step, wait=0.55)
    downs = _downs(sender)
    assert any(name == "r" for _, name in downs)
    assert any(name == "lmb" for _, name in downs)
    assert not sender.pressed


def test_normal_skill_does_not_plunge():
    step = _action_step(op="skill", key="e", duration=0.5)
    sender, _ = _run_step(step, wait=0.5)
    downs = _downs(sender)
    assert all(name == "e" for _, name in downs)


def test_no_input_when_on_field_char_mismatch():
    """在场角色和步骤所属角色对不上时（刚开场/误读/用户切走）不能把键按到错的人身上。"""
    sender = FakeSender()
    player = AutoPlayer(sender=sender, guard=FakeGuard())
    player.start()
    step = _action_step(op="skill", key="e", duration=0.5)
    player.set_context(("t", 0), step, True, char_ok=False)
    time.sleep(0.2)
    assert sender.events == []
    player.set_context(("t", 0), step, True, char_ok=True)
    assert _wait_until(lambda: ("down", "e") in sender.events)
    player.stop()
    assert not sender.pressed


def test_pause_releases_held_key():
    sender = FakeSender()
    player = AutoPlayer(sender=sender, guard=FakeGuard())
    player.start()
    step = _action_step(key="lmb_hold", duration=2.0)
    player.set_context(("t", 0), step, True)
    assert _wait_until(lambda: ("down", "lmb") in sender.events)
    time.sleep(0.1)
    player.set_active(False)
    assert _wait_until(lambda: not sender.pressed)
    assert ("up", "lmb") in sender.events
    player.stop()


def test_pause_during_guard_check_prevents_down():
    """guard.check() 期间收到暂停：代次已失效，绝不能补发一次按下。"""
    sender = FakeSender()
    player = AutoPlayer(sender=sender, guard=FakeGuard())
    step = _action_step(op="skill", key="e", duration=0.5)

    class PausingGuard(FakeGuard):
        def check(self):
            player.set_active(False)
            return True, ""

    player._guard = PausingGuard()
    player.start()
    player.set_context(("t", 0), step, True)
    time.sleep(0.15)
    player.stop()
    assert sender.events == []
    assert not sender.pressed


def test_resume_reholds_same_token():
    sender = FakeSender()
    player = AutoPlayer(sender=sender, guard=FakeGuard())
    step = _action_step(key="lmb_hold", duration=0.45)
    player.start()
    player.set_context(("t", 0), step, True)
    assert _wait_until(lambda: ("down", "lmb") in sender.events)

    player.set_active(False)
    assert _wait_until(lambda: not sender.pressed)
    assert _wait_until(lambda: len(sender.events) == 2)
    time.sleep(0.12)
    assert len(_downs(sender)) == 1

    player.set_active(True)
    assert _wait_until(lambda: len(_downs(sender)) >= 2)
    assert _wait_until(lambda: not sender.pressed)
    assert len(_downs(sender)) == 2
    player.stop()


def test_step_advance_releases_hold_without_retry():
    sender = FakeSender()
    player = AutoPlayer(sender=sender, guard=FakeGuard())
    step = _action_step(key="lmb_hold", duration=2.0)
    player.start()
    player.set_context(("t", 0), step, True)
    assert _wait_until(lambda: ("down", "lmb") in sender.events)

    player.set_context(("t", 1), PlanStep(kind=StepKind.NOTE), True)
    assert _wait_until(lambda: not sender.pressed)
    count = len(_downs(sender))
    time.sleep(0.2)
    assert len(_downs(sender)) == count == 1
    player.stop()


def test_stream_window_starts_after_waiting_for_guard():
    sender = FakeSender()
    guard = FakeGuard(ok=False)
    player = AutoPlayer(sender=sender, guard=guard)
    step = _action_step(key="lmb", duration=0.45)
    player.start()
    player.set_context(("t", 0), step, True)
    time.sleep(0.55)
    assert sender.events == []

    guard.ok = True
    assert _wait_until(lambda: len(_downs(sender)) >= 3, timeout=1.5)
    assert _wait_until(lambda: not sender.pressed)
    assert all(name == "lmb" for _, name in _downs(sender))
    player.stop()


def test_stream_pause_then_full_window_resume():
    sender = FakeSender()
    player = AutoPlayer(sender=sender, guard=FakeGuard())
    step = _action_step(key="lmb", duration=0.65)
    player.start()
    player.set_context(("t", 0), step, True)
    assert _wait_until(lambda: len(_downs(sender)) >= 1)
    before_pause = len(_downs(sender))

    player.set_active(False)
    assert _wait_until(lambda: not sender.pressed)
    time.sleep(0.75)
    assert len(_downs(sender)) == before_pause

    player.set_active(True)
    assert _wait_until(
        lambda: len(_downs(sender)) >= before_pause + 4, timeout=1.5)
    assert _wait_until(lambda: not sender.pressed)
    assert len(_downs(sender)) >= before_pause + 4
    player.stop()


def test_hud_blip_releases_and_retries_hold():
    sender = FakeSender()
    player = AutoPlayer(sender=sender, guard=FakeGuard())
    step = _action_step(key="lmb_hold", duration=0.45)
    player.start()
    player.set_context(("t", 0), step, True)
    assert _wait_until(lambda: ("down", "lmb") in sender.events)

    player.set_context(("t", 0), step, False)
    assert _wait_until(lambda: not sender.pressed)
    assert _wait_until(lambda: len(sender.events) == 2)
    time.sleep(0.12)
    assert len(_downs(sender)) == 1

    player.set_context(("t", 0), step, True)
    assert _wait_until(lambda: len(_downs(sender)) >= 2)
    assert _wait_until(lambda: not sender.pressed)
    assert len(_downs(sender)) == 2
    player.stop()


def test_char_mismatch_releases_and_retries_hold():
    sender = FakeSender()
    player = AutoPlayer(sender=sender, guard=FakeGuard())
    step = _action_step(key="lmb_hold", duration=0.45)
    player.start()
    player.set_context(("t", 0), step, True)
    assert _wait_until(lambda: ("down", "lmb") in sender.events)

    player.set_context(("t", 0), step, True, char_ok=False)
    assert _wait_until(lambda: not sender.pressed)
    assert _wait_until(lambda: len(sender.events) == 2)
    time.sleep(0.12)
    assert len(_downs(sender)) == 1

    player.set_context(("t", 0), step, True, char_ok=True)
    assert _wait_until(lambda: len(_downs(sender)) >= 2)
    assert _wait_until(lambda: not sender.pressed)
    assert len(_downs(sender)) == 2
    player.stop()


def test_hud_hidden_during_guard_check_prevents_down_and_recovers():
    sender = FakeSender()
    player = AutoPlayer(sender=sender, guard=FakeGuard())
    step = _action_step(op="skill", key="e", duration=0.5)
    checks = []

    class HidingGuard(FakeGuard):
        def check(self):
            checks.append(True)
            if len(checks) == 1:
                player.set_context(("t", 0), step, False, True)
            return True, ""

    player._guard = HidingGuard()
    player.start()
    player.set_context(("t", 0), step, True)
    assert _wait_until(lambda: len(checks) >= 1)
    time.sleep(0.15)
    assert sender.events == []

    player.set_context(("t", 0), step, True)
    assert _wait_until(lambda: ("down", "e") in sender.events)
    player.stop()
    assert not sender.pressed


def test_hold_guard_check_rechecks_char_state_and_releases():
    sender = FakeSender()
    player = AutoPlayer(sender=sender, guard=FakeGuard())
    step = _action_step(key="lmb_hold", duration=2.0)
    calls = []

    class MismatchOnSecondGuard(FakeGuard):
        def check(self):
            calls.append(True)
            if len(calls) == 2:
                player.set_context(("t", 0), step, True, char_ok=False)
            return True, ""

    player._guard = MismatchOnSecondGuard()
    player.start()
    player.set_context(("t", 0), step, True)
    assert _wait_until(lambda: len(calls) >= 2)
    assert _wait_until(lambda: not sender.pressed)
    assert len(_downs(sender)) == 1
    time.sleep(0.15)
    assert len(_downs(sender)) == 1

    player.set_context(("t", 0), step, True, char_ok=True)
    assert _wait_until(lambda: len(_downs(sender)) >= 2)
    player.stop()
    assert not sender.pressed


def test_send_failure_backs_off_and_recovers(monkeypatch):
    monkeypatch.setattr(auto_input_module, "SEND_RETRY_BASE", 0.05)
    monkeypatch.setattr(auto_input_module, "SEND_RETRY_MAX", 0.2)

    class FlakySender(FakeSender):
        def __init__(self):
            super().__init__()
            self.down_attempts = 0

        def down(self, name):
            self.down_attempts += 1
            if self.down_attempts <= 3:
                self.last_error = "系统拒绝发送模拟输入（错误码 5）"
                return False
            return super().down(name)

    sender = FlakySender()
    player = AutoPlayer(sender=sender, guard=FakeGuard())
    step = PlanStep(kind=StepKind.SWITCH, to_char_id="jinhsi", switch_key="1")
    player.start()
    started = time.monotonic()
    player.set_context(("t", 0), step, True)
    assert _wait_until(lambda: ("down", "1") in sender.events, timeout=1.2)
    elapsed = time.monotonic() - started
    assert sender.down_attempts == 4
    assert elapsed >= 0.30
    assert _wait_until(lambda: player.pause_reason == "")
    player.stop()
    assert not sender.pressed


def test_send_failure_backoff_interrupted_by_generation_change(monkeypatch):
    monkeypatch.setattr(auto_input_module, "SEND_RETRY_BASE", 5.0)
    monkeypatch.setattr(auto_input_module, "SEND_RETRY_MAX", 5.0)

    sender = FakeSender()
    sender.fail_down = True
    player = AutoPlayer(sender=sender, guard=FakeGuard())
    first = PlanStep(kind=StepKind.SWITCH, to_char_id="jinhsi", switch_key="1")
    second = PlanStep(kind=StepKind.SWITCH, to_char_id="jinhsi", switch_key="2")
    player.start()
    player.set_context(("t", 0), first, True)
    assert _wait_until(lambda: "系统拒绝" in player.pause_reason)

    sender.fail_down = False
    player.set_active(False)
    player.set_active(True)
    started = time.monotonic()
    player.set_context(("t", 1), second, True)
    assert _wait_until(lambda: ("down", "2") in sender.events, timeout=0.5)
    assert time.monotonic() - started < 0.5
    player.stop()
    assert not sender.pressed


def test_stop_interrupts_send_failure_backoff(monkeypatch):
    monkeypatch.setattr(auto_input_module, "SEND_RETRY_BASE", 5.0)
    monkeypatch.setattr(auto_input_module, "SEND_RETRY_MAX", 5.0)

    sender = FakeSender()
    sender.fail_down = True
    player = AutoPlayer(sender=sender, guard=FakeGuard())
    step = PlanStep(kind=StepKind.SWITCH, to_char_id="jinhsi", switch_key="1")
    player.start()
    player.set_context(("t", 0), step, True)
    assert _wait_until(lambda: "系统拒绝" in player.pause_reason)

    started = time.monotonic()
    player.stop()
    assert time.monotonic() - started < 0.5
    assert player._thread is not None and not player._thread.is_alive()
    assert not sender.pressed


def test_context_change_during_blocked_send_releases_without_down_event():
    entered = threading.Event()
    release = threading.Event()
    events = []

    class BlockingSender(FakeSender):
        def down(self, name):
            entered.set()
            assert release.wait(1.0)
            return super().down(name)

    sender = BlockingSender()
    player = AutoPlayer(
        sender=sender, guard=FakeGuard(),
        on_event=lambda kind, **data: events.append((kind, data)))
    first = PlanStep(kind=StepKind.SWITCH, to_char_id="jinhsi", switch_key="1")
    player.set_context(("t", 0), first, True)

    sent = []
    worker = threading.Thread(
        target=lambda: sent.append(player._send_down(("t", 0), 0, "1")))
    worker.start()
    assert entered.wait(1.0)

    context_done = threading.Event()

    def switch_context():
        player.set_context(("t", 1), PlanStep(kind=StepKind.NOTE), True)
        context_done.set()

    context_thread = threading.Thread(target=switch_context)
    context_thread.start()
    assert context_done.wait(0.5)
    release.set()
    worker.join(1.0)
    context_thread.join(1.0)

    assert sent == [False]
    assert sender.events == [("down", "1"), ("up", "1")]
    assert not sender.pressed
    assert "down" not in [kind for kind, _ in events]


def test_pause_during_blocked_send_releases_without_down_event():
    entered = threading.Event()
    release = threading.Event()
    events = []

    class BlockingSender(FakeSender):
        def down(self, name):
            entered.set()
            assert release.wait(1.0)
            return super().down(name)

    sender = BlockingSender()
    player = AutoPlayer(
        sender=sender, guard=FakeGuard(),
        on_event=lambda kind, **data: events.append((kind, data)))
    step = _action_step(op="skill", key="e", duration=0.5)
    player.set_context(("t", 0), step, True)

    sent = []
    worker = threading.Thread(
        target=lambda: sent.append(player._send_down(("t", 0), 0, "e")))
    worker.start()
    assert entered.wait(1.0)
    player.set_active(False)
    release.set()
    worker.join(1.0)

    assert sent == [False]
    assert sender.events == [("down", "e"), ("up", "e")]
    assert not sender.pressed
    assert "down" not in [kind for kind, _ in events]
