"""Real CPU video indexing and training with synthetic local authorized media."""
import json

import cv2
import numpy as np

from tests.test_video_dataset import _write_frames
from wwguide.rl.hud_world_model import HudWorldConfig, train_hud_world_model
from wwguide.rl.video_dataset import (
    _read_groups, build_hud_observations, build_hud_sequences, build_video_index,
)
from wwguide.rl.visual_pretrain import (
    VisualTrainConfig, evaluate_visual_encoder, train_visual_encoder,
)


def _write_video(path):
    out = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), 8, (160, 90))
    assert out.isOpened()
    try:
        for n in range(64):
            frame = np.full((90, 160, 3), (n * 7 % 255, 35, 110), dtype=np.uint8)
            frame[12:36, (n * 3) % 120:(n * 3) % 120 + 28] = (40, 210, 220)
            out.write(frame)
    finally:
        out.release()


def _media(tmp_path, *, multiple):
    video = tmp_path / "recording.avi"
    _write_video(video)
    clips = [
        {"id": "video-start", "video": "recording.avi", "start_seconds": 0, "end_seconds": 3},
        {"id": "video-end", "video": "./recording.avi", "start_seconds": 4, "end_seconds": 7},
    ]
    if multiple:
        palette = [(40 + 10 * n, 180, 30) for n in range(6)]
        b1 = _write_frames(tmp_path / "b1", "b1", palette)
        b2 = _write_frames(tmp_path / "b2", "b2", palette[::-1])
        c1 = _write_frames(tmp_path / "c1", "c1", [(90, 30, 220)] * 6)
        c2 = _write_frames(tmp_path / "c2", "c2", [(200, 70, 20)] * 6)
        clips.extend([
            {"id": "recorded-a", "frames": b1, "source_id": "explicit-camera"},
            {"id": "recorded-b", "frames": b2, "source_id": "explicit-camera"},
            {"id": "shared-a", "frames": c1},
            {"id": "shared-b", "frames": [c1[0], *c2]},
        ])
    for clip in clips:
        clip.update(authorized=True, source="同一条宽泛备注，不是来源 ID")
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"clips": clips}), encoding="utf-8")
    return manifest


def _visual_config():
    return VisualTrainConfig(epochs=2, embedding_dim=8, batch_size=8,
                             validation_fraction=0.34, seed=3)


def test_one_recording_with_two_disjoint_slices_is_only_self_test(tmp_path):
    manifest = _media(tmp_path, multiple=False)
    index = tmp_path / "index"
    source = build_video_index(manifest, index, sample_fps=2)
    assert source.contrastive_pairs == 0  # no cross-source negatives are invented
    model = tmp_path / "visual.npz"
    result = train_visual_encoder(index, model, _visual_config())
    assert result.train_sources == 1 and result.validation_sources == 0
    assert result.train_pairs > 0 and result.validation_pairs == 0
    assert result.evaluation_scope == "training_clips"
    assert any("训练内自测，无独立验证" in note for note in result.warnings)
    evaluation = evaluate_visual_encoder(model, index)
    assert evaluation["evaluation_scope"] == "training_clips"
    assert "无独立验证" in evaluation["note"] and evaluation["evaluated_pairs"] > 0
    hud = tmp_path / "hud"
    build_hud_observations(manifest, hud, sample_fps=2)
    build_hud_sequences(hud)
    result = train_hud_world_model(hud, tmp_path / "hud-model.npz", HudWorldConfig(epochs=2))
    assert result.train_sources == 1 and result.validation_sources == 0
    assert result.evaluation_scope == "training_clips"
    assert result.validation_samples == 0


def test_grouped_sources_are_disjoint_in_both_trainers_and_visual_rechecks(tmp_path, monkeypatch):
    manifest = _media(tmp_path, multiple=True)
    index = tmp_path / "index"
    build_video_index(manifest, index, sample_fps=2)
    model = tmp_path / "visual.npz"
    from wwguide.rl import visual_pretrain as visual
    applied = []
    original_builder = visual._temporal_pairs

    def checked_pairs(clips, active, allowed_negative, **options):
        groups = options["source_groups"]
        pairs = original_builder(clips, active, allowed_negative, **options)
        for anchor, positive, negative in zip(*pairs):
            assert clips[anchor] == clips[positive]
            assert clips[anchor] in active
            assert clips[negative] in allowed_negative
            assert groups[clips[anchor]] != groups[clips[negative]]
        applied.append((set(active), set(allowed_negative)))
        return pairs

    monkeypatch.setattr(visual, "_temporal_pairs", checked_pairs)
    result = train_visual_encoder(index, model, _visual_config())
    assert applied[0][0] == applied[0][1]
    assert not applied[1][0] & applied[0][0] and applied[1][1] == applied[0][0]
    assert (result.train_sources, result.validation_sources) == (2, 1)
    assert result.validation_pairs and result.evaluation_scope == "held_out_clips"
    with np.load(index / "features.npz", allow_pickle=False) as p:
        original_data = {name: p[name] for name in p.files}
        clips = p["clip_ids"]
        groups = _read_groups(p, clips, p["frame_refs"])
        raw = p["features"]
    assert groups["video-start"] == groups["video-end"]
    assert groups["recorded-a"] == groups["recorded-b"]
    assert groups["shared-a"] == groups["shared-b"]
    assert len(set(groups.values())) == 3  # shared notes must not merge them
    with np.load(model, allow_pickle=False) as p:
        train, valid = p["train_clip_ids"], p["validation_clip_ids"]
        assert not {groups[c] for c in train} & {groups[c] for c in valid}
        assert np.allclose(p["feature_mean"], raw[np.isin(clips, train)].mean(axis=0), atol=1e-5)
        assert str(tmp_path) not in str(p["metrics_json"][0])
        assert json.loads(str(p["metrics_json"][0]))["model_path"] == model.name
    assert evaluate_visual_encoder(model, index)["evaluation_scope"] == "held_out_clips"

    hud = tmp_path / "hud"
    build_hud_observations(manifest, hud, sample_fps=2)
    build_hud_sequences(hud)
    hud_model = tmp_path / "hud-model.npz"
    hud_result = train_hud_world_model(hud, hud_model, HudWorldConfig(epochs=2, seed=3))
    assert (hud_result.train_sources, hud_result.validation_sources) == (2, 1)
    assert hud_result.validation_samples and hud_result.evaluation_scope == "held_out_clips"
    with np.load(hud_model, allow_pickle=False) as p:
        assert not {groups[c] for c in p["train_clip_ids"]} & {
            groups[c] for c in p["validation_clip_ids"]}
        assert json.loads(str(p["_metrics_json"][0]))["model_path"] == hud_model.name

    # Reusing the clip IDs cannot make reshaped provenance an independent holdout.
    changed_groups = dict(groups)
    changed_groups[str(valid[0])] = groups[str(train[0])]
    original_data["source_groups_json"] = np.asarray([json.dumps(changed_groups)])
    np.savez_compressed(index / "features.npz", **original_data)
    metrics = evaluate_visual_encoder(model, index)
    assert metrics["evaluation_scope"] == "unavailable"
    assert metrics["retrieval_accuracy"] is None
