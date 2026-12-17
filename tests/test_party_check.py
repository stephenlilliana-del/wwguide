"""Tests read only PNGs generated in a local temporary test directory."""
import json
import os
from pathlib import Path
import subprocess
import sys

import cv2
import numpy as np

from tests.test_party_occupancy_gate import (_ice_icon, _number_plaque,
                                            _synthetic_shifted_party)
from tests.test_vision import _draw_ring, _draw_skill_icons, _draw_skill_labels
from wwguide.vision.party_check import FORMAT, inspect_party, main
from wwguide.vision.state import GameState


ROOT = Path(__file__).resolve().parents[1]


def _write_png(path, pixels):
    success, buffer = cv2.imencode(".png", pixels)
    assert success
    path.write_bytes(buffer.tobytes())


def _run(*args):
    return subprocess.run(
        [sys.executable, "-B", "-m", "wwguide.vision.party_check", *map(str, args)],
        cwd=ROOT, env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        capture_output=True, encoding="utf-8", text=True, timeout=20)


def test_cli_real_synthetic_image_reports_occupancy_without_start(tmp_path):
    screenshot = tmp_path / "仅为测试生成的画面.png"
    directory = tmp_path / "合成模板"
    directory.mkdir()
    frame, layout, templates = _synthetic_shifted_party()
    by_id = dict(templates)
    for i, cid in enumerate(("carlotta", "sanhua")):
        rect = layout.char_boxes[i]
        frame[rect.as_slice()] = cv2.resize(by_id[cid], (rect.w, rect.h),
                                            interpolation=cv2.INTER_AREA)
    _number_plaque(frame, layout, 2)
    _ice_icon(frame, layout, 2, dark=False)
    _draw_ring(frame, layout, layout.char_boxes[0])
    _draw_skill_icons(frame, layout)
    _draw_skill_labels(frame, layout)
    _write_png(screenshot, frame)
    for actor, pixels in templates:
        _write_png(directory / f"char_{actor}.png", pixels)

    before = {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}
    result = _run(screenshot, "--templates", directory, "--json")
    assert result.returncode == 0 and not result.stderr, result.stderr
    report = json.loads(result.stdout)
    assert report["format"] == FORMAT and report["status"] == "needs_confirmation"
    assert report["size"] == {"width": 1920, "height": 1080}
    assert report["hud_visible"] and report["active_slot"] == 1
    assert report["ready_to_start"] is False
    first, second, third = report["slots"]
    assert first["normal"]["character_id"] == "carlotta"
    assert second["normal"]["character_id"] == "sanhua"
    assert third["slot"] == 3 and third["occupancy"] == "numeric_plaque"
    assert third["normal"] is None and third["nominal_score"] < 0.70
    hit = third["refined_candidate"]
    assert hit["character_id"] == "baizhi" and not hit["confirmed"]
    assert hit["full_score"] >= 0.70 and hit["center_score"] >= 0.82
    assert hit["full_margin"] >= 0.15 and hit["center_margin"] >= 0.15
    assert str(tmp_path) not in result.stdout and screenshot.name not in result.stdout
    assert {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()} == before

    text = _run(screenshot, "--templates", directory)
    assert text.returncode == 0 and "头像位 3" in text.stdout and "未确认" in text.stdout
    assert "不能启动" in text.stdout


def test_no_hud_no_templates_and_narrow_frames_remain_not_confirmed():
    frame, _, _ = _synthetic_shifted_party()
    unloaded = inspect_party(frame, [], state=GameState(current_index=0))
    assert unloaded["status"] == "no_templates"
    assert unloaded["slots"][0]["occupancy"] == "active_ring"
    assert unloaded["slots"][0]["refined_candidate"] is None
    hidden = inspect_party(frame, [], state=GameState(hud_visible=False))
    assert hidden["status"] == "hud_not_visible"
    assert all(slot["status"] == "not_checked" for slot in hidden["slots"])
    narrow = inspect_party(frame[:, :1500].copy(), [], state=GameState(hud_visible=True))
    assert narrow["status"] == "layout_unsupported"
    assert narrow["hud_visible"] is None and not narrow["ready_to_start"]


def test_missing_or_broken_images_are_clean_and_do_not_echo_paths(tmp_path, capsys):
    empty = _run()
    assert empty.returncode == 2 and "本机截图" in empty.stdout and not empty.stderr
    corrupt = tmp_path / "不能显示的名字.png"
    corrupt.touch()
    result = _run(corrupt, "--templates", tmp_path, "--json")
    assert result.returncode == 2 and not result.stderr
    payload = json.loads(result.stdout)
    assert payload["format"] == FORMAT and payload["ready_to_start"] is False
    assert "无法读取截图" in payload["error"] and corrupt.name not in result.stdout
    assert main(["https://example.invalid/not-local.png", "--json"]) == 2
    assert "只接受本机" in json.loads(capsys.readouterr().out)["error"]


