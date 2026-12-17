import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from wwguide.vision.layout import (BOX_CHAR_1, BOX_ECHO, BOX_LIBERATION,
                                   BOX_RESONANCE, Layout, Rect)
from wwguide.vision import state as state_module
from wwguide.vision.state import (_ring_cover, measure_concerto, read_frame,
                                  read_skill)


def test_layout_4k_identity():
    layout = Layout(3840, 2160)
    rect = layout.rect(BOX_CHAR_1)
    assert (rect.x, rect.y, rect.w, rect.h) == BOX_CHAR_1


def test_layout_1080p_scales():
    layout = Layout(1920, 1080)
    rect = layout.rect(BOX_CHAR_1)
    assert abs(rect.w - BOX_CHAR_1[2] / 2) <= 1
    assert abs(rect.h - BOX_CHAR_1[3] / 2) <= 1


def test_layout_ultrawide_centers():
    layout = Layout(3440, 1440)
    # HUD 以高度为基准居中，两侧留黑
    rect = layout.rect(BOX_LIBERATION)
    assert rect.x + rect.w <= 3440
    assert rect.x > 1920  # 落在右侧 HUD 区内


def test_rect_clamp():
    rect = Rect(10, 10, 100, 100).clamp(50, 50)
    assert rect.w <= 50 and rect.h <= 50


def test_layout_rejects_bad_size():
    with pytest.raises(ValueError):
        Layout(0, 100)


def test_layout_narrow_detection():
    """比 16:9 窄的画面右侧 HUD 会被裁掉，必须能认出来（调用方据此提示）。"""
    assert not Layout(3840, 2160).is_narrow
    assert not Layout(1920, 1080).is_narrow
    assert not Layout(3440, 1440).is_narrow      # 超宽屏没问题
    assert not Layout(1919, 1080).is_narrow      # 1px 误差不算
    assert Layout(1920, 1200).is_narrow          # 16:10
    assert Layout(1024, 768).is_narrow


def test_layout_cached_geometry_is_stable_and_returns_copies():
    layout = Layout(3440, 1440)
    char_boxes = layout.char_boxes
    skill_boxes = layout.skill_boxes
    element_boxes = layout.element_icon_boxes
    key_labels = layout.key_label_boxes
    skill_labels = layout.skill_key_labels

    char_boxes.clear()
    skill_boxes.clear()
    element_boxes.append(Rect(0, 0, 0, 0))
    key_labels.clear()
    skill_labels.clear()

    assert layout.char_boxes == [layout.rect(b) for b in (
        (3515, 418, 129, 157),
        (3515, 686, 126, 151),
        (3516, 954, 133, 149),
    )]
    assert set(layout.skill_boxes) == {"resonance", "echo", "liberation"}
    assert len(layout.element_icon_boxes) == 3
    assert len(layout.key_label_boxes) == 3
    assert len(layout.skill_key_labels) == 3
    assert layout.con_ring is layout.con_ring
    assert layout.con_ring_center is layout.con_ring_center
    assert layout.ring_radius == layout.ring_radius
    assert layout.ring_half_width == layout.ring_half_width
    assert layout.ring_bands == layout.ring_bands


def test_pil_bbox_conversion():
    """PIL 回退：region 是 (left, top, width, height)，PIL 的 bbox 是右下角坐标。"""
    from wwguide.vision.capture import _pil_bbox

    assert _pil_bbox(None) is None
    assert _pil_bbox((100, 100, 800, 600)) == (100, 100, 900, 700)


def test_carlotta_forte_detector_on_real_frames():
    """Carlotta 回路条：满条帧读到 4 段，空条帧读到 0 段。"""
    from wwguide.vision.character import read_character_state
    from wwguide.vision.image_io import read_image

    frames = Path(__file__).resolve().parents[1] / "data" / "frames"
    full = read_image(frames / "ow_carlotta_on.png")
    if full is None:
        pytest.skip("没有真实帧")
    empty = read_image(frames / "fight_start_carlotta.png")
    full_reading = read_character_state(full, Layout(full.shape[1], full.shape[0]),
                                       "carlotta")
    empty_reading = read_character_state(empty, Layout(empty.shape[1], empty.shape[0]),
                                         "carlotta")
    assert full_reading.confidence >= 0.6
    assert full_reading.forte == 1.0
    assert empty_reading.forte == 0.0


