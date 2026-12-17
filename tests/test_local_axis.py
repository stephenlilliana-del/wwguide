"""Offline integration checks for the current load / tick / generation contract."""
from pathlib import Path
from threading import Event, Thread

import pytest

from wwguide.combat.local_axis import LocalAxisRunner
from wwguide.combat.local_plan import LocalPlanRunner
from wwguide.combat.session import ScriptedBattleSession
from wwguide.custom_axis import AxisStep, CustomAxis
from wwguide.planner.rotation import PlanStep, StepKind, TeamPlan
from wwguide.roster.loader import Character, Roster, Step
from wwguide.vision.state import GameState


class MemorySender:
    """Records transitions in memory; never touches the operating system."""
    def __init__(self):
        self.keys = []
        self.held = set()

    def down(self, key):
        self.keys.append(("down", key))
        self.held.add(key)
        return True

    def up(self, key):
        self.keys.append(("up", key))
        self.held.discard(key)
        return True

    def release_all(self):
        for key in tuple(self.held):
            self.up(key)


class ScreenGuard:
    def __init__(self):
        self.checked = Event()

    def check(self):
        self.checked.set()
        return True, ""


@pytest.fixture
def rig():
    sender, guard = MemorySender(), ScreenGuard()
    actor = Character("a", "A", "A", "wind", "main_dps", "high",
                      ["test"], {}, [], 0.0, 0.0)
    session = ScriptedBattleSession(Roster(chars={"a": actor}),
                                    sender=sender, guard=guard)
    # Tick synchronously: this tests the real session without its worker or a game.
    session._running = True
    try:
        yield session, sender, guard
    finally:
        session.stop()
        assert not sender.held


def axis(*, repeat=1, cycles=1):
    return CustomAxis("test", ["a"], [
        AxisStep("s", "a", 0, "attack", "lmb", 0.02, repeat=repeat)],
        loop_from=0, loop_count=cycles)


def plan(key="lmb"):
    action = Step("attack", "test", key, 0.02)
    return TeamPlan(["a"], steps=[
        PlanStep(StepKind.ACTION, char_id="a", action=action, duration=0.02)],
        loop_count=1)


def publish(session, slot=0):
    return session.update_snapshot(GameState(hud_visible=True, current_index=slot))


def test_local_axis_runner_does_not_import_legacy_scripts():
    import ast
    path = Path(__file__).resolve().parents[1] / "wwguide" / "combat" / "local_axis.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    imports = [name.name for node in ast.walk(tree) if isinstance(node, ast.Import)
               for name in node.names]
    imports.extend((node.module or "") + "." + name.name
                   for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
                   for name in node.names)
    assert not any("combat.scripts" in name or name.endswith(".script_for")
                   for name in imports)


def test_session_routes_custom_axis_through_local_runner(rig):
    session, sender, _ = rig
    session.load_axis(axis())
    runner = session._task_for_current_team()
    assert isinstance(runner, LocalAxisRunner)
    publish(session)
    runner.tick()
    assert runner.done and not runner.error
    assert sender.keys == [("down", "lmb"), ("up", "lmb")]


def test_local_axis_runner_waits_for_pause_and_finishes_loops(rig):
    session, sender, _ = rig
    session.load_axis(axis(repeat=2, cycles=2))
    runner = session._task_for_current_team()
    for _ in range(4):
        publish(session)
        assert not runner.done
        runner.tick()
    assert runner.done and not runner.error and runner.cycle == 2
    runner.tick()
    assert sender.keys == [("down", "lmb"), ("up", "lmb")] * 4


def test_local_axis_runner_does_not_send_when_paused(rig):
    session, sender, _ = rig
    session.load_axis(axis())
    runner = session._task_for_current_team()
    session.set_active(False)
    publish(session)
    runner.tick()
    assert not sender.keys and not runner.done
    session.set_active(True)
    publish(session)
    runner.tick()
    assert runner.done and sender.keys == [("down", "lmb"), ("up", "lmb")]


