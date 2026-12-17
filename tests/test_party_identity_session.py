"""The App and real session share a guarded input path with fake I/O only."""

from dataclasses import replace
from queue import Queue
from threading import Thread
from types import SimpleNamespace
import time

import pytest

from tests.test_combat_app import _roster
from tests.test_combat_session import FakeClock, FakeGuard, FakeSender, _wait_until
from tests.test_party_identity import _frame, _scene
from wwguide import app as app_module
from wwguide.app import App
from wwguide.combat import session as session_module
from wwguide.combat.session import ScriptedBattleSession
from wwguide.custom_axis import AxisStep, CustomAxis
from wwguide.rl.control import LivePolicyController
from wwguide.vision.state import GameState


ORIGINAL = {0: "carlotta", 2: "sanhua"}
SWAPPED = {0: "sanhua", 2: "carlotta"}
REPLACED = {0: "carlotta", 2: "verina"}


@pytest.fixture
def battle(monkeypatch):
    clock, guard, sender = FakeClock(), FakeGuard(), FakeSender()
    timing = SimpleNamespace(monotonic=clock, time=time.time, perf_counter=time.perf_counter)
    monkeypatch.setattr(app_module, "time", timing)
    monkeypatch.setattr(session_module, "time", timing)
    app = object.__new__(App)
    app.roster = _roster()
    session = app._combat_session = app._auto_player = ScriptedBattleSession(
        app.roster, guard=guard, sender=sender, monotonic=clock)
    session._running = True  # drive synchronously; no worker, capture or global hooks
    app._custom_axis = app.team_ids = None
    app._last_frame = app._last_state = None
    app._using_live_model = False
    app._auto_started_once = True
    app._party_focus_generation = None
    app._last_trace_state_at = 0.0
    app.toggle_key = "F10"
    messages = []
    app.overlay = SimpleNamespace(show_message=lambda *args: messages.append(args),
                                  set_step=lambda **kwargs: None)
    layout, portraits = _scene()
    app._templates = list(portraits.items())
    app._rover_elements = {}
    monkeypatch.setattr(app, "_load_templates", lambda: app._templates)
    state = GameState(current_index=0)
    monkeypatch.setattr(app_module, "read_frame", lambda *a, **k: replace(state))

    def read(mapping, *, advance=0.42, capture=None):
        clock.advance(advance)
        if capture is None:
            capture = session.begin_capture()
            assert capture is not None
        app._process(_frame(layout, portraits, mapping), layout,
                     captured_at=session.now(), capture=capture)

    yield SimpleNamespace(app=app, session=session, read=read, state=state,
                          sender=sender, guard=guard, clock=clock, messages=messages)
    session.stop()


@pytest.mark.parametrize(("mode", "changed"), [
    ("plan", SWAPPED), ("axis", REPLACED), ("policy", REPLACED),
])
def test_conflict_disarms_shared_input_and_releases_in_all_modes(battle, mode, changed):
    app, session, read = battle.app, battle.session, battle.read
    if mode == "axis":
        app._apply_custom_axis(CustomAxis(
            "试验轴", list(ORIGINAL.values()),
            [AxisStep("1", "carlotta", 0, "skill", "e", 0.05)],
            slots=list(ORIGINAL)))
    else:
        if mode == "policy":
            app._using_live_model = True
            session.set_external_control(True)
        app._start_with_team(list(ORIGINAL.values()), list(ORIGINAL))
    if mode != "policy":
        assert session._task.source == ("local_axis" if mode == "axis" else "local_plan")

    read(ORIGINAL)
    assert session.current_char_id() == "carlotta"
    assert session.down("e") and battle.sender.pressed == {"e"}
    generation, team_generation = session.input_generation, session.team_generation

    read(changed)
    assert session.active and session.latest() is None
    assert not battle.sender.pressed and ("up", "e") in battle.sender.events
    assert session.wait_send_ready(timeout=0) is None
    assert not session.tap("q", expected_generation=generation)
    assert app.plan is not None

    read(changed, advance=0.20)
    assert not session.active and not session.toggle_active()
    assert session.current_char_id() is None and session.latest() is None
    assert session._task is None
    assert session.team_generation > team_generation
    assert app.plan is None and app.engine is None
    assert "头像位" in session.pause_reason
    assert not session.down("q")
    assert ("down_attempt", "q") not in battle.sender.events
    if mode == "axis":
        assert "自定义轴" in battle.messages[-1][1]
        app._on_restart()
        app._rescan()
        assert app.plan is None and not session.active
    elif mode == "policy":
        policy = SimpleNamespace(choose=lambda _: pytest.fail("失效阵容不得触发策略推断"))
        assert LivePolicyController(session, policy, team_ids=list(ORIGINAL.values())).step() is None


@pytest.mark.parametrize("live", [False, True])
def test_f5_rebinds_only_fresh_frames_and_requires_explicit_restart(battle, live):
    app, session, read = battle.app, battle.session, battle.read
    if live:
        app._using_live_model = True
        session.set_external_control(True)
        app._rl_controller = LivePolicyController(session, object())
    app._start_with_team(list(ORIGINAL.values()), list(ORIGINAL))
    read(ORIGINAL)
    read(SWAPPED)
    read(SWAPPED)
    assert "F5" in battle.messages[-1][1]
    pre_f5 = session.begin_capture()
    app._rescan()
    read(ORIGINAL, capture=pre_f5)
    assert app.plan is None and session.latest() is None
    app._toggle_auto()
    assert not session.active
    read(SWAPPED)
    assert app._current_team() == list(SWAPPED.values())
    if live:
        assert app._rl_controller.team_ids == list(SWAPPED.values())
    assert app._current_slots() == [0, 2] and not session.active
    assert not session.down("q")
    app._toggle_auto()
    read(SWAPPED, advance=0.03)
    assert session.active and session.current_char_id() == "sanhua"