def test_ciaccona_partial_and_full_thresholds():
    """夏空真实帧校准结果：2/3 半满读 0.667、满条读 1.0、空条读 0.0。"""
    import numpy as np
    from wwguide.vision.character import (CIACCONA_FORTE_BOX,
                                          read_character_state)

    h, w = 1080, 1920
    layout = Layout(w, h)
    x1, y1, x2, y2 = CIACCONA_FORTE_BOX
    left, right = int(x1 * w), int(x2 * w)
    top, bottom = int(y1 * h), int(y2 * h)
    width = right - left
    img = np.zeros((h, w, 3), np.uint8)
    # 前 2/3 段填实测青绿色（BGR），第 3 段保持空
    img[top:bottom, left:left + int(width * 2 / 3)] = (190, 247, 90)
    assert read_character_state(img, layout, "ciaccona").forte == 0.6666666666666666
    img[top:bottom, left:right] = (190, 247, 90)
    assert read_character_state(img, layout, "ciaccona").forte == 1.0
    img[:] = 0
    assert read_character_state(img, layout, "ciaccona").forte == 0.0


def test_character_bar_detectors_synthetic():
    """长离/夏空/椿的回路条检测器：按各自坐标和颜色能读出分段/占比。"""
    import numpy as np
    from wwguide.vision.character import (CIACCONA_FORTE_BOX,
                                          CHANGLI_FORTE_BOX,
                                          CAMELLYA_FORTE_BOX,
                                          read_character_state)

    h, w = 1080, 1920

    def frame_with(box_norm, bgr):
        img = np.zeros((h, w, 3), dtype=np.uint8)
        x1, y1, x2, y2 = box_norm
        img[int(y1 * h):int(y2 * h), int(x1 * w):int(x2 * w)] = bgr
        return img

    layout = Layout(w, h)
    # 长离蓝紫色竖条（实测满条颜色 RGB(100,110,230)）
    f = frame_with(CHANGLI_FORTE_BOX, (230, 110, 100))  # BGR
    assert read_character_state(f, layout, "changli").forte == 1.0
    assert read_character_state(np.zeros((h, w, 3), np.uint8),
                                layout, "changli").forte == 0.0
    # 夏空青绿条（实测满条颜色 RGB(90,247,190)）
    f = frame_with(CIACCONA_FORTE_BOX, (190, 247, 90))  # BGR
    assert read_character_state(f, layout, "ciaccona").forte == 1.0
    # 椿紫色条
    f = frame_with(CAMELLYA_FORTE_BOX, (145, 70, 220))  # RGB(220,70,145)
    reading = read_character_state(f, layout, "camellya")
    assert reading.forte is not None and reading.forte > 0.01
    assert read_character_state(np.zeros((h, w, 3), np.uint8),
                                layout, "camellya").forte == 0.0
    pytest.importorskip("mss")
    from wwguide.vision.capture import CaptureError, ScreenCapture

    with pytest.raises(CaptureError):
        ScreenCapture(monitor=99)


def test_read_skill_ready():
    """可用：白色字形铺到图标上下外圈。"""
    patch = np.zeros((60, 60, 3), dtype=np.uint8)
    patch[6:54, 18:42] = 255
    state = read_skill(patch)
    assert state.ready
    assert not state.on_cooldown


def test_read_skill_cooldown():
    """冷却：整块变灰，中间叠一个亮白冷却数字。"""
    patch = np.full((60, 60, 3), 140, dtype=np.uint8)
    patch[22:38, 12:48] = 255
    state = read_skill(patch)
    assert state.on_cooldown
    assert not state.ready


