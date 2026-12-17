"""Real index/CLI quality checks built from test-generated image sequences."""
import json
import os
from pathlib import Path
import subprocess
import sys

import cv2
import numpy as np

from wwguide.rl import video_dataset


ROOT = Path(__file__).resolve().parents[1]


def _scenes(seed):
    rng = np.random.default_rng(seed)
    return [np.repeat(np.repeat(rng.integers(16, 230, (9, 16, 3), dtype=np.uint8),
                                10, axis=0), 10, axis=1) for _ in range(6)]


def _index(tmp_path, specs):
    clips = []
    for identifier, frames, group in specs:
        names = []
        for n, frame in enumerate(frames):
            path = tmp_path / f"{identifier}-{n}.png"
            ok, encoded = cv2.imencode(".png", frame, [cv2.IMWRITE_PNG_COMPRESSION, n % 3])
            assert ok
            path.write_bytes(encoded.tobytes())
            names.append(path.name)
        clips.append({"id": identifier, "frames": names, "source_id": group,
                      "authorized": True})
    manifest = tmp_path / "synthetic-manifest.json"
    manifest.write_text(json.dumps({"clips": clips}), encoding="utf-8")
    index = tmp_path / "index"
    video_dataset.build_video_index(manifest, index)
    return index


def _real_cli(index):
    completed = subprocess.run(
        [sys.executable, "-B", "-m", "wwguide.rl", "video-inspect", str(index)],
        cwd=ROOT, env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        capture_output=True, text=True, encoding="utf-8", timeout=20)
    assert completed.returncode == 0, completed.stdout + completed.stderr
    return json.loads(completed.stdout)


def test_same_dynamic_content_across_distinct_files_warns_without_reassigning(tmp_path):
    frames = _scenes(12)
    copied = [frame.copy() for frame in frames]
    index = _index(tmp_path, [("a", frames, "an-opaque-original-id"),
                              ("b", copied, "a-declared-other-id"),
                              ("c", _scenes(44), "third-source")])
    before = {p.name: p.read_bytes() for p in index.iterdir()}
    report = _real_cli(index)
    result = report["cross_source_repetition"]
    assert result["status"] == "review" and result["cross_source_signatures"] == 3
    assert result["frames_checked"] == 18 and result["windows_checked"] == 9
    assert result["affected_groups"] == [
        {"group": "source-01", "matching_windows": 3, "matching_signatures": 3},
        {"group": "source-02", "matching_windows": 3, "matching_signatures": 3},
    ]
    nested = json.dumps(result, ensure_ascii=False)
    assert "a-declared-other-id" not in nested and str(tmp_path) not in nested
    assert "不是像素或同源证明" in result["note"]
    assert report["source_groups"] == 3
    assert report["training_readiness"]["visual"]["recording_sources"] == 3
    assert report["quality_advice"] and "人工核对" in report["quality_advice"][0]
    assert {p.name: p.read_bytes() for p in index.iterdir()} == before


def test_blank_and_static_duplicate_frames_are_not_dynamic_evidence(tmp_path):
    constant = _scenes(34)[0]
    blank = np.zeros_like(constant)
    mixed = [blank, blank, constant, constant, constant, constant]
    index = _index(tmp_path, [("blank-a", mixed, "a"), ("blank-b", mixed, "b")])
    result = _real_cli(index)["cross_source_repetition"]
    assert result["status"] == "insufficient"
    assert result["cross_source_signatures"] == 0 and not result["affected_groups"]


def test_same_declared_source_and_near_not_exact_do_not_warn(tmp_path):
    shots = _scenes(15)
    near = [(frame + 1).astype(np.uint8) for frame in shots]
    index = _index(tmp_path, [("shared-a", shots, "a"),
                              ("shared-b", [frame.copy() for frame in shots], "a"),
                              ("near", near, "b")])
    report = _real_cli(index)
    result = report["cross_source_repetition"]
    assert report["source_groups"] == 2
    assert result["status"] == "no_match" and not result["affected_groups"]
    assert "不排除" in result["advice"]


def test_report_explicitly_skips_when_probe_hits_budget(tmp_path, monkeypatch):
    index = _index(tmp_path, [("a", _scenes(22), "a"), ("b", _scenes(23), "b")])
    monkeypatch.setattr(video_dataset, "_REPEAT_NPY_BUDGET", 1)
    report = video_dataset.summarize_index(index)
    result = report["cross_source_repetition"]
    assert result["status"] == "skipped_budget" and "预算" in result["advice"]
    assert result["frames_checked"] == 0 and report["frames"] == 12