def test_local_plan_runner_uses_own_plan_and_waits_for_pause(rig):
    session, sender, _ = rig
    original = plan()
    session.load_local_plan(original)
    runner = session._task_for_current_team()
    assert isinstance(runner, LocalPlanRunner)
    original.steps.clear()
    session.set_active(False)
    runner.tick()
    assert not sender.keys and not runner.done
    session.set_active(True)
    publish(session)
    runner.tick()
    assert runner.done and not runner.error
    assert sender.keys == [("down", "lmb"), ("up", "lmb")]


def test_local_plan_runner_stops_when_plan_is_replaced(rig):
    session, sender, _ = rig
    session.load_local_plan(plan("lmb"))
    old = session._task_for_current_team()
    session.load_local_plan(plan("e"))
    new = session._task_for_current_team()
    assert old is not new and session.local_generation(old) is None
    publish(session)
    old.tick()
    assert not sender.keys
    new.tick()
    assert sender.keys == [("down", "e"), ("up", "e")]


def test_local_axis_uses_real_session_tap_and_refuses_unknown_character(rig):
    session, sender, guard = rig
    session.load_axis(axis())
    runner = session._task_for_current_team()
    publish(session, slot=-1)
    worker = Thread(target=runner.tick, daemon=True)
    worker.start()
    try:
        assert guard.checked.wait(1), "runner did not reach frame gating"
        assert not sender.keys
    finally:
        session.set_active(False)
        worker.join(1)
    assert not worker.is_alive() and not sender.keys and not runner.done
    session.set_active(True)
    publish(session)
    runner.tick()
    assert sender.keys == [("down", "lmb"), ("up", "lmb")]


@pytest.mark.parametrize(("kind", "duration"), [(StepKind.NOTE, 0.0),
                                                (StepKind.WAIT, 0.005)])
def test_passive_steps_keep_declared_duration_without_press_floor(rig, monkeypatch,
                                                                  kind, duration):
    session, sender, _ = rig
    with_note = plan()
    with_note.steps.insert(0, PlanStep(kind, duration=duration))
    session.load_local_plan(with_note)
    waits = []
    def capture(seconds, *, expected_generation):
        waits.append(seconds)
        return expected_generation == session.input_generation
    monkeypatch.setattr(session, "sleep", capture)
    session._task_for_current_team().tick()
    assert waits == [duration]
    assert not sender.keys


def test_input_steps_still_respect_minimum_press(rig, monkeypatch):
    from wwguide.combat.local_sequence import MIN_PRESS

    session, _, _ = rig
    short = plan()
    short.steps[0].duration = 0.005
    session.load_local_plan(short)
    runner = session._task_for_current_team()
    durations = []

    def record_execution(step, generation, duration):
        durations.append(duration)
        return True

    monkeypatch.setattr(runner, "_execute", record_execution)
    runner.tick()
    assert durations == [MIN_PRESS]


def test_local_plan_resumes_after_completed_tap_without_replaying_it(rig, monkeypatch):
    session, sender, _ = rig
    combo = plan()
    combo.steps[0].action = Step("attack", "combo", "lmb", 0.09, count=3)
    combo.steps[0].duration = 0.09
    session.load_local_plan(combo)
    runner = session._task_for_current_team()
    original_sleep = session.sleep

    def pause_between_taps(seconds, *, expected_generation):
        session.set_active(False)
        return False

    monkeypatch.setattr(session, "sleep", pause_between_taps)
    publish(session)
    runner.tick()
    assert sender.keys == [("down", "lmb"), ("up", "lmb")]
    assert not runner.done

    monkeypatch.setattr(session, "sleep", original_sleep)
    session.set_active(True)
    publish(session)
    runner.tick()
    assert runner.done and not runner.error
    assert sender.keys == [("down", "lmb"), ("up", "lmb")] * 3


