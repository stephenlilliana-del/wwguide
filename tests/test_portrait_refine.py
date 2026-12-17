"""Synthetic-only verification of the bounded portrait fallback."""

import cv2
import numpy as np
import pytest

from wwguide.vision import portrait_refine as refine
from wwguide.vision.layout import Rect


def _portrait(seed, size=(74, 64)):
    return np.random.default_rng(seed).integers(12, 245, (*size, 3), dtype=np.uint8)


def _frame(rect, portrait, dx, dy, *, height=1080, background=85):
    frame = np.full((height, 260, 3), background, dtype=np.uint8)
    frame[rect.y + dy:rect.y + dy + rect.h, rect.x + dx:rect.x + dx + rect.w] = portrait
    return frame


def _normal_score(frame, rect, templates):
    patch = frame[rect.as_slice()]
    return max(0., *(float(cv2.matchTemplate(
        patch, template, cv2.TM_CCOEFF_NORMED).max()) for _, template in templates))


def test_recovers_small_shift_with_subject_detail_and_different_background():
    rect = Rect(101, 130, 64, 74)
    original = _portrait(10)
    alternative = _portrait(21)
    third = _portrait(25)
    templates = [("a", original), ("b", alternative), ("c", third)]
    observed = (0.46 * original + 0.54 * _portrait(15)).astype(np.uint8)
    x, y = round(rect.w * 0.17), round(rect.h * 0.14)
    observed[y:-y, x:-x] = original[y:-y, x:-x]
    frame = _frame(rect, observed, -5, 4, background=201)
    nominal = _normal_score(frame, rect, templates)
    assert nominal < 0.70
    result = refine.refine_portrait(frame, rect, templates, nominal_score=nominal)
    assert result is not None and result.character_id == "a"
    assert (result.dx, result.dy) == (-5, 4)
    assert result.full_score >= 0.70 and result.center_score >= 0.82
    assert result.full_margin >= 0.15 and result.center_margin >= 0.15


@pytest.mark.parametrize(("height", "shift", "passes"), [
    (540, 3, True), (540, 4, False), (1080, 6, True), (1080, 7, False),
    (2160, 12, True), (2160, 13, False),
])
def test_correction_range_scales_with_screen_height(height, shift, passes):
    rect = Rect(75, 80, 64, 74)
    original = _portrait(32)
    templates = [("a", original), ("b", _portrait(45))]
    frame = _frame(rect, original, shift, 0, height=height)
    result = refine.refine_portrait(
        frame, rect, templates, nominal_score=_normal_score(frame, rect, templates))
    assert (result is not None) == passes
    if passes:
        assert result.character_id == "a" and (result.dx, result.dy) == (shift, 0)


def test_edge_clipping_does_not_use_padding_and_templates_can_resize():
    rect = Rect(1, 2, 64, 74)
    source = _portrait(51, (37, 32))
    observed = cv2.resize(source, (64, 74), interpolation=cv2.INTER_AREA)
    frame = _frame(rect, observed, 2, -2)
    result = refine.refine_portrait(frame, rect, [("a", source), ("b", _portrait(52))],
                                    nominal_score=0.12)
    assert result is not None and result.character_id == "a"
    assert (result.dx, result.dy) == (2, -2)


def test_second_identity_can_veto_even_if_its_full_crop_is_a_mismatch():
    rect = Rect(86, 76, 64, 74)
    original, rival = _portrait(60), _portrait(61)
    inset_x, inset_y = round(rect.w * 0.17), round(rect.h * 0.14)
    rival[inset_y:-inset_y, inset_x:-inset_x] = original[inset_y:-inset_y, inset_x:-inset_x]
    frame = _frame(rect, original, 5, 2)
    templates = [("a", original), ("b", rival), ("c", _portrait(64))]
    result = refine.refine_portrait(frame, rect, templates, nominal_score=0.3)
    assert result is None  # Identical central evidence for two distinct identities.


