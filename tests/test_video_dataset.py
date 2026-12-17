import json
from pathlib import Path

import cv2
import numpy as np
import pytest

from wwguide.rl.__main__ import main
from wwguide.rl.video_dataset import (
    DESCRIPTOR_DIM,
    VideoClipSpec,
    build_temporal_pairs,
    build_video_index,
    compute_activity,
    extract_frames,
    frame_descriptor,
    load_manifest,
    normalize_features,
    pseudo_phase_labels,
    segment_activity,
    select_diverse_clips,
    summarize_index,
)


def _write_frames(directory: Path, clip_name: str, colors) -> list[str]:
    directory.mkdir(parents=True, exist_ok=True)
    paths: list[str] = []
    for index, color in enumerate(colors):
        frame = np.zeros((90, 160, 3), dtype=np.uint8)
        frame[:, :] = color
        frame[:18, :] = (255, 255, 255) if index % 2 == 0 else (40, 40, 40)
        frame[36:54, 50:110] = (index * 40 % 255, 90, 180)
        path = directory / f"{clip_name}_{index}.png"
        assert cv2.imwrite(str(path), frame)
        paths.append(f"{clip_name}/{path.name}")
    return paths


def _manifest(tmp_path: Path, *, authorized: bool = True) -> Path:
    clips = []
    for clip_name, palette in (
        ("red", [(30, 30, 200), (40, 50, 180), (60, 40, 160), (90, 30, 140)]),
        ("green", [(30, 180, 30), (40, 160, 50), (60, 140, 40), (90, 120, 30)]),
    ):
        frames = _write_frames(tmp_path / clip_name, clip_name, palette)
        clips.append({
            "id": clip_name,
            "frames": frames,
            "authorized": authorized,
            "source": "synthetic-test",
            "labels": {"boss": "test"},
        })
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps({"clips": clips}), encoding="utf-8")
    return path


def test_manifest_requires_authorization_and_resolves_paths(tmp_path):
    path = _manifest(tmp_path, authorized=False)
    with pytest.raises(ValueError, match="authorized"):
        load_manifest(path)
    specs = load_manifest(path, allow_unverified=True)
    assert [spec.clip_id for spec in specs] == ["red", "green"]
    assert specs[0].frames and specs[0].frames[0].is_absolute()
    assert specs[0].authorized is False


def test_manifest_rejects_ambiguous_permission_paths_and_time_ranges(tmp_path):
    frames = _write_frames(tmp_path / "clip", "clip", [(10, 20, 30), (40, 50, 60)])
    invalid_entries = [
        {"id": "string-auth", "frames": frames, "authorized": "false"},
        {"id": "number-auth", "frames": frames, "authorized": 1},
        {"id": "bad-frames", "frames": "clip/clip_0.png", "authorized": True},
        {"id": "bad-video", "video": ["clip.mp4"], "authorized": True},
        {"id": "bad-start", "frames": frames, "authorized": True,
         "start_seconds": "NaN"},
        {"id": "bad-end", "frames": frames, "authorized": True,
         "start_seconds": 3.0, "end_seconds": 2.0},
        {"id": "bad-labels", "frames": frames, "authorized": True,
         "labels": ["boss"]},
        {"id": "bad-events", "frames": frames, "authorized": True,
         "key_events": ["at 2 seconds"]},
    ]
    for index, entry in enumerate(invalid_entries):
        path = tmp_path / f"invalid-{index}.json"
        path.write_text(json.dumps({"clips": [entry]}), encoding="utf-8")
        with pytest.raises(ValueError):
            load_manifest(path, allow_unverified=True)


def test_image_sequence_timestamps_honor_fps_bounds_and_limit(tmp_path):
    frames = _write_frames(tmp_path / "seq", "seq", [(0, 0, 0), (50, 50, 50),
                                                     (100, 100, 100), (150, 150, 150)])
    spec = VideoClipSpec(
        clip_id="seq",
        frames=[tmp_path / "seq" / Path(item).name for item in frames],
        start_seconds=1.0,
        end_seconds=2.0,
        authorized=True,
    )
    sampled = list(extract_frames(spec, sample_fps=2.0, max_frames=10))
    assert [round(item[0], 3) for item in sampled] == [1.0, 1.5, 2.0]
    limited = list(extract_frames(spec, sample_fps=2.0, max_frames=2))
    assert [round(item[0], 3) for item in limited] == [1.0, 1.5]


def test_descriptor_activity_and_weak_phase_labels():
    first = np.zeros((90, 160, 3), dtype=np.uint8)
    second = first.copy()
    second[:, :] = (0, 0, 255)
    second[10:30, 20:80] = (255, 255, 255)
    descriptor = frame_descriptor(first)
    assert descriptor.shape == (DESCRIPTOR_DIM,)
    assert descriptor.dtype == np.float32
    assert np.all(np.isfinite(descriptor))
    assert DESCRIPTOR_DIM == 192

    features = np.stack([descriptor, frame_descriptor(second)])
    normalized = normalize_features(features)
    assert np.allclose(np.linalg.norm(normalized, axis=1), 1.0, atol=1e-5)
    activity = compute_activity(features)
    assert activity.shape == (2,)
    assert activity[0] == 0.0
    assert activity[1] > 0.0
    assert pseudo_phase_labels(np.zeros(0)) == []
    labels = pseudo_phase_labels(np.asarray([0.0, 0.1, 0.2, 0.3, 0.4]))
    assert set(labels) <= {"quiet", "burst", "transition"}
    assert "burst" in labels and "quiet" in labels


