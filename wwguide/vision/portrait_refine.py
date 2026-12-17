"""Conservative small-offset portrait evidence, separate from control decisions."""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
import math
import threading
from typing import Sequence

import cv2
import numpy as np

from wwguide.vision.layout import Rect


MIN_FULL = 0.70
MIN_CENTER = 0.82
MIN_MARGIN = 0.15
_SHIFT_AT_1080P = 6
_MAX_SHIFT = 24  # Covers up to 8K while bounding this rare fallback.
_CENTER_INSET_X = 0.17
_CENTER_INSET_Y = 0.14
_MIN_TEXTURE_STD = 8.0
_MIN_EDGE_CONTRAST = 10
_MIN_EDGE_FRACTION = 0.07
_PREPARED_LIMIT = 192
_PREPARED_BYTE_LIMIT = 24 * 1024 * 1024
_PREPARED_LOCK = threading.Lock()


@dataclass(frozen=True)
class _PreparedPortrait:
    full: np.ndarray | None
    center: np.ndarray | None
    size: int


# The key contains exactly the input pixels, not an object id or a lossy hash.
# A template modified in place therefore cannot reuse stale prepared data.
_PREPARED: "OrderedDict[tuple[tuple[int, ...], int, int, int, int, bytes], _PreparedPortrait]" = OrderedDict()
_PREPARED_BYTES = 0


@dataclass(frozen=True)
class RefinedPortrait:
    character_id: str
    full_score: float
    center_score: float
    full_margin: float
    center_margin: float
    dx: int
    dy: int


def _usable_image(image: np.ndarray) -> bool:
    """Accept only known camera/template pixel formats, not alpha or unknown floats."""
    return (
        isinstance(image, np.ndarray) and image.dtype == np.uint8 and image.size > 0
        and (image.ndim == 2 or (image.ndim == 3 and image.shape[2] == 3))
    )


def _textured(image: np.ndarray) -> bool:
    # Compare channels separately: a flat but colorful block isn't information.
    _mean, deviation = cv2.meanStdDev(image)
    if float(np.sqrt(np.mean(deviation ** 2))) < _MIN_TEXTURE_STD:
        return False
    pixels = image.astype(np.int16, copy=False)
    for axis in (0, 1):
        change = np.abs(np.diff(pixels, axis=axis))
        if change.ndim == 3:
            change = change.max(axis=2)
        if float(np.mean(change >= _MIN_EDGE_CONTRAST)) < _MIN_EDGE_FRACTION:
            return False
    return True


def _prepare_template(template: np.ndarray, h: int, w: int,
                      inset_y: int, inset_x: int) -> _PreparedPortrait:
    global _PREPARED_BYTES
    raw = template.tobytes()
    key = (template.shape, h, w, inset_y, inset_x, raw)
    with _PREPARED_LOCK:
        cached = _PREPARED.get(key)
        if cached is not None:
            _PREPARED.move_to_end(key)
            return cached

    pixels = np.frombuffer(raw, dtype=np.uint8).reshape(template.shape)
    full = (pixels if pixels.shape[:2] == (h, w) else
            cv2.resize(pixels, (w, h), interpolation=cv2.INTER_AREA))
    center = full[inset_y:h - inset_y, inset_x:w - inset_x]
    if _textured(full) and _textured(center):
        full.setflags(write=False)
        center.setflags(write=False)
        # Count shared memory conservatively; the center is a view of full.
        prepared = _PreparedPortrait(full, center, len(raw) + full.nbytes)
    else:
        prepared = _PreparedPortrait(None, None, len(raw))

    with _PREPARED_LOCK:
        cached = _PREPARED.get(key)
        if cached is not None:
            _PREPARED.move_to_end(key)
            return cached
        if _PREPARED_LIMIT > 0 and prepared.size <= _PREPARED_BYTE_LIMIT:
            _PREPARED[key] = prepared
            _PREPARED_BYTES += prepared.size
            while len(_PREPARED) > _PREPARED_LIMIT or _PREPARED_BYTES > _PREPARED_BYTE_LIMIT:
                _old_key, evicted = _PREPARED.popitem(last=False)
                _PREPARED_BYTES -= evicted.size
    return prepared


def _scores(roi: np.ndarray, template: np.ndarray) -> np.ndarray:
    values = cv2.matchTemplate(roi, template, cv2.TM_CCOEFF_NORMED).astype(np.float64)
    return np.clip(np.where(np.isfinite(values), values, -1.0), -1.0, 1.0)


