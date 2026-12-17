"""Hold attribution and freshness use only virtual clocks and in-memory signals."""

from types import SimpleNamespace

import pytest

from wwguide.rl.demo import HumanInputRecorder


def fixture_demo(*, poll_interval=.008):
    env = {"mono": 0., "wall": 100., "keys": {"lmb": True},
           "team": ["a", "b"], "slots": [0, 1]}
    state = SimpleNamespace(input_visible=True, frame_time=100., current_index=0,
                            artificial_features=[1., 2.])
    rows = []
    def record_state(snapshot, action, _reward, **data):
        rows.append((snapshot, action, data))
    actor = HumanInputRecorder(
        SimpleNamespace(record_state=record_state),
        state_provider=lambda: state, foreground_check=lambda: True,
        team_ids_provider=lambda: env["team"], slots_provider=lambda: env["slots"],
        monotonic=lambda: env["mono"], clock_time=lambda: env["wall"],
        key_state=lambda: env["keys"], poll_interval=poll_interval)
    return actor, state, rows, env


def tick(actor, state, env, at, keys, *, fresh=True):
    env["mono"], env["wall"], env["keys"] = at, 100. + at, keys
    if fresh:
        state.frame_time = env["wall"]
    actor.poll_once()


@pytest.mark.parametrize("change", ["team", "slots", "active"])
def test_context_change_discards_pending_hold_even_before_first_written_row(change):
    actor, state, rows, env = fixture_demo()
    tick(actor, state, env, 0., {"lmb": True})
    if change == "team":
        env["team"][:] = ["c", "b"]
    elif change == "slots":
        env["slots"][:] = [1, 0]
    else:
        state.current_index = 1
    tick(actor, state, env, .06, {})
    assert rows == []
    info = actor.diagnostics()
    assert info["discarded_holds"] == info["discarded_hold_context"] == 1
    assert info["action_edges"] == 1 and info["actions_written"] == 0


def test_slot_changes_that_were_observed_then_reverted_still_invalidate_hold():
    actor, state, rows, env = fixture_demo()
    tick(actor, state, env, 0., {"lmb": True})
    env["slots"][:] = [1, 0]
    tick(actor, state, env, .05, {"lmb": True})
    env["slots"][:] = [0, 1]
    tick(actor, state, env, .09, {})
    assert rows == [] and actor.diagnostics()["discarded_hold_context"] == 1
    tick(actor, state, env, .12, {"lmb": True})
    tick(actor, state, env, .18, {})
    assert [row[1] for row in rows] == ["attack"]


def test_unobserved_long_interval_reseeds_and_never_synthesizes_a_hold():
    actor, state, rows, env = fixture_demo()
    tick(actor, state, env, 0., {"lmb": True})
    tick(actor, state, env, .72, {"e": True})
    summary = actor.diagnostics()
    assert rows == [] and summary["discarded_hold_gap"] == 1
    assert summary["poll_gaps"] == 1 and summary["max_poll_gap_ms"] == 720.
    tick(actor, state, env, .77, {})
    assert rows == []  # Releasing a key first seen after the gap isn't a new action.
    tick(actor, state, env, .83, {"e": True})
    assert [row[1] for row in rows] == ["skill"]


def test_contiguous_hold_uses_the_original_observation_and_slots():
    actor, state, rows, env = fixture_demo()
    tick(actor, state, env, 0., {"lmb": True})
    state.artificial_features[:] = [9., 10.]
    for at in (.06, .12, .18, .24, .30, .36, .42):
        tick(actor, state, env, at, {"lmb": True})
    tick(actor, state, env, .47, {})
    assert len(rows) == 1
    saved_state, action, details = rows[0]
    assert action == "heavy" and details["metadata"]["held_ms"] == 470.
    assert details["team_ids"] == ["a", "b"] and details["slots"] == [0, 1]
    assert saved_state.frame_time == 100. and saved_state.artificial_features == [1., 2.]
    assert actor.diagnostics()["discarded_holds"] == 0


def test_slow_backend_snapshot_cannot_write_a_stale_action():
    actor, state, rows, env = fixture_demo()
    def read():
        env["mono"] += .81
        env["wall"] += .81
        return {"e": True}
    actor.key_state = read
    tick(actor, state, env, 0., {})
    assert rows == []
    info = actor.diagnostics()
    assert info["discarded_snapshots"] == 1 and info["hud_blocked"] == 1
    assert info["key_snapshots"] == 1 and info["actions_written"] == 0


def test_timestamp_missing_is_not_fresh_and_never_samples_keys():
    actor, state, rows, env = fixture_demo()
    def forbidden():
        pytest.fail("HUD without timestamp must not reach key backend")
    actor.key_state = forbidden
    state.frame_time = 0.
    tick(actor, state, env, 0., {"lmb": True}, fresh=False)
    assert rows == [] and actor.diagnostics()["readiness"] == "awaiting_hud"


def test_recording_stop_does_not_act_as_a_physical_release():
    actor, state, rows, env = fixture_demo()
    tick(actor, state, env, 0., {"lmb": True})
    for at in (.06, .12, .18, .24, .30, .36, .42):
        tick(actor, state, env, at, {"lmb": True})
    actor.stop()
    info = actor.diagnostics()
    assert rows == [] and info["discarded_holds"] == info["discarded_hold_unreleased"] == 1
    assert info["status"] == "no_samples" and info["readiness"] == "stopped"


@pytest.mark.parametrize(("poll_interval", "gap", "passes"), [
    (.008, .100, True), (.008, .101, False),
    (.040, .200, True), (.040, .201, False),
    (.080, .250, True), (.080, .251, False),
])
def test_gap_boundary_honors_poll_period_and_hard_cap_with_low_hud_fps(
        poll_interval, gap, passes):
    actor, state, rows, env = fixture_demo(poll_interval=poll_interval)
    tick(actor, state, env, 0., {"lmb": True})
    holds = 1
    while (holds + 1) * gap < .4:
        tick(actor, state, env, round(holds * gap, 4), {"lmb": True}, fresh=False)
        holds += 1
    tick(actor, state, env, round(holds * gap, 4), {"lmb": True}, fresh=False)
    tick(actor, state, env, round((holds + 1) * gap, 4), {}, fresh=False)
    # Poll snapshots are separate from HUD refreshes; a reused state is okay
    # while still fresh, and must not hide an actual keyboard gap.
    assert state.frame_time == 100.
    summary = actor.diagnostics()
    if passes:
        assert [row[1] for row in rows] == ["heavy"] and not summary["poll_gaps"]
    else:
        assert not rows and summary["discarded_hold_gap"] == 1


def test_hold_rejects_unknown_team_or_missing_active_slot_even_with_fresh_hud():
    for unknown in ("team", "active_slot"):
        actor, state, rows, env = fixture_demo()
        if unknown == "team":
            env["team"][:] = []
        else:
            state.current_index = 2
        tick(actor, state, env, 0., {"lmb": True})
        tick(actor, state, env, .06, {})
        assert not rows
        assert actor.diagnostics()["discarded_hold_context"] == 1