def test_activity_keeps_identical_zero_features_at_zero_distance():
    features = np.zeros((4, DESCRIPTOR_DIM), dtype=np.float32)
    activity = compute_activity(features)
    assert np.allclose(activity, 0.0)
    with pytest.raises(ValueError, match="NaN"):
        compute_activity(np.asarray([[1.0, np.nan]], dtype=np.float32))


def test_contrastive_gradient_matches_finite_differences():
    from wwguide.rl.visual_pretrain import _contrastive_batch

    rng = np.random.default_rng(4)
    encoder = rng.normal(size=(7, 3))
    anchors = rng.normal(size=(5, 7))
    positives = rng.normal(size=(5, 7))
    negatives = rng.normal(size=(5, 7))
    _, analytic = _contrastive_batch(
        anchors, positives, negatives, encoder, 0.2)
    numeric = np.zeros_like(encoder)
    epsilon = 1e-6
    for row in range(encoder.shape[0]):
        for column in range(encoder.shape[1]):
            plus = encoder.copy()
            minus = encoder.copy()
            plus[row, column] += epsilon
            minus[row, column] -= epsilon
            loss_plus = _contrastive_batch(
                anchors, positives, negatives, plus, 0.2)[0]
            loss_minus = _contrastive_batch(
                anchors, positives, negatives, minus, 0.2)[0]
            numeric[row, column] = (loss_plus - loss_minus) / (2.0 * epsilon)
    assert np.allclose(analytic, numeric, rtol=2e-4, atol=2e-5)


def test_segment_activity_and_temporal_pairs_shapes():
    times = np.asarray([0.0, 1.0, 2.0, 3.0, 4.0], dtype=np.float32)
    activity = np.asarray([0.0, 0.0, 0.5, 0.0, 0.4], dtype=np.float32)
    segments = segment_activity(activity, times, threshold=0.3,
                                min_gap_seconds=0.5)
    assert len(segments) == 2
    assert segments[0]["start_seconds"] == 2.0
    assert segments[1]["start_seconds"] == 4.0

    clip_ids = ["a", "a", "a", "b", "b", "b", "c", "c"]
    anchor, positive, negative = build_temporal_pairs(clip_ids, max_pairs=20, seed=3)
    assert anchor.ndim == positive.ndim == negative.ndim == 1
    assert len(anchor) == len(positive) == len(negative)
    assert 0 < len(anchor) <= 20
    for item_anchor, item_positive, item_negative in zip(anchor, positive, negative):
        assert clip_ids[item_anchor] == clip_ids[item_positive]
        assert clip_ids[item_anchor] != clip_ids[item_negative]
    assert build_temporal_pairs(["only", "only"])[0].size == 0
    assert build_temporal_pairs(["a", "a", "b", "b"], max_pairs=0)[0].size == 0

    # The middle pair crosses a missing-frame gap of ten seconds and must not
    # be presented to contrastive training as an adjacent transition.
    gapped = build_temporal_pairs(
        ["a", "a", "a", "b", "b", "b"],
        times=[0.0, 1.0, 11.0, 0.0, 1.0, 2.0],
        max_gap_seconds=1.5, seed=3)
    assert len(gapped[0]) == 3
    assert all(not (a == 1 and p == 2)
               for a, p in zip(gapped[0], gapped[1]))


def test_diverse_clip_selection_is_unique_and_deterministic():
    embeddings = np.asarray([
        [1.0, 0.0], [1.0, 0.0],
        [0.0, 1.0], [0.0, 1.0],
        [-1.0, 0.0], [-1.0, 0.0],
        [0.0, -1.0], [0.0, -1.0],
    ], dtype=np.float32)
    clip_ids = ["a", "a", "b", "b", "c", "c", "d", "d"]
    selected = select_diverse_clips(embeddings, clip_ids, 3, seed=1)
    assert len(selected) == 3
    assert len(set(selected)) == 3
    assert selected == select_diverse_clips(embeddings, clip_ids, 3, seed=1)
    assert select_diverse_clips(embeddings, clip_ids, 0) == []


