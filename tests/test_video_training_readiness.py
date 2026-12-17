import json
import os
import subprocess
import sys

import numpy as np

from tests.test_video_source_validation import _media
from wwguide.rl.video_dataset import (
    build_hud_observations, build_hud_sequences, build_video_index, summarize_index,
)


def _cli(*args):
    proc = subprocess.run(
        [sys.executable, "-B", "-m", "wwguide.rl", "video-inspect", *map(str, args)],
        capture_output=True, text=True, encoding="utf-8", check=True,
        env={**os.environ, "PYTHONIOENCODING": "utf-8"}, timeout=20,
    )
    return json.loads(proc.stdout)


def test_cli_readiness_with_one_recording_and_failed_clip(tmp_path):
    manifest = _media(tmp_path, multiple=False)
    payload = json.loads(manifest.read_text(encoding="utf-8"))
    payload["clips"].append({"id": "bad-media", "video": "not-found.avi", "authorized": True})
    manifest.write_text(json.dumps(payload), encoding="utf-8")
    index = tmp_path / "visual"
    build_video_index(manifest, index, sample_fps=2, max_frames_per_clip=4)
    before = {item.name: item.read_bytes() for item in index.iterdir()}
    report = _cli(index)
    assert report["failed_clips"] == 1 and report["capped_clips"] == 2
    [coverage] = report["source_coverage"]
    assert coverage["clips"] == 2 and coverage["frames"] == 8
    assert coverage["adjacent_pairs"] == 6 and coverage["capped_clips"] == 2
    assert [item["clip_id"] for item in report["failed_clip_details"]] == ["bad-media"]
    ready = report["training_readiness"]
    assert ready["visual"]["independent_validation"] == "training_only"
    assert ready["visual"]["missing_sources"] == 2
    assert ready["hud"]["independent_validation"] == "not_verified"
    assert not ready["action_labels"]["available"]
    assert report["quality_advice"]
    assert "not-found.avi" not in json.dumps(report)
    assert {item.name: item.read_bytes() for item in index.iterdir()} == before


def test_ready_sources_and_real_hud_then_discontinuous_and_legacy(tmp_path):
    manifest = _media(tmp_path, multiple=True)
    raw = json.loads(manifest.read_text(encoding="utf-8"))
    image_clip = next(clip for clip in raw["clips"] if clip["id"] == "recorded-a")
    image_clip["frames"].insert(0, "corrupt-frame.png")
    (tmp_path / "corrupt-frame.png").write_bytes(b"not a png")
    manifest.write_text(json.dumps(raw), encoding="utf-8")
    index, hud = tmp_path / "v", tmp_path / "h"
    build_video_index(manifest, index, sample_fps=2)
    build_hud_observations(manifest, hud, sample_fps=2)
    build_hud_sequences(hud)
    ready = _cli(index / "index.json", "--hud-sequences", hud)
    assert ready["unreadable_frames"] == 1
    assert sorted(group["unreadable_frames"] for group in ready["source_coverage"]) == [0, 0, 1]
    assert len(ready["source_coverage"]) == 3
    assert ready["training_readiness"]["visual"]["independent_validation"] == "possible"
    assert ready["training_readiness"]["hud"]["independent_validation"] == "possible"

    features = index / "features.npz"
    with np.load(features, allow_pickle=False) as data:
        arrays = {name: data[name] for name in data.files}
    for name in ("recorded-a", "recorded-b", "shared-a", "shared-b"):
        indexes = np.flatnonzero(arrays["clip_ids"] == name)
        arrays["times"][indexes] = np.arange(len(indexes)) * 10
    np.savez_compressed(features, **arrays)
    ready = summarize_index(index / "index.json")["training_readiness"]["visual"]
    assert ready["recording_sources"] == 3 and ready["sources_with_adjacent_pairs"] == 1
    assert ready["independent_validation"] == "training_only"
    assert "连续" in ready["advice"]

    arrays.pop("source_groups_json")
    arrays.pop("frame_refs")
    np.savez_compressed(features, **arrays)
    report = summarize_index(index)
    assert not report["source_coverage"] and len(report["unverified_clip_details"]) == 6
    assert report["training_readiness"]["visual"]["independent_validation"] == "not_verified"
