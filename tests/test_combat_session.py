"""战斗会话回归：时钟冻结、输入竞态、发送恢复与线程异常退避。"""

from __future__ import annotations

import threading
import time

import pytest

import wwguide.combat.session as session_module
from wwguide.combat.session import ScriptedBattleSession
from wwguide.roster.loader import Roster
from wwguide.vision.state import GameState, SkillState


class FakeClock:
    def __init__(self, value: float = 100.0) -> None:
        self._lock = threading.Lock()
        self._value = float(value)

    def __call__(self) -> float:
        with self._lock:
            return self._value

    def advance(self, seconds: float) -> None:
        with self._lock:
            self._value += max(0.0, float(seconds))


class FakeSender:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.events: list[tuple] = []
        self.pressed: set[str] = set()
        self.last_error = "发送按键失败"
        self.fail_down = False
        self.block_down = False
        self.entered = threading.Event()
        self.release_after_block = threading.Event()
        self.down_event = threading.Event()

    def down(self, key: str) -> bool:
        with self._lock:
            self.events.append(("down_attempt", key))
        self.entered.set()
        if self.block_down:
            self.release_after_block.wait(timeout=2.0)
        if self.fail_down:
            with self._lock:
                self.events.append(("down_failed", key))
            return False
        with self._lock:
            self.events.append(("down", key))
            self.pressed.add(key)
        self.down_event.set()
        return True

    def up(self, key: str) -> None:
        with self._lock:
            self.events.append(("up", key))
            self.pressed.discard(key)

    def release_all(self) -> None:
        with self._lock:
            self.events.append(("release_all",))
            keys = list(self.pressed)
        for key in keys:
            self.up(key)

    def kinds(self) -> list[str]:
        with self._lock:
            return [event[0] for event in self.events]


class FakeGuard:
    def __init__(self, ok: bool = True) -> None:
        self._lock = threading.Lock()
        self.ok = ok
        self.reason = "游戏窗口不在前台"
        self.calls = 0

    def check(self) -> tuple[bool, str]:
        with self._lock:
            self.calls += 1
            ok = self.ok
        return (True, "") if ok else (False, self.reason)

    def focus(self) -> bool:
        return True


def _visible(
    *,
    current_index: int = 0,
    resonance_ready: bool = False,
) -> GameState:
    skills = {
        "resonance": SkillState(
            ready=resonance_ready,
            confidence=1.0,
        ),
        "echo": SkillState(),
        "liberation": SkillState(),
    }
    return GameState(
        hud_visible=True,
        party_visible=True,
        current_index=current_index,
        skills=skills,
    )


def _hidden() -> GameState:
    return GameState(
        hud_visible=False,
        party_visible=False,
        current_index=-1,
    )