def test_manual_without_templates_preserves_switch_pause_and_stop(battle):
    app, session, read = battle.app, battle.session, battle.read
    app._templates.clear()
    app.team_ids = list(ORIGINAL.values())
    app._start_with_team(app.team_ids, list(ORIGINAL))
    read(ORIGINAL)
    assert session.down("e")
    battle.state.current_index = 2
    read(ORIGINAL, advance=0.03)
    assert session.current_char_id() == "sanhua"
    app._toggle_auto()
    assert not session.active and not battle.sender.pressed
    app._toggle_auto()
    read(ORIGINAL)
    assert session.down("q")
    session.stop()
    assert not battle.sender.pressed and session.begin_capture() is None


def test_manual_conflict_requires_explicit_reselection(battle):
    app, session, read = battle.app, battle.session, battle.read
    app.team_ids = list(ORIGINAL.values())
    app._start_with_team(app.team_ids, list(ORIGINAL))
    read(ORIGINAL)
    read(REPLACED)
    read(REPLACED)
    assert "手动指定阵容" in battle.messages[-1][1]
    app._rescan()
    app._toggle_auto()
    assert app.plan is None and not session.active


def test_focus_loss_rejects_old_capture_and_breaks_candidate_streak(battle):
    app, session, read = battle.app, battle.session, battle.read
    app._start_with_team(list(ORIGINAL.values()), list(ORIGINAL))
    read(ORIGINAL)
    read(REPLACED)
    old = session.begin_capture()
    battle.guard.ok = False
    assert session.begin_capture() is None
    battle.guard.ok = True
    read(REPLACED, capture=old)
    assert session.active and session.latest() is None
    read(REPLACED, advance=0.20)
    assert session.active and session.latest() is None
    read(REPLACED, advance=0.20)
    assert not session.active


@pytest.mark.parametrize("held", [False, True], ids=["no_held_input", "held_input"])
def test_axis_empty_wait_requires_two_fresh_frames_after_focus_loss(battle, monkeypatch, held):
    app, session, sender = battle.app, battle.session, battle.sender
    monkeypatch.setattr(app_module, "read_character_state", lambda *_: SimpleNamespace(
        forte=0.0, confidence=1.0))
    app._apply_custom_axis(CustomAxis(
        "失焦回归", list(ORIGINAL.values()), [
            AxisStep("wait", "carlotta", 0, "wait", "none", 1.2, condition="forte_empty"),
            AxisStep("next", "carlotta", 0, "skill", "e", 0.05),
        ], slots=list(ORIGINAL), loop_from=None))
    battle.read(ORIGINAL)
    runner = session._task_for_current_team()
    outcomes = []

    def record_event(kind, **data):
        if kind == "condition_wait":
            outcomes.append(data["outcome"])

    monkeypatch.setattr(session, "_on_event", record_event)
    progress = Queue()
    wait_send_ready = session.wait_send_ready

    def report_wait(**kwargs):
        if not kwargs.get("require_control", True):
            progress.put(kwargs["after_revision"])
        return wait_send_ready(**kwargs)

    def tick():
        try:
            runner.tick()
        finally:
            progress.put(None)

    monkeypatch.setattr(session, "wait_send_ready", report_wait)
    workers = []

    def start_tick():
        worker = Thread(target=tick, daemon=True)
        workers.append(worker)
        worker.start()
        assert progress.get(timeout=2) == session.revision()

    def assert_waiting_for_next_frame():
        assert progress.get(timeout=2) == session.revision(), (
            "wait finished before a second fresh frame")
        assert runner.index == 0 and not outcomes

    def guard_paused():
        with session._lock:
            return any(token.startswith("guard:") for token in session._auto_pause_tokens)

    try:
        start_tick()
        battle.read(ORIGINAL, advance=0.07)
        assert_waiting_for_next_frame()
        if held:
            assert session.down("q") and sender.pressed == {"q"}

        battle.clock.advance(0.01)
        old_capture = session.begin_capture()
        assert old_capture is not None
        battle.guard.ok = False
        assert session.begin_capture() is None
        assert "不在前台" in session.pause_reason
        if held:
            assert progress.get(timeout=2) is None
            workers[-1].join(timeout=2)
            assert not workers[-1].is_alive() and not sender.pressed
            assert ("up", "q") in sender.events
        else:
            assert _wait_until(guard_paused)
            frozen_time = session.now()
            battle.clock.advance(0.2)
            assert session.now() == frozen_time

        battle.guard.ok = True
        battle.read(ORIGINAL, advance=0.03, capture=old_capture)
        assert session.latest() is None and not outcomes
        if held:
            start_tick()
        battle.read(ORIGINAL, advance=0.03)
        assert_waiting_for_next_frame()
        battle.read(ORIGINAL, advance=0.03)
        assert progress.get(timeout=2) is None
        assert runner.index == 1 and outcomes == ["matched"]
        assert not sender.pressed and ("down_attempt", "e") not in sender.events
    finally:
        session.stop()
        for worker in workers:
            worker.join(timeout=2)
            assert not worker.is_alive()
