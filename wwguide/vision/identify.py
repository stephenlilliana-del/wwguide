"""队伍识别：头像模板匹配 + 元素图标定形态。

从 `app.py` 抽出来的纯函数，不依赖 Tk，测试可以直接喂帧。
"""

from __future__ import annotations

from collections.abc import Iterator
from functools import lru_cache
import sys
from pathlib import Path

import cv2
import numpy as np

from wwguide.vision.image_io import read_image
from wwguide.vision.layout import Layout
from wwguide.vision.state import (LABEL_WHITE_S, LABEL_WHITE_V, _key_label_white,
                                  classify_element, icon_dark_ratio, read_frame,
                                  read_slot_elements)

MATCH_THRESHOLD = 0.7   # 头像模板匹配得分下限（实测正确角色 ≥0.82，错误角色 ≤0.62）
# 漂泊者四个形态的头像是同一张图（互相相似度 0.83~0.97，模板分不出来），
# 只能靠元素图标定形态。图标画在深色圆底上（暗占比实测 0.69~0.88）；
# 阵亡角色的头像旁没有图标、只有场景背景（0.00~0.26），所以要求暗占比够高才认。
ROVER_ICON_MIN_DARK = 0.5


def load_templates(templates_dir: Path) -> list[tuple[str, np.ndarray]]:
    """读取头像模板：[(角色 id, 图)]。

    char_<id>.png（在场）和 char_<id>_off.png（不在场）算同一个角色。
    """
    if not templates_dir.is_dir():
        return []
    loaded: list[tuple[str, np.ndarray]] = []
    for path in sorted(templates_dir.glob("char_*.png")):
        try:
            image = read_image(path)
        except cv2.error:
            # The decoder can raise on malformed input, including an empty file.
            image = None
        if image is None:
            print(f"[模板] 读不到 {path.name}", file=sys.stderr)
            continue
        loaded.append((path.stem.removeprefix("char_").removesuffix("_off"), image))
    return loaded


def _portrait_vector(pixels: np.ndarray) -> np.ndarray | None:
    """Per-channel centering and a single L2 norm, as in TM_CCOEFF_NORMED."""
    values = np.ascontiguousarray(pixels)
    mean, std = cv2.meanStdDev(values)
    if not np.any(std > 1e-6):
        # OpenCV treats a constant template as a perfect match everywhere.
        return None
    centered = cv2.subtract(values, tuple(mean.ravel()), dtype=cv2.CV_32F)
    norm = cv2.norm(centered)
    if norm == 0 or not np.isfinite(norm):
        return None
    centered /= norm
    return centered.ravel()


@lru_cache(maxsize=256)
def _template_vector(raw: bytes, shape: tuple[int, ...], dtype: str,
                     height: int, width: int) -> np.ndarray | None:
    # Content keys also invalidate in-place edits to an existing template.
    template = np.frombuffer(raw, dtype=dtype).reshape(shape)
    if shape[:2] != (height, width):
        template = cv2.resize(template, (width, height), interpolation=cv2.INTER_AREA)
    return _portrait_vector(template)


def _slot_scores(patch: np.ndarray,
                 templates: list[tuple[str, np.ndarray]]) -> Iterator[tuple[str, float]]:
    if not templates or not patch.size:
        return
    vector = _portrait_vector(patch)
    for name, template in templates:
        if not template.size or template.shape[2:] != patch.shape[2:]:
            continue
        prepared = _template_vector(template.tobytes(), template.shape,
                                    template.dtype.str, *patch.shape[:2])
        if vector is not None and prepared is not None:
            yield name, float(np.dot(vector, prepared))


def match_slot(patch: np.ndarray,
               templates: list[tuple[str, np.ndarray]]) -> tuple[str, float]:
    """Same-size correlation needs one dot product, not a sliding search."""
    best_name, best_score = "", 0.0
    for name, score in _slot_scores(patch, templates):
        if score > best_score:
            best_name, best_score = name, min(1.0, score)
    return best_name, best_score


def _key_plaque_structure(patch: np.ndarray) -> bool:
    """Recognize a clipped key-plaque silhouette, not just white pixels.

    The viewport can clip the top of the plaque. Look instead for successive
    glyph rows with white on both sides, then a white foot and a dark region
    below. This deliberately accepts only strong structure; a negative test
    does not mean an empty slot, and a positive test never names its actor.
    """
    height, width = patch.shape[:2]
    if height < 10 or width < 10:
        return False
    hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
    white = (hsv[..., 2] >= LABEL_WHITE_V) & (hsv[..., 1] <= LABEL_WHITE_S)
    edge = max(2, round(width * 0.22))
    body = white[:, edge:width - edge]
    ink = 1.0 - body.mean(axis=1)
    # Rounded layout coordinates can include an antialiased outer column.
    # Measure the same-width side bands one pixel inside the plaque.
    side_white = ((white[:, 1:edge + 1].mean(axis=1) >= 0.8)
                  & (white[:, -edge - 1:-1].mean(axis=1) >= 0.8))
    glyph_row = side_white & (ink >= 0.12) & (ink <= 0.68)
    row_white = white.mean(axis=1)
    solid = row_white >= 0.83
    dark = row_white <= 0.22
    needed_foot = max(2, round(height * 0.10))
    needed_tail = max(2, round(height * 0.12))
    needed_ink = max(3, round(height * 0.25))
    for foot in range(round(height * 0.38), round(height * 0.80)):
        if foot + needed_foot + needed_tail > height:
            break
        if not np.all(solid[foot:foot + needed_foot]):
            continue
        if not np.all(dark[-needed_tail:]):
            continue
        glyph = glyph_row[:foot]
        if (np.count_nonzero(glyph) >= needed_ink
                and np.count_nonzero(glyph[1:] & glyph[:-1]) >= 2):
            return True
    return False


