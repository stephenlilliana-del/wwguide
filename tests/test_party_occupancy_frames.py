"""Offline App hint regressions using tracked screenshots and portrait templates."""

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
import time

import cv2
import numpy as np
import pytest

from wwguide import app as app_module
from wwguide.app import App
from wwguide.roster.loader import load_roster
from wwguide.vision.identify import load_templates, unidentified_slot_evidence
from wwguide.vision.image_io import read_image
from wwguide.vision.layout import Layout


DATA = Path(__file__).resolve().parents[1] / "data"
PARTY = ["carlotta", "sanhua", "verina"]


class _OffsetThirdPortrait(Layout):
    """Simulate portrait ROI drift without editing the screenshot pixels."""

    def __init__(self, width, height, dx):
        super().__init__(width, height)
        self.dx = dx

    @property
    def char_boxes(self):
        first, second, third = super().char_boxes
        return [first, second, replace(third, x=third.x + self.dx)]


@pytest.fixture(scope="module")
def roster():
    return load_roster(DATA / "roster")


@pytest.fixture(scope="module")
def templates():
    return load_templates(DATA / "templates")


@pytest.fixture
def hints_app(roster, templates, monkeypatch):
    def fail_capture(*args, **kwargs):
        pytest.fail("offline regression must not capture the screen")

    monkeypatch.setattr(app_module, "ScreenCapture", fail_capture)
    monkeypatch.setattr(app_module, "time", SimpleNamespace(
        monotonic=lambda: 100.0, time=time.time, perf_counter=time.perf_counter,
    ))
    # Skip window/capture construction. Run the actual App recognition, planner,
    # coach and F5 handlers with only the overlay and template reload as stand-ins.
    app = object.__new__(App)
    app.roster = roster
    app.team_ids = app.plan = app.engine = None
    app._auto_player = app._combat_session = None
    app._failed = False
    app._templates = templates
    app._load_templates = lambda: templates
    app._rover_elements = {}
    messages, steps = [], []
    app.overlay = SimpleNamespace(
        show_message=lambda title, hint: messages.append((title, hint)),
        set_step=lambda **step: steps.append(step),
    )
    return app, messages, steps


def _frame(name, width, *, offset=0):
    image = read_image(DATA / "frames" / f"{name}.png")
    assert image is not None and image.shape[:2] == (1080, 1920)
    if width == 1280:
        image = cv2.resize(image, (1280, 720), interpolation=cv2.INTER_AREA)
    height = image.shape[0]
    layout = _OffsetThirdPortrait(width, height, offset) if offset else Layout(width, height)
    return image, layout


def _assert_plan(app, ids):
    assert app.plan is not None and app.plan.steps and app.engine is not None
    assert list(app.plan.team) == ids
    assert app._current_slots() == list(range(len(ids)))


@pytest.mark.parametrize("width", [1920, 1280], ids=["native-1080p", "resampled-720p"])
def test_complete_real_party_drives_app_hints_in_hud_order(hints_app, width):
    app, messages, steps = hints_app
    app._process(*_frame("ow_switch1", width), captured_at=1.0)
    _assert_plan(app, PARTY)
    app._process(*_frame("ow_switch2", width), captured_at=1.25)
    assert not messages and len(steps) == 1
    assert steps[0]["title"].startswith("珂莱塔 / 散华 / 维里奈")
    assert steps[0]["status"].startswith("协奏 ")


@pytest.mark.parametrize("width", [1920, 1280], ids=["native-1080p", "resampled-720p"])
@pytest.mark.parametrize(("first_name", "reason"), [
    ("ow_switch1", "数字键牌"),
    ("fight_start_carlotta", "数字键牌"),
    ("fight_switch_verina", "在场高亮环"),
])
def test_occupied_third_on_real_frame_waits_without_verina_templates(
        hints_app, width, first_name, reason):
    app, messages, steps = hints_app
    app._templates = [(cid, image) for cid, image in app._templates if cid != "verina"]
    first, layout = _frame(first_name, width)
    app._process(first, layout, captured_at=1.0)
    assert app.plan is None and app.engine is None
    assert app._identify_team(first, layout, app._last_state) == (PARTY[:2], [0, 1])
    assert messages[0][0] == "阵容尚未识别完整"
    assert f"头像位 3（{reason}）" in messages[0][1]
    assert "身份未确认" in messages[0][1]

    app._process(*_frame("ow_switch2", width), captured_at=1.25)
    assert app.plan is None and app.engine is None and not steps


def test_resampled_bright_scene_waits_if_full_templates_are_insufficient(hints_app):
    app, messages, steps = hints_app
    frame, layout = _frame("ow_bright_bg", 1280)
    app._process(frame, layout, captured_at=1.0)
    assert app._identify_team(frame, layout, app._last_state) == (["sanhua"], [1])
    assert app.plan is None and app._auto_refine_pending is None and not steps
    assert "1（在场高亮环）" in messages[0][1] and "3（数字键牌）" in messages[0][1]