def test_build_video_index_writes_features_pairs_and_summary(tmp_path):
    manifest = _manifest(tmp_path)
    output = tmp_path / "index"
    result = build_video_index(
        manifest, output, sample_fps=1.0, max_frames_per_clip=10,
        diverse_count=2)
    assert result.feature_shape == (8, DESCRIPTOR_DIM)
    assert result.contrastive_pairs > 0
    assert len(result.diverse_clips) == 2
    assert len(set(result.diverse_clips)) == 2
    assert all(row.error == "" for row in result.clips)
    assert all(row.frame_count == 4 for row in result.clips)
    assert all(row.segments for row in result.clips)
    assert (output / "index.json").exists()
    assert (output / "features.npz").exists()
    assert (output / "contrastive_pairs.npz").exists()

    payload = json.loads((output / "index.json").read_text(encoding="utf-8"))
    assert payload["format"] == "wwguide-video-index-v1"
    assert payload["descriptor_dim"] == 192
    assert payload["totals"]["clips"] == 2
    assert payload["totals"]["frames"] == 8
    assert payload["totals"]["failed_clips"] == 0
    assert payload["pseudo_label_note"]
    assert payload["clips"][0]["labels"] == {"boss": "test"}
    assert payload["clips"][0]["feature_start"] == 0
    assert payload["clips"][1]["feature_start"] == 4

    data = np.load(output / "features.npz")
    assert data["features"].shape == (8, DESCRIPTOR_DIM)
    assert data["normalized"].shape == (8, DESCRIPTOR_DIM)
    assert data["times"].shape == (8,)
    assert data["activity"].shape == (8,)
    assert data["phases"].shape == (8,)
    assert np.all(np.isfinite(data["features"]))
    assert list(data["clip_ids"]) == ["red"] * 4 + ["green"] * 4
    pairs = np.load(output / "contrastive_pairs.npz")
    assert pairs["anchor"].ndim == 1
    assert len(pairs["anchor"]) == result.contrastive_pairs

    summary = summarize_index(output / "index.json")
    assert summary["clips"] == 2
    assert summary["frames"] == 8
    assert summary["contrastive_pairs"] == result.contrastive_pairs
    assert summary["diverse_clips"] == 2


def test_candidate_clips_expand_activity_peaks_with_source_context(tmp_path):
    from wwguide.rl.video_dataset import build_candidate_clips

    manifest = _manifest(tmp_path)
    index = tmp_path / "index"
    build_video_index(
        manifest, index, sample_fps=1.0, max_frames_per_clip=10,
        diverse_count=2)
    report = build_candidate_clips(
        index, tmp_path / "candidates", pad_seconds=1.0,
        merge_gap_seconds=0.5)
    assert report["format"] == "wwguide-video-candidates-v1"
    assert report["totals"]["candidates"] == len(report["candidates"])
    assert report["candidates"]
    for row in report["candidates"]:
        assert row["needs_review"] is True
        assert row["start_seconds"] <= row["end_seconds"]
        assert row["start_seconds"] >= 0.0
        assert row["frame_start"] <= row["frame_end"]
        assert row["authorized"] is True
        assert row["source"]
    assert (tmp_path / "candidates" / "candidates.json").exists()
    markdown = (tmp_path / "candidates" / "candidates.md").read_text(
        encoding="utf-8")
    assert "不是动作标签" in markdown
    assert "起始帧引用" in markdown


def test_candidate_clips_reject_invalid_index_and_parameters(tmp_path):
    from wwguide.rl.video_dataset import build_candidate_clips

    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"format": "wrong"}), encoding="utf-8")
    with pytest.raises(ValueError, match="视觉索引"):
        build_candidate_clips(bad, tmp_path / "out")
    manifest = _manifest(tmp_path)
    index = tmp_path / "index"
    build_video_index(manifest, index, diverse_count=1)
    for kwargs in (
            {"pad_seconds": float("nan")},
            {"merge_gap_seconds": -1.0},
            {"max_candidates_per_clip": 0}):
        with pytest.raises(ValueError):
            build_candidate_clips(index, tmp_path / "out", **kwargs)


def test_candidate_clips_respect_clip_boundaries_and_explicit_times(tmp_path):
    from wwguide.rl.video_dataset import build_candidate_clips

    index = tmp_path / "manual-index"
    index.mkdir()
    # Deliberately overlapping absolute times: each candidate must stay inside
    # its own clip's global array range and be clipped to that clip's time span.
    features = np.ones((6, DESCRIPTOR_DIM), dtype=np.float32)
    np.savez_compressed(
        index / "features.npz",
        features=features,
        times=np.asarray([0.0, 1.0, 2.0, 0.0, 1.0, 2.0]),
        clip_ids=np.asarray(["a", "a", "a", "b", "b", "b"]),
        frame_refs=np.asarray(["a#0", "a#1", "a#2", "b#0", "b#1", "b#2"]),
    )
    payload = {
        "format": "wwguide-video-index-v1",
        "clips": [
            {
                "clip_id": "a", "source": "a.mp4", "authorized": True,
                "feature_start": 0, "feature_end": 3, "labels": {},
                "segments": [{"start_seconds": 1.0, "end_seconds": 1.0,
                              "frame_start": 1, "frame_end": 1}],
            },
            {
                "clip_id": "b", "source": "b.mp4", "authorized": True,
                "feature_start": 3, "feature_end": 6, "labels": {},
                "segments": [{"start_seconds": 1.0, "end_seconds": 1.0,
                              "frame_start": 1, "frame_end": 1}],
            },
        ],
    }
    (index / "index.json").write_text(json.dumps(payload), encoding="utf-8")
    report = build_candidate_clips(
        index, tmp_path / "out", pad_seconds=10.0, merge_gap_seconds=1.0)
    assert [(row["clip_id"], row["frame_start"], row["frame_end"])
            for row in report["candidates"]] == [("a", 1, 1), ("b", 4, 4)]
    assert [(row["start_seconds"], row["end_seconds"])
            for row in report["candidates"]] == [(0.0, 2.0), (0.0, 2.0)]
    assert [row["frame_ref_start"] for row in report["candidates"]] == [
        "a#1", "b#1"]


