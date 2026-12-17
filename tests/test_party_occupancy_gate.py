"""Synthetic HUD tests for safe startup after an incomplete identification."""
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from wwguide import app as app_module
from wwguide.vision.identify import unidentified_occupied_slots
from wwguide.vision.layout import Layout
from wwguide.vision.state import GameState


def _hud():
    layout = Layout(1920, 1080)
    return np.zeros((1080, 1920, 3), np.uint8), layout


def _label(frame, layout, index, *, glyph=True):
    patch = frame[layout.key_label_boxes[index].as_slice()]
    patch[:] = 245
    if glyph:
        patch[4:15, 7:14] = 24


def _ice_icon(frame, layout, index, *, dark=True):
    patch = frame[layout.element_icon_boxes[index].as_slice()]
    patch[:] = 24 if dark else 160
    ice = cv2.cvtColor(np.array([[[100, 230, 220]]], dtype=np.uint8), cv2.COLOR_HSV2BGR)[0, 0]
    patch[8:15, 8:15] = ice


@pytest.mark.parametrize("cue", ["empty", "label", "icon", "bright_sky", "bright_icon"])
def test_unmatched_but_not_proven_occupied_does_not_block(cue):
    frame, layout = _hud()
    if cue in ("label", "bright_sky", "bright_icon"):
        _label(frame, layout, 2, glyph=cue != "bright_sky")
    if cue in ("icon", "bright_sky", "bright_icon"):
        _ice_icon(frame, layout, 2, dark=cue != "bright_icon")
    assert unidentified_occupied_slots(frame, layout, [0, 1], GameState(current_index=0)) == ()


def test_occupied_unknown_needs_no_identity_and_works_for_active_slot():
    frame, layout = _hud()
    _label(frame, layout, 2)
    _ice_icon(frame, layout, 2)
    assert unidentified_occupied_slots(frame, layout, [0, 1], GameState(current_index=0)) == (2,)
    clean, _ = _hud()
    assert unidentified_occupied_slots(clean, layout, [1], GameState(current_index=0)) == (0,)
    assert unidentified_occupied_slots(frame, layout, [0, 1, 2], GameState(current_index=0)) == ()
    assert unidentified_occupied_slots(
        frame, layout, [0, 1], GameState(hud_visible=False, current_index=0)) == ()


def _mock_app(monkeypatch):
    calls = []
    messages = []
    state = GameState(current_index=0)
    monkeypatch.setattr(app_module, "read_frame", lambda *args, **kwargs: state)
    fake = SimpleNamespace(
        engine=None, plan=None, team_ids=None, _failed=False, _auto_player=None,
        _team_elements=lambda: None, _warned_no_template=False,
        roster=SimpleNamespace(display_name=lambda cid: cid, get=lambda cid: cid),
        _identify_team=lambda *args: (["carlotta", "sanhua"], [0, 1]),
        _start_with_team=lambda team, slots: calls.append((team, slots)),
        overlay=SimpleNamespace(show_message=lambda title, message: messages.append((title, message))),
    )
    return fake, calls, messages


def test_auto_waits_for_unknown_occupied_slot_even_when_cue_briefly_disappears(monkeypatch):
    fake, started, messages = _mock_app(monkeypatch)
    frame, layout = _hud()
    _label(frame, layout, 2)
    _ice_icon(frame, layout, 2)
    app_module.App._process(fake, frame, layout)
    empty, _ = _hud()
    app_module.App._process(fake, empty, layout)
    assert not started
    assert len(messages) == 1 and "头像位 3" in messages[0][1]
    assert "手动指定整队" in messages[0][1]
    fake._identify_team = lambda *args: (["carlotta", "sanhua", "baizhi"], [0, 1, 2])
    app_module.App._process(fake, frame, layout)
    assert started == [(["carlotta", "sanhua", "baizhi"], [0, 1, 2])]


@pytest.mark.parametrize("ids", [["carlotta"], ["carlotta", "sanhua"]])
def test_fresh_manual_and_unoccupied_solo_duo_remain_available(monkeypatch, ids):
    fake, started, messages = _mock_app(monkeypatch)
    frame, layout = _hud()
    slots = list(range(len(ids)))
    fake._identify_team = lambda *args: (ids, slots)
    app_module.App._process(fake, frame, layout)
    assert started == [(ids, slots)]
    assert not messages
    fake.team_ids = ids
    fake._identify_team = lambda *a: pytest.fail("手动阵容不应跑自动识别")
    app_module.App._process(fake, frame, layout)
    assert started == [(ids, slots)]

def _synthetic_shifted_party():
    from tests.test_portrait_refine import _portrait

    frame, layout = _hud()
    rect = layout.char_boxes[2]
    shape = (rect.h, rect.w)
    original = _portrait(10, shape)
    observed = (0.46 * original + 0.54 * _portrait(15, shape)).astype(np.uint8)
    x, y = round(rect.w * 0.17), round(rect.h * 0.14)
    observed[y:-y, x:-x] = original[y:-y, x:-x]
    dx, dy = -1, -2
    frame[rect.y + dy:rect.y + dy + rect.h, rect.x + dx:rect.x + dx + rect.w] = observed
    _label(frame, layout, 2)
    _ice_icon(frame, layout, 2)
    templates = [("baizhi", original), ("carlotta", _portrait(21, shape)),
                 ("sanhua", _portrait(25, shape))]
    return frame, layout, templates