def _without_third_hud(image, layout):
    """Composite an unoccupied third slot from a HUD-free area of the same frame."""
    _, second, third = layout.char_boxes
    margin = round(image.shape[0] * 0.02)
    top = (second.y + second.h + third.y) // 2
    bottom = third.y + third.h + margin
    left = layout.key_label_boxes[2].x - margin
    donor = image.shape[1] // 4
    result = image.copy()
    result[top:bottom, left:] = image[top:bottom, donor:donor + image.shape[1] - left]
    return result


@pytest.mark.parametrize("width", [1920, 1280], ids=["native-1080p", "resampled-720p"])
def test_explicitly_empty_third_slot_allows_duo_hint_plan(hints_app, width):
    app, messages, steps = hints_app
    first, layout = _frame("ow_switch1", width)
    duo = _without_third_hud(first, layout)
    app._process(duo, layout, captured_at=1.0)
    _assert_plan(app, PARTY[:2])
    assert unidentified_slot_evidence(duo, layout, [0, 1], app._last_state) == {}
    second, layout = _frame("ow_switch2", width)
    app._process(_without_third_hud(second, layout), layout, captured_at=1.25)
    assert not messages and len(steps) == 1
    assert steps[0]["title"].startswith("珂莱塔 / 散华　")


def _assert_pending(app, image, layout):
    assert app.plan is None and app.engine is None
    assert app._auto_refine_pending is not None
    assert app._identify_team(image, layout, app._last_state) == (PARTY[:2], [0, 1])


@pytest.mark.parametrize("width", [1920, 1280], ids=["native-1080p", "resampled-720p"])
def test_refinement_needs_distinct_screenshots_and_fresh_acquisition(hints_app, width):
    app, messages, steps = hints_app
    first, layout = _frame("ow_switch1", width, offset=2)
    second, second_layout = _frame("ow_switch2", width, offset=2)
    assert not np.array_equal(first, second)
    app._process(first, layout, captured_at=1.0)
    _assert_pending(app, first, layout)
    app._process(first, layout, captured_at=1.25)
    app._process(second, second_layout, captured_at=1.0)
    _assert_pending(app, first, layout)
    replay, replay_layout = _frame("ow_switch1", width, offset=2)
    assert replay is not first and np.array_equal(replay, first)
    app._process(replay, replay_layout, captured_at=1.375)
    _assert_pending(app, replay, replay_layout)
    assert not steps and len(messages) == 1

    app._process(second, second_layout, captured_at=1.5)
    _assert_plan(app, PARTY)


def test_refinement_accepts_a_scene_change_with_unchanged_portraits(hints_app):
    app, _, _ = hints_app
    first, layout = _frame("ow_switch1", 1920, offset=2)
    # Match the non-contiguous BGR view returned by the MSS capture backend.
    bgra = cv2.cvtColor(first, cv2.COLOR_BGR2BGRA)
    app._process(bgra[..., :3], layout, captured_at=1.0)
    _assert_pending(app, first, layout)

    # Same BGR pixels as the strided view, now stored in a contiguous array.
    app._process(first, layout, captured_at=1.25)
    _assert_pending(app, first, layout)

    # Composite a different scene patch outside the HUD from another screenshot.
    source, _ = _frame("ow_switch2", 1920)
    second = first.copy()
    second[:100, :100] = source[:100, :100]
    assert not np.array_equal(second, first)
    assert all(np.array_equal(second[box.as_slice()], first[box.as_slice()])
               for box in layout.char_boxes)
    app._process(second, layout, captured_at=1.5)
    _assert_plan(app, PARTY)


@pytest.mark.parametrize("reset", ["f5", "scale", "portrait_roi"])
def test_refinement_starts_a_fresh_pair_after_reset(hints_app, reset):
    app, messages, _ = hints_app
    first, first_layout = _frame("ow_switch1", 1920, offset=2)
    app._process(first, first_layout, captured_at=1.0)
    _assert_pending(app, first, first_layout)
    width, offset = 1920, 2
    if reset == "f5":
        app._rescan()
        assert app._auto_refine_pending is None and app._last_unidentified_slots == ()
        assert messages[-1][0] == "重新识别阵容中…"
    elif reset == "scale":
        width = 1280
    else:
        offset = 3
    second, layout = _frame("ow_switch2", width, offset=offset)
    app._process(second, layout, captured_at=1.25)
    _assert_pending(app, second, layout)
    app._process(*_frame("fight_switch_sanhua", width, offset=offset), captured_at=1.5)
    _assert_plan(app, PARTY)