def refine_portrait(
    frame: np.ndarray,
    rect: Rect,
    templates: Sequence[tuple[str, np.ndarray]],
    *,
    nominal_score: float,
) -> RefinedPortrait | None:
    """Return only spatial match evidence for an ordinarily unmatched portrait.

    Call for known occupied HUD slots. This does not establish slot occupancy,
    confirm a team across frames, or authorize any action. Distinct identities
    compete across the full search region, not just at the winning offset.
    """
    if not math.isfinite(nominal_score) or not 0.0 <= nominal_score < MIN_FULL:
        return None
    if not _usable_image(frame) or not templates:
        return None
    height, width = frame.shape[:2]
    x, y, w, h = rect.x, rect.y, rect.w, rect.h
    if (min(w, h) < 12 or not 0 <= x <= width - w or not 0 <= y <= height - h):
        return None
    radius = min(_MAX_SHIFT, int(_SHIFT_AT_1080P * height / 1080 + 0.5))
    if radius < 1:
        return None
    left, top = max(0, x - radius), max(0, y - radius)
    right, bottom = min(width, x + w + radius), min(height, y + h + radius)
    # MSS gives a BGR view of BGRA storage. Pack the search region once
    # instead of asking OpenCV to copy it again for each template.
    roi = np.ascontiguousarray(frame[top:bottom, left:right])
    inset_x = max(1, round(w * _CENTER_INSET_X))
    inset_y = max(1, round(h * _CENTER_INSET_Y))
    # Full and inset correlation maps refer to identical top-left displacements.
    roi_center = roi[inset_y:roi.shape[0] - inset_y, inset_x:roi.shape[1] - inset_x]
    best_by_identity: dict[str, tuple[float, float]] = {}
    eligible: list[tuple[str, np.ndarray, np.ndarray]] = []
    for identity, template in templates:
        if (not identity or not _usable_image(template) or template.ndim != frame.ndim
                or min(template.shape[:2]) < 12):
            continue
        prepared = _prepare_template(template, h, w, inset_y, inset_x)
        if prepared.full is None or prepared.center is None:
            continue
        full_map = _scores(roi, prepared.full)
        center_map = _scores(roi_center, prepared.center)
        previous = best_by_identity.get(identity, (-1.0, -1.0))
        best_by_identity[identity] = (max(previous[0], float(full_map.max())),
                                      max(previous[1], float(center_map.max())))
        if np.any((full_map >= MIN_FULL) & (center_map >= MIN_CENTER)):
            eligible.append((identity, full_map, center_map))
    if len(best_by_identity) < 2:
        return None  # No alternative identity against which to establish a margin.

    best: RefinedPortrait | None = None
    best_rank: tuple[float, float, int] | None = None
    texture_by_offset: dict[tuple[int, int], bool] = {}
    for identity, full_map, center_map in eligible:
        competitors = [pair for name, pair in best_by_identity.items() if identity != name]
        second_full = max(0.0, max(pair[0] for pair in competitors))
        second_center = max(0.0, max(pair[1] for pair in competitors))
        valid_offsets = ((full_map >= MIN_FULL) & (center_map >= MIN_CENTER)
                         & (full_map - second_full >= MIN_MARGIN)
                         & (center_map - second_center >= MIN_MARGIN))
        for iy, ix in np.argwhere(valid_offsets):
            dx, dy = left + int(ix) - x, top + int(iy) - y
            if dx == dy == 0:
                continue  # No offset correction; the normal comparison owns this case.
            full, center = float(full_map[iy, ix]), float(center_map[iy, ix])
            full_margin, center_margin = full - second_full, center - second_center
            rank = (min(full_margin, center_margin), full + center, -abs(dx) - abs(dy))
            if best_rank is not None and rank <= best_rank:
                continue
            offset = (dx, dy)
            if offset not in texture_by_offset:
                patch = frame[y + dy:y + dy + h, x + dx:x + dx + w]
                middle = patch[inset_y:h - inset_y, inset_x:w - inset_x]
                texture_by_offset[offset] = _textured(patch) and _textured(middle)
            if texture_by_offset[offset]:
                best = RefinedPortrait(identity, full, center, full_margin, center_margin, dx, dy)
                best_rank = rank
    return best