def _changed_background(frame, level):
    updated = frame.copy()
    updated[0, 0, :] = level
    return updated


def test_complete_refinement_real_match_needs_two_distinct_captures(monkeypatch):
    from wwguide.vision.identify import match_slot, refine_occupied_party

    fake, started, messages = _mock_app(monkeypatch)
    frame, layout, fake._templates = _synthetic_shifted_party()
    assert match_slot(frame[layout.char_boxes[2].as_slice()], fake._templates)[1] < 0.70
    proposal = refine_occupied_party(frame, layout, fake._templates,
                                     ["carlotta", "sanhua"], [0, 1], (2,))
    assert proposal == ((0, "carlotta"), (1, "sanhua"), (2, "baizhi"))
    app_module.App._process(fake, frame, layout, captured_at=1.0)
    app_module.App._process(fake, frame, layout, captured_at=2.0)  # same static frame object
    next_frame = _changed_background(frame, 120)
    app_module.App._process(fake, next_frame, layout, captured_at=1.0)  # old acquisition time
    assert not started and len(messages) == 1
    app_module.App._process(fake, next_frame, layout, captured_at=3.0)
    assert started == [(["carlotta", "sanhua", "baizhi"], [0, 1, 2])]


def test_loss_of_hud_between_candidates_resets_confirmation(monkeypatch):
    fake, started, _ = _mock_app(monkeypatch)
    frame, layout, fake._templates = _synthetic_shifted_party()
    state = GameState(current_index=0)
    monkeypatch.setattr(app_module, "read_frame", lambda *a, **k: state)
    app_module.App._process(fake, frame, layout, captured_at=1.0)
    state.hud_visible = False
    app_module.App._process(fake, frame.copy(), layout, captured_at=2.0)
    assert fake._auto_refine_pending is None
    assert fake._last_unidentified_slots == (2,)  # occupancy is still known
    state.hud_visible = True
    app_module.App._process(fake, _changed_background(frame, 60), layout, captured_at=3.0)
    assert not started
    app_module.App._process(fake, _changed_background(frame, 120), layout, captured_at=4.0)
    assert len(started) == 1


def test_f5_rescan_clears_pending_identity_and_occupancy(monkeypatch):
    fake, started, _ = _mock_app(monkeypatch)
    frame, layout, fake._templates = _synthetic_shifted_party()
    fake._load_templates = lambda: fake._templates
    app_module.App._process(fake, frame, layout, captured_at=1.0)
    assert fake._auto_refine_pending is not None and fake._last_unidentified_slots == (2,)
    app_module.App._rescan(fake)
    assert fake._auto_refine_pending is None and fake._last_unidentified_slots == ()
    app_module.App._process(fake, _changed_background(frame, 60), layout, captured_at=2.0)
    assert not started
    app_module.App._process(fake, _changed_background(frame, 120), layout, captured_at=3.0)
    assert len(started) == 1


@pytest.mark.parametrize("identity", ["carlotta", "rover-havoc"])
def test_refined_proposal_vetoes_duplicate_or_ambiguous_form(monkeypatch, identity):
    from wwguide.vision import portrait_refine
    from wwguide.vision.identify import refine_occupied_party

    frame, layout, templates = _synthetic_shifted_party()
    monkeypatch.setattr(portrait_refine, "refine_portrait",
                        lambda *args, **kwargs: SimpleNamespace(character_id=identity))
    assert refine_occupied_party(frame, layout, templates,
                                 ["carlotta", "sanhua"], [0, 1], (2,)) is None


def test_unconfirmed_proposal_must_agree_on_entire_mapping(monkeypatch):
    fake, started, _ = _mock_app(monkeypatch)
    frame, layout = _hud()
    _label(frame, layout, 2)
    _ice_icon(frame, layout, 2)
    candidates = iter(("baizhi", "verina", "verina"))
    monkeypatch.setattr(
        app_module, "refine_occupied_party",
        lambda *a: ((0, "carlotta"), (1, "sanhua"), (2, next(candidates))))
    app_module.App._process(fake, frame, layout, captured_at=1.0)
    app_module.App._process(fake, _changed_background(frame, 60), layout, captured_at=2.0)
    assert not started
    app_module.App._process(fake, _changed_background(frame, 120), layout, captured_at=3.0)
    assert started == [(["carlotta", "sanhua", "verina"], [0, 1, 2])]


def _number_plaque(frame, layout, index, *, glyph=True):
    """Composite an invented plaque with a partial top and detached lower background."""
    patch = frame[layout.key_label_boxes[index].as_slice()]
    h, w = patch.shape[:2]
    patch[:] = 30
    foot = round(h * 0.60)
    patch[:round(h * 0.77), :] = 240
    if glyph:
        x = w // 2
        patch[:foot, x:x + 3] = 42
        patch[2:4, x - 4:x + 3] = 42
        patch[6:8, x - 3:x + 3] = 42
        patch[foot - 2:foot, x - 4:x + 3] = 42


