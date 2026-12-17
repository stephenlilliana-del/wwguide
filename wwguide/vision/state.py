"""从一帧画面里读出 HUD 状态。

输出 GameState；每个量都带置信度，读取不可靠时宁可标 unknown，
让上层（教练引擎）改成"这一步不判定、直接显示下一步"而不是误判。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import lru_cache

import cv2
import numpy as np

from wwguide.vision.layout import (CON_RING_INNER_RATIO, CON_RING_OUTER_RATIO,
                                   Layout, Rect)

# 技能图标"可用"时的高亮白色像素阈值（近白）
READY_WHITE_LO = 235
READY_WHITE_HI = 255
# 技能图标"冷却中"被压暗，CD 数字是半透明白，亮度明显更低
DIM_TEXT_LO = 110
DIM_TEXT_HI = 175

# 技能图标判定（实测：可用时白色字形铺满图标，冷却时整块变灰 + 中间亮白数字）
OUTER_BAND = 0.28            # 图标上下各取这么高的一段看"外圈还有没有白色字形"
READY_OUTER_WHITE = 0.02     # 外圈白色占比 ≥ 这个值 → 可用
COOLDOWN_CENTER_WHITE = 0.05  # 外圈没白色、中间有亮白 → 冷却中

# 协奏环按元素取色相（OpenCV H: 0-179）
ELEMENT_HUES = {
    "spectro": 28,    # 黄
    "electric": 135,  # 紫
    "fire": 5,        # 红
    "ice": 100,       # 蓝
    "wind": 75,       # 绿
    "havoc": 165,     # 洋红
}
CON_HUE_TOLERANCE = 14
CON_MIN_SATURATION = 90
CON_MIN_VALUE = 90
CON_ANGLE_BINS = 72
CON_MIN_PIXELS_PER_BIN = 2

# 元素图标识别（头像旁的小图标 / 协奏环中心的图标）：按元素色相投票
ICON_MIN_SATURATION = 80
ICON_MIN_VALUE = 100
ICON_MIN_BRIGHT = 25        # 至少这么多高饱和亮像素才认得出图标
ICON_HUE_TOLERANCE = 12
ICON_MIN_FRACTION = 0.4     # 落在某个元素色相里的比例低于它就认不出
ICON_DARK_VALUE = 70        # 图标画在深色圆底上；V 低于它算"暗"

# 在场高亮圈检测
RING_SECTORS = 36          # 把圆周分成多少扇区
RING_DELTA = 12.0          # 环带比两侧参考带亮多少才算"有环"（V 的绝对差）
CURRENT_MIN_SCORE = 0.25   # 最高分低于这个值就不下结论
CURRENT_MIN_MARGIN = 0.2   # 第一名比第二名至少高这么多才下结论

# 数字键标签：白底（近白、低饱和）+ 中间有深色数字
LABEL_WHITE_V = 200
LABEL_WHITE_S = 60
LABEL_MIN_WHITE = 0.4    # 低于这个值：标签区是暗背景，没有标签
LABEL_MAX_WHITE = 0.95   # 高于这个值：整块纯白 = 亮场景背景，不是标签

# HUD 存在性：技能图标要有边缘，且至少两个键标签是白底小块
# 实测（1080p）：HUD 在时技能图标边缘密度 0.09~0.17、键标签白占比 0.19~0.32；
# HUD 不在（解放动画/弹窗/菜单/地图）时分别是 0.00~0.03 和 0.00~0.02。
# 键标签是主要判据，边缘密度只用来挡"技能栏整块空白"（阈值放低，纯色图标也能过）
HUD_SKILL_MIN_EDGE = 0.02
HUD_LABEL_MIN_WHITE = 0.12
HUD_LABEL_MAX_WHITE = 0.95
HUD_LABEL_MIN_COUNT = 2

SKILL_KEYS = ("resonance", "echo", "liberation")


@dataclass
class SkillState:
    """一个技能图标的状态。"""

    ready: bool = False        # 高亮且不在冷却
    on_cooldown: bool = False  # 看到冷却数字
    bright: float = 0.0        # 近白像素占比
    confidence: float = 0.0    # 0~1，越低越可能是误读


@dataclass
class GameState:
    """一帧画面里能读到的全部状态。"""

    frame_time: float = 0.0
    hud_visible: bool = True          # 队伍头像栏是否可见（解放动画时消失）
    # 队伍头像/数字键仍在，但右下角标准技能栏被隐藏或被角色专属界面替换。
    party_visible: bool = False
    current_index: int = -1           # 当前在场角色，0/1/2；未知为 -1
    concerto: float = 0.0             # 当前角色协奏值 0~1
    concerto_confidence: float = 0.0
    skills: dict[str, SkillState] = field(default_factory=dict)
    team_confidence: list[float] = field(default_factory=list)
    # 角色专属读数（如 Carlotta 回路条）：由 vision/character.py 填充
    forte: float | None = None
    forte_confidence: float = 0.0

    def skill_ready(self, name: str) -> bool:
        state = self.skills.get(name)
        return bool(state and state.ready and state.confidence >= 0.5)

    def skill_on_cooldown(self, name: str) -> bool:
        state = self.skills.get(name)
        return bool(state and state.on_cooldown)

    @property
    def is_reliable(self) -> bool:
        """整体是否值得信任。"""
        return self.hud_visible and self.current_index >= 0

    @property
    def control_visible(self) -> bool:
        """标准技能栏或带已知角色的头像栏是否仍可用于界面判定。"""
        return self.hud_visible or (
            self.party_visible and self.current_index >= 0)

    @property
    def input_visible(self) -> bool:
        """能否可靠确认前台角色，并据此发送切人或角色专属输入。"""
        return self.current_index >= 0 and (
            self.hud_visible or self.party_visible)


def _crop(frame: np.ndarray, rect: Rect) -> np.ndarray:
    rows, cols = rect.as_slice()
    return frame[rows, cols]


def _white_ratio(patch: np.ndarray, lo: int = READY_WHITE_LO) -> float:
    """近白像素占比。"""
    if patch.size == 0:
        return 0.0
    gray = cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY) if patch.ndim == 3 else patch
    return float(np.count_nonzero(gray >= lo)) / float(gray.size)


def _dim_text_ratio(patch: np.ndarray) -> float:
    """冷却数字（半透明灰白）像素占比。"""
    if patch.size == 0:
        return 0.0
    gray = cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY) if patch.ndim == 3 else patch
    mask = (gray >= DIM_TEXT_LO) & (gray <= DIM_TEXT_HI)
    return float(np.count_nonzero(mask)) / float(gray.size)


def _has_edge_structure(patch: np.ndarray) -> float:
    """图标是否有清晰边缘结构；纯色/糊成一片时返回低值。"""
    if patch.size == 0:
        return 0.0
    gray = cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY) if patch.ndim == 3 else patch
    edges = cv2.Canny(gray, 60, 160)
    return float(np.count_nonzero(edges)) / float(gray.size)


def _gray_patch(patch: np.ndarray) -> np.ndarray:
    return cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY) if patch.ndim == 3 else patch


def _skill_gray_and_edge(patch: np.ndarray) -> tuple[np.ndarray, float]:
    if patch.size == 0:
        return patch, 0.0
    gray = _gray_patch(patch)
    edges = cv2.Canny(gray, 60, 160)
    return gray, float(np.count_nonzero(edges)) / float(gray.size)


def _read_skill_with_edge(patch: np.ndarray,
                          edge: float | None = None,
                          gray: np.ndarray | None = None) -> SkillState:
    """读一个技能图标。

    实测（1080p 维里奈）：可用时图标主体是白色字形；进冷却后整块图标变灰，
    中间叠一个**亮白色**的冷却数字（"10.0"）。所以不能按"暗灰数字"判冷却，
    要看"外圈还有没有白色字形"和"中间有没有亮白数字"：

    - 外圈（上下各 28%）还有白色字形 → 可用；
    - 外圈没有白色、中间有一块亮白 → 冷却中；
    - 两者都没有 → 不可用但也没在冷却（例如共鸣能量不够）。
    """
    if patch.size == 0:
        return SkillState(confidence=0.0)
    if gray is None:
        gray = _gray_patch(patch)
    height, width = gray.shape[:2]
    bright = _white_ratio(gray)
    dim = _dim_text_ratio(gray)
    if edge is None:
        edge = _has_edge_structure(gray)

    top = int(height * OUTER_BAND)
    outer = np.concatenate([gray[:top].ravel(), gray[height - top:].ravel()])
    outer_white = _white_ratio(outer)
    center = gray[int(height * 0.34):int(height * 0.66),
                  int(width * 0.15):int(width * 0.85)]
    center_white = _white_ratio(center)

    ready = outer_white >= READY_OUTER_WHITE
    on_cooldown = (not ready) and center_white >= COOLDOWN_CENTER_WHITE

    clarity = min(1.0, edge / 0.06)
    if bright < 0.01 and dim < 0.01:
        # 什么都没有：可能是 HUD 消失了
        confidence = 0.1
    else:
        confidence = 0.6 + 0.4 * clarity
    return SkillState(ready=ready, on_cooldown=on_cooldown,
                      bright=bright, confidence=confidence)


def read_skill(patch: np.ndarray) -> SkillState:
    """读一个技能图标；保留独立调用接口，内部可复用 HUD 的边缘测量。"""
    return _read_skill_with_edge(patch)


def measure_concerto(patch: np.ndarray, element: str | None = None) -> tuple[float, float]:
    """量协奏环覆盖比例。

    返回 (比例 0~1, 置信度 0~1)。必须给 element：环是按在场角色的元素色相量的，
    不知道元素就返回 (0, 0)——**不要按画面里占比最大的色相去猜**，实测背景
    （红草地、蓝色地砖）会把半环读成 0.97。
    """
    if patch.size == 0 or element not in ELEMENT_HUES:
        return 0.0, 0.0
    height, width = patch.shape[:2]
    if height < 8 or width < 8:
        return 0.0, 0.0
    hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
    band, bin_index = _concerto_geometry(height, width)
    saturated = (hsv[..., 1] >= CON_MIN_SATURATION) & (hsv[..., 2] >= CON_MIN_VALUE)

    best_value, best_conf = 0.0, 0.0
    for hue in [ELEMENT_HUES[element]]:
        hue_diff = np.abs(hsv[..., 0].astype(np.int16) - hue)
        hue_diff = np.minimum(hue_diff, 180 - hue_diff)
        mask = band & saturated & (hue_diff <= CON_HUE_TOLERANCE)
        counts = np.bincount(bin_index[mask], minlength=CON_ANGLE_BINS)
        covered = counts >= CON_MIN_PIXELS_PER_BIN
        if not covered.any():
            continue
        if covered.all():
            value, conf = 1.0, 1.0
        else:
            bridged = covered.copy()
            for i in range(CON_ANGLE_BINS):
                if (not covered[i] and covered[i - 1]
                        and covered[(i + 1) % CON_ANGLE_BINS]):
                    bridged[i] = True
            value = 1.0 if bridged.all() else min(
                float(bridged.sum()) / CON_ANGLE_BINS, 0.99)
            conf = min(1.0, float(counts[covered].mean()) / 6.0)
        if value > best_value:
            best_value, best_conf = value, conf
    return best_value, best_conf


@lru_cache(maxsize=16)
def _concerto_geometry(height: int, width: int) -> tuple[np.ndarray, np.ndarray]:
    """协奏环的像素掩码与角度分箱只取决于 ROI 尺寸。"""
    center_y, center_x = (height - 1) / 2, (width - 1) / 2
    yy, xx = np.mgrid[0:height, 0:width]
    distance = np.hypot(yy - center_y, xx - center_x)
    band = ((distance >= height * CON_RING_INNER_RATIO)
            & (distance <= height * CON_RING_OUTER_RATIO + 1))
    angles = (np.degrees(np.arctan2(xx - center_x, center_y - yy)) + 360) % 360
    bin_size = 360 / CON_ANGLE_BINS
    bin_index = (angles / bin_size).astype(np.int16) % CON_ANGLE_BINS
    return band, bin_index


def classify_element(patch: np.ndarray) -> str | None:
    """按色相判断一小块图标是哪个元素；认不出返回 None。

    实测（1080p）：衍射 ≈25、气动 ≈77、冷凝 ≈106、导电 ≈135、湮灭 ≈165，
    和协奏环用的 ELEMENT_HUES 是一致的。
    """
    if patch.size == 0:
        return None
    hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
    bright = (hsv[..., 1] >= ICON_MIN_SATURATION) & (hsv[..., 2] >= ICON_MIN_VALUE)
    total = int(np.count_nonzero(bright))
    if total < ICON_MIN_BRIGHT:
        return None
    hue = hsv[..., 0][bright].astype(np.int16)
    best_name: str | None = None
    best_count = 0
    for name, center in ELEMENT_HUES.items():
        diff = np.abs(hue - center)
        diff = np.minimum(diff, 180 - diff)
        count = int(np.count_nonzero(diff <= ICON_HUE_TOLERANCE))
        if count > best_count:
            best_name, best_count = name, count
    if best_name is None or best_count / total < ICON_MIN_FRACTION:
        return None
    return best_name


def icon_dark_ratio(patch: np.ndarray) -> float:
    """图标区的暗像素占比。

    真图标画在深色圆底上（漂泊者四形态实测 0.69~0.88）；阵亡角色的头像旁没有图标、
    只有场景背景（0.00~0.26）。要靠元素图标定形态时用它挡掉"把背景当图标"。
    """
    if patch.size == 0:
        return 0.0
    hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
    return float(np.count_nonzero(hsv[..., 2] < ICON_DARK_VALUE)) / float(hsv[..., 2].size)


def read_slot_elements(frame: np.ndarray, layout: Layout, current_index: int,
                       min_dark: float = 0.0) -> list[str | None]:
    """三个头像位各自的元素；认不出的位是 None。

    不在场的角色看头像右侧的元素图标；在场的那一个头像旁没有图标（只有高亮圈），
    看左下角协奏环中心的图标。谁在场都判不出来时全部返回 None——宁可不改判，
    也不要拿在场头像旁的高亮圈当图标（实测会把各种元素都读成冷凝/热熔）。

    min_dark：头像旁图标区的暗像素占比下限。阵亡角色的头像旁没有图标（只有场景），
    不设下限的话会把背景色读成元素；靠图标定形态时传 0.5 挡掉这种情况。
    """
    if current_index < 0:
        return [None] * len(layout.char_boxes)
    ring = classify_element(_crop(frame, layout.con_ring_center))
    out: list[str | None] = []
    for index, rect in enumerate(layout.element_icon_boxes):
        if index == current_index:
            out.append(ring)
            continue
        patch = _crop(frame, rect)
        out.append(None if icon_dark_ratio(patch) < min_dark
                   else classify_element(patch))
    return out


def _hud_visible_with_skill_edges(
    frame: np.ndarray, layout: Layout,
) -> tuple[bool, dict[str, tuple[np.ndarray, float]]]:
    """队伍头像栏 + 技能栏是否在画面上（解放/入场动画时整块 HUD 会消失）。

    只看"头像框区域有没有边缘结构"会被动画特效骗过：实测解放动画里那块区域
    边缘密度 0.27，和真 HUD 的 0.29 几乎一样。技能图标下方的 E/Q/R 键标签是
    固定位置的白底小块，HUD 不在时整块没有，所以加上技能图标边缘和键标签一起判。
    """
    char_boxes = layout.char_boxes
    if not any(_has_edge_structure(_crop(frame, rect)) > 0.02
               for rect in char_boxes):
        return False, {}
    skill_boxes = layout.skill_boxes
    skill_readings = {
        name: _skill_gray_and_edge(_crop(frame, rect))
        for name, rect in skill_boxes.items()
    }
    if min(edge for _gray, edge in skill_readings.values()) < HUD_SKILL_MIN_EDGE:
        return False, {}
    hits = 0
    for rect in layout.skill_key_labels:
        value = _white_ratio(_crop(frame, rect))
        if HUD_LABEL_MIN_WHITE <= value <= HUD_LABEL_MAX_WHITE:
            hits += 1
    return hits >= HUD_LABEL_MIN_COUNT, skill_readings


def _hud_visible(frame: np.ndarray, layout: Layout) -> bool:
    return _hud_visible_with_skill_edges(frame, layout)[0]


def _party_visible_with_current(
    frame: np.ndarray, layout: Layout,
) -> tuple[bool, int, list[float]]:
    """识别“队伍 HUD 还在、但标准技能栏未必还在”的角色专属界面。"""
    if not any(_has_edge_structure(_crop(frame, rect)) > 0.02
               for rect in layout.char_boxes):
        return False, -1, []
    current, confidence = _current_index(frame, layout)
    return current >= 0, current, confidence


def _ring_cover(frame: np.ndarray, layout: Layout, rect: Rect) -> float:
    """头像框外侧高亮圈的覆盖率（0~1）。

    高亮圈是画在头像框外侧的细圆环：把环带按角度分成若干扇区，
    环带比内外两侧的参考带明显更亮的扇区算"有环"。背景是场景画面，
    所以必须看"环带相对两侧的亮度差"，不能看绝对亮度。
    """
    cx, cy = layout.ring_center(rect)
    radius = layout.ring_radius
    half = layout.ring_half_width
    (in_lo, in_hi), (out_lo, out_hi) = layout.ring_bands

    x0 = int(max(0, cx - out_hi - 2))
    x1 = int(min(frame.shape[1], cx + out_hi + 3))
    y0 = int(max(0, cy - out_hi - 2))
    y1 = int(min(frame.shape[0], cy + out_hi + 3))
    if x1 - x0 < 8 or y1 - y0 < 8:
        return 0.0

    patch = frame[y0:y1, x0:x1]
    value = np.max(patch, axis=2).astype(np.int32, copy=False)
    indices, starts, counts, valid = _ring_geometry(
        y1 - y0, x1 - x0, cx - x0, cy - y0, radius, half,
        in_lo, in_hi, out_lo, out_hi)
    if indices.size == 0 or not valid.any():
        return 0.0
    sums = np.add.reduceat(value.ravel()[indices], starts)
    ring_counts = counts[:RING_SECTORS]
    bg_counts = counts[RING_SECTORS:]
    ring_means = sums[:RING_SECTORS] / np.maximum(ring_counts, 1)
    bg_means = sums[RING_SECTORS:] / np.maximum(bg_counts, 1)
    hit = int(np.count_nonzero((ring_means - bg_means > RING_DELTA) & valid))
    total = int(valid.sum())
    return hit / total if total else 0.0


@lru_cache(maxsize=32)
def _ring_geometry(
    height: int, width: int, center_x: float, center_y: float,
    radius: float, half: float, in_lo: float, in_hi: float,
    out_lo: float, out_hi: float,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """按扇区预计算扁平像素索引与归约起点，避免每帧重复算几何和逐扇区切片。"""
    yy, xx = np.mgrid[0:height, 0:width]
    distance = np.hypot(yy - center_y, xx - center_x)
    angle = (np.degrees(np.arctan2(xx - center_x, center_y - yy)) + 360) % 360
    ring = (distance >= radius - half) & (distance <= radius + half)
    background = (((distance >= out_lo) & (distance <= out_hi))
                  | ((distance >= in_lo) & (distance <= in_hi)))
    sector = (angle / (360 / RING_SECTORS)).astype(int) % RING_SECTORS
    ring_index = np.flatnonzero(ring)
    bg_index = np.flatnonzero(background)
    ring_sector = sector.ravel()[ring_index]
    bg_sector = sector.ravel()[bg_index]
    ring_order = np.argsort(ring_sector, kind="stable")
    bg_order = np.argsort(bg_sector, kind="stable")
    ring_index = ring_index[ring_order]
    bg_index = bg_index[bg_order]
    ring_sector = ring_sector[ring_order]
    bg_sector = bg_sector[bg_order]
    ring_counts = np.bincount(ring_sector, minlength=RING_SECTORS)
    bg_counts = np.bincount(bg_sector, minlength=RING_SECTORS)
    counts = np.concatenate((ring_counts, bg_counts))
    valid = (ring_counts > 0) & (bg_counts > 0)

    indices = np.concatenate((ring_index, bg_index))
    starts = np.empty(RING_SECTORS * 2, dtype=np.int64)
    ring_pos = bg_pos = length = 0
    for index in range(RING_SECTORS):
        starts[index] = length
        count = int(ring_counts[index])
        ring_pos += count
        length += count
    for index in range(RING_SECTORS):
        starts[RING_SECTORS + index] = length
        count = int(bg_counts[index])
        bg_pos += count
        length += count
    if length:
        starts = np.minimum(starts, length - 1)
    return indices, starts, counts, valid


def _key_label_white(frame: np.ndarray, rect: Rect) -> float:
    """数字键标签（白底数字块）的近白像素占比；不是标签时返回 0。

    不在场的角色头像左上角有这块标签，在场的那一个没有。
    实测踩过的坑：亮场景（白色地砖、天空）会让标签区整块纯白，
    那不是标签——真标签中间有深色数字，白占比只会落在 0.4~0.95。
    """
    patch = _crop(frame, rect)
    if patch.size == 0:
        return 0.0
    hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
    white = float(((hsv[..., 2] >= LABEL_WHITE_V) & (hsv[..., 1] <= LABEL_WHITE_S)).mean())
    if white > LABEL_MAX_WHITE or white < LABEL_MIN_WHITE:
        return 0.0
    return white


def _current_index(frame: np.ndarray, layout: Layout) -> tuple[int, list[float]]:
    """判断当前在场角色。

    在场的头像框外侧有一圈高亮圆环，且左上角没有数字键标签；
    不在场的有标签、没有环。两个信号一起用（环覆盖率 − 标签白占比），
    得分最高且明显领先第二名的才算在场，否则返回 -1（宁可不知道）。
    """
    scores: list[float] = []
    for rect, label in zip(layout.char_boxes, layout.key_label_boxes):
        cover = _ring_cover(frame, layout, rect)
        label_white = _key_label_white(frame, label)
        scores.append(cover - label_white)

    if not scores:
        return -1, []
    ordered = sorted(scores, reverse=True)
    margin = ordered[0] - (ordered[1] if len(ordered) > 1 else 0.0)
    if ordered[0] < CURRENT_MIN_SCORE or margin < CURRENT_MIN_MARGIN:
        return -1, [float(np.clip(s, 0.0, 1.0)) for s in scores]
    best = int(np.argmax(scores))
    return best, [float(np.clip(s, 0.0, 1.0)) for s in scores]


def read_frame(frame: np.ndarray, layout: Layout, frame_time: float = 0.0,
               element: str | None = None,
               elements: list[str] | None = None) -> GameState:
    """读一帧，返回 GameState。

    elements：三个头像位各自的元素（按队伍顺序）。协奏环按当前在场角色的元素取色；
    不给 elements 时改用**协奏环中心的图标**认元素（认不出就不读，返回 0）——
    不能按画面里占比最大的色相猜，背景（地板、天空）会把它带偏。
    """
    state = GameState(frame_time=frame_time)
    if frame is None or frame.size == 0:
        state.hud_visible = False
        return state

    state.hud_visible, skill_readings = _hud_visible_with_skill_edges(
        frame, layout)
    state.party_visible = state.hud_visible
    if not state.hud_visible:
        for name in SKILL_KEYS:
            state.skills[name] = SkillState(confidence=0.0)
        state.party_visible, state.current_index, state.team_confidence = (
            _party_visible_with_current(frame, layout))
        if state.party_visible:
            if (element is None and elements
                    and 0 <= state.current_index < len(elements)):
                element = elements[state.current_index]
            if element is None:
                element = classify_element(
                    _crop(frame, layout.con_ring_center))
            con_patch = _crop(frame, layout.con_ring)
            state.concerto, state.concerto_confidence = measure_concerto(
                con_patch, element)
        return state

    for name, rect in layout.skill_boxes.items():
        reading = skill_readings.get(name)
        if reading is None:
            state.skills[name] = _read_skill_with_edge(_crop(frame, rect))
        else:
            gray, edge = reading
            state.skills[name] = _read_skill_with_edge(
                _crop(frame, rect), edge=edge, gray=gray)

    state.current_index, state.team_confidence = _current_index(frame, layout)

    if element is None and elements and 0 <= state.current_index < len(elements):
        element = elements[state.current_index]
    if element is None:
        element = classify_element(_crop(frame, layout.con_ring_center))
    con_patch = _crop(frame, layout.con_ring)
    state.concerto, state.concerto_confidence = measure_concerto(con_patch, element)
    return state
