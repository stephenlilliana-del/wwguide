"""Synthetic portraits and controlled capture times for the live identity check."""

import cv2
import numpy as np

from wwguide.vision import party_identity as identity
from wwguide.vision.layout import Layout
from wwguide.vision.state import GameState


def _scene():
    layout = Layout(1280, 720)
    rect = layout.char_boxes[0]
    rng = np.random.default_rng(472)
    keys = ("carlotta", "sanhua", "baizhi", "verina")
    portraits = {key: rng.integers(0, 256, (rect.h, rect.w, 3), dtype=np.uint8)
                 for key in keys}
    return layout, portraits


def _frame(layout, portraits, slots):
    frame = np.zeros((layout.frame_h, layout.frame_w, 3), dtype=np.uint8)
    for slot, key in slots.items():
        rect = layout.char_boxes[slot]
        frame[rect.as_slice()] = cv2.resize(portraits[key], (rect.w, rect.h),
                                            interpolation=cv2.INTER_AREA)
    return frame


def test_two_distinct_samples_detect_physical_third_slot_and_throttle(monkeypatch):
    layout, portraits = _scene()
    expected = {0: "carlotta", 2: "sanhua"}
    changed = {0: "sanhua", 2: "carlotta"}
    monitor = identity.PartyIdentityMonitor()
    state = GameState(current_index=0)
    reads = []
    recognize = identity._recognize_slots

    def watched(*args):
        reads.append(1)
        return recognize(*args)

    monkeypatch.setattr(identity, "_recognize_slots", watched)

    def observe(frame, stamp):
        return monitor.observe(frame, layout, state, captured_at=stamp, expected=expected,
                               templates=list(portraits.items()), rover_elements={})

    assert observe(_frame(layout, portraits, expected), 1.0) == {}
    state.current_index = 2  # ordinary switch with unchanged physical identities
    assert observe(_frame(layout, portraits, expected), 1.4) == {}
    assert not monitor.pending
    first = _frame(layout, portraits, changed)
    assert observe(first, 1.81) == {}
    assert monitor.pending
    assert observe(first.copy(), 1.9) == {}  # too soon for a confirmation sample
    assert observe(first, 2.0) == {}         # same capture object
    assert observe(first.copy(), 1.8) == {}  # old capture time
    assert observe(first.copy(), 2.01) == changed
    assert len(reads) == 4


def test_blind_and_low_confidence_frames_break_confirmation():
    layout, portraits = _scene()
    expected = {0: "carlotta", 2: "sanhua"}
    changed = {0: "carlotta", 2: "verina"}
    monitor = identity.PartyIdentityMonitor()
    state = GameState(current_index=0)

    def observe(slots, stamp):
        return monitor.observe(_frame(layout, portraits, slots), layout, state,
                               captured_at=stamp, expected=expected,
                               templates=list(portraits.items()), rover_elements={})

    assert observe(changed, 1.0) == {} and monitor.pending
    state.hud_visible = False
    assert observe(changed, 1.1) == {}
    state.hud_visible = True
    assert observe(changed, 1.15) == {} and monitor.pending
    assert observe({0: "carlotta"}, 1.4) == {} and not monitor.pending
    assert observe(changed, 1.9) == {} and monitor.pending
    assert observe(changed, 2.1) == {2: "verina"}


def test_recognition_ignores_ambiguous_matches_and_requires_rover_element(monkeypatch):
    layout, portraits = _scene()
    frame = _frame(layout, portraits, {0: "carlotta", 2: "sanhua"})
    state = GameState(current_index=0)
    templates = [("carlotta", portraits["carlotta"]), ("verina", portraits["carlotta"]),
                 ("rover-spectro", portraits["sanhua"]), ("rover-havoc", portraits["sanhua"])]
    forms = {"spectro": "rover-spectro", "havoc": "rover-havoc"}
    monkeypatch.setattr(identity, "read_slot_elements", lambda *a, **k: [None] * 3)
    assert identity._recognize_slots(frame, layout, state, templates, forms) == {}
    monkeypatch.setattr(identity, "read_slot_elements", lambda *a, **k: [None, None, "havoc"])
    assert identity._recognize_slots(frame, layout, state, templates, forms) == {2: "rover-havoc"}
