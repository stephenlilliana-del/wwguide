"""HUD 布局坐标。

所有坐标以 3840x2160（4K 16:9）为基准；实际使用时按"以高度为基准的
等比缩放 + 水平居中"换算，超宽屏也适用（HUD 相对高度定位，水平居中）。
"""

from __future__ import annotations

from dataclasses import dataclass

REF_W = 3840
REF_H = 2160

# 队伍头像框（右侧竖排三个）
BOX_CHAR_1 = (3515, 418, 129, 157)
BOX_CHAR_2 = (3515, 686, 126, 151)
BOX_CHAR_3 = (3516, 954, 133, 149)

# 技能栏（右下角）
BOX_RESONANCE = (3185, 1877, 135, 113)
BOX_ECHO = (3371, 1877, 135, 117)
BOX_LIBERATION = (3572, 1877, 126, 113)

# 协奏能量环（当前角色）
BOX_CON_RING = (1431, 1942, 126, 126)

# 在场高亮圈：画在头像框**外侧**的细圆环（1080p 实测：环心 = 框中心偏右 6px、
# 半径 42px、环宽约 3px）。判断"谁在场"要看这个圈，不能看框内亮度。
RING_CENTER_OFFSET = (12, 0)        # 相对头像框中心（4K 基准）
RING_RADIUS = 84
RING_HALF_WIDTH = 6
RING_INNER_BAND = (60, 72)          # 环内侧参考带（比环暗 = 背景）
RING_OUTER_BAND = (94, 112)         # 环外侧参考带

# 数字键标签（1/2/3）：不在场的角色头像左上角有白底数字块，在场的那一个没有
KEY_LABEL_OFFSET = (-48, 6)         # 相对头像框左上角（4K 基准）
KEY_LABEL_SIZE = (44, 42)

# 技能键标签（E/Q/R）：技能图标正下方的白底小块。HUD 不在时整块没有，
# 用它判断"技能栏在不在"比只看图标边缘稳（解放动画的特效会骗过边缘检测）
SKILL_KEY_LABEL_SIZE = (56, 44)     # 4K 基准
SKILL_KEY_LABEL_OFFSET_Y = 4        # 图标底边往下多少（4K 基准）

# 头像右侧的元素图标：只在**不在场**的角色头像旁出现（在场时那里只有高亮圈）。
# 1080p 实测：图标中心 = 头像框左上角 +(71, 57)，图标约 24x24。
# 注意偏移是相对**左**边缘：三个头像框量出来的宽度不一样（63/63/66），
# 但图标相对左上角的距离是一样的。
ELEMENT_ICON_OFFSET = (142, 114)    # 相对头像框左上角（4K 基准）
ELEMENT_ICON_SIZE = 48              # 4K 基准

# 协奏环内外半径占框高的比例（取自实测）
CON_RING_INNER_RATIO = 0.35119
CON_RING_OUTER_RATIO = 0.47
# 协奏环中心的元素图标区：取环框中间 40%（在场角色的元素看这里）
CON_RING_CENTER_INSET = 0.3


@dataclass(frozen=True)
class Rect:
    """实际像素矩形。"""

    x: int
    y: int
    w: int
    h: int

    def as_slice(self) -> tuple[slice, slice]:
        return slice(self.y, self.y + self.h), slice(self.x, self.x + self.w)

    def clamp(self, width: int, height: int) -> "Rect":
        x0 = max(0, min(self.x, width))
        y0 = max(0, min(self.y, height))
        x1 = max(0, min(self.x + self.w, width))
        y1 = max(0, min(self.y + self.h, height))
        return Rect(x0, y0, x1 - x0, y1 - y0)


