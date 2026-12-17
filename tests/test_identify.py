"""队伍识别：模板匹配 + 漂泊者形态（靠元素图标）。"""

import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from wwguide.roster.loader import load_roster  # noqa: E402
from wwguide.vision.identify import (identify_team, load_templates,  # noqa: E402
                                     match_slot)
from wwguide.vision.image_io import read_image  # noqa: E402
from wwguide.vision.layout import Layout  # noqa: E402

FRAMES = ROOT / "data" / "frames"
TEMPLATES = ROOT / "data" / "templates"


@pytest.fixture(scope="module")
def templates():
    loaded = load_templates(TEMPLATES)
    assert loaded, "data/templates 里没有模板"
    return loaded


@pytest.fixture(scope="module")
def rover_elements():
    roster = load_roster(ROOT / "data" / "roster")
    return {char.element: char.id for char in roster.all()
            if char.id.startswith("rover-")}


def _frame(name):
    path = FRAMES / f"{name}.png"
    if not path.is_file():
        pytest.skip("没有真实帧")
    frame = read_image(path)
    assert frame is not None
    return frame, Layout(frame.shape[1], frame.shape[0])


@pytest.mark.parametrize("name", [
    "ow_switch1", "ow_switch2", "ow_switch3", "ow_bright_bg",
    "fight_start_carlotta", "fight_switch_sanhua", "fight_switch_verina",
    "fight_skill_cd", "ow_concerto_empty",
])
def test_identify_team_real_frames(name, templates, rover_elements):
    """回归帧：珂莱塔 / 散华 / 维里奈，按头像位 0/1/2 认出。"""
    frame, layout = _frame(name)
    found = identify_team(frame, layout, templates, rover_elements)
    assert found is not None
    assert found == (["carlotta", "sanhua", "verina"], [0, 1, 2])


def test_identify_rover_form_off_field(templates, rover_elements):
    """主角不在场：头像旁有元素图标，认出是衍射形态。"""
    frame, layout = _frame("rover_spectro_off")
    found = identify_team(frame, layout, templates, rover_elements)
    assert found == (["carlotta", "rover-spectro", "verina"], [0, 1, 2])


def test_identify_rover_form_on_field(templates, rover_elements):
    """主角在场：头像旁没有图标（只有高亮圈），靠协奏环认出是湮灭形态。"""
    frame, layout = _frame("rover_havoc_on")
    found = identify_team(frame, layout, templates, rover_elements)
    assert found == (["carlotta", "rover-havoc", "verina"], [0, 1, 2])


def test_identify_without_rover_map_keeps_template(templates):
    """不给形态映射时退回模板匹配的结果（只有一套漂泊者模板 → rover-aero）。"""
    frame, layout = _frame("rover_spectro_off")
    found = identify_team(frame, layout, templates)
    assert found is not None
    assert found[0][1] == "rover-aero"


def test_identify_team_no_hud(templates, rover_elements):
    """解放动画期间 HUD 不在画面上：认不出来就返回 None。"""
    frame, layout = _frame("fight_liberation_cinematic")
    assert identify_team(frame, layout, templates, rover_elements) is None


def test_identify_team_without_templates(rover_elements):
    frame, layout = _frame("ow_switch1")
    assert identify_team(frame, layout, [], rover_elements) is None


def test_match_slot_prefers_same_character(templates):
    """同一个角色的在场/不在场模板互相匹配得上，别的角色分数明显更低。"""
    frame, layout = _frame("ow_switch1")
    patch = frame[layout.char_boxes[0].as_slice()[0], layout.char_boxes[0].as_slice()[1]]
    name, score = match_slot(patch, templates)
    assert name == "carlotta"
    assert score >= 0.8


def test_match_slot_reuses_resized_template(monkeypatch):
    """同一尺寸下重复匹配只缩放一次模板。"""
    from wwguide.vision import identify as identify_module

    patch = np.zeros((30, 30, 3), dtype=np.uint8)
    template = np.zeros((20, 20, 3), dtype=np.uint8)
    calls = 0
    real_resize = identify_module.cv2.resize

    def counting_resize(*args, **kwargs):
        nonlocal calls
        calls += 1
        return real_resize(*args, **kwargs)

    monkeypatch.setattr(identify_module.cv2, "resize", counting_resize)
    match_slot(patch, [("same", template)])
    match_slot(patch, [("same", template)])
    assert calls == 1


def test_match_slot_skips_resize_when_template_matches_patch_size(monkeypatch):
    from wwguide.vision import identify as identify_module

    patch = np.zeros((24, 24, 3), dtype=np.uint8)
    template = np.zeros((24, 24, 3), dtype=np.uint8)

    def fail_resize(*_args, **_kwargs):
        pytest.fail("尺寸相同时不应调用 cv2.resize")

    monkeypatch.setattr(identify_module.cv2, "resize", fail_resize)
    match_slot(patch, [("same", template)])


def test_save_templates_from_frame(tmp_path):
    """F9：把当前帧的头像按队伍存成模板，在场的存 char_<id>.png、不在场的存 _off。"""
    from types import SimpleNamespace

    from wwguide.app import App
    from wwguide.planner.planner import plan_team

    roster = load_roster(ROOT / "data" / "roster")
    plan = plan_team(["carlotta", "sanhua", "verina"], roster)
    frame, layout = _frame("fight_switch_sanhua")   # 散华在场
    fake = SimpleNamespace(plan=plan, _last_frame=frame, _layout=layout,
                           overlay=SimpleNamespace(show_message=lambda *a, **k: None))
    App._save_templates(fake, out_dir=tmp_path)
    assert sorted(p.name for p in tmp_path.glob("char_*.png")) == [
        "char_carlotta_off.png", "char_sanhua.png", "char_verina_off.png"]


def test_save_templates_without_plan(tmp_path):
    """还没排轴（没认出来、也没给 --team）时按 F9 只提示，不写文件。"""
    from types import SimpleNamespace

    from wwguide.app import App

    messages = []
    fake = SimpleNamespace(plan=None, _last_frame=None, _layout=None,
                           overlay=SimpleNamespace(
                               show_message=lambda *a, **k: messages.append(a)))
    App._save_templates(fake, out_dir=tmp_path)
    assert messages and not list(tmp_path.glob("*.png"))


def test_flat_portraits_cannot_match_and_cache_tracks_content():
    rng = np.random.default_rng(57)
    patch = rng.integers(0, 256, (76, 64, 4), dtype=np.uint8)[:, :, :3]
    template = patch.copy()
    templates = [("same", template)]
    assert match_slot(patch, templates)[1] == pytest.approx(1.0, abs=1e-6)
    template[:] = (90, 100, 40)
    assert match_slot(patch, templates) == ("", 0.0)


def test_same_size_scores_agree_with_opencv_for_mss_views():
    import cv2
    rng = np.random.default_rng(123)
    patch = rng.integers(0, 256, (74, 65, 4), dtype=np.uint8)[:, :, :3]
    template = patch.copy()
    template[:21] = template[-21:]
    expected = cv2.matchTemplate(patch, template, cv2.TM_CCOEFF_NORMED)[0, 0]
    assert match_slot(patch, [("test", template)])[1] == pytest.approx(expected, abs=1e-5)