def _wait_until(predicate, timeout: float = 1.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return bool(predicate())


def _live_session(
    *,
    clock: FakeClock | None = None,
    sender: FakeSender | None = None,
    guard: FakeGuard | None = None,
    on_status=None,
    on_event=None,
) -> ScriptedBattleSession:
    session = ScriptedBattleSession(
        Roster(),
        sender=sender or FakeSender(),
        guard=guard or FakeGuard(),
        monotonic=clock or FakeClock(),
        on_status=on_status,
        on_event=on_event,
    )
    session._running = True
    return session


def test_pause_freezes_battle_clock_and_buffers_wait_next_until_resume():
    clock = FakeClock(100.0)
    session = _live_session(clock=clock)

    clock.advance(2.0)
    assert session.now() == pytest.approx(102.0)
    session.set_active(False)
    clock.advance(10.0)
    assert session.now() == pytest.approx(102.0)

    view = session.update_snapshot(_visible())
    results = []
    waiter = threading.Thread(
        target=lambda: results.append(session.wait_next(0, timeout=0.5)))
    waiter.start()
    time.sleep(0.04)
    assert waiter.is_alive()
    assert results == []

    session.set_active(True)
    waiter.join(timeout=1.0)
    assert results and results[0] is view
    assert session.now() == pytest.approx(102.0)
    clock.advance(1.0)
    assert session.now() == pytest.approx(103.0)


def test_sleep_does_not_expire_while_paused():
    clock = FakeClock(50.0)
    session = _live_session(clock=clock)
    session.set_active(False)
    result = []
    sleeper = threading.Thread(
        target=lambda: result.append(session.sleep(0.2)))
    sleeper.start()
    time.sleep(0.25)
    assert sleeper.is_alive()
    assert result == []

    session.set_active(True)
    clock.advance(0.1)
    time.sleep(0.03)
    assert sleeper.is_alive()
    clock.advance(0.15)
    sleeper.join(timeout=1.0)
    assert result == [True]


def test_send_failure_releases_transient_pause_after_backoff(monkeypatch):
    monkeypatch.setattr(session_module, "SEND_RETRY_BASE", 0.01)
    monkeypatch.setattr(session_module, "SEND_RETRY_MAX", 0.02)
    clock = FakeClock(100.0)
    sender = FakeSender()
    sender.fail_down = True
    session = _live_session(clock=clock, sender=sender)
    session.update_snapshot(_visible())

    assert session.down("e") is False

    assert "send" in session._auto_pause_tokens
    assert session.pause_reason
    session.clear_transient_pause()
    assert "send" not in session._auto_pause_tokens
    assert session.pause_reason == ""
    clock.advance(1.0)
    assert session.now() == pytest.approx(101.0)


@pytest.mark.parametrize("action", ["pause", "team"])
def test_tap_aborts_and_releases_when_invalidated_during_hold(action):
    clock = FakeClock(10.0)
    sender = FakeSender()
    session = _live_session(clock=clock, sender=sender)
    session.update_snapshot(_visible())
    results = []
    worker = threading.Thread(
        target=lambda: results.append(session.tap("e", hold=2.0)))
    worker.start()
    assert sender.down_event.wait(timeout=1.0)

    if action == "pause":
        session.set_active(False)
    else:
        session.set_team(["alpha"], [0])
    worker.join(timeout=1.0)

    assert results == [False]
    assert not sender.pressed


@pytest.mark.parametrize("action", ["stop", "team"])
def test_inflight_down_is_released_after_stop_or_team_change(action):
    sender = FakeSender()
    sender.block_down = True
    session = _live_session(sender=sender)
    session.update_snapshot(_visible())
    results = []
    down_worker = threading.Thread(
        target=lambda: results.append(session.down("e")))
    down_worker.start()
    assert sender.entered.wait(timeout=1.0)
    old_team_generation = session.team_generation

    if action == "stop":
        mutator = threading.Thread(target=session.stop)
        changed = lambda: not session.running
    else:
        mutator = threading.Thread(
            target=lambda: session.set_team(["alpha"], [0]))
        changed = lambda: session.team_generation > old_team_generation
    mutator.start()
    assert _wait_until(changed)
    sender.release_after_block.set()

    down_worker.join(timeout=1.0)
    mutator.join(timeout=1.0)
    assert results == [False]
    assert not sender.pressed
    assert sender.kinds().index("down") < sender.kinds().index("up")


def test_focus_loss_freezes_battle_clock_during_guard_wait():
    clock = FakeClock(200.0)
    guard = FakeGuard(ok=False)
    sender = FakeSender()
    events = []
    session = _live_session(
        clock=clock, sender=sender, guard=guard,
        on_event=lambda kind, **data: events.append((kind, data)))
    session.update_snapshot(_visible())

    results = []
    worker = threading.Thread(
        target=lambda: results.append(session.down("e")))
    worker.start()
    assert _wait_until(lambda: "不在前台" in session.pause_reason)
    clock.advance(5.0)
    assert session.now() == pytest.approx(200.0)

    guard.ok = True
    worker.join(timeout=1.0)
    assert results == [True]
    assert session.now() == pytest.approx(200.0)
    clock.advance(1.0)
    assert session.now() == pytest.approx(201.0)
    assert any(kind == "down" for kind, _data in events)
    session.up("e")
    assert not sender.pressed


def test_wait_send_ready_guard_timeout_is_bounded():
    guard = FakeGuard(ok=False)
    session = _live_session(guard=guard)
    session.update_snapshot(_visible())

    started = time.monotonic()
    assert session.wait_send_ready(timeout=0.02) is None
    elapsed = time.monotonic() - started

    assert elapsed < 0.5
    assert "不在前台" in session.pause_reason


def test_wait_send_ready_waits_for_control_frame_then_resumes():
    session = _live_session()
    session.update_snapshot(_hidden())
    results = []
    worker = threading.Thread(
        target=lambda: results.append(
            session.wait_send_ready(timeout=0.5)))
    worker.start()
    time.sleep(0.03)
    assert worker.is_alive()

    visible = session.update_snapshot(_visible())
    worker.join(timeout=1.0)

    assert results == [visible]


def test_send_failure_freezes_battle_clock_and_recovers(monkeypatch):
    monkeypatch.setattr(session_module, "SEND_RETRY_BASE", 0.01)
    monkeypatch.setattr(session_module, "SEND_RETRY_MAX", 0.02)
    clock = FakeClock(300.0)
    sender = FakeSender()
    sender.fail_down = True
    events = []
    session = _live_session(
        clock=clock, sender=sender,
        on_event=lambda kind, **data: events.append((kind, data)))
    session.update_snapshot(_visible())

    assert session.down("e") is False
    assert session.now() == pytest.approx(300.0)
    wait_started = time.monotonic()
    assert session.wait_next(
        session.revision(), timeout=0.02) is None
    assert time.monotonic() - wait_started < 0.5
    assert session.now() == pytest.approx(300.0)
    clock.advance(5.0)
    assert session.now() == pytest.approx(300.0)
    assert session.last_input_revision == 0

    sender.fail_down = False
    assert session.tap("e", hold=0.0) is True
    assert session.now() == pytest.approx(300.0)
    clock.advance(1.0)
    assert session.now() == pytest.approx(301.0)
    assert not sender.pressed
    assert session.pause_reason == ""

    kinds = [kind for kind, _data in events]
    assert kinds.count("send_failure") == 1
    assert kinds.count("down") == 1
    failure = next(data for kind, data in events if kind == "send_failure")
    assert failure["failures"] == 1
    assert failure["delay"] == pytest.approx(0.01)


def test_down_event_exposes_snapshot_and_publish_age():
    clock = FakeClock(100.0)
    events = []
    session = _live_session(
        clock=clock,
        on_event=lambda kind, **data: events.append((kind, data)),
    )
    session.update_snapshot(_visible(), captured_at=99.8)
    clock.advance(0.05)

    assert session.down("e") is True

    down = next(data for kind, data in events if kind == "down")
    assert down["snapshot_age_ms"] == pytest.approx(250.0)
    assert down["publish_to_down_ms"] == pytest.approx(50.0)


def test_chord_presses_and_releases_keys_in_order():
    session = _live_session()
    session.update_snapshot(_visible(resonance_ready=True))

    assert session.chord(
        "lmb",
        "r",
        hold_before=0.0,
        press_hold=0.0,
        hold_after=0.0,
    ) is True

    key_events = [
        (kind, key)
        for kind, key in session._sender.events
        if kind in ("down", "up")
    ]
    assert key_events == [
        ("down", "lmb"),
        ("down", "r"),
        ("up", "r"),
        ("up", "lmb"),
    ]
    assert not session._sender.pressed


def test_chord_releases_held_key_when_inserted_press_fails(monkeypatch):
    monkeypatch.setattr(session_module, "SEND_RETRY_BASE", 0.001)
    monkeypatch.setattr(session_module, "SEND_RETRY_MAX", 0.001)

    class FailR(FakeSender):
        def down(self, key: str) -> bool:
            if key == "r":
                return False
            return super().down(key)

    sender = FailR()
    session = _live_session(sender=sender)
    session.update_snapshot(_visible(resonance_ready=True))

    assert session.chord(
        "lmb",
        "r",
        hold_before=0.0,
        press_hold=0.0,
        hold_after=0.0,
    ) is False

    assert ("down", "lmb") in sender.events
    assert ("up", "lmb") in sender.events
    assert "lmb" not in sender.pressed


def test_chord_aborts_and_releases_when_paused_while_holding():
    session = _live_session()
    session.update_snapshot(_visible(resonance_ready=True))
    results = []
    worker = threading.Thread(target=lambda: results.append(session.chord(
        "lmb",
        "r",
        hold_before=1.0,
        press_hold=0.0,
        hold_after=0.0,
    )))
    worker.start()
    assert session._sender.down_event.wait(timeout=1.0)
    assert session.is_key_held("lmb")

    session.set_active(False)
    worker.join(timeout=1.0)

    assert results == [False]
    assert not session._sender.pressed
    assert ("down", "r") not in session._sender.events


def test_chord_does_not_send_press_after_focus_loss_releases_hold():
    guard = FakeGuard()

    class DropFocusSender(FakeSender):
        def down(self, key: str) -> bool:
            ok = super().down(key)
            if ok and key == "lmb":
                guard.ok = False
            return ok

        def release_all(self) -> None:
            super().release_all()
            self.released.set()

    sender = DropFocusSender()
    sender.released = threading.Event()
    session = _live_session(sender=sender, guard=guard)
    session.update_snapshot(_visible(resonance_ready=True))
    old_generation = session.input_generation
    results = []
    worker = threading.Thread(target=lambda: results.append(session.chord(
        "lmb",
        "r",
        hold_before=0.0,
        press_hold=0.0,
        hold_after=0.0,
    )))
    worker.start()
    assert sender.released.wait(timeout=1.0)
    assert "lmb" not in sender.pressed
    assert _wait_until(
        lambda: session.input_generation > old_generation,
        timeout=0.5,
    )

    guard.ok = True
    worker.join(timeout=1.0)

    assert results == [False]
    assert ("down", "r") not in sender.events
    assert not sender.pressed


def test_tap_rejects_expected_generation_after_pause_resume():
    sender = FakeSender()
    session = _live_session(sender=sender)
    session.update_snapshot(_visible(resonance_ready=True))
    old_generation = session.input_generation
    session.set_active(False)
    session.set_active(True)

    assert session.tap("e", expected_generation=old_generation) is False
    assert ("down", "e") not in sender.events


def test_hold_ignores_pre_send_until_frame_and_stops_on_new_frame():
    session = _live_session()
    session.update_snapshot(_visible(resonance_ready=True))
    results = []
    holder = threading.Thread(target=lambda: results.append(session.hold(
        "lmb",
        1.0,
        until=lambda state: state.skill_ready("resonance"),
    )))
    holder.start()
    assert session._sender.down_event.wait(timeout=1.0)
    time.sleep(0.04)
    assert holder.is_alive()
    assert "lmb" in session._sender.pressed

    session.update_snapshot(_visible(resonance_ready=True))
    holder.join(timeout=1.0)

    assert results == [True]
    assert not session._sender.pressed


def test_hold_aborts_if_control_disappears_or_focus_is_lost():
    for failure in ("control", "guard"):
        sender = FakeSender()
        guard = FakeGuard()
        session = _live_session(sender=sender, guard=guard)
        session.update_snapshot(_visible())
        results = []
        holder = threading.Thread(
            target=lambda: results.append(session.hold("lmb", 2.0)))
        holder.start()
        assert sender.down_event.wait(timeout=1.0)
        if failure == "control":
            session.update_snapshot(_hidden())
        else:
            guard.ok = False
        holder.join(timeout=1.0)
        assert results == [False]
        assert not sender.pressed


def test_status_callbacks_are_serialized_and_status_copies_are_isolated():
    entered = threading.Event()
    release = threading.Event()
    received = []

    def on_status(status):
        received.append(status.action)
        if status.action == "first":
            entered.set()
            release.wait(timeout=1.0)

    session = _live_session(on_status=on_status)
    first = threading.Thread(target=lambda: session.set_status(
        "first", "A", tracks=[("alpha", "留场", 1.0, False)]))
    second = threading.Thread(target=lambda: session.set_status(
        "second", "B"))
    first.start()
    assert entered.wait(timeout=1.0)
    second.start()
    time.sleep(0.03)
    assert received == ["first"]
    release.set()
    first.join(timeout=1.0)
    second.join(timeout=1.0)

    assert received == ["first", "second"]
    copied = session.status()
    assert copied.action == "second"
    copied.tracks.append(("x", "y", 2.0, True))
    assert session.status().tracks == []


def test_clear_context_compat_releases_input_and_invalidates_generation():
    sender = FakeSender()
    session = _live_session(sender=sender)
    session.update_snapshot(_visible())
    assert session.down("e") is True
    assert "e" in sender.pressed
    old_generation = session._generation
    session._task = object()

    session.clear_context()

    assert session._generation > old_generation
    assert session._task is None
    assert not sender.pressed


def test_set_team_clears_stale_view_status_and_releases_input():
    sender = FakeSender()
    session = _live_session(sender=sender)
    session.update_snapshot(_visible())
    assert session.down("e") is True
    session.set_status("旧状态", "旧角色")
    old_generation = session.team_generation

    session.set_team(["alpha", "beta"], [0, 2])

    assert session.team_generation == old_generation + 1
    assert session.latest() is None
    assert session.current_char_id() is None
    assert session.status().action == "待命"
    assert not sender.pressed


def test_run_exception_backoff_releases_keys_without_hot_loop(monkeypatch):
    monkeypatch.setattr(session_module, "SCRIPT_ERROR_BACKOFF_BASE", 0.03)
    monkeypatch.setattr(session_module, "SCRIPT_ERROR_BACKOFF_MAX", 0.05)
    sender = FakeSender()
    events = []
    session = ScriptedBattleSession(
        Roster(),
        sender=sender,
        guard=FakeGuard(),
        monotonic=FakeClock(0.0),
        on_event=lambda kind, **data: events.append((kind, data)),
    )
    calls = []

    class FlakyTask:
        team_generation = 0

        def tick(self):
            calls.append(time.monotonic())
            sender.down("e")
            raise RuntimeError("script broke")

    task = FlakyTask()
    session._task_for_current_team = lambda: task
    session.start()
    try:
        assert _wait_until(lambda: len(calls) >= 2, timeout=1.0)
        assert _wait_until(lambda: not sender.pressed, timeout=1.0)
        assert calls[1] - calls[0] >= 0.025
        assert session.pause_reason.startswith("战斗脚本出错")
        assert "release_all" in sender.kinds()
        assert any(kind == "script_error" for kind, _data in events)
        assert len(calls) <= 4
    finally:
        session.stop()
    assert not sender.pressed


@pytest.mark.parametrize("cancel", [False, True])
def test_indefinite_local_ready_wait_reports_missing_frame_and_clears_reason(cancel):
    clock = FakeClock(100.0)
    session = _live_session(clock=clock)
    session.update_snapshot(_hidden())
    evidence = []
    start_generation = session.input_generation
    waiter = threading.Thread(
        target=lambda: evidence.append(session.wait_send_ready(
            timeout=None, expected_generation=start_generation)), daemon=True)
    waiter.start()
    try:
        assert _wait_until(lambda: session.pause_reason
                           == session_module.CONTROL_FRAME_WAIT_REASON)
        clock.advance(10.0)
        assert session.now() == pytest.approx(100.0)
        assert not evidence
        if cancel:
            session.set_active(False)
        else:
            new_view = session.update_snapshot(_visible())
        waiter.join(1)
        assert not waiter.is_alive()
        assert evidence == ([None] if cancel else [new_view])
        assert not session.pause_reason
        if cancel:
            session.set_active(True)
        clock.advance(3.0)
        assert session.now() == pytest.approx(103.0)
    finally:
        session.stop()
        waiter.join(1)