def test_read_skill_not_ready_not_cooldown():
    """能量不够：图标暗、没有白色字形也没有冷却数字。"""
    patch = np.full((60, 60, 3), 60, dtype=np.uint8)
    state = read_skill(patch)
    assert not state.ready
    assert not state.on_cooldown


def test_read_skill_empty_low_confidence():
    patch = np.zeros((60, 60, 3), dtype=np.uint8)
    state = read_skill(patch)
    assert state.confidence < 0.3


def test_measure_concerto_full_ring():
    size = 126
    patch = np.zeros((size, size, 3), dtype=np.uint8)
    yy, xx = np.mgrid[0:size, 0:size]
    center = (size - 1) / 2
    dist = np.hypot(yy - center, xx - center)
    ring = (dist >= size * 0.36) & (dist <= size * 0.46)
    # 热熔红：HSV H≈5
    hsv = np.zeros((size, size, 3), dtype=np.uint8)
    hsv[..., 0] = 5
    hsv[..., 1] = 200
    hsv[..., 2] = 220
    import cv2
    bgr = cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)
    patch[ring] = bgr[ring]
    value, conf = measure_concerto(patch, "fire")
    assert value >= 0.9
    assert conf > 0


def test_measure_concerto_empty():
    patch = np.zeros((126, 126, 3), dtype=np.uint8)
    value, conf = measure_concerto(patch, "fire")
    assert value == 0.0
    assert conf == 0.0


def test_measure_concerto_half():
    import cv2
    size = 126
    patch = np.zeros((size, size, 3), dtype=np.uint8)
    yy, xx = np.mgrid[0:size, 0:size]
    center = (size - 1) / 2
    dist = np.hypot(yy - center, xx - center)
    ring = (dist >= size * 0.36) & (dist <= size * 0.46)
    half = ring & (xx >= center)
    hsv = np.zeros((size, size, 3), dtype=np.uint8)
    hsv[..., 0] = 5
    hsv[..., 1] = 200
    hsv[..., 2] = 220
    bgr = cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)
    patch[half] = bgr[half]
    value, _ = measure_concerto(patch, "fire")
    assert 0.3 <= value <= 0.7


def test_read_frame_black_screen():
    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    layout = Layout(1920, 1080)
    state = read_frame(frame, layout)
    assert not state.hud_visible
    assert state.current_index == -1


def test_read_frame_none():
    state = read_frame(None, Layout(1920, 1080))
    assert not state.hud_visible


def test_ring_cover_tiny_rect_has_no_geometry():
    """极小尺寸或几何掩码为空时不能把空索引交给 reduceat。"""
    frame = np.zeros((16, 16, 3), dtype=np.uint8)
    layout = Layout(16, 16)
    assert _ring_cover(frame, layout, Rect(7, 7, 2, 2)) == 0.0


def test_ring_cover_matches_hsv_value_channel():
    """BGR 的 HSV V 等于三通道最大值；替换后覆盖率必须逐位一致。"""
    import cv2

    rng = np.random.default_rng(19)
    frame = rng.integers(0, 256, size=(1080, 1920, 3), dtype=np.uint8)
    layout = Layout(1920, 1080)
    rect = layout.char_boxes[0]
    hsv_value = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)[..., 2]
    assert np.array_equal(np.max(frame, axis=2), hsv_value)
    score = _ring_cover(frame, layout, rect)
    assert 0.0 <= score <= 1.0


def test_ring_cover_accumulates_bright_pixels_without_overflow():
    """全亮环带必须判为 100% 覆盖，不能因 uint8 累加溢出而误判。"""
    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    layout = Layout(1920, 1080)
    rect = layout.char_boxes[0]
    cx, cy = layout.ring_center(rect)
    radius = layout.ring_radius
    half = layout.ring_half_width
    yy, xx = np.mgrid[0:frame.shape[0], 0:frame.shape[1]]
    distance = np.hypot(yy - cy, xx - cx)
    ring = (distance >= radius - half) & (distance <= radius + half)
    frame[ring] = 255
    assert _ring_cover(frame, layout, rect) == 1.0