def test_visible_number_plaque_preserves_unknown_slot_on_bright_element_background():
    frame, layout = _hud()
    _number_plaque(frame, layout, 2)
    _ice_icon(frame, layout, 2, dark=False)
    assert unidentified_occupied_slots(frame, layout, [0, 1], GameState(current_index=0)) == (2,)


@pytest.mark.parametrize("kind", ["bright_band", "half_bright", "patchy"])
def test_bright_background_is_not_a_number_plaque(kind):
    frame, layout = _hud()
    if kind == "bright_band":
        _number_plaque(frame, layout, 2, glyph=False)
    else:
        patch = frame[layout.key_label_boxes[2].as_slice()]
        h, w = patch.shape[:2]
        if kind == "half_bright":
            patch[:, :2*w//3] = 240
        else:
            patch[(np.indices((h,w)).sum(axis=0) % 3) > 0] = 245
    _ice_icon(frame, layout, 2, dark=False)
    assert unidentified_occupied_slots(frame, layout, [0, 1], GameState(current_index=0)) == ()


def test_bright_number_plaque_alone_never_assigns_actor_or_starts_duo(monkeypatch):
    fake, started, messages = _mock_app(monkeypatch)
    frame, layout = _hud()
    _number_plaque(frame, layout, 2)
    _ice_icon(frame, layout, 2, dark=False)
    app_module.App._process(fake, frame, layout, captured_at=1.0)
    app_module.App._process(fake, frame.copy(), layout, captured_at=2.0)
    assert not started and len(messages) == 1 and "身份未确认" in messages[0][1]


def test_qualified_portrait_with_bright_plaque_still_requires_two_captures(monkeypatch):
    fake, started, _ = _mock_app(monkeypatch)
    frame, layout, fake._templates = _synthetic_shifted_party()
    _number_plaque(frame, layout, 2)
    _ice_icon(frame, layout, 2, dark=False)
    app_module.App._process(fake, frame, layout, captured_at=1.0)
    assert not started
    app_module.App._process(fake, _changed_background(frame, 120), layout, captured_at=2.0)
    assert started == [(["carlotta", "sanhua", "baizhi"], [0, 1, 2])]


@pytest.mark.parametrize(("width", "height"), [(1280, 720), (1920, 1080), (2560, 1440)])
def test_plaque_evidence_survives_common_capture_scales(width, height):
    from wwguide.vision.identify import unidentified_slot_evidence

    frame = np.zeros((height, width, 3), np.uint8)
    layout = Layout(width, height)
    _number_plaque(frame, layout, 2)
    _ice_icon(frame, layout, 2, dark=False)
    state = GameState(current_index=0)
    assert unidentified_slot_evidence(frame, layout, [0, 1], state) == {2: "numeric_plaque"}


def test_read_only_occupancy_reasons_do_not_infer_an_actor(monkeypatch):
    from wwguide.vision.identify import unidentified_slot_evidence

    frame, layout = _hud()
    _label(frame, layout, 1)
    _ice_icon(frame, layout, 1)
    _number_plaque(frame, layout, 2)
    _ice_icon(frame, layout, 2, dark=False)
    assert unidentified_slot_evidence(frame, layout, [], GameState(current_index=0)) == {
        0: "active_ring", 1: "key_and_element", 2: "numeric_plaque",
    }
    fake, started, messages = _mock_app(monkeypatch)
    fake._identify_team = lambda *args: (["baizhi"], [2])
    app_module.App._process(fake, frame, layout)
    assert not started
    assert "1（在场高亮环）" in messages[0][1] and "2（数字键与元素图标）" in messages[0][1]


@pytest.mark.parametrize("change", ["frame_scale", "portrait_coords"])
def test_matching_proposal_cannot_count_twice_across_different_geometry(monkeypatch, change):
    from wwguide.vision.layout import Rect

    fake, started, notices = _mock_app(monkeypatch)
    monkeypatch.setattr(app_module, "refine_occupied_party",
                        lambda *args: ((0, "carlotta"), (1, "sanhua"), (2, "baizhi")))
    first, layout = _hud()
    _number_plaque(first, layout, 2)
    app_module.App._process(fake, first, layout, captured_at=1.0)
    assert not started and "数字键牌" in notices[0][1]

    if change == "frame_scale":
        adjusted = Layout(1280, 720)
        second = np.zeros((720, 1280, 3), np.uint8)
        _number_plaque(second, adjusted, 2)
    else:
        last = layout.char_boxes[2]
        adjusted = SimpleNamespace(
            char_boxes=[*layout.char_boxes[:2], Rect(last.x + 1, last.y, last.w, last.h)],
            key_label_boxes=layout.key_label_boxes, element_icon_boxes=layout.element_icon_boxes)
        second = _changed_background(first, 60)
    app_module.App._process(fake, second, adjusted, captured_at=2.0)
    assert not started
    app_module.App._process(fake, _changed_background(second, 120), adjusted, captured_at=3.0)
    assert started == [(["carlotta", "sanhua", "baizhi"], [0, 1, 2])]
