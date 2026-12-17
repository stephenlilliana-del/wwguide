"""Rate-limited identity checks for the physical slots of an existing plan."""

from __future__ import annotations

from collections import Counter
import weakref

from wwguide.vision.identify import (MATCH_THRESHOLD, ROVER_ICON_MIN_DARK,
                                     _slot_scores, unidentified_slot_evidence)
from wwguide.vision.portrait_refine import refine_portrait
from wwguide.vision.state import read_slot_elements


CHECK_INTERVAL = 0.40
CONFIRM_INTERVAL = 0.15
MIN_SCORE = 0.80
MIN_MARGIN = 0.10


def _recognize_slots(frame, layout, state, templates, rover_elements) -> dict[int, str]:
    """Read strong, distinct identities. Missing or ambiguous matches carry no vote."""
    known: dict[int, str] = {}
    nominal: dict[int, float] = {}
    for slot, rect in enumerate(layout.char_boxes):
        scores: dict[str, float] = {}
        for char_id, score in _slot_scores(frame[rect.as_slice()], templates):
            identity = "rover" if char_id.startswith("rover-") else char_id
            scores[identity] = max(min(1.0, score), scores.get(identity, 0.0))
        ranked = sorted(scores, key=scores.get, reverse=True)
        if ranked:
            first = ranked[0]
            score = nominal[slot] = scores[first]
            second = scores[ranked[1]] if len(ranked) > 1 else 0.0
            if score >= MIN_SCORE and score - second >= MIN_MARGIN:
                known[slot] = first

    # The same strict offset evidence used during startup also covers an
    # occupied third slot whose portrait falls outside the nominal box.
    for slot in unidentified_slot_evidence(frame, layout, list(known), state):
        score = nominal.get(slot, 0.0)
        if score < MATCH_THRESHOLD:
            hit = refine_portrait(frame, layout.char_boxes[slot], templates, nominal_score=score)
            if hit is not None and not hit.character_id.startswith("rover-"):
                known[slot] = hit.character_id

    if "rover" in known.values():
        elements = read_slot_elements(frame, layout, state.current_index,
                                      min_dark=ROVER_ICON_MIN_DARK)
        for slot, identity in list(known.items()):
            if identity == "rover":
                char_id = rover_elements.get(elements[slot])
                if char_id is None:
                    del known[slot]
                else:
                    known[slot] = char_id
    counts = Counter(known.values())
    return {slot: char_id for slot, char_id in known.items() if counts[char_id] == 1}


class PartyIdentityMonitor:
    def __init__(self) -> None:
        self.pending = False
        self._previous: dict[int, str] = {}
        self._next_check = float("-inf")
        self._last_time = float("-inf")
        self._last_frame = None
        self._geometry = None

    def interrupt(self) -> None:
        """A gap breaks confirmation. A suspicion still needs a fresh HUD check."""
        self._previous = {}
        self._next_check = float("-inf")

    def observe(self, frame, layout, state, *, captured_at: float,
                expected: dict[int, str], templates, rover_elements) -> dict[int, str]:
        if not templates or not state.hud_visible:
            self.interrupt()
            return {}
        if captured_at <= self._last_time or (self._last_frame is not None
                                               and self._last_frame() is frame):
            return {}
        geometry = (frame.shape[:2], tuple(layout.char_boxes))
        if geometry != self._geometry:
            self.interrupt()
            self._geometry = geometry
        if captured_at < self._next_check:
            return {}

        if captured_at - self._last_time > 1.0:
            self.interrupt()
        self._last_time, self._last_frame = captured_at, weakref.ref(frame)
        seen = _recognize_slots(frame, layout, state, templates, rover_elements)
        conflicts = {slot: char_id for slot, char_id in seen.items()
                     if expected.get(slot) != char_id}
        confirmed = {slot: char_id for slot, char_id in conflicts.items()
                     if self._previous.get(slot) == char_id}
        self._previous = conflicts
        self.pending = bool(conflicts)
        self._next_check = captured_at + (CONFIRM_INTERVAL if conflicts else CHECK_INTERVAL)
        return confirmed
