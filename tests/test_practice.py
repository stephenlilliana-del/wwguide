"""The offline player runs against deterministic plan snapshots and a fake clock."""

from copy import deepcopy
from dataclasses import replace
import math

import pytest

from wwguide.custom_axis import AxisStep, CustomAxis, axis_to_plan
from wwguide.planner.planner import plan_team
from wwguide.planner.rotation import PlanStep, StepKind, TeamPlan
from wwguide.practice import Cue, Mode, Outcome, Phase, Practice, Track
from wwguide.roster.loader import load_roster


@pytest.fixture(scope="module")
def roster():
    return load_roster()


def make_track(*cues):
    return Track(("今汐",), cues, "自定义轴")


E = Cue("今汐", 1, "技能", "e", 0.8)
HOLD = Cue("今汐", 1, "重击", "lmb", 1.0, hold=True)
MULTI = Cue("今汐", 1, "普攻", "lmb", 1.2, count=3)
WAIT = Cue("等待", None, "等待", "", 0.5)


def test_snapshot_honors_switch_destinations_and_empty_seats(roster):
    plan = plan_team(["jinhsi", "sanhua"], roster, [0, 2])
    original = deepcopy(plan)
    track = Track.from_plan(plan, roster)
    assert plan == original
    assert track.team == ("今汐", "散华")
    assert [(c.key, c.actor, c.slot) for c in track.cues if c.key.isdigit()] == [
        ("1", "今汐", 1), ("3", "散华", 3)]
    assert any(c.hold and c.key == "lmb" for c in track.cues)
    assert any(c.count == 4 and c.prompt == "左键 ×4" for c in track.cues)
    assert track.cues[0].key == ""
    assert track.duration == pytest.approx(plan.cycle_time)
    plan.steps[0].label = "changed later"
    assert track.cues[0].label != plan.steps[0].display
    assert Track.example(roster).source == "内置示例"


def test_roster_rotations_translate_to_valid_tracks(roster):
    for hero in roster.all():
        plan = plan_team([hero.id], roster)
        track = Track.from_plan(plan, roster)
        assert len(track.cues) == len(plan.steps)
        assert all(c.prompt for c in track.cues)
        assert math.isfinite(track.duration)


def test_import_delay_repeats_wait_and_implicit_swap(roster):
    axis = CustomAxis(name="test", team=["jinhsi", "sanhua"], slots=[0, 2],
                      loop_from=None, steps=[
                          AxisStep("1", "jinhsi", 0, "skill", key="e", duration=.5, delay=.25, repeat=2),
                          AxisStep("2", "sanhua", 2, "wait", key="none", duration=.1, condition="con_full"),
                          AxisStep("3", "sanhua", 2, "heavy", key="lmb", duration=1.5)])
    track = Track.from_plan(axis_to_plan(axis, roster), roster)
    assert track.source == "自定义轴"
    assert [c.key for c in track.cues] == ["", "e", "", "e", "", "3", "lmb"]
    assert track.cues[4].condition == "协奏满"
    assert track.cues[-1].hold
    assert Practice(track).total == 4


def test_learn_requires_corrections_distinct_beats_and_a_hold():
    player = Practice(make_track(E, MULTI, HOLD))
    player.press("e", 0)
    assert player.phase == Phase.READY and player.index == 0
    player.start(0)
    player.press("z", 0)
    player.press("r", 1)
    player.tick(200)
    assert player.index == 0 and player.results[0].wrong == 1
    player.press("e", 200)
    for n in range(3):
        assert (player.index, player.beat) == (1, n)
        player.press("lmb", 201 + n)
    player.press("lmb", 204)
    player.release("lmb", 204.1)
    assert player.index == 2 and not player.holding
    player.press("lmb", 205)
    player.release("e", 205.2)
    assert player.progress == pytest.approx(2/3)
    player.release("lmb", 205.3)
    assert player.phase == Phase.FINISHED
    assert player.summary == Outcome(correct=5, first_try=3, wrong=2)
    assert player.best_streak == 3
    assert player.review_range() == (0, 1)
    player.start(230)
    player.press("e", 231)
    assert player.phase == Phase.FINISHED and player.summary.wrong == 2


def test_pause_discards_partial_hold_and_monotonic_clock_does_not_drift():
    player = Practice(make_track(WAIT, HOLD, E))
    player.start(10)
    player.pause(10.25)
    player.tick(30)
    assert player.progress == pytest.approx(.5)
    player.start(30)
    player.tick(29)
    player.press("lmb", 30.25)
    assert player.holding
    player.pause(30.26)
    assert not player.holding
    player.release("lmb", 50)
    player.start(55)
    player.release("lmb", 55.3)
    assert player.index == 1 and player.summary == Outcome()
    player.press("lmb", 56)
    player.release("lmb", 56.4)
    player.press("e", 57)
    assert player.review_range() is None and player.summary.first_try == 2


def test_rhythm_handles_countdown_focus_change_late_ticks_and_extra_keys():
    player = Practice(make_track(E, WAIT, MULTI, HOLD), Mode.RHYTHM)
    player.start(0)
    player.press("r", .5)
    player.pause(1)
    assert player.countdown == 1
    player.start(20)
    player.press("e", 21)
    player.press("r", 21.1)
    player.press("e", 21.8)
    assert player.index == 1 and player.summary == Outcome(correct=1, first_try=1)
    player.press("r", 22.4)
    player.press("lmb", 22.5)
    player.tick(23.15)
    assert (player.index, player.beat) == (2, 2)
    assert player.results[2] == Outcome(correct=1, wrong=1, missed=1)
    player.press("lmb", 23.5)
    assert player.index == 3 and not player.holding
    player.tick(24.5)
    assert player.phase == Phase.FINISHED
    assert player.total == 5
    assert player.summary == Outcome(correct=3, first_try=2, wrong=1, missed=2)
    assert player.review_range() == (1, 3)


@pytest.mark.parametrize("speed", [.5, .75, 1, 1.25])
def test_watch_clips_to_segment_and_never_scores(speed):
    player = Practice(make_track(E, WAIT, MULTI, HOLD), Mode.WATCH, speed, first=1, last=2)
    player.start(0)
    player.press("lmb", .7/speed)
    assert player.phase == Phase.RUNNING and player.index == 2
    player.tick(1.7/speed)
    assert player.phase == Phase.FINISHED and player.index == 2
    assert player.total == 0 and player.summary == Outcome()
    assert player.progress == 1


def test_only_passive_steps_end_without_an_input_or_score():
    player = Practice(make_track(WAIT, replace(WAIT, duration=0)))
    player.start(0)
    player.tick(1)
    assert player.phase == Phase.FINISHED
    assert player.total == 0 and player.review_range() is None


def test_invalid_ranges_and_invalid_plan_fail_explicitly(roster):
    for kwargs in ({"first": -1}, {"last": 1}, {"speed": 0}, {"mode": "invalid"}):
        with pytest.raises(ValueError):
            Practice(make_track(E), **kwargs)
    for steps in ([], [PlanStep(StepKind.SWITCH)], [PlanStep(StepKind.WAIT, duration=math.nan)]):
        with pytest.raises(ValueError):
            Track.from_plan(TeamPlan(["jinhsi"], steps), roster)