@pytest.mark.parametrize("phase", ["delay", "passive"])
def test_local_plan_preserves_remaining_wait_after_resume(rig, monkeypatch, phase):
    from types import SimpleNamespace
    import wwguide.combat.local_sequence as sequence

    session, sender, _ = rig
    if phase == "delay":
        source = axis()
        from dataclasses import replace
        source.steps[0] = replace(source.steps[0], delay=0.40)
        session.load_axis(source)
        publish(session)
    else:
        source = plan()
        source.steps.insert(0, PlanStep(StepKind.WAIT, duration=0.40))
        session.load_local_plan(source)

    runner = session._task_for_current_team()
    now = [100.0]
    sleeps = []
    monkeypatch.setattr(sequence, "time", SimpleNamespace(monotonic=lambda: now[0]))
    # Simulate the pulse itself in this deterministic test; another test exercises real tap.
    monkeypatch.setattr(session, "tap", lambda *args, **kwargs: True)

    def sleep(seconds, *, expected_generation):
        sleeps.append(seconds)
        if len(sleeps) == 1:
            now[0] += 0.15
            session.set_active(False)
            return False
        now[0] += seconds
        return expected_generation == session.input_generation

    monkeypatch.setattr(session, "sleep", sleep)
    runner.tick()
    assert not runner.done and not sender.keys
    now[0] += 10.0
    session.set_active(True)
    publish(session)
    runner.tick()
    assert sleeps[:2] == pytest.approx([0.40, 0.25])
    assert not runner.error


@pytest.mark.parametrize("switch_only", [False, True])
def test_resuming_after_completed_input_does_not_switch_back(rig, monkeypatch,
                                                            switch_only):
    from dataclasses import replace

    session, sender, _ = rig
    session.roster.chars["b"] = replace(session.roster.get("a"), id="b")
    source = plan()
    source.team.append("b")
    if switch_only:
        source.steps = [PlanStep(StepKind.SWITCH, to_char_id="a", duration=0.09)]
    session.load_local_plan(source)
    runner = session._task_for_current_team()
    original_sleep = session.sleep

    def pause_during_gap(seconds, *, expected_generation):
        session.set_active(False)
        return False

    monkeypatch.setattr(session, "sleep", pause_during_gap)
    publish(session)
    runner.tick()
    before_pause = [] if switch_only else [("down", "lmb"), ("up", "lmb")]
    assert sender.keys == before_pause
    assert not runner.done

    monkeypatch.setattr(session, "sleep", original_sleep)
    session.set_active(True)
    publish(session, slot=1)
    runner.tick()
    assert runner.done and not runner.error
    assert sender.keys == before_pause


@pytest.mark.parametrize("release_error", ["refused", "exception"])
def test_local_axis_does_not_replay_after_key_release_failure(rig, monkeypatch,
                                                          release_error):
    session, sender, _ = rig
    session.load_axis(axis(repeat=2))
    runner = session._task_for_current_team()
    actual_up = sender.up
    up_attempts = []

    def fail_first_up(key):
        up_attempts.append(key)
        if len(up_attempts) == 1:
            if release_error == "exception":
                raise OSError("simulated key-up exception")
            return False
        return actual_up(key)

    monkeypatch.setattr(sender, "up", fail_first_up)
    publish(session)
    runner.tick()
    # A bulk release retry can succeed, but does not un-send the earlier key-down.
    assert sender.keys == [("down", "lmb"), ("up", "lmb")]
    assert up_attempts == ["lmb", "lmb"]
    assert not sender.held
    publish(session)
    runner.tick()
    assert sender.keys == [("down", "lmb"), ("up", "lmb")]
    assert runner.done and "松开按键失败" in runner.error


def test_worker_reports_first_release_failure_and_clears_task(rig, monkeypatch):
    session, sender, _ = rig
    halted = Event()
    events = []
    def observe_status(status):
        if status.action == "执行已停止":
            halted.set()

    session._on_status = observe_status
    session._on_event = lambda kind, **data: events.append((kind, data))
    original_up = sender.up
    first_release = True

    def refuse_initial_release(key):
        nonlocal first_release
        if first_release:
            first_release = False
            return False
        return original_up(key)

    monkeypatch.setattr(sender, "up", refuse_initial_release)
    combo = plan()
    combo.steps.append(combo.steps[0])
    session.load_local_plan(combo)
    fresh = publish(session)
    session.start()
    assert halted.wait(1.5), "worker did not end current plan"
    assert session._task_for_current_team() is None
    note = session.status().note
    assert "第 1 轮第 1 步" in note and "松开按键失败" in note
    errors = [data for kind, data in events if kind == "local_release_failure"]
    assert len(errors) == 1
    assert (errors[0]["key"], errors[0]["source"], errors[0]["revision"]) == (
        "lmb", "local_plan", fresh.revision)
    assert sender.keys == [("down", "lmb"), ("up", "lmb")]
    assert not sender.held