def _draw_ring(frame, layout, rect, bright=230):
    """按 layout 的环几何画一圈在场高亮圈。"""
    cx, cy = layout.ring_center(rect)
    radius = layout.ring_radius
    half = layout.ring_half_width
    yy, xx = np.mgrid[0:frame.shape[0], 0:frame.shape[1]]
    distance = np.hypot(yy - cy, xx - cx)
    ring = (distance >= radius - half) & (distance <= radius + half)
    frame[ring] = bright


def _draw_key_label(frame, rect):
    """画一个不在场角色才有的白底数字键标签。"""
    rows, cols = rect.as_slice()
    frame[rows, cols] = 255


def _draw_skill_labels(frame, layout):
    """画技能图标下方的 E/Q/R 白底键标签（中间有深色字母）。

    HUD 存在性判定要看这个：没有键标签就算"技能栏不在"。
    """
    for rect in layout.skill_key_labels:
        rows, cols = rect.as_slice()
        frame[rows, cols] = 240
        patch = frame[rows, cols]
        h, w = patch.shape[:2]
        patch[h // 4:3 * h // 4, w // 3:2 * w // 3] = 40


def _draw_skill_icons(frame, layout):
    """给三个技能图标画上高对比棋盘纹理，让 HUD 存在性判定认得出技能栏。

    真图标内部结构多（实测边缘密度 0.09~0.17）；纯色块只有边框有边缘，
    判定会认不出来。棋盘里有 255 的白格，read_skill 会读成"可用"。
    """
    for rect in layout.skill_boxes.values():
        rows, cols = rect.as_slice()
        patch = frame[rows, cols]
        checker = (np.indices(patch.shape[:2]).sum(axis=0) // 8) % 2
        patch[checker == 1] = 255
        patch[checker == 0] = 30


def test_read_frame_with_hud():
    """画一个带头像、技能栏的假 HUD，确认能读出状态。"""
    import cv2
    frame = np.zeros((2160, 3840, 3), dtype=np.uint8)
    layout = Layout(3840, 2160)
    # 头像：第 1 个在场（外侧有高亮圈、没有数字键标签），其余不在场（有标签）
    for i, rect in enumerate(layout.char_boxes):
        rows, cols = rect.as_slice()
        if i == 0:
            frame[rows, cols] = (40, 180, 240)
        else:
            frame[rows, cols] = (60, 60, 60)
        # 加棋盘纹理，让边缘检测看得出"这里有 UI"
        checker = (np.indices((rect.h, rect.w)).sum(axis=0) // 12) % 2
        patch = frame[rows, cols]
        patch[checker == 1] = patch[checker == 1] // 2
    _draw_ring(frame, layout, layout.char_boxes[0])
    for rect in layout.key_label_boxes[1:]:
        _draw_key_label(frame, rect)
    _draw_skill_icons(frame, layout)
    _draw_skill_labels(frame, layout)
    # 技能栏：共鸣可用（棋盘里有白格，外圈有白色字形）；
    # 声骸冷却（整块压暗、没有近白像素 + 中间叠一个亮白冷却数字）
    skills = layout.skill_boxes
    rows, cols = skills["echo"].as_slice()
    patch = frame[rows, cols]
    h, w = patch.shape[:2]
    checker = (np.indices((h, w)).sum(axis=0) // 8) % 2
    patch[checker == 1] = 220
    patch[checker == 0] = 40
    patch[int(h * 0.36):int(h * 0.64), int(w * 0.2):int(w * 0.8)] = 250
    state = read_frame(frame, layout)
    assert state.hud_visible
    assert state.current_index == 0
    assert state.skill_ready("resonance")
    assert state.skill_on_cooldown("echo")


def test_read_frame_reuses_skill_edge_measurements(monkeypatch):
    """HUD 判定量过的技能框边缘，read_skill 不能再做一遍 Canny。"""
    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    layout = Layout(1920, 1080)
    for rect in layout.char_boxes:
        rows, cols = rect.as_slice()
        checker = (np.indices((rect.h, rect.w)).sum(axis=0) // 8) % 2
        frame[rows, cols] = (checker * 180)[..., None]
    _draw_skill_icons(frame, layout)
    _draw_skill_labels(frame, layout)

    calls = 0
    real_canny = state_module.cv2.Canny

    def counting_canny(*args, **kwargs):
        nonlocal calls
        calls += 1
        return real_canny(*args, **kwargs)

    monkeypatch.setattr(state_module.cv2, "Canny", counting_canny)
    state = read_frame(frame, layout)

    assert state.hud_visible
    assert calls == 4  # 第一个有边缘的头像框 + 三个技能框


def test_read_frame_no_ring_is_unknown():
    """没有高亮圈也没有标签时，宁可判不出在场角色，也不要瞎猜。"""
    frame = np.zeros((2160, 3840, 3), dtype=np.uint8)
    layout = Layout(3840, 2160)
    for rect in layout.char_boxes:
        rows, cols = rect.as_slice()
        frame[rows, cols] = (60, 60, 60)
        checker = (np.indices((rect.h, rect.w)).sum(axis=0) // 12) % 2
        patch = frame[rows, cols]
        patch[checker == 1] = patch[checker == 1] // 2
    _draw_skill_icons(frame, layout)
    _draw_skill_labels(frame, layout)
    state = read_frame(frame, layout)
    assert state.hud_visible
    assert state.current_index == -1


def test_read_frame_effects_without_hud_are_hidden():
    """整块 HUD 消失（解放动画/弹窗）时不能被特效骗成"HUD 在"。

    实测过的坑：解放动画里头像框那块区域的边缘密度和真 HUD 几乎一样，
    所以必须同时看技能图标边缘和 E/Q/R 键标签。
    """
    frame = np.zeros((2160, 3840, 3), dtype=np.uint8)
    layout = Layout(3840, 2160)
    rng = np.random.default_rng(7)
    # 满屏特效：随机噪点，边缘密度很高，但没有技能栏和键标签
    frame[:] = rng.integers(0, 255, size=frame.shape, dtype=np.uint8)
    state = read_frame(frame, layout)
    assert not state.hud_visible
    assert state.current_index == -1


@pytest.mark.parametrize("name,expected", [("ow_switch1", 0), ("ow_switch2", 1),
                                           ("ow_switch3", 2),
                                           ("ow_carlotta_on", 0),
                                           ("ow_bright_bg", 0)])
def test_real_frames_current_index(name, expected):
    """真实大世界帧：按 1/2/3 切人后抓的图，在场角色必须判对。

    ow_bright_bg 是亮场景（白色地砖）下抓的：标签区整块纯白，不能误判成标签。
    """
    from pathlib import Path

    from wwguide.vision.image_io import read_image

    path = (Path(__file__).resolve().parents[1] / "data" / "frames" / f"{name}.png")
    if not path.is_file():
        pytest.skip("没有真实帧")
    frame = read_image(path)
    assert frame is not None
    layout = Layout(frame.shape[1], frame.shape[0])
    state = read_frame(frame, layout)
    assert state.hud_visible
    assert state.current_index == expected


def test_real_frame_skill_states():
    """真实帧：按 E 之前共鸣技能可用，按 E 之后进冷却（图标变灰 + 亮白数字）。"""
    from pathlib import Path

    from wwguide.vision.image_io import read_image

    base = Path(__file__).resolve().parents[1] / "data" / "frames"
    ready = read_image(base / "ow_skill_ready.png")
    cooling = read_image(base / "ow_skill_cd.png")
    if ready is None or cooling is None:
        pytest.skip("没有真实帧")
    layout = Layout(ready.shape[1], ready.shape[0])
    before = read_frame(ready, layout)
    after = read_frame(cooling, layout)
    assert before.skill_ready("resonance")
    assert not before.skill_on_cooldown("resonance")
    assert after.skill_on_cooldown("resonance")
    assert not after.skill_ready("resonance")
    # 声骸没按过，两帧都可用
    assert before.skill_ready("echo")
    assert after.skill_ready("echo")


COMBAT_ELEMENTS = ["ice", "ice", "spectro"]   # 头像位 1/2/3：珂莱塔 / 散华 / 维里奈


def _real_frame(name):
    from pathlib import Path

    from wwguide.vision.image_io import read_image

    path = (Path(__file__).resolve().parents[1] / "data" / "frames" / f"{name}.png")
    if not path.is_file():
        pytest.skip("没有真实帧")
    frame = read_image(path)
    assert frame is not None
    return frame, Layout(frame.shape[1], frame.shape[0])


@pytest.mark.parametrize("name,expected", [
    ("fight_start_carlotta", 0),
    ("fight_switch_sanhua", 1),
    ("fight_switch_verina", 2),
    ("ow_concerto_empty", 0),
])
def test_real_combat_frames_current_index(name, expected):
    """真实战斗帧：全息战术里按 2 → 3 → 1 切人后抓的图，在场角色必须判对。"""
    frame, layout = _real_frame(name)
    state = read_frame(frame, layout, elements=COMBAT_ELEMENTS)
    assert state.hud_visible
    assert state.current_index == expected


def test_real_combat_frame_skill_cooldown():
    """真实战斗帧：维里奈 E、R 都进了冷却（图标上有亮白冷却数字），声骸可用。"""
    frame, layout = _real_frame("fight_skill_cd")
    state = read_frame(frame, layout, elements=COMBAT_ELEMENTS)
    assert state.current_index == 2
    assert state.skill_on_cooldown("resonance")
    assert not state.skill_ready("resonance")
    assert state.skill_ready("echo")
    assert state.skill_on_cooldown("liberation")


def test_real_frame_skill_cooldown_open_world():
    """第二张大世界冷却帧：E 进冷却、声骸可用，解放没充能（既不可用也没在冷却）。"""
    frame, layout = _real_frame("ow_skill_cd2")
    state = read_frame(frame, layout)
    assert state.hud_visible
    assert state.current_index == 2
    assert state.skill_on_cooldown("resonance")
    assert state.skill_ready("echo")
    assert not state.skill_ready("liberation")
    assert not state.skill_on_cooldown("liberation")


def test_real_frames_concerto_both_ends():
    """协奏环两端：战斗里满环读满，战斗结束后大世界里空环读 0。"""
    full, layout = _real_frame("fight_start_carlotta")
    state_full = read_frame(full, layout, elements=COMBAT_ELEMENTS)
    assert state_full.concerto >= 0.95
    assert state_full.concerto_confidence > 0.5

    empty, layout_empty = _real_frame("ow_concerto_empty")
    state_empty = read_frame(empty, layout_empty, elements=COMBAT_ELEMENTS)
    assert state_empty.concerto <= 0.05


def test_measure_concerto_without_element_is_zero():
    """不知道元素就不读：按背景色相猜会把半环读成 0.97（实测 ow_switch3）。"""
    frame, layout = _real_frame("ow_switch3")
    ring = frame[layout.con_ring.as_slice()[0], layout.con_ring.as_slice()[1]]
    assert measure_concerto(ring, None) == (0.0, 0.0)
    assert measure_concerto(ring, "不是元素") == (0.0, 0.0)


def test_real_frame_partial_concerto():
    """真实半环帧（ow_switch3，维里奈在场、协奏约半）：按元素读 0.5 左右。

    不给 elements 时改用协奏环中心的图标认元素，读数应该一样；
    修复前这里会按背景色相读成 0.97。
    """
    frame, layout = _real_frame("ow_switch3")
    with_elements = read_frame(frame, layout, elements=COMBAT_ELEMENTS)
    assert with_elements.current_index == 2
    assert 0.4 <= with_elements.concerto <= 0.65

    from_icon = read_frame(frame, layout)
    assert 0.4 <= from_icon.concerto <= 0.65


def test_real_liberation_cinematic_hides_hud():
    """解放动画期间整块 HUD 消失：hud_visible 必须是 False（特效不能骗过判定）。"""
    frame, layout = _real_frame("fight_liberation_cinematic")
    state = read_frame(frame, layout, elements=COMBAT_ELEMENTS)
    assert not state.hud_visible
    assert state.current_index == -1


ELEMENTS_DIR = Path(__file__).resolve().parent / "assets" / "elements"


@pytest.mark.parametrize("element", ["spectro", "havoc", "electric", "wind", "ice"])
def test_classify_element_avatar_icon(element):
    """头像旁的元素图标（不在场才有）：五个元素都要认对。"""
    from wwguide.vision.image_io import read_image
    from wwguide.vision.state import classify_element

    patch = read_image(ELEMENTS_DIR / f"avatar_{element}.png")
    assert patch is not None
    assert classify_element(patch) == element


@pytest.mark.parametrize("element", ["spectro", "havoc", "electric", "wind", "ice"])
def test_classify_element_ring_center(element):
    """协奏环中心的元素图标（在场角色）：五个元素都要认对。"""
    from wwguide.vision.image_io import read_image
    from wwguide.vision.state import classify_element

    patch = read_image(ELEMENTS_DIR / f"ring_{element}.png")
    assert patch is not None
    assert classify_element(patch) == element


def test_classify_element_blank_is_none():
    """没有高饱和亮像素时认不出，返回 None 而不是瞎猜。"""
    from wwguide.vision.state import classify_element

    assert classify_element(np.zeros((24, 24, 3), dtype=np.uint8)) is None


def test_read_slot_elements_real_frame():
    """真实帧：不在场看头像旁图标，在场看协奏环中心。

    rover_spectro_off：珂莱塔在场（冷凝）、主角衍射不在场、维里奈衍射不在场。
    """
    from wwguide.vision.state import read_slot_elements

    frame, layout = _real_frame("rover_spectro_off")
    state = read_frame(frame, layout)
    assert state.current_index == 0
    assert read_slot_elements(frame, layout, state.current_index) == [
        "ice", "spectro", "spectro"]


def test_read_slot_elements_unknown_current_is_none():
    """谁在场都判不出来时全部给 None，不拿头像旁的高亮圈当图标。"""
    from wwguide.vision.state import read_slot_elements

    frame, layout = _real_frame("rover_spectro_off")
    assert read_slot_elements(frame, layout, -1) == [None, None, None]


def test_read_slot_elements_dead_avatar_is_none():
    """阵亡角色的头像旁没有图标（只有场景背景），min_dark 要挡掉它。"""
    from wwguide.vision.state import read_slot_elements

    frame, layout = _real_frame("fight_skill_cd")
    state = read_frame(frame, layout)
    assert state.current_index == 2          # 维里奈在场
    strict = read_slot_elements(frame, layout, state.current_index, min_dark=0.5)
    assert strict[0] is None and strict[1] is None
    assert strict[2] == "spectro"


def test_image_io_unicode_path(tmp_path):
    """Windows 下 OpenCV 读写不了中文路径，封装函数必须能读写。"""
    from wwguide.vision.image_io import read_image, write_image

    target = tmp_path / "中文目录" / "头像.png"
    image = np.full((12, 16, 3), 128, dtype=np.uint8)
    assert write_image(target, image)
    loaded = read_image(target)
    assert loaded is not None
    assert loaded.shape == image.shape
    assert np.array_equal(loaded, image)
    assert read_image(tmp_path / "不存在.png") is None


def test_input_visible_requires_a_known_current_character():
    from wwguide.vision.state import GameState

    unknown = GameState(
        hud_visible=True, party_visible=True, current_index=-1,
    )
    assert unknown.control_visible
    assert not unknown.input_visible
    assert GameState(
        hud_visible=True, party_visible=True, current_index=1,
    ).input_visible
    assert GameState(
        hud_visible=False, party_visible=True, current_index=1,
    ).input_visible