def test_hud_sequences_do_not_invent_deltas_across_time_gaps(tmp_path):
    from wwguide.rl.video_dataset import build_hud_sequences

    directory = tmp_path / "hud"
    directory.mkdir()
    rows = [
        {"clip_id": "a", "time_seconds": 0.0, "observation": [1.0] * 21},
        {"clip_id": "a", "time_seconds": 10.0, "observation": [2.0] * 21},
        {"clip_id": "a", "time_seconds": 11.0, "observation": [3.0] * 21},
        {"clip_id": "b", "observation": [5.0] * 21},
        {"clip_id": "b", "observation": [7.0] * 21},
    ]
    (directory / "hud-observations.jsonl").write_text(
        "\n".join(json.dumps(row) for row in rows), encoding="utf-8")
    build_hud_sequences(directory)
    with np.load(directory / "hud-sequences.npz") as payload:
        features = payload["features"]
        clip_ids = payload["clip_ids"].astype(str)
    clip_a = features[clip_ids == "a"]
    assert np.allclose(clip_a[0, 21:42], 0.0)
    assert np.allclose(clip_a[1, 21:42], 0.0)  # ten-second gap is not adjacency
    assert np.allclose(clip_a[2, 21:42], 1.0)
    clip_b = features[clip_ids == "b"]
    assert np.allclose(clip_b[:, 21:42], 0.0)  # missing timestamps are preserved