class Layout:
    """把 4K 基准坐标换算到实际帧尺寸。"""

    def __init__(self, frame_w: int, frame_h: int):
        if frame_w <= 0 or frame_h <= 0:
            raise ValueError("帧尺寸必须为正")
        self.frame_w = frame_w
        self.frame_h = frame_h
        self.scale = frame_h / REF_H
        # HUD 相对高度定位；比 16:9 更宽时两侧多出的空间不参与 HUD
        self.hud_w = min(frame_w, frame_h * REF_W / REF_H)
        self.hud_x0 = (frame_w - self.hud_w) / 2
        self._char_boxes = tuple(
            self.rect(b) for b in (BOX_CHAR_1, BOX_CHAR_2, BOX_CHAR_3)
        )
        self._skill_boxes = {
            "resonance": self.rect(BOX_RESONANCE),
            "echo": self.rect(BOX_ECHO),
            "liberation": self.rect(BOX_LIBERATION),
        }
        self._con_ring = self.rect(BOX_CON_RING)
        inset = int(round(self._con_ring.w * CON_RING_CENTER_INSET))
        self._con_ring_center = Rect(
            self._con_ring.x + inset,
            self._con_ring.y + inset,
            self._con_ring.w - 2 * inset,
            self._con_ring.h - 2 * inset,
        ).clamp(self.frame_w, self.frame_h)
        icon_size = max(1, int(round(ELEMENT_ICON_SIZE * self.scale)))
        self._element_icon_boxes = tuple(
            Rect(
                box.x + int(round(ELEMENT_ICON_OFFSET[0] * self.scale)) - icon_size // 2,
                box.y + int(round(ELEMENT_ICON_OFFSET[1] * self.scale)) - icon_size // 2,
                icon_size,
                icon_size,
            ).clamp(self.frame_w, self.frame_h)
            for box in self._char_boxes
        )
        label_w = max(1, int(round(KEY_LABEL_SIZE[0] * self.scale)))
        label_h = max(1, int(round(KEY_LABEL_SIZE[1] * self.scale)))
        self._key_label_boxes = tuple(
            Rect(
                int(round(box.x + KEY_LABEL_OFFSET[0] * self.scale)),
                int(round(box.y + KEY_LABEL_OFFSET[1] * self.scale)),
                label_w,
                label_h,
            ).clamp(self.frame_w, self.frame_h)
            for box in self._char_boxes
        )
        skill_label_w = max(1, int(round(SKILL_KEY_LABEL_SIZE[0] * self.scale)))
        skill_label_h = max(1, int(round(SKILL_KEY_LABEL_SIZE[1] * self.scale)))
        skill_label_y = int(round(SKILL_KEY_LABEL_OFFSET_Y * self.scale))
        self._skill_key_labels = tuple(
            Rect(
                box.x + box.w // 2 - skill_label_w // 2,
                box.y + box.h + skill_label_y,
                skill_label_w,
                skill_label_h,
            ).clamp(self.frame_w, self.frame_h)
            for box in self._skill_boxes.values()
        )
        self._ring_radius = RING_RADIUS * self.scale
        self._ring_half_width = max(1.0, RING_HALF_WIDTH * self.scale)
        self._ring_bands = (
            (RING_INNER_BAND[0] * self.scale, RING_INNER_BAND[1] * self.scale),
            (RING_OUTER_BAND[0] * self.scale, RING_OUTER_BAND[1] * self.scale),
        )

    @property
    def is_narrow(self) -> bool:
        """画面比 16:9 窄（留 1% 容差）。

        这种画面右侧的 HUD 坐标会被裁出画面，识别结果不可信——
        调用方应该提示用户改用 16:9 的画面，而不是继续读。
        """
        return self.frame_w / self.frame_h < REF_W / REF_H * 0.99

    def rect(self, box: tuple[int, int, int, int]) -> Rect:
        """把 4K 基准的 (x, y, w, h) 换算成实际像素矩形。"""
        x, y, w, h = box
        return Rect(
            x=int(round(self.hud_x0 + (x - REF_W / 2) * self.scale + self.hud_w / 2)),
            y=int(round(y * self.scale)),
            w=max(1, int(round(w * self.scale))),
            h=max(1, int(round(h * self.scale))),
        ).clamp(self.frame_w, self.frame_h)

    @property
    def char_boxes(self) -> list[Rect]:
        return list(self._char_boxes)

    @property
    def skill_boxes(self) -> dict[str, Rect]:
        return dict(self._skill_boxes)

    @property
    def con_ring(self) -> Rect:
        return self._con_ring

    @property
    def con_ring_center(self) -> Rect:
        """协奏环中心的元素图标区（当前在场角色的元素）。"""
        return self._con_ring_center

    @property
    def element_icon_boxes(self) -> list[Rect]:
        """三个头像右侧的元素图标区（不在场才有图标）。"""
        return list(self._element_icon_boxes)

    @property
    def key_label_boxes(self) -> list[Rect]:
        """三个头像左上角的数字键标签区（不在场才有白底数字块）。"""
        return list(self._key_label_boxes)

    @property
    def skill_key_labels(self) -> list[Rect]:
        """三个技能图标正下方的键标签区（E/Q/R 白底小块）。"""
        return list(self._skill_key_labels)

    def ring_center(self, box: Rect) -> tuple[float, float]:
        """高亮圈圆心（实际像素）。"""
        return (box.x + box.w / 2 + RING_CENTER_OFFSET[0] * self.scale,
                box.y + box.h / 2 + RING_CENTER_OFFSET[1] * self.scale)

    @property
    def ring_radius(self) -> float:
        return self._ring_radius

    @property
    def ring_half_width(self) -> float:
        return self._ring_half_width

    @property
    def ring_bands(self) -> tuple[tuple[float, float], tuple[float, float]]:
        """(环内侧参考带, 环外侧参考带)，实际像素半径。"""
        return self._ring_bands