def unidentified_slot_evidence(frame: np.ndarray, layout: Layout,
                               identified_slots: list[int], state) -> dict[int, str]:
    """Read-only reason why an unmatched physical slot should not be skipped.

    Evidence identifies occupancy, not the actor. No signal is not proof a
    slot is empty. The returned reason is the first sufficient rule, not a
    score or a guess based on the closest portrait template.
    """
    if frame is None or frame.size == 0 or not state.hud_visible:
        return {}
    known = set(identified_slots)
    evidence = {}
    for index, (label, icon) in enumerate(zip(layout.key_label_boxes, layout.element_icon_boxes)):
        if index in known:
            continue
        if index == state.current_index:
            evidence[index] = "active_ring"
            continue
        if not _key_label_white(frame, label):
            continue
        if _key_plaque_structure(frame[label.as_slice()]):
            evidence[index] = "numeric_plaque"
            continue
        element_patch = frame[icon.as_slice()]
        if (icon_dark_ratio(element_patch) >= ROVER_ICON_MIN_DARK
                and classify_element(element_patch) is not None):
            evidence[index] = "key_and_element"
    return evidence


def unidentified_occupied_slots(frame: np.ndarray, layout: Layout,
                                 identified_slots: list[int], state) -> tuple[int, ...]:
    """Compatibility helper returning the physical slots that need identity confirmation."""
    return tuple(unidentified_slot_evidence(frame, layout, identified_slots, state))


def refine_occupied_party(frame: np.ndarray, layout: Layout,
                          templates: list[tuple[str, np.ndarray]],
                          ids: list[str], slots: list[int],
                          occupied_missing: tuple[int, ...]
                          ) -> tuple[tuple[int, str], ...] | None:
    """Propose a complete physical-slot mapping, not a confirmed identity."""
    if not templates or not occupied_missing:
        return None
    from wwguide.vision.portrait_refine import refine_portrait

    identified = dict(zip(slots, ids))
    if len(identified) != len(slots) or len(ids) != len(slots) or len(set(ids)) != len(ids):
        return None
    reserved = set(ids)
    boxes = layout.char_boxes
    for index in occupied_missing:
        if not 0 <= index < len(boxes) or index in identified:
            return None
        rect = boxes[index]
        nominal_patch = frame[rect.as_slice()]
        if nominal_patch.size == 0:
            return None
        _, score = match_slot(nominal_patch, templates)
        hit = refine_portrait(frame, rect, templates, nominal_score=score)
        if (hit is None or hit.character_id in reserved
                or hit.character_id.startswith("rover-")):
            # Preserve multi-form identity handling; this fallback only works
            # for a distinct identity with a unique best template signature.
            return None
        identified[index] = hit.character_id
        reserved.add(hit.character_id)
    return tuple(sorted(identified.items()))


def identify_team(frame: np.ndarray, layout: Layout,
                  templates: list[tuple[str, np.ndarray]],
                  rover_elements: dict[str, str] | None = None,
                  state=None,
                  ) -> tuple[list[str], list[int]] | None:
    """从队伍头像识别角色 id。

    返回 (ids, slots)：只认出 1~2 个头像格也照样可用（单通/双人），
    slots 是每个角色在 HUD 上的头像位。一个都没认出来时返回 None。

    rover_elements：{元素: 漂泊者形态 id}（例如 {"wind": "rover-aero"}）。
    给了才会按元素图标把漂泊者定到具体形态：不在场的看头像右侧的图标，
    在场的看协奏环中心的图标；图标认不出时保留模板匹配的结果。

    state：调用方已经读过的 GameState（省一次 read_frame）；不给就自己读。
    """
    if not templates or frame is None or frame.size == 0:
        return None
    if state is None:
        state = read_frame(frame, layout)
    if not state.hud_visible:
        return None

    ids: list[str] = []
    slots: list[int] = []
    for index, rect in enumerate(layout.char_boxes):
        patch = frame[rect.as_slice()[0], rect.as_slice()[1]]
        if patch.size == 0:
            continue
        name, score = match_slot(patch, templates)
        if score >= MATCH_THRESHOLD and name not in ids:
            ids.append(name)
            slots.append(index)
    if not ids:
        return None

    if rover_elements and any(cid.startswith("rover-") for cid in ids):
        elements = read_slot_elements(frame, layout, state.current_index,
                                      min_dark=ROVER_ICON_MIN_DARK)
        for position, (cid, slot) in enumerate(zip(ids, slots)):
            element = elements[slot]
            if cid.startswith("rover-") and element in rover_elements:
                ids[position] = rover_elements[element]
    return ids, slots
