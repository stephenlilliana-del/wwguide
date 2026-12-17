"""NumPy-only next-state prediction for unlabeled HUD video sequences.

The predictor learns how observable HUD state changes over time.  It never
claims that a predicted change was caused by a particular key press.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
import csv
import io
import json
import math
from pathlib import Path
import random
from typing import Any

import numpy as np

from wwguide.rl.archive import write_npz
from wwguide.rl.video_dataset import _split_recordings, _training_source_groups


MODEL_FORMAT = "wwguide-hud-world-v1"


@dataclass
class HudWorldConfig:
    epochs: int = 40
    learning_rate: float = 0.02
    weight_decay: float = 1e-4
    validation_fraction: float = 0.2
    seed: int = 7

    def __post_init__(self) -> None:
        for name in ("epochs",):
            value = getattr(self, name)
            if not isinstance(value, int) or isinstance(value, bool) or value < 1:
                raise ValueError("epochs 必须是正整数")
        if not math.isfinite(self.learning_rate) or self.learning_rate <= 0.0:
            raise ValueError("learning_rate 必须是有限正数")
        if not math.isfinite(self.weight_decay) or self.weight_decay < 0.0:
            raise ValueError("weight_decay 必须是非负有限数")
        if (not math.isfinite(self.validation_fraction)
                or not 0.0 <= self.validation_fraction <= 0.5):
            raise ValueError("validation_fraction 必须在 0 到 0.5 之间")


@dataclass
class HudWorldResult:
    samples: int
    train_samples: int
    validation_samples: int
    feature_dim: int
    target_dim: int
    train_mse: float
    validation_mse: float
    validation_mae: float
    baseline_validation_mse: float
    skill_vs_baseline: float
    validation_clips: int
    evaluation_scope: str
    model_path: str = ""
    warnings: list[str] | None = None
    split_basis: str = "recording_source"
    train_sources: int = 0
    validation_sources: int = 0


def _load_sequences(path: str | Path) -> tuple[np.ndarray, np.ndarray]:
    source = Path(path)
    if source.is_dir():
        source = source / "hud-sequences.npz"
    if not source.exists():
        raise FileNotFoundError(f"找不到 HUD 时序文件：{source}")
    try:
        with np.load(source, allow_pickle=False) as payload:
            features = np.asarray(payload["features"], dtype=np.float64)
            clip_ids = np.asarray(payload["clip_ids"]).astype(str)
    except (OSError, KeyError, ValueError) as exc:
        raise ValueError("HUD 时序文件格式无效") from exc
    if features.ndim != 2 or features.shape[1] != 43:
        raise ValueError("HUD 时序特征必须是 43 维")
    if clip_ids.shape != (features.shape[0],):
        raise ValueError("片段 id 数量与特征行数不一致")
    if not np.all(np.isfinite(features)):
        raise ValueError("HUD 时序特征包含 NaN 或无穷大")
    return features, clip_ids


def _load_sequence_context(path: str | Path, count: int
                           ) -> tuple[list[float | None], list[str]]:
    """Load optional timestamps and source references for review reports."""
    source = Path(path)
    if source.is_dir():
        source = source / "hud-sequences.npz"
    times: list[float | None] = [None] * count
    refs: list[str] = [""] * count
    try:
        with np.load(source, allow_pickle=False) as payload:
            if "times" in payload:
                raw_times = np.asarray(payload["times"], dtype=np.float64)
                if raw_times.shape == (count,):
                    for index, value in enumerate(raw_times):
                        numeric = float(value)
                        if math.isfinite(numeric):
                            times[index] = round(numeric, 3)
            if "frame_refs" in payload:
                raw_refs = np.asarray(payload["frame_refs"]).astype(str)
                if raw_refs.shape == (count,):
                    refs = [str(value) for value in raw_refs]
    except (OSError, KeyError, ValueError, TypeError):
        # Older sequence files may not carry context.  The model can still be
        # evaluated, and the report simply omits unavailable location fields.
        pass
    return times, refs


def _split(features: np.ndarray, clip_ids: np.ndarray, fraction: float,
           seed: int) -> tuple[np.ndarray, np.ndarray, set[str]]:
    clips = sorted(set(str(item) for item in clip_ids))
    if len(clips) < 2 or fraction <= 0.0:
        return np.arange(len(features)), np.zeros(0, dtype=np.int64), set()
    rng = random.Random(seed)
    shuffled = list(clips)
    rng.shuffle(shuffled)
    count = min(max(1, int(round(len(shuffled) * fraction))), len(shuffled) - 1)
    held_out = set(shuffled[:count])
    train = np.asarray([index for index, clip in enumerate(clip_ids)
                        if str(clip) not in held_out], dtype=np.int64)
    validation = np.asarray([index for index, clip in enumerate(clip_ids)
                             if str(clip) in held_out], dtype=np.int64)
    return train, validation, held_out


def train_hud_world_model(sequences: str | Path, output: str | Path,
                          config: HudWorldConfig | None = None) -> HudWorldResult:
    """Fit a linear next-state predictor on adjacent frames of each clip."""
    config = config or HudWorldConfig()
    features, clip_ids = _load_sequences(sequences)
    # A transition is valid only inside one clip.  Rows at a clip boundary are
    # excluded rather than predicting the next clip's first state.
    times, _refs = _load_sequence_context(sequences, len(features))
    source = Path(sequences)
    if source.is_dir():
        source = source / "hud-sequences.npz"
    with np.load(source, allow_pickle=False) as payload:
        groups, source_known, _ = _training_source_groups(payload, clip_ids)
    usable = [
        index for index in range(len(features) - 1)
        if clip_ids[index] == clip_ids[index + 1]
        and not (
            times[index] is not None and times[index + 1] is not None
            and times[index + 1] - times[index] > 1.5)
    ]
    if len(usable) < 2:
        raise ValueError("至少需要 2 个同片段的相邻帧才能训练下一状态预测器")
    usable_array = np.asarray(usable, dtype=np.int64)
    inputs = features[usable_array]
    targets = features[usable_array + 1, :21]
    training_clips, held_out = _split_recordings(
        clip_ids[usable_array], groups, config.validation_fraction, config.seed,
        min_train_sources=1)
    valid_mask = np.isin(clip_ids[usable_array], sorted(held_out))
    validation = np.flatnonzero(valid_mask)
    train = np.flatnonzero(~valid_mask)
    if len(train) == 0:
        raise ValueError("没有训练片段")
    mean = np.mean(inputs[train], axis=0)
    scale = np.std(inputs[train], axis=0)
    scale = np.where(scale < 1e-6, 1.0, scale)
    train_x = (inputs[train] - mean) / scale
    weights = np.zeros((43, 21), dtype=np.float64)
    bias = np.mean(targets[train], axis=0)
    for _ in range(config.epochs):
        prediction = train_x @ weights + bias
        residual = prediction - targets[train]
        gradient = train_x.T @ residual / max(1, len(train))
        weights -= config.learning_rate * (
            gradient + config.weight_decay * weights)
        bias -= config.learning_rate * np.mean(residual, axis=0)
    train_prediction = train_x @ weights + bias
    train_mse = float(np.mean((train_prediction - targets[train]) ** 2))
    validation_mse = 0.0
    validation_mae = 0.0
    baseline_mse = 0.0
    if len(validation):
        validation_x = (inputs[validation] - mean) / scale
        prediction = validation_x @ weights + bias
        residual = prediction - targets[validation]
        validation_mse = float(np.mean(residual ** 2))
        validation_mae = float(np.mean(np.abs(residual)))
        baseline_residual = (
            inputs[validation, :21] - targets[validation])
        baseline_mse = float(np.mean(baseline_residual ** 2))
    skill_vs_baseline = (
        (baseline_mse - validation_mse) / baseline_mse
        if baseline_mse > 1e-12 else 0.0)
    target = Path(output)
    warnings = []
    if not len(validation):
        warnings.append("没有独立验证片段：训练内自测，无独立验证")
        if not source_known:
            warnings.append("旧时序没有完整录像来源证据，建议重建 HUD 序列")
    elif skill_vs_baseline <= 0.0:
        warnings.append("状态预测器未优于“保持现状”基线，暂不建议用于筛选复核帧")
    result = HudWorldResult(
        samples=len(inputs), train_samples=len(train),
        validation_samples=len(validation), feature_dim=43, target_dim=21,
        train_mse=train_mse, validation_mse=validation_mse,
        validation_mae=validation_mae,
        baseline_validation_mse=baseline_mse,
        skill_vs_baseline=skill_vs_baseline,
        validation_clips=len(held_out),
        evaluation_scope=("held_out_clips" if len(validation)
                          else "training_clips"),
        model_path=str(target), warnings=warnings,
        split_basis="recording_source" if source_known else "unverified_origin",
        train_sources=len({groups[c] for c in training_clips}) if source_known else 0,
        validation_sources=len({groups[c] for c in held_out}))
    write_npz(
        target, weights=weights, bias=bias, feature_mean=mean,
        feature_scale=scale, _format=np.asarray([MODEL_FORMAT]),
        train_clip_ids=np.asarray(sorted(training_clips), dtype=str),
        validation_clip_ids=np.asarray(sorted(held_out), dtype=str),
        _metrics_json=np.asarray([json.dumps({**asdict(result), "model_path": target.name},
                                             ensure_ascii=False)]),
    )
    return result


def predict_hud_errors(sequences: str | Path, model_path: str | Path
                       ) -> dict[str, Any]:
    """Return per-frame prediction error for prioritizing human review."""
    features, clip_ids = _load_sequences(sequences)
    times, refs = _load_sequence_context(sequences, len(features))
    try:
        with np.load(model_path, allow_pickle=False) as payload:
            weights = np.asarray(payload["weights"], dtype=np.float64)
            bias = np.asarray(payload["bias"], dtype=np.float64)
            mean = np.asarray(payload["feature_mean"], dtype=np.float64)
            scale = np.asarray(payload["feature_scale"], dtype=np.float64)
            fmt = str(payload["_format"].reshape(-1)[0])
    except (OSError, KeyError, ValueError, IndexError, TypeError) as exc:
        raise ValueError("HUD 世界模型文件无效") from exc
    if (fmt != MODEL_FORMAT or weights.shape != (43, 21)
            or bias.shape != (21,)
            or not np.all(np.isfinite(weights))
            or not np.all(np.isfinite(bias))):
        raise ValueError("HUD 世界模型形状或格式不匹配")
    if (mean.shape != (43,) or scale.shape != (43,)
            or not np.all(np.isfinite(mean)) or not np.all(np.isfinite(scale))
            or np.any(np.abs(scale) < 1e-9)):
        raise ValueError("HUD 世界模型归一化参数无效")
    errors = []
    skipped_time_gaps = 0
    for index in range(len(features) - 1):
        if clip_ids[index] != clip_ids[index + 1]:
            continue
        if (times[index] is not None and times[index + 1] is not None
                and times[index + 1] - times[index] > 1.5):
            skipped_time_gaps += 1
            continue
        normalized = (features[index] - mean) / scale
        prediction = normalized @ weights + bias
        error = float(np.mean((prediction - features[index + 1, :21]) ** 2))
        errors.append({
            "index": index, "clip_id": str(clip_ids[index]),
            "mse": round(error, 6),
            "time_seconds": times[index],
            "frame_ref": refs[index],
        })
    errors.sort(key=lambda row: (-row["mse"], row["index"]))
    by_time = sorted(errors, key=lambda row: row["index"])
    if by_time:
        values = np.asarray([row["mse"] for row in by_time])
        cutoff = float(np.quantile(values, 0.8))
        hot = [row for row in by_time if row["mse"] >= cutoff]
        segments: list[dict[str, Any]] = []
        for row in hot:
            if (segments and row["clip_id"] == segments[-1]["clip_id"]
                    and row["index"] <= segments[-1]["frame_end"] + 1):
                segments[-1]["frame_end"] = row["index"]
                segments[-1]["peak_mse"] = max(
                    segments[-1]["peak_mse"], row["mse"])
                segments[-1]["frames"] += 1
                if row["time_seconds"] is not None:
                    segments[-1]["time_end"] = row["time_seconds"]
                if row["frame_ref"]:
                    segments[-1]["frame_ref_end"] = row["frame_ref"]
            else:
                segments.append({
                    "clip_id": row["clip_id"],
                    "frame_start": row["index"],
                    "frame_end": row["index"],
                    "peak_mse": row["mse"],
                    "frames": 1,
                    "time_start": row["time_seconds"],
                    "time_end": row["time_seconds"],
                    "frame_ref_start": row["frame_ref"],
                    "frame_ref_end": row["frame_ref"],
                })
    else:
        segments = []
    report = {
        "format": "wwguide-hud-world-errors-v1",
        "evaluation_scope": "review_only",
        "note": "逐帧复核排序包含训练样本，不是独立验证结果",
        "frames": len(errors),
        "skipped_time_gap_transitions": skipped_time_gaps,
        "highest_error_frames": errors[:20],
        "high_error_segments": sorted(
            segments, key=lambda row: -row["peak_mse"])[:20],
        "has_action_labels": False,
    }
    target = Path(model_path)
    report_path = target.with_name("hud-world-errors.json")
    report_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        lines = [
            "# HUD 状态预测复核清单",
            "",
            "以下帧仅按无标签下一状态预测误差排序，不是动作或奖励标签。",
            "请人工查看对应片段，确认是否为阶段转换、菜单遮挡或识别失败。",
            "",
            "## 连续高误差段",
            "",
            "| 排名 | 片段 | 起始秒 | 结束秒 | 起始帧引用 | 结束帧引用 | 帧数 | 峰值 MSE |",
            "|---:|---|---:|---:|---|---|---:|---:|",
        ]
        for rank, segment in enumerate(
                report["high_error_segments"][:20], 1):
            start_time = (f"{segment['time_start']:.3f}"
                          if segment.get("time_start") is not None else "—")
            end_time = (f"{segment['time_end']:.3f}"
                        if segment.get("time_end") is not None else "—")
            lines.append(
                f"| {rank} | {segment['clip_id']} | {start_time} | "
                f"{end_time} | {segment.get('frame_ref_start') or '—'} | "
                f"{segment.get('frame_ref_end') or '—'} | "
                f"{segment['frames']} | {segment['peak_mse']:.6f} |")
        lines.extend([
            "",
            "## 单帧误差排名",
            "",
            "| 排名 | 片段 | 秒 | 帧索引 | 帧引用 | 预测 MSE |",
            "|---:|---|---:|---:|---|---:|",
        ])
        for rank, row in enumerate(errors[:20], 1):
            time_text = (f"{row['time_seconds']:.3f}"
                         if row.get("time_seconds") is not None else "—")
            lines.append(
                f"| {rank} | {row['clip_id']} | {time_text} | {row['index']} | "
                f"{row.get('frame_ref') or '—'} | {row['mse']:.6f} |")
        target.with_name("hud-review.md").write_text(
            "\n".join(lines) + "\n", encoding="utf-8")
        csv_buffer = io.StringIO(newline="")
        writer = csv.writer(csv_buffer, lineterminator="\n")
        writer.writerow([
            "rank", "clip_id", "time_start_seconds", "time_end_seconds",
            "frame_start", "frame_end", "frame_ref_start", "frame_ref_end",
            "frames", "peak_mse",
        ])
        for rank, segment in enumerate(
                report["high_error_segments"][:20], 1):
            writer.writerow([
                rank, segment["clip_id"],
                segment.get("time_start", ""),
                segment.get("time_end", ""),
                segment["frame_start"], segment["frame_end"],
                segment.get("frame_ref_start", ""),
                segment.get("frame_ref_end", ""),
                segment["frames"], f"{segment['peak_mse']:.6f}",
            ])
        target.with_name("hud-review.csv").write_text(
            csv_buffer.getvalue(), encoding="utf-8-sig")
    except OSError:
        pass
    return report