def _comparison_scene(tmp_path):
    from tests.test_portrait_refine import _portrait

    frame, layout, templates = _synthetic_shifted_party()
    directory = tmp_path / "模板"
    directory.mkdir()
    by_id = dict(templates)
    for i, cid in enumerate(("carlotta", "sanhua")):
        rect = layout.char_boxes[i]
        frame[rect.as_slice()] = cv2.resize(by_id[cid], (rect.w, rect.h),
                                            interpolation=cv2.INTER_AREA)
    _number_plaque(frame, layout, 2)
    _ice_icon(frame, layout, 2, dark=False)
    _draw_ring(frame, layout, layout.char_boxes[0])
    _draw_skill_icons(frame, layout)
    _draw_skill_labels(frame, layout)
    third = layout.char_boxes[2]
    other_portrait = _portrait(98, (third.h, third.w))
    for actor, pixels in [*templates, ("verina", other_portrait)]:
        _write_png(directory / f"char_{actor}.png", pixels)
    return frame, layout, directory, other_portrait


def test_pair_cli_matches_candidates_without_claiming_capture_timing(tmp_path):
    from wwguide.vision.party_check import COMPARISON_FORMAT

    frame, _, directory, _ = _comparison_scene(tmp_path)
    one, two = tmp_path / "第一张.png", tmp_path / "第二张.png"
    _write_png(one, frame)
    changed = frame.copy()
    changed[4:8, 5:9, :] ^= 25  # outside the HUD; not a duplicate image
    _write_png(two, changed)
    before = {item: item.read_bytes() for item in tmp_path.rglob("*") if item.is_file()}
    proc = _run(one, "--against", two, "--templates", directory, "--json")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    report = json.loads(proc.stdout)
    assert report["format"] == COMPARISON_FORMAT
    assert report["status"] == "consistent_candidate_proposals"
    assert report["geometry_consistent"] and not report["same_file"]
    assert not (report["repeated_pixels"] or report["ready_to_start"]
                or report["capture_timing_verified"])
    assert not report["divergent_slots"]
    assert report["slots"][2]["first_identity"]["character_id"] == "baizhi"
    assert report["slots"][2]["second_identity"]["source"] == "candidate_unconfirmed"
    assert str(tmp_path) not in proc.stdout and one.name not in proc.stdout
    assert {item: item.read_bytes() for item in tmp_path.rglob("*") if item.is_file()} == before
    text = _run(one, "--against", two, "--templates", directory)
    assert "校准提案一致（仅离线）" in text.stdout and "不能启动" in text.stdout


def test_repeated_pixels_and_same_file_do_not_count_as_two_observations(tmp_path):
    frame, _, directory, _ = _comparison_scene(tmp_path)
    one, copy = tmp_path / "a.png", tmp_path / "different-encoding.png"
    _write_png(one, frame)
    ok, encoded = cv2.imencode(".png", frame, [cv2.IMWRITE_PNG_COMPRESSION, 9])
    assert ok
    copy.write_bytes(encoded.tobytes())
    assert one.read_bytes() != copy.read_bytes()

    for target, same_file in ((one, True), (copy, False)):
        result = _run(one, "--against", target, "--templates", directory, "--json")
        assert result.returncode == 0 and not result.stderr
        report = json.loads(result.stdout)
        assert report["status"] == "not_reproduced"
        assert report["same_file"] is same_file
        assert report["repeated_pixels"] is True
        assert "repeated_pixels" in report["blockers"]
        assert report["ready_to_start"] is False


def test_pair_distinguishes_another_physical_identity_and_geometry(tmp_path):
    frame, layout, directory, other_portrait = _comparison_scene(tmp_path)
    one, other = tmp_path / "原图.png", tmp_path / "换人图.png"
    _write_png(one, frame)
    moved = frame.copy()
    moved[layout.char_boxes[2].as_slice()] = other_portrait
    _number_plaque(moved, layout, 2)
    _ice_icon(moved, layout, 2, dark=False)
    _write_png(other, moved)
    result = _run(one, "--against", other, "--templates", directory, "--json")
    assert result.returncode == 0, result.stdout + result.stderr
    report = json.loads(result.stdout)
    assert report["status"] == "not_reproduced" and report["divergent_slots"] == [3]
    assert report["slots"][2]["reason"] == "identity_changed"
    assert report["slots"][2]["second_identity"]["character_id"] == "verina"
    assert report["ready_to_start"] is False

    small = tmp_path / "窗口缩小后.png"
    _write_png(small, cv2.resize(frame, (1600, 900)))
    result = _run(one, "--against", small, "--templates", directory, "--json")
    report = json.loads(result.stdout)
    assert not report["geometry_consistent"]
    assert "different_or_unsupported_geometry" in report["blockers"]

    missing = tmp_path / "这里没有第二张图.png"
    result = _run(one, "--against", missing, "--templates", directory, "--json")
    assert result.returncode == 2 and missing.name not in result.stdout
    assert "无法读取第二张截图" in json.loads(result.stdout)["error"]
