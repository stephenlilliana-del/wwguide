"""Only injected snapshots and synthetic states: no Windows input backend."""

from collections import deque
from threading import Event
from types import SimpleNamespace

import pytest

from wwguide.rl.demo import HumanInputRecorder


class MemoryRecorder:
    def __init__(self):
        self.actions = []
        self.fail = False
        self.attempts = 0

    def record_state(self, _state, action, _reward, **_metadata):
        self.attempts += 1
        if self.fail:
            raise OSError("sensitive-path-not-for-diagnostics")
        self.actions.append(action)


def make_recorder(*, wait_interval=0., on_diagnostics=None):
    state = SimpleNamespace(input_visible=True, frame_time=100., current_index=0)
    recorder = MemoryRecorder()
    env = {"now": 0., "foreground": True, "reads": 0, "keys": {}, "error": False}
    def snapshot():
        env["reads"] += 1
        if env["error"]:
            raise OSError("sensitive-backend-detail")
        return env["keys"]
    demo = HumanInputRecorder(
        recorder, state_provider=lambda: state, foreground_check=lambda: env["foreground"],
        team_ids_provider=lambda: ["synthetic-actor"], slots_provider=lambda: [0],
        key_state=snapshot, monotonic=lambda: env["now"], clock_time=lambda: 100.,
        wait_interval=wait_interval, on_diagnostics=on_diagnostics)
    return demo, recorder, state, env


def test_one_snapshot_can_capture_a_pulse_visible_only_in_first_read():
    demo, recorder, _, env = make_recorder(wait_interval=.5)
    snapshots = deque([{"e": True}, {}, {}])
    reads = []
    def read_once():
        reads.append(True)
        return snapshots.popleft() if snapshots else {}
    demo.key_state = read_once
    demo.poll_once()
    assert reads == [True] and recorder.actions == ["skill"]
    env["now"] = .6
    demo.poll_once()
    assert len(reads) == 2 and recorder.actions == ["skill", "wait"]
    summary = demo.diagnostics()
    assert summary["actions_written"] == summary["wait_written"] == summary["action_edges"] == 1
    assert summary["key_snapshots"] == summary["polls"] == 2
    assert summary["status"] == "has_actions" and summary["readiness"] == "ready"


def test_wait_only_is_not_presented_as_action_training_data():
    demo, recorder, _, env = make_recorder(wait_interval=.5)
    demo.poll_once()
    env["now"] = 1.
    demo.poll_once()
    summary = demo.diagnostics()
    assert recorder.actions == ["wait", "wait"]
    assert summary["status"] == "wait_only" and summary["actions_written"] == 0
    assert summary["poll_gaps"] == 1 and summary["max_poll_gap_ms"] == 1000.
    assert "不能用于动作模仿训练" in summary["message"]
    assert "synthetic-actor" not in str(summary)


@pytest.mark.parametrize("break_kind", ["foreground", "hud", "backend"])
def test_gap_drops_pending_lmb_and_reseeds_held_keys(break_kind):
    demo, recorder, state, env = make_recorder()
    env["keys"] = {"lmb": True}
    demo.poll_once()
    assert demo.diagnostics()["action_edges"] == 1
    # Isolate the selected gate with contiguous observation times.
    env["now"] = .05
    env["keys"] = {"lmb": True, "r": True}
    if break_kind == "foreground":
        env["foreground"] = False
    elif break_kind == "hud":
        state.input_visible = False
    else:
        env["error"] = True
    demo.poll_once()
    after_loss = demo.diagnostics()
    assert after_loss["lost_segments"] == 1
    assert after_loss["readiness"] == {
        "foreground": "awaiting_foreground", "hud": "awaiting_hud",
        "backend": "backend_error"}[break_kind]
    assert env["reads"] == (2 if break_kind == "backend" else 1)
    assert after_loss["key_snapshots"] == 1
    assert "sensitive-backend-detail" not in demo.last_error and "sensitive" not in str(after_loss)

    env["now"] = .11
    env["foreground"], env["error"] = True, False
    state.input_visible = True
    demo.poll_once()  # The keys already being held are a baseline, not new actions.
    env["now"] = .17
    env["keys"] = {}
    demo.poll_once()
    assert recorder.actions == []
    env["now"] = .23
    env["keys"] = {"r": True}
    demo.poll_once()
    assert recorder.actions == ["liberation"]
    assert demo.diagnostics()["lost_segments"] == 1


def test_snapshot_is_discarded_when_focus_changes_during_read():
    demo, recorder, _, env = make_recorder()
    def read():
        env["foreground"] = False
        return {"e": True}

    demo.key_state = read
    demo.poll_once()
    assert recorder.actions == []
    summary = demo.diagnostics()
    assert summary["foreground_blocked"] == 1
    assert summary["actions_written"] == 0
    assert summary["readiness"] == "awaiting_foreground"


def test_failed_writer_is_distinct_and_wait_attempts_are_bounded():
    demo, recorder, _, env = make_recorder(wait_interval=.5)
    recorder.fail = True
    demo.poll_once()
    for seconds in (.1, .15, .17):
        env["now"] = seconds
        demo.poll_once()
    assert recorder.attempts == 1
    env["now"] = .6
    demo.poll_once()
    summary = demo.diagnostics()
    assert recorder.attempts == summary["writer_errors"] == 2
    assert summary["backend_errors"] == 0 and summary["status"] == "no_samples"
    assert "sensitive-path" not in str(summary) and "sensitive-path" not in demo.last_error


def test_missing_foreground_guard_fails_closed_even_if_hud_looks_valid():
    state = SimpleNamespace(input_visible=True, frame_time=100., current_index=0)
    def forbidden():
        pytest.fail("missing guard must not read even injected keys")
    demo = HumanInputRecorder(MemoryRecorder(), state_provider=lambda: state,
                              key_state=forbidden, clock_time=lambda: 100.)
    demo.poll_once()
    assert demo.diagnostics()["readiness"] == "awaiting_foreground"


def test_stopped_worker_reports_once_and_reader_gets_independent_copy():
    reports = []
    ready = Event()
    demo, recorder, _, _ = make_recorder(wait_interval=.5, on_diagnostics=reports.append)
    def snapshot():
        ready.set()
        return {}

    demo.key_state = snapshot
    assert demo.start() and ready.wait(1.)
    exposed = demo.diagnostics()
    exposed["actions_written"] = -1
    demo.stop()
    demo.stop()
    final = demo.diagnostics()
    assert not demo.running and reports == [final]
    assert final["actions_written"] == 0 and final["readiness"] == "stopped"
    assert recorder.actions == ["wait"]


def test_readiness_expires_when_worker_has_not_polled_again():
    demo, _, _, env = make_recorder()
    demo.poll_once()
    assert demo.diagnostics()["readiness"] == "ready"
    env["now"] = .31
    summary = demo.diagnostics()
    assert summary["readiness"] == "awaiting_checks"
    assert summary["polls"] == summary["key_snapshots"] == 1