@pytest.mark.parametrize("still_cooling", [False, True])
def test_plan_skips_only_confirmed_cooldown_and_preserves_duration(rig, monkeypatch, still_cooling):
    from wwguide.vision.state import SkillState

    session, sender, _ = rig
    source = plan("e")
    source.steps[0].action = Step("skill", "E", "e", 0.2)
    source.steps[0].duration = 0.2
    session.load_local_plan(source)
    runner = session._task_for_current_team()
    events, waits = [], []
    session._on_event = lambda kind, **data: events.append(kind)

    def frame(cooling):
        return session.update_snapshot(GameState(
            current_index=0, skills={"resonance": SkillState(
                ready=not cooling, on_cooldown=cooling, confidence=1.0)}))

    first = frame(True)
    actual_wait = session.wait_send_ready

    def wait(**kwargs):
        if kwargs.get("after_revision") == first.revision:
            frame(still_cooling)
        return actual_wait(**kwargs)

    monkeypatch.setattr(session, "wait_send_ready", wait)
    monkeypatch.setattr(session, "sleep", lambda seconds, **kw: waits.append(seconds) or True)
    runner.tick()
    assert runner.done and not runner.error
    if still_cooling:
        assert not sender.keys and "cooldown_skip" in events
        assert waits[0] == pytest.approx(0.2, abs=0.01)
    else:
        assert sender.keys == [("down", "e"), ("up", "e")]


@pytest.mark.parametrize("restore", [False, True])
def test_post_liberation_hold_requires_stable_hud(rig, monkeypatch, restore):
    session, sender, _ = rig
    source = plan("r")
    source.steps[0].action = Step("liberation", "R", "r", 0.02)
    source.steps.append(PlanStep(StepKind.ACTION, char_id="a", duration=0.02,
                                 action=Step("heavy", "hold", "lmb_hold", 0.02)))
    session.load_local_plan(source)
    runner = session._task_for_current_team()
    runner.index = 1
    publish(session)
    observations = iter([True, True, False, True, True, restore])
    actual_wait = session.wait_send_ready

    def wait(**kwargs):
        if "after_revision" in kwargs:
            assert not sender.keys
            visible = next(observations, None)
            if visible is None:
                return None
            session.update_snapshot(GameState(current_index=0, hud_visible=visible, party_visible=True))
        return actual_wait(**kwargs)

    monkeypatch.setattr(session, "wait_send_ready", wait)
    runner.tick()
    assert runner.done
    if restore:
        assert not runner.error
        assert sender.keys == [("down", "lmb"), ("up", "lmb")]
    else:
        assert not sender.keys and "连续确认" in runner.error


@pytest.mark.parametrize("recovered_slot", [0, 1])
def test_lost_portrait_releases_heavy_and_never_repeats(rig, monkeypatch, recovered_slot):
    session, sender, _ = rig
    source = plan()
    source.steps[0].action = Step("heavy", "heavy", "lmb_hold", 0.08)
    source.steps[0].duration = 0.08
    session.load_local_plan(source)
    runner = session._task_for_current_team()
    events = []
    session._on_event = lambda kind, **data: events.append(kind)
    original_down = sender.down
    original_wait = session.wait_send_ready

    def hide_portrait(key):
        ok = original_down(key)
        publish(session, slot=-1)
        return ok

    def restore_portrait(**kwargs):
        if "after_revision" in kwargs:
            assert not sender.held
            publish(session, slot=recovered_slot)
        return original_wait(**kwargs)

    monkeypatch.setattr(sender, "down", hide_portrait)
    monkeypatch.setattr(session, "wait_send_ready", restore_portrait)
    publish(session)
    runner.tick()
    assert runner.done and bool(runner.error) == bool(recovered_slot)
    assert sender.keys == [("down", "lmb"), ("up", "lmb")]
    assert "hold_interrupted" in events and "local_input" not in events
    assert ("hud_restored" in events) == (recovered_slot == 0)
