"""角色专属的画面状态识别（回路条等）。

通用识别（HUD/在场角色/技能图标/协奏环）覆盖所有角色；这里放需要每个角色
单独调坐标与颜色的判据。读数读不准时 confidence 低，上层会退回按估算时长处理。
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from wwguide.vision.layout import Layout


@dataclass
class CharacterReading:
    """一个角色的专属状态读数。"""

    forte: float | None = None     # 回路条 0~1
    confidence: float = 0.0


# Carlotta 回路条：4 段蓝色晶条（ok-ww 的 5120x2880 坐标换算到实际分辨率）
# 实测真实帧（1080p）：满条每段蓝占比 ~0.22~0.27，空条 0.0
CARLOTTA_FORTE_BOX = (2163 / 5120, 2654 / 2880, 2899 / 5120, 2688 / 2880)
CARLOTTA_SEGMENTS = 4
CARLOTTA_SEGMENT_MIN_RATIO = 0.08


def _crop_box(frame: np.ndarray, box) -> np.ndarray:
    h, w = frame.shape[:2]
    x1, y1, x2, y2 = box
    left = max(0, min(w, int(round(x1 * w))))
    right = max(0, min(w, int(round(x2 * w))))
    top = max(0, min(h, int(round(y1 * h))))
    bottom = max(0, min(h, int(round(y2 * h))))
    if right <= left or bottom <= top:
        return frame[:0, :0]
    return frame[top:bottom, left:right]


def detect_carlotta(frame: np.ndarray, layout: Layout) -> CharacterReading:
    """数 Carlotta 回路条有几段亮着（0~4 段）。"""
    box = _crop_box(frame, CARLOTTA_FORTE_BOX)
    if box.size == 0 or box.shape[1] < CARLOTTA_SEGMENTS * 4:
        return CharacterReading(forte=None, confidence=0.0)
    b = box[..., 0].astype(np.int16)
    g = box[..., 1].astype(np.int16)
    r = box[..., 2].astype(np.int16)
    # 亮蓝色晶条（BGR）
    mask = ((r >= 70) & (r <= 135) & (g >= 175) & (g <= 245)
            & (b >= 235) & ((b - r) >= 100))
    segments = np.array_split(mask, CARLOTTA_SEGMENTS, axis=1)
    lit = sum(1 for seg in segments
              if seg.size and float(seg.mean()) >= CARLOTTA_SEGMENT_MIN_RATIO)
    return CharacterReading(forte=lit / CARLOTTA_SEGMENTS, confidence=0.75)


def _color_mask(box: np.ndarray, ranges) -> np.ndarray:
    """ranges: [((r1,r2),(g1,g2),(b1,b2)), ...] 任一颜色范围命中即为 True。"""
    b = box[..., 0].astype(np.int16)
    g = box[..., 1].astype(np.int16)
    r = box[..., 2].astype(np.int16)
    mask = np.zeros(box.shape[:2], dtype=bool)
    for (r1, r2), (g1, g2), (b1, b2) in ranges:
        mask |= ((r >= r1) & (r <= r2)
                 & (g >= g1) & (g <= g2)
                 & (b >= b1) & (b <= b2))
    return mask


def _segment_mask_bar(frame: np.ndarray, box_norm, segments: int,
                      min_ratio: float, mask_fn) -> CharacterReading:
    box = _crop_box(frame, box_norm)
    if box.size == 0 or box.shape[1] < segments * 4:
        return CharacterReading(forte=None, confidence=0.0)
    mask = mask_fn(box)
    parts = np.array_split(mask, segments, axis=1)
    lit = sum(1 for part in parts
              if part.size and float(part.mean()) >= min_ratio)
    return CharacterReading(forte=lit / segments, confidence=0.7)


def _segment_bar(frame: np.ndarray, box_norm, ranges, segments: int,
                 min_ratio: float = 0.06) -> CharacterReading:
    return _segment_mask_bar(frame, box_norm, segments, min_ratio,
                             lambda box: _color_mask(box, ranges))


def _ratio_bar(frame: np.ndarray, box_norm, ranges) -> CharacterReading:
    box = _crop_box(frame, box_norm)
    if box.size == 0:
        return CharacterReading(forte=None, confidence=0.0)
    mask = _color_mask(box, ranges)
    return CharacterReading(forte=float(mask.mean()), confidence=0.7)


# 长离：4 段蓝紫色音符竖条。
# 实测校准（ok-ww 真实长离测试帧 33_forte_3.png，1600x900，满条状态）：
#   条体归一化范围 x 0.400~0.596, y 0.890~0.950；
#   满条 4 段颜色占比约 [0.30, 0.37, 0.34, 0.26]，候选阈值 0.08
#   （比原 ok-ww 的红色范围更贴合当前画面里的蓝紫竖条；空条段为 0）
CHANGLI_FORTE_BOX = (0.400, 0.890, 0.596, 0.950)
CHANGLI_SEGMENTS = 4
CHANGLI_SEGMENT_MIN_RATIO = 0.08


def _changli_mask(box: np.ndarray) -> np.ndarray:
    b = box[..., 0].astype(np.int16)
    g = box[..., 1].astype(np.int16)
    r = box[..., 2].astype(np.int16)
    return (b >= 150) & (b >= r + 20) & ((b - g) >= 15) & (r >= 60) & (g >= 60)


def detect_changli(frame: np.ndarray, layout: Layout) -> CharacterReading:
    return _segment_mask_bar(frame, CHANGLI_FORTE_BOX, CHANGLI_SEGMENTS,
                             CHANGLI_SEGMENT_MIN_RATIO, _changli_mask)


# 夏空：3 段青绿色回路，坐标来自 ok-ww 3840x2160 框。
# 实测当前版本（1080p 真实帧校准）：
#   2/3 半满帧每段占比 [0.186, 0.185, 0.000]；满条 [0.803, 0.713, 0.831]；空条 ~[0.002,0,0]
#   注意满条时颜色会变亮/偏青（含 r<70 的像素），不能只用 ok-ww 原来的 r70-100 窄范围
CIACCONA_FORTE_BOX = (1612 / 3840, 1987 / 2160, 2188 / 3840, 2008 / 2160)
CIACCONA_SEGMENTS = 3
CIACCONA_SEGMENT_MIN_RATIO = 0.08


def _ciaccona_mask(box: np.ndarray) -> np.ndarray:
    b = box[..., 0].astype(np.int16)
    g = box[..., 1].astype(np.int16)
    r = box[..., 2].astype(np.int16)
    return (g >= 150) & (g >= r + 40) & (b >= r) & (b >= 80)


def detect_ciaccona(frame: np.ndarray, layout: Layout) -> CharacterReading:
    return _segment_mask_bar(frame, CIACCONA_FORTE_BOX, CIACCONA_SEGMENTS,
                             CIACCONA_SEGMENT_MIN_RATIO, _ciaccona_mask)


# 椿：底部细长紫色回路条（普通/含苞两种颜色；按颜色占比读数）
CAMELLYA_FORTE_BOX = (1630 / 3840, 1996 / 2160, 2176 / 3840, 2012 / 2160)
CAMELLYA_FORTE_COLORS = (
    ((193, 255), (46, 93), (127, 163)),
    ((220, 255), (161, 213), (167, 225)),
)


def detect_camellya(frame: np.ndarray, layout: Layout) -> CharacterReading:
    return _ratio_bar(frame, CAMELLYA_FORTE_BOX, CAMELLYA_FORTE_COLORS)


DETECTORS = {
    "carlotta": detect_carlotta,
    "changli": detect_changli,
    "ciaccona": detect_ciaccona,
    "camellya": detect_camellya,
}


def has_detector(char_id: str | None) -> bool:
    return bool(char_id) and char_id in DETECTORS


def read_character_state(frame: np.ndarray, layout: Layout,
                         char_id: str | None) -> CharacterReading:
    detector = DETECTORS.get(char_id or "")
    if detector is None:
        return CharacterReading()
    try:
        return detector(frame, layout)
    except Exception:
        return CharacterReading()