def test_same_identity_variants_are_not_miscounted_as_competitors():
    rect = Rect(93, 105, 64, 74)
    original = _portrait(70)
    frame = _frame(rect, original, 5, -3)
    result = refine.refine_portrait(
        frame, rect, [("a", original), ("a", original.copy()), ("b", _portrait(71))],
        nominal_score=0.25)
    assert result is not None and result.character_id == "a"
    assert (result.dx, result.dy) == (5, -3)


def test_flat_avatars_smooth_background_empty_slot_and_bad_pixels_rejected():
    rect = Rect(91, 104, 64, 74)
    flat_color = np.full((74, 64, 3), (20, 150, 230), dtype=np.uint8)
    ramp = np.repeat(np.arange(64, dtype=np.uint8)[None, :, None] * 3, 74, axis=0)
    ramp = np.repeat(ramp, 3, axis=2)
    others = [("b", _portrait(82)), ("c", _portrait(83))]
    for invalid in (flat_color, ramp):
        frame = _frame(rect, invalid, 5, 3)
        assert refine.refine_portrait(frame, rect, [("a", invalid), *others],
                                       nominal_score=0.10) is None
    empty = np.full((1080, 260, 3), (20, 90, 200), dtype=np.uint8)
    assert refine.refine_portrait(empty, rect, others, nominal_score=0.0) is None
    assert refine.refine_portrait(empty.astype(np.float32), rect, others,
                                   nominal_score=0.0) is None
    bad_alpha = np.empty((74, 64, 4), dtype=np.uint8)
    assert refine.refine_portrait(empty, rect, [("a", bad_alpha), others[0]],
                                   nominal_score=0.0) is None
    assert refine.refine_portrait(empty, Rect(-1, 20, 64, 74), others,
                                   nominal_score=0.0) is None


def test_one_remaining_identity_cannot_establish_a_margin():
    rect = Rect(82, 84, 64, 74)
    original = _portrait(87)
    frame = _frame(rect, original, -3, 5)
    assert refine.refine_portrait(frame, rect, [("a", original), ("a", original.copy())],
                                   nominal_score=0.1) is None


def test_normal_success_skips_fallback_matching(monkeypatch):
    def forbidden(*_args, **_kwargs):
        pytest.fail("the ordinary threshold should short circuit the fallback")

    monkeypatch.setattr(refine.cv2, "matchTemplate", forbidden)
    rect = Rect(71, 90, 64, 74)
    original = _portrait(89)
    frame = _frame(rect, original, 0, 0)
    for score in (0.70, 0.91, float("nan"), -0.01):
        assert refine.refine_portrait(frame, rect, [("a", original), ("b", _portrait(90))],
                                       nominal_score=score) is None


@pytest.mark.parametrize("separation", ["offsets", "versions"])
def test_full_and_center_must_pass_at_same_offset_and_template_version(monkeypatch, separation):
    def grid(a, b, *, base=0.05):
        values = np.full((13, 13), base)
        values[3, 8], values[9, 9] = a, b
        return values

    if separation == "offsets":
        # Same identity: whole and center pass independently, but not at the same offset.
        maps = [grid(.94, .69), grid(.81, .95), grid(.08, .04), grid(.07, .05)]
        names = ["a", "b"]
    else:
        # Same identity, different versions: cannot combine one variant's whole
        # value with another version's central value, even on the same pixel.
        maps = [grid(.94, .04), grid(.81, .05), grid(.69, .03), grid(.95, .04),
                grid(.08, .04), grid(.07, .05)]
        names = ["a", "a", "b"]
    itr = iter(maps)
    monkeypatch.setattr(refine, "_scores", lambda *_args: next(itr))
    rect = Rect(78, 88, 64, 74)
    frame = _frame(rect, _portrait(90), 2, -3)
    candidates = [(name, _portrait(i + 91)) for i, name in enumerate(names)]
    assert refine.refine_portrait(frame, rect, candidates, nominal_score=0.45) is None


def test_margin_compares_rival_at_a_different_offset(monkeypatch):
    def grid(value, at):
        result = np.zeros((13, 13))
        result[at] = value
        return result

    maps = iter([grid(.88, (3, 8)), grid(.92, (3, 8)),
                 grid(.69, (9, 9)), grid(.78, (9, 9))])
    monkeypatch.setattr(refine, "_scores", lambda *_args: next(maps))
    rect = Rect(78, 94, 64, 74)
    frame = _frame(rect, _portrait(97), 2, -3)
    assert refine.refine_portrait(frame, rect, [("a", _portrait(97)), ("b", _portrait(98))],
                                   nominal_score=0.48) is None  # Central lead is only 0.14.