def test_hud_world_report_handles_time_gaps_and_csv_escaping(tmp_path):
    import csv
    from wwguide.rl.hud_world_model import predict_hud_errors

    directory = tmp_path / "hud"
    directory.mkdir()
    features = np.ones((5, 43), dtype=np.float64)
    np.savez_compressed(
        directory / "hud-sequences.npz",
        features=features,
        clip_ids=np.asarray(["a", "a", "a", "b", "b"]),
        times=np.asarray([0.0, 10.0, 11.0, 0.0, 1.0]),
        frame_refs=np.asarray([
            'a,"quoted"', "a#1", "a#2", "b#0", "b#1"]),
    )
    np.savez_compressed(
        tmp_path / "hud-world.npz",
        weights=np.zeros((43, 21)), bias=np.ones(21),
        feature_mean=np.zeros(43), feature_scale=np.ones(43),
        _format=np.asarray(["wwguide-hud-world-v1"]),
    )
    report = predict_hud_errors(directory, tmp_path / "hud-world.npz")
    assert report["frames"] == 2
    assert report["skipped_time_gap_transitions"] == 1
    with (tmp_path / "hud-review.csv").open(
            encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert rows
    assert all(len(row) == 10 for row in rows)
    # Frame references are user-controlled strings.  Put commas, quotes and a
    # newline into a frame reference and prove the CSV still parses as rows
    # with exactly ten columns.
    with np.load(directory / "hud-sequences.npz") as payload:
        stored = {key: payload[key] for key in payload.files}
    refs = [str(value) for value in stored["frame_refs"]]
    refs[1] = 'a, "quoted"\nnext'
    np.savez_compressed(directory / "hud-sequences.npz", **{
        **stored, "frame_refs": refs})
    predict_hud_errors(directory, tmp_path / "hud-world.npz")
    with (tmp_path / "hud-review.csv").open(
            encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert rows and all(len(row) == 10 for row in rows)
    assert any(row["frame_ref_start"].replace("\r\n", "\n") == 'a, "quoted"\nnext'
               or row["frame_ref_end"].replace("\r\n", "\n") == 'a, "quoted"\nnext'
               for row in rows)


def test_build_video_index_records_unreadable_clip_without_aborting(tmp_path):
    frames = _write_frames(tmp_path / "ok", "ok", [(10, 20, 30), (40, 50, 60)])
    manifest = tmp_path / "mixed.json"
    manifest.write_text(json.dumps({
        "clips": [
            {"id": "ok", "frames": frames, "authorized": True},
            {"id": "missing", "video": "does-not-exist.mp4", "authorized": True},
        ]
    }), encoding="utf-8")
    result = build_video_index(manifest, tmp_path / "out", diverse_count=1)
    assert result.feature_shape == (2, DESCRIPTOR_DIM)
    assert len(result.clips) == 2
    assert result.clips[0].error == ""
    assert result.clips[1].error


def test_video_cli_index_and_inspect(tmp_path, capsys):
    manifest = _manifest(tmp_path)
    output = tmp_path / "cli-index"
    code = main([
        "video-index", str(manifest), str(output),
        "--sample-fps", "1.0", "--max-frames", "10", "--diverse", "2",
    ])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["clips"] == 2
    assert payload["frames"] == 8
    assert payload["feature_shape"] == [8, DESCRIPTOR_DIM]
    assert payload["contrastive_pairs"] > 0

    code = main(["video-inspect", str(output / "index.json")])
    assert code == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["clips"] == 2
    assert summary["frames"] == 8

    code = main([
        "video-candidates", str(output / "index.json"),
        str(tmp_path / "cli-candidates"), "--pad-seconds", "1.0",
        "--merge-gap", "0.5", "--max-per-clip", "3",
    ])
    assert code == 0
    candidates = json.loads(capsys.readouterr().out)
    assert candidates["format"] == "wwguide-video-candidates-v1"
    assert candidates["totals"]["candidates"] == len(candidates["candidates"])


def test_video_hud_observations_are_label_free_and_frame_sized(tmp_path):
    from wwguide.rl.video_dataset import build_hud_observations

    manifest = _manifest(tmp_path)
    result = build_hud_observations(
        manifest, tmp_path / "hud", sample_fps=2.0, max_frames_per_clip=3)
    assert result.clips == 2
    assert result.frames == 6
    records = [
        json.loads(line) for line in
        (tmp_path / "hud" / "hud-observations.jsonl").read_text(
            encoding="utf-8").splitlines() if line.strip()
    ]
    assert len(records) == result.readable_frames
    assert all(len(record["observation"]) == 21 for record in records)
    assert all(record["source"] == "video_hud_unlabeled" for record in records)
    assert all("action" not in record for record in records)
    summary = json.loads(
        (tmp_path / "hud" / "hud-observations.json").read_text(encoding="utf-8"))
    assert summary["format"] == "wwguide-video-hud-observations-v1"
    assert "不含按键" in summary["note"]


def test_hud_audit_reports_coverage_and_ignores_corrupt_records(tmp_path):
    from wwguide.rl.video_dataset import audit_hud_observations

    directory = tmp_path / "hud"
    directory.mkdir()
    valid = [
        {"clip_id": "a", "observation": [0.0] * 21, "hud_visible": True,
         "input_visible": True, "current_index": 0},
        {"clip_id": "a", "observation": [1.0] * 21, "hud_visible": True,
         "input_visible": False, "current_index": 1},
        {"clip_id": "b", "observation": [0.5] * 21, "hud_visible": False,
         "input_visible": False, "current_index": -1},
    ]
    (directory / "hud-observations.jsonl").write_text(
        "\n".join(json.dumps(row) for row in valid)
        + "\nnot-json\n"
        + json.dumps({"clip_id": "bad", "observation": [0.0] * 20}) + "\n",
        encoding="utf-8")
    report = audit_hud_observations(directory)
    assert report["records"] == 5
    assert report["valid_records"] == 3
    assert report["invalid_records"] == 2
    assert report["clips"] == 2
    assert report["hud_visible_ratio"] == pytest.approx(2 / 3, abs=1e-4)
    assert report["team_reliable_ratio"] == pytest.approx(2 / 3, abs=1e-4)
    assert report["has_action_labels"] is False
    assert report["state_diversity"] is not None and report["state_diversity"] > 0
    assert report["readiness"] in {"insufficient", "review", "ready"}
    assert report["advice"]
    assert report["per_clip_quality"]["a"]["records"] == 2
    assert report["weakest_clip"]["clip_id"] == "b"
    assert report["weakest_clip"]["hud_visible_ratio"] == 0.0
    saved = json.loads((directory / "hud-audit.json").read_text(encoding="utf-8"))
    assert saved["valid_records"] == 3


def test_hud_sequences_use_sorted_adjacent_observations_without_labels(tmp_path):
    from wwguide.rl.video_dataset import build_hud_sequences

    directory = tmp_path / "hud"
    directory.mkdir()
    rows = [
        {"clip_id": "a", "time_seconds": 1.0, "frame_ref": "a#2",
         "observation": [1.0] * 21, "hud_visible": True},
        {"clip_id": "a", "time_seconds": 0.0, "frame_ref": "a#1",
         "observation": [0.0] * 21, "hud_visible": True},
        {"clip_id": "b", "time_seconds": 0.0, "frame_ref": "b#1",
         "observation": [0.5] * 21, "hud_visible": False},
    ]
    (directory / "hud-observations.jsonl").write_text(
        "\n".join(json.dumps(row) for row in rows) + "\nbad\n",
        encoding="utf-8")
    summary = build_hud_sequences(directory)
    assert summary["frames"] == 3 and summary["clips"] == 2
    assert summary["feature_dim"] == 43
    assert summary["has_action_labels"] is False
    with np.load(directory / "hud-sequences.npz") as payload:
        features = payload["features"]
        clip_ids = payload["clip_ids"].astype(str)
        refs = payload["frame_refs"].astype(str)
    assert features.shape == (3, 43)
    first = np.flatnonzero(clip_ids == "a")[0]
    second = np.flatnonzero(clip_ids == "a")[1]
    assert refs[first] == "a#1" and refs[second] == "a#2"
    assert np.allclose(features[first, 21:42], 0.0)
    assert np.allclose(features[second, 21:42], 1.0)
    assert features[second, 42] == 0.0


def test_hud_world_model_respects_clip_boundaries_and_reports_errors(tmp_path):
    from wwguide.rl.hud_world_model import (
        HudWorldConfig, predict_hud_errors, train_hud_world_model,
    )

    directory = tmp_path / "hud"
    directory.mkdir()
    rows = []
    for clip in ("a", "b", "c"):
        for step in range(4):
            rows.append({
                "clip_id": clip, "time_seconds": float(step),
                "frame_ref": f"{clip}#{step}",
                "observation": [float(step + (1 if clip == "c" else 0))] * 21,
                "hud_visible": True,
            })
    (directory / "hud-observations.jsonl").write_text(
        "\n".join(json.dumps(row) for row in rows), encoding="utf-8")
    from wwguide.rl.video_dataset import build_hud_sequences
    build_hud_sequences(directory)
    model = tmp_path / "hud-world.npz"
    result = train_hud_world_model(
        directory, model,
        HudWorldConfig(epochs=20, validation_fraction=0.34, seed=2))
    assert result.samples == 9  # three clips x three adjacent transitions
    assert result.validation_samples > 0
    assert result.evaluation_scope == "held_out_clips"
    assert result.validation_mse >= 0.0
    assert result.baseline_validation_mse >= 0.0
    assert isinstance(result.skill_vs_baseline, float)
    errors = predict_hud_errors(directory, model)
    assert errors["frames"] == 9
    assert errors["has_action_labels"] is False
    assert errors["high_error_segments"]
    for segment in errors["high_error_segments"]:
        assert set(segment) == {
            "clip_id", "frame_start", "frame_end", "peak_mse", "frames",
            "time_start", "time_end", "frame_ref_start", "frame_ref_end",
        }
        assert segment["frame_start"] <= segment["frame_end"]
        assert segment["frames"] >= 1
    assert all(row["clip_id"] in {"a", "b", "c"}
               for row in errors["highest_error_frames"])
    assert all("time_seconds" in row and "frame_ref" in row
               for row in errors["highest_error_frames"])
    assert (tmp_path / "hud-world-errors.json").exists()
    assert (tmp_path / "hud-review.csv").exists()
    review = (tmp_path / "hud-review.md").read_text(encoding="utf-8")
    assert "HUD 状态预测复核清单" in review
    assert "不是动作或奖励标签" in review
    assert "起始秒" in review and "帧引用" in review


def test_hud_world_errors_merge_adjacent_hot_frames_within_clip(tmp_path):
    from wwguide.rl.hud_world_model import predict_hud_errors

    directory = tmp_path / "hud"
    directory.mkdir()
    # Every transition has the same prediction error, so all seven belong to
    # the hot quantile.  Clip "a" has five transitions and clip "b" has two;
    # contiguous frames from different clips must never merge.
    features = []
    clip_ids = []
    for clip, count in (("a", 6), ("b", 3)):
        for index in range(count):
            features.append([6.0] * 43)
            clip_ids.append(clip)
    np.savez_compressed(
        directory / "hud-sequences.npz",
        features=np.asarray(features, dtype=np.float64),
        clip_ids=np.asarray(clip_ids),
    )
    np.savez_compressed(
        tmp_path / "hud-world.npz",
        weights=np.zeros((43, 21), dtype=np.float64),
        bias=np.zeros(21, dtype=np.float64),
        feature_mean=np.zeros(43, dtype=np.float64),
        feature_scale=np.ones(43, dtype=np.float64),
        _format=np.asarray(["wwguide-hud-world-v1"]),
    )
    report = predict_hud_errors(directory, tmp_path / "hud-world.npz")
    assert report["has_action_labels"] is False
    assert {row["clip_id"] for row in report["high_error_segments"]} == {
        "a", "b",
    }
    clip_a = next(row for row in report["high_error_segments"]
                  if row["clip_id"] == "a")
    assert (clip_a["frame_start"], clip_a["frame_end"]) == (0, 4)
    assert clip_a["frames"] == 5
    clip_b = next(row for row in report["high_error_segments"]
                  if row["clip_id"] == "b")
    assert (clip_b["frame_start"], clip_b["frame_end"]) == (6, 7)
    assert clip_b["frames"] == 2
    assert clip_a["time_start"] is None and clip_a["frame_ref_start"] == ""


def test_video_cli_rejects_unverified_manifest(tmp_path, capsys):
    manifest = _manifest(tmp_path, authorized=False)
    with pytest.raises(ValueError, match="authorized"):
        main(["video-index", str(manifest), str(tmp_path / "blocked")])
    capsys.readouterr()


def test_hud_state_map_is_deterministic_and_label_free(tmp_path, capsys):
    from wwguide.rl.hud_states import HudStateMapConfig, build_hud_state_map

    directory = tmp_path / "hud"
    directory.mkdir()
    rows = []
    for clip, values in (("a", (0.0, 1.0, 0.0, 1.0)),
                         ("b", (1.0, 0.0, 1.0, 0.0))):
        for step, value in enumerate(values):
            observation = [0.0] * 21
            observation[4:] = [value] * 17
            rows.append({
                "clip_id": clip, "time_seconds": float(step),
                "observation": observation, "hud_visible": True,
            })
    (directory / "hud-observations.jsonl").write_text(
        "\n".join(json.dumps(row) for row in rows), encoding="utf-8")
    first = build_hud_state_map(
        directory, tmp_path / "state-map",
        config=HudStateMapConfig(clusters=2, iterations=10, seed=3))
    second = build_hud_state_map(
        directory, None,
        config=HudStateMapConfig(clusters=2, iterations=10, seed=3))
    assert first["format"] == "wwguide-hud-state-map-v1"
    assert first["has_action_labels"] is False
    assert first["clusters_found"] == 2
    assert first["clusters"] == second["clusters"]
    assert all(row["frames"] >= 1 for row in first["clusters"])
    assert sum(row["frames"] for row in first["clusters"]) == 8
    assert (tmp_path / "state-map" / "hud-state-map.json").exists()
    assert "不是按键动作或奖励标签" in (
        tmp_path / "state-map" / "hud-state-map.md").read_text(encoding="utf-8")

    code = main([
        "video-hud-states", str(directory), str(tmp_path / "cli-state-map"),
        "--clusters", "2", "--iterations", "5", "--seed", "1",
    ])
    assert code == 0
    assert json.loads(capsys.readouterr().out)["clusters_found"] == 2


def test_visual_encoder_trains_validates_and_encodes_without_torch(tmp_path, capsys):
    from wwguide.rl.visual_pretrain import (
        VisualTrainConfig,
        encode_visual_index,
        encode_visual_features,
        evaluate_visual_encoder,
        load_visual_encoder,
        train_visual_encoder,
    )

    manifest = _manifest(tmp_path)
    index = tmp_path / "visual-index"
    build_video_index(manifest, index, diverse_count=2)
    model_path = tmp_path / "visual.npz"
    result = train_visual_encoder(
        index, model_path,
        VisualTrainConfig(embedding_dim=8, epochs=2, batch_size=4, seed=3))
    assert result.samples == 8
    assert result.train_pairs > 0
    assert result.validation_pairs == 0
    assert result.validation_clips == 0
    assert any("没有独立验证片段" in item for item in result.warnings)
    assert 0.0 <= result.retrieval_accuracy <= 1.0
    assert 0.0 <= result.phase_accuracy <= 1.0
    assert 0.0 <= result.phase_balanced_accuracy <= 1.0
    model = load_visual_encoder(model_path)
    features = np.load(index / "features.npz")["features"]
    embeddings = encode_visual_features(features, model)
    assert embeddings.shape == (8, 8)
    assert np.allclose(np.linalg.norm(embeddings, axis=1), 1.0, atol=1e-5)
    metrics = evaluate_visual_encoder(model_path, index)
    assert metrics["pairs"] > 0
    assert metrics["evaluated_pairs"] == metrics["pairs"]
    assert metrics["evaluation_scope"] == "training_clips"
    assert 0.0 <= metrics["retrieval_accuracy"] <= 1.0
    encoded = encode_visual_index(model_path, index, tmp_path / "encoded.npz")
    assert encoded["samples"] == 8
    with np.load(tmp_path / "encoded.npz") as payload:
        assert payload["embeddings"].shape == (8, 8)
        assert list(payload["clip_ids"]) == ["red"] * 4 + ["green"] * 4

    corrupt = tmp_path / "corrupt.npz"
    np.savez_compressed(corrupt, _format=np.asarray(["wrong"]), encoder=np.ones((2, 2)))
    with pytest.raises(ValueError, match="不是可用的视觉编码器"):
        load_visual_encoder(corrupt)

    output = tmp_path / "cli-visual.npz"
    code = main([
        "video-train", str(index), "--output", str(output),
        "--embedding-dim", "8", "--epochs", "2", "--batch-size", "4",
    ])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["embedding_dim"] == 8
    assert payload["train_pairs"] > 0
    assert main(["video-evaluate", str(output), str(index)]) == 0
    assert "retrieval_accuracy" in json.loads(capsys.readouterr().out)
    assert main([
        "video-encode", str(output), str(index), str(tmp_path / "cli-encoded.npz")
    ]) == 0
    assert json.loads(capsys.readouterr().out)["samples"] == 8


def test_visual_encoder_disjoint_validation_uses_only_training_negatives(tmp_path):
    from wwguide.rl.visual_pretrain import (
        VisualTrainConfig, _pairs_from_clip_split, _split_clips,
        evaluate_visual_encoder, train_visual_encoder,
    )

    manifest = _manifest(tmp_path)
    clips = json.loads(manifest.read_text(encoding="utf-8"))["clips"]
    blue_frames = _write_frames(
        tmp_path / "blue", "blue",
        [(200, 30, 30), (180, 40, 40), (160, 50, 50), (140, 60, 60)])
    clips.append({"id": "blue", "frames": blue_frames, "authorized": True})
    manifest.write_text(json.dumps({"clips": clips}), encoding="utf-8")
    index = tmp_path / "three-clip-index"
    build_video_index(manifest, index, diverse_count=3)
    with np.load(index / "features.npz") as payload:
        clip_ids = payload["clip_ids"].astype(str)
    train_clips, validation_clips = _split_clips(clip_ids, 0.34, 3)
    assert len(train_clips) >= 2 and len(validation_clips) >= 1
    assert not (train_clips & validation_clips)
    train_pairs = _pairs_from_clip_split(
        clip_ids, train_clips, train_clips, seed=3)
    validation_pairs = _pairs_from_clip_split(
        clip_ids, validation_clips, train_clips, seed=4)
    assert all(str(clip_ids[index]) in train_clips
               for index in train_pairs[2])
    assert all(str(clip_ids[index]) in train_clips
               for index in validation_pairs[2])
    assert all(str(clip_ids[index]) in validation_clips
               for index in validation_pairs[0])
    result = train_visual_encoder(
        index, tmp_path / "three.npz",
        VisualTrainConfig(embedding_dim=8, epochs=2, batch_size=4, seed=3,
                          validation_fraction=0.34))
    assert result.validation_clips >= 1
    assert result.validation_pairs > 0
    assert not any("没有独立验证片段" in item for item in result.warnings)
    metrics = evaluate_visual_encoder(tmp_path / "three.npz", index)
    assert metrics["evaluation_scope"] == "held_out_clips"
    assert 0 < metrics["evaluated_pairs"] <= metrics["pairs"]


def test_visual_encoder_handles_many_negative_clips_without_quadratic_lookup(
        tmp_path):
    from wwguide.rl.visual_pretrain import _pairs_from_clip_split

    clip_ids = np.asarray(
        [f"clip-{index:04d}" for index in range(4000)
         for _ in range(2)], dtype=str)
    train_clips = {f"clip-{index:04d}" for index in range(3000)}
    validation_clips = {f"clip-{index:04d}" for index in range(3000, 4000)}
    train_pairs = _pairs_from_clip_split(
        clip_ids, train_clips, train_clips, seed=3)
    validation_pairs = _pairs_from_clip_split(
        clip_ids, validation_clips, train_clips, seed=4)
    assert len(train_pairs[0]) == 3000
    assert len(validation_pairs[0]) == 1000
    assert all(str(clip_ids[index]) in train_clips
               for index in validation_pairs[2])


def test_visual_training_rejects_nonfinite_config_and_preserves_scope(tmp_path):
    from wwguide.rl.visual_pretrain import (
        VisualTrainConfig, train_visual_encoder,
    )

    manifest = _manifest(tmp_path)
    index = tmp_path / "scope-index"
    build_video_index(manifest, index, diverse_count=2)
    for invalid in (
        VisualTrainConfig(learning_rate=float("nan")),
        VisualTrainConfig(temperature=float("inf")),
        VisualTrainConfig(weight_decay=-1.0),
        VisualTrainConfig(validation_fraction=float("nan")),
        VisualTrainConfig(epochs=2.5),
    ):
        with pytest.raises(ValueError):
            train_visual_encoder(index, tmp_path / "bad.npz", invalid)

    result = train_visual_encoder(
        index, tmp_path / "two.npz",
        VisualTrainConfig(embedding_dim=8, epochs=2, batch_size=4, seed=3))
    assert result.evaluation_scope == "training_clips"
    with np.load(tmp_path / "two.npz", allow_pickle=False) as payload:
        metrics = json.loads(str(payload["metrics_json"][0]))
    assert metrics["evaluation_scope"] == "training_clips"


def test_held_out_evaluation_does_not_fall_back_to_training_pairs(tmp_path):
    from wwguide.rl.visual_pretrain import (
        VisualTrainConfig, evaluate_visual_encoder, train_visual_encoder,
    )

    manifest = _manifest(tmp_path)
    clips = json.loads(manifest.read_text(encoding="utf-8"))["clips"]
    clips.append({
        "id": "blue",
        "frames": _write_frames(
            tmp_path / "blue", "blue",
            [(200, 30, 30), (180, 40, 40), (160, 50, 50), (140, 60, 60)]),
        "authorized": True,
    })
    manifest.write_text(json.dumps({"clips": clips}), encoding="utf-8")
    index = tmp_path / "held-out-index"
    build_video_index(manifest, index, diverse_count=3)
    train_visual_encoder(
        index, tmp_path / "three.npz",
        VisualTrainConfig(embedding_dim=8, epochs=2, batch_size=4, seed=3,
                          validation_fraction=0.34))

    # Simulate an older/sampled pair file that happens to contain no held-out
    # pair.  Evaluation must report that the metric is unavailable, not quietly
    # report training-set retrieval as a held-out score.
    with np.load(index / "features.npz") as payload:
        clip_ids = payload["clip_ids"].astype(str)
    train_pair = next(
        index_in_clip for index_in_clip in range(len(clip_ids) - 1)
        if clip_ids[index_in_clip] == clip_ids[index_in_clip + 1])
    other = next(i for i, clip_id in enumerate(clip_ids)
                 if clip_id != clip_ids[train_pair])
    np.savez_compressed(
        index / "contrastive_pairs.npz",
        anchor=np.asarray([train_pair], dtype=np.int64),
        positive=np.asarray([train_pair + 1], dtype=np.int64),
        negative=np.asarray([other], dtype=np.int64),
    )
    metrics = evaluate_visual_encoder(tmp_path / "three.npz", index)
    assert metrics["evaluation_scope"] == "unavailable"
    assert metrics["evaluated_pairs"] == 0
    assert metrics["retrieval_accuracy"] is None