@pytest.fixture
def prepared_cache(monkeypatch):
    from collections import OrderedDict

    monkeypatch.setattr(refine, "_PREPARED", OrderedDict())
    monkeypatch.setattr(refine, "_PREPARED_BYTES", 0)
    return refine._PREPARED


def test_warm_templates_reuse_preparation_but_scores_follow_each_frame(
        prepared_cache, monkeypatch):
    rect = Rect(75, 85, 64, 74)
    small_a = _portrait(101, (37, 32))
    small_b = _portrait(102, (37, 32))
    resized = (cv2.resize(small_a, (64, 74), interpolation=cv2.INTER_AREA),
               cv2.resize(small_b, (64, 74), interpolation=cv2.INTER_AREA))
    first_frame = _frame(rect, resized[0], 4, -3)
    second_frame = _frame(rect, resized[1], -5, 2)
    real_resize, real_scores = refine.cv2.resize, refine._scores
    calls = {"resize": 0, "scores": 0}

    def resize(*args, **kwargs):
        calls["resize"] += 1
        return real_resize(*args, **kwargs)

    def compute(*args, **kwargs):
        calls["scores"] += 1
        return real_scores(*args, **kwargs)

    monkeypatch.setattr(refine.cv2, "resize", resize)
    monkeypatch.setattr(refine, "_scores", compute)
    variants = [("a", small_a), ("b", small_b)]
    initial = refine.refine_portrait(first_frame, rect, variants, nominal_score=.51)
    later = refine.refine_portrait(second_frame, rect, variants, nominal_score=.53)
    repeat = refine.refine_portrait(first_frame, rect, variants, nominal_score=.51)
    assert initial is not None and later is not None
    assert (initial.character_id, initial.dx, initial.dy) == ("a", 4, -3)
    assert (later.character_id, later.dx, later.dy) == ("b", -5, 2)
    assert repeat == initial
    assert len(prepared_cache) == 2 and calls == {"resize": 2, "scores": 12}

    # More than just object identity: changed bytes under the same original ID
    # are new preparation. A formerly valid candidate now fails safely.
    small_a.fill(90)
    assert refine.refine_portrait(first_frame, rect, variants, nominal_score=.51) is None
    assert len(prepared_cache) == 3 and calls["resize"] == 3


@pytest.mark.parametrize(("max_entries", "max_bytes"), [(2, 10**9), (50, 60_000)])
def test_prepared_cache_keeps_recent_entries_under_both_limits(
        prepared_cache, monkeypatch, max_entries, max_bytes):
    monkeypatch.setattr(refine, "_PREPARED_LIMIT", max_entries)
    monkeypatch.setattr(refine, "_PREPARED_BYTE_LIMIT", max_bytes)
    templates = [_portrait(111 + index) for index in range(3)]
    prepare = lambda arr: refine._prepare_template(arr, 74, 64, 10, 11)
    one, two = prepare(templates[0]), prepare(templates[1])
    assert prepare(templates[0]) is one  # Touch the oldest to make it most recent.
    three = prepare(templates[2])
    assert len(prepared_cache) == 2
    entries = list(prepared_cache.values())
    assert entries[0] is one and entries[1] is three
    assert all(item is not two for item in entries)
    assert refine._PREPARED_BYTES == sum(item.size for item in entries) <= max_bytes
    assert one.full is not None and one.center is not None
    assert not one.full.flags.writeable and not one.center.flags.writeable


def test_single_oversized_preparation_is_not_retained(prepared_cache, monkeypatch):
    monkeypatch.setattr(refine, "_PREPARED_BYTE_LIMIT", 25)
    image = _portrait(120)
    prepared = refine._prepare_template(image, 74, 64, 10, 11)
    assert prepared.full is not None
    assert not prepared_cache and refine._PREPARED_BYTES == 0
