"""NumPy-only temporal contrastive pretraining for indexed combat video.

This module learns a compact visual encoder from adjacent-frame pairs produced
by :mod:`wwguide.rl.video_dataset`.  It deliberately trains on *visual*
structure only; no keyboard or combat-action label is invented.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
import math
from pathlib import Path
import random
from typing import Any

import numpy as np

from wwguide.rl.archive import write_npz
from wwguide.rl.video_dataset import (_read_limits, _split_recordings, _temporal_pairs,
                                     _training_source_groups)


MODEL_FORMAT = "wwguide-visual-contrastive-v1"


@dataclass
class VisualTrainConfig:
    embedding_dim: int = 32
    epochs: int = 40
    batch_size: int = 128
    learning_rate: float = 0.02
    temperature: float = 0.2
    weight_decay: float = 1e-4
    validation_fraction: float = 0.2
    seed: int = 7


@dataclass
class VisualTrainResult:
    samples: int
    train_pairs: int
    validation_pairs: int
    embedding_dim: int
    loss: float
    retrieval_accuracy: float
    retrieval_margin: float
    phase_accuracy: float
    phase_balanced_accuracy: float
    phase_macro_f1: float
    validation_clips: int
    evaluation_scope: str = "training_clips"
    warnings: list[str] | None = None
    model_path: str = ""
    split_basis: str = "recording_source"
    train_sources: int = 0
    validation_sources: int = 0


def _source_fingerprint(features: np.ndarray, clips: np.ndarray, times: np.ndarray,
                        refs: np.ndarray, groups: dict[str, str], limits: np.ndarray) -> str:
    # Bind evaluation to the actual trained source/index even when another
    # index has the same clip IDs. Do not persist file references in the model.
    digest = hashlib.sha256()
    digest.update(json.dumps([clips.tolist(), refs.tolist(), groups],
                             sort_keys=True).encode("utf-8"))
    for array in (features, times, limits):
        contiguous = np.ascontiguousarray(array, dtype="<f8")
        if contiguous.nbytes:
            digest.update(memoryview(contiguous).cast("B"))
    return digest.hexdigest()


def _training_only_pairs(clips: np.ndarray, times: np.ndarray, limits: np.ndarray,
                         refs: np.ndarray) -> tuple[np.ndarray, ...]:
    """Within-clip distant-frame references for explicitly non-independent runs."""
    by_clip: dict[str, list[int]] = {}
    for n, clip in enumerate(clips):
        by_clip.setdefault(str(clip), []).append(n)
    anchors, positives, negatives = [], [], []
    for indices in by_clip.values():
        for left, right in zip(indices[:-1], indices[1:]):
            if not 0.0 < times[right] - times[left] <= min(limits[left], limits[right]) + 1e-6:
                continue
            for other in (indices[-1], indices[0]):
                if (other not in (left, right)
                        and min(abs(times[other] - times[left]), abs(times[other] - times[right]))
                        > max(limits[left], limits[right], limits[other])
                        and (not refs[other] or refs[other] not in (refs[left], refs[right]))):
                    anchors.append(left)
                    positives.append(right)
                    negatives.append(other)
                    break
            if len(anchors) == 100000:
                return tuple(np.asarray(a, dtype=np.int64)
                             for a in (anchors, positives, negatives))
    return tuple(np.asarray(a, dtype=np.int64)
                 for a in (anchors, positives, negatives))


def _l2_normalize(values: np.ndarray) -> np.ndarray:
    values = np.asarray(values, dtype=np.float64)
    norms = np.linalg.norm(values, axis=1, keepdims=True)
    safe = norms > 1e-9
    return np.divide(values, norms, out=np.zeros_like(values), where=safe)


def _softmax(logits: np.ndarray) -> np.ndarray:
    logits = np.asarray(logits, dtype=np.float64)
    if not np.all(np.isfinite(logits)):
        raise ValueError("softmax 输入包含 NaN 或无穷大")
    shifted = logits - np.max(logits, axis=1, keepdims=True)
    values = np.exp(shifted)
    return values / np.maximum(np.sum(values, axis=1, keepdims=True), 1e-12)


def _split_clips(clip_ids: np.ndarray, fraction: float,
                 seed: int) -> tuple[set[str], set[str]]:
    clips = sorted({str(item) for item in clip_ids})
    # A disjoint validation split needs at least two training clips (so
    # training negatives never come from validation) and one held-out clip.
    if len(clips) < 3 or fraction <= 0.0:
        return set(clips), set()
    rng = random.Random(seed)
    shuffled = list(clips)
    rng.shuffle(shuffled)
    validation_count = max(1, int(round(len(shuffled) * fraction)))
    validation_count = min(validation_count, len(shuffled) - 1)
    return set(shuffled[validation_count:]), set(shuffled[:validation_count])


def _prepare_features(features: np.ndarray, train_mask: np.ndarray
                      ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    values = np.asarray(features, dtype=np.float64)
    if values.ndim != 2 or values.shape[1] == 0:
        raise ValueError("features 必须是非空二维数组")
    if values.shape[0] == 0:
        raise ValueError("features 至少需要一帧")
    mask = np.asarray(train_mask, dtype=bool)
    if mask.shape != (values.shape[0],):
        raise ValueError("训练掩码长度必须与特征行数一致")
    if not np.all(np.isfinite(values)):
        raise ValueError("features 包含 NaN 或无穷大")
    reference = values[mask] if np.any(mask) else values
    mean = np.mean(reference, axis=0)
    scale = np.std(reference, axis=0)
    scale = np.where(scale < 1e-6, 1.0, scale)
    prepared = (values - mean) / scale
    return prepared, mean, scale


def _index_sample_fps(directory: Path) -> float:
    """Read and validate the sampling cadence used for temporal pairs."""
    try:
        payload = json.loads((directory / "index.json").read_text(encoding="utf-8"))
        sample_fps = float(payload["sample_fps"])
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
        raise ValueError(f"无法读取视觉索引的 sample_fps：{exc}") from exc
    if not math.isfinite(sample_fps) or sample_fps <= 0.0:
        raise ValueError("视觉索引的 sample_fps 必须是有限正数")
    return sample_fps


def _pair_subset(anchor: np.ndarray, positive: np.ndarray, negative: np.ndarray,
                 clip_ids: np.ndarray, allowed: set[str]) -> tuple[np.ndarray, ...]:
    mask = np.asarray([
        str(clip_ids[a]) in allowed and str(clip_ids[p]) in allowed
        and str(clip_ids[n]) in allowed
        for a, p, n in zip(anchor, positive, negative)
    ], dtype=bool)
    return anchor[mask], positive[mask], negative[mask]


def _pairs_from_clip_split(clip_ids: np.ndarray, anchor_clips: set[str],
                           negative_clips: set[str], *, seed: int,
                           max_pairs: int = 100000,
                           times: np.ndarray | None = None,
                           max_gap_seconds: float | None = None
                           ) -> tuple[np.ndarray, ...]:
    if times is not None and len(clip_ids) != len(times):
        raise ValueError("times 必须与 clip_ids 长度一致")
    groups: dict[str, list[int]] = {}
    for index, clip_id in enumerate(clip_ids):
        groups.setdefault(str(clip_id), []).append(index)
    negative_groups = {
        clip_id: groups[clip_id] for clip_id in sorted(negative_clips)
        if groups.get(clip_id)
    }
    candidates: list[tuple[int, int, str]] = []
    for clip_id in sorted(anchor_clips):
        indices = groups.get(clip_id, [])
        for anchor, positive in zip(indices[:-1], indices[1:]):
            if (times is not None and max_gap_seconds is not None
                    and float(times[positive] - times[anchor])
                    > float(max_gap_seconds) + 1e-6):
                continue
            candidates.append((anchor, positive, clip_id))
    if not candidates or not negative_groups:
        empty = np.zeros(0, dtype=np.int64)
        return empty, empty.copy(), empty.copy()
    rng = np.random.default_rng(seed)
    if len(candidates) > max_pairs:
        selected = rng.choice(len(candidates), size=max_pairs, replace=False)
        candidates = [candidates[int(index)] for index in selected]
    anchors: list[int] = []
    positives: list[int] = []
    negatives: list[int] = []
    for anchor, positive, clip_id in candidates:
        other_ids = [key for key in negative_groups if key != clip_id]
        if not other_ids:
            continue
        other_id = other_ids[int(rng.integers(len(other_ids)))]
        choices = negative_groups[other_id]
        anchors.append(anchor)
        positives.append(positive)
        negatives.append(int(rng.choice(choices)))
    return (np.asarray(anchors, dtype=np.int64),
            np.asarray(positives, dtype=np.int64),
            np.asarray(negatives, dtype=np.int64))


def _contrastive_batch(x_anchor: np.ndarray, x_positive: np.ndarray,
                       x_negative: np.ndarray, encoder: np.ndarray,
                       temperature: float) -> tuple[float, np.ndarray]:
    if temperature <= 0.0 or not math.isfinite(temperature):
        raise ValueError("temperature 必须是有限正数")
    if not (len(x_anchor) == len(x_positive) == len(x_negative)):
        raise ValueError("对比批次三个数组的长度必须一致")
    if len(x_anchor) == 0:
        raise ValueError("对比批次不能为空")
    za = _l2_normalize(x_anchor @ encoder)
    zp = _l2_normalize(x_positive @ encoder)
    zn = _l2_normalize(x_negative @ encoder)
    positive_logit = np.sum(za * zp, axis=1) / temperature
    negative_logit = np.sum(za * zn, axis=1) / temperature
    logits = np.stack([positive_logit, negative_logit], axis=1)
    probabilities = _softmax(logits)
    loss = float(-np.mean(np.log(np.maximum(probabilities[:, 0], 1e-12))))

    d_logits = probabilities.copy()
    d_logits[:, 0] -= 1.0
    d_logits /= len(x_anchor)
    d_positive = d_logits[:, 0:1] / temperature
    d_negative = d_logits[:, 1:2] / temperature
    d_za = d_positive * zp + d_negative * zn
    d_zp = d_positive * za
    d_zn = d_negative * za

    def through_normalization(raw: np.ndarray, normalized: np.ndarray,
                              gradient: np.ndarray) -> np.ndarray:
        norm = np.linalg.norm(raw, axis=1, keepdims=True)
        projection = np.sum(gradient * normalized, axis=1, keepdims=True)
        safe = norm > 1e-9
        result = gradient - normalized * projection
        return np.divide(result, norm, out=np.zeros_like(result), where=safe)

    raw_a = x_anchor @ encoder
    raw_p = x_positive @ encoder
    raw_n = x_negative @ encoder
    grad = (x_anchor.T @ through_normalization(raw_a, za, d_za)
            + x_positive.T @ through_normalization(raw_p, zp, d_zp)
            + x_negative.T @ through_normalization(raw_n, zn, d_zn))
    return loss, grad


def _retrieval_metrics(anchor_features: np.ndarray,
                       positive_features: np.ndarray,
                       negative_features: np.ndarray,
                       encoder: np.ndarray) -> tuple[float, float]:
    za = _l2_normalize(anchor_features @ encoder)
    zp = _l2_normalize(positive_features @ encoder)
    zn = _l2_normalize(negative_features @ encoder)
    positive_similarity = np.sum(za * zp, axis=1)
    negative_similarity = np.sum(za * zn, axis=1)
    accuracy = float(np.mean(positive_similarity > negative_similarity))
    margin = float(np.mean(positive_similarity - negative_similarity))
    return accuracy, margin


def _phase_metrics(train_features: np.ndarray, train_labels: np.ndarray,
                   validation_features: np.ndarray,
                   validation_labels: np.ndarray,
                   *, seed: int) -> tuple[float, float, float]:
    if (len(train_features) == 0 or len(train_labels) == 0
            or len(validation_features) == 0 or len(validation_labels) == 0):
        return 0.0, 0.0, 0.0
    rng = np.random.default_rng(seed)
    weights = rng.normal(0.0, 0.01, (train_features.shape[1], 3))
    bias = np.zeros(3, dtype=np.float64)
    labels = np.clip(np.asarray(train_labels, dtype=np.int64), 0, 2)
    for _epoch in range(120):
        logits = train_features @ weights + bias
        probabilities = _softmax(logits)
        target = np.eye(3)[labels]
        difference = (probabilities - target) / max(1, len(train_features))
        weights -= 0.2 * (train_features.T @ difference + 1e-4 * weights)
        bias -= 0.2 * np.sum(difference, axis=0)
    predicted = np.argmax(validation_features @ weights + bias, axis=1)
    accuracy = float(np.mean(predicted == validation_labels))
    recalls: list[float] = []
    f1_scores: list[float] = []
    for label in range(3):
        expected = validation_labels == label
        actual = predicted == label
        if np.any(expected):
            recalls.append(float(np.sum(expected & actual) / np.sum(expected)))
        true_positive = int(np.sum(expected & actual))
        false_positive = int(np.sum(~expected & actual))
        false_negative = int(np.sum(expected & ~actual))
        denominator = 2 * true_positive + false_positive + false_negative
        if denominator:
            f1_scores.append(2.0 * true_positive / denominator)
    balanced = float(np.mean(recalls)) if recalls else 0.0
    macro_f1 = float(np.mean(f1_scores)) if f1_scores else 0.0
    return accuracy, balanced, macro_f1


def train_visual_encoder(index_dir: str | Path, output_path: str | Path,
                         config: VisualTrainConfig | None = None
                         ) -> VisualTrainResult:
    """Train and save a temporal contrastive visual encoder."""
    settings = config or VisualTrainConfig()
    for name in ("epochs", "batch_size", "embedding_dim"):
        value = getattr(settings, name)
        if isinstance(value, bool) or int(value) != value:
            raise ValueError(f"视觉编码器的 {name} 必须是整数")
    if settings.epochs < 1 or settings.batch_size < 1:
        raise ValueError("视觉编码器的 epochs 和 batch_size 必须大于 0")
    if settings.embedding_dim < 2:
        raise ValueError("视觉编码器的 embedding_dim 至少为 2")
    if (not math.isfinite(float(settings.learning_rate))
            or settings.learning_rate <= 0.0):
        raise ValueError("视觉编码器的学习率必须是有限正数")
    if (not math.isfinite(float(settings.temperature))
            or settings.temperature <= 0.0):
        raise ValueError("视觉编码器的温度必须是有限正数")
    if (not math.isfinite(float(settings.weight_decay))
            or settings.weight_decay < 0.0):
        raise ValueError("视觉编码器的 weight_decay 必须是非负有限数字")
    if not math.isfinite(float(settings.validation_fraction)):
        raise ValueError("视觉编码器的 validation_fraction 必须是有限数字")
    if not 0.0 <= float(settings.validation_fraction) <= 0.5:
        raise ValueError("视觉编码器的 validation_fraction 必须在 0 到 0.5 之间")
    directory = Path(index_dir)
    with np.load(directory / "features.npz", allow_pickle=False) as data:
        features = np.asarray(data["features"], dtype=np.float64)
        clip_ids = np.asarray(data["clip_ids"]).astype(str)
        phases = np.asarray(data["phases"]).astype(str)
        times = np.asarray(data["times"], dtype=np.float64)
        groups, source_known, refs = _training_source_groups(data, clip_ids)
        limits = _read_limits(data, len(clip_ids), 1.5 / _index_sample_fps(directory))
    with np.load(directory / "contrastive_pairs.npz", allow_pickle=False) as pairs:
        anchor = np.asarray(pairs["anchor"], dtype=np.int64)
        positive = np.asarray(pairs["positive"], dtype=np.int64)
        negative = np.asarray(pairs["negative"], dtype=np.int64)
    if not (len(anchor) == len(positive) == len(negative)):
        raise ValueError("contrastive_pairs 数组长度不一致")
    if (len(features) != len(clip_ids) or len(features) != len(phases)
            or len(features) != len(times)):
        raise ValueError("视觉索引的特征、片段、相位和时间数组长度不一致")
    if times.ndim != 1 or not np.all(np.isfinite(times)):
        raise ValueError("视觉索引的时间数组无效")
    if features.ndim != 2 or len(features) == 0:
        raise ValueError("视觉索引没有可训练的特征")
    if not np.all(np.isfinite(features)):
        raise ValueError("视觉索引特征包含 NaN 或无穷大")
    if (np.any(anchor < 0) or np.any(positive < 0) or np.any(negative < 0)
            or np.any(anchor >= len(features))
            or np.any(positive >= len(features))
            or np.any(negative >= len(features))):
        raise ValueError("视觉索引的对比样本索引越界")
    for anchor_index, positive_index, negative_index in zip(anchor, positive, negative):
        if clip_ids[anchor_index] != clip_ids[positive_index]:
            raise ValueError("视觉索引的对比样本正例不属于同一片段")
        if clip_ids[anchor_index] == clip_ids[negative_index]:
            raise ValueError("视觉索引的对比样本负例与锚点属于同一片段")
    train_clips, validation_clips = _split_recordings(
        clip_ids, groups, settings.validation_fraction, settings.seed, min_train_sources=2)
    train_pairs = _temporal_pairs(clip_ids, train_clips, train_clips, seed=settings.seed,
                                  times=times, max_gap_seconds=limits, source_groups=groups)
    validation_pairs = _temporal_pairs(
        clip_ids, validation_clips, train_clips, seed=settings.seed + 1,
        times=times, max_gap_seconds=limits, source_groups=groups)
    if not len(train_pairs[0]) or (validation_clips and not len(validation_pairs[0])):
        # A source containing only discontinuous or isolated frames cannot
        # provide a validation metric. Use all data for self-test instead.
        train_clips, validation_clips = set(groups), set()
        train_pairs = _temporal_pairs(
            clip_ids, train_clips, train_clips, seed=settings.seed,
            times=times, max_gap_seconds=limits, source_groups=groups)
        validation_pairs = tuple(np.zeros(0, dtype=np.int64) for _ in range(3))
    if not len(train_pairs[0]) and len(set(groups.values())) == 1:
        train_pairs = _training_only_pairs(clip_ids, times, limits, refs)
    if not len(train_pairs[0]):
        raise ValueError("没有可用的时间对比样本：请增加同一片段内足够连续且能拉开时间距离的帧，"
                         "或添加另一段独立的授权录像")
    train_mask = np.asarray([str(item) in train_clips for item in clip_ids])
    prepared, mean, scale = _prepare_features(features, train_mask)
    
    rng = np.random.default_rng(settings.seed)
    encoder = rng.normal(
        0.0, np.sqrt(2.0 / prepared.shape[1]),
        (prepared.shape[1], max(2, int(settings.embedding_dim))),
    )
    first_moment = np.zeros_like(encoder)
    second_moment = np.zeros_like(encoder)
    step = 0
    last_loss = 0.0
    for _epoch in range(max(1, int(settings.epochs))):
        order = rng.permutation(len(train_pairs[0]))
        for start in range(0, len(order), max(1, int(settings.batch_size))):
            batch = order[start:start + max(1, int(settings.batch_size))]
            a, p, n = train_pairs
            loss, gradient = _contrastive_batch(
                prepared[a[batch]], prepared[p[batch]], prepared[n[batch]],
                encoder, max(1e-3, float(settings.temperature)))
            gradient += settings.weight_decay * encoder
            step += 1
            first_moment = 0.9 * first_moment + 0.1 * gradient
            second_moment = 0.999 * second_moment + 0.001 * gradient * gradient
            corrected_first = first_moment / (1.0 - 0.9 ** step)
            corrected_second = second_moment / (1.0 - 0.999 ** step)
            encoder -= settings.learning_rate * corrected_first / (
                np.sqrt(corrected_second) + 1e-8)
            last_loss = loss

    evaluation_scope = ("held_out_clips" if len(validation_pairs[0])
                        else "training_clips")
    evaluation_pairs = validation_pairs if len(validation_pairs[0]) else train_pairs
    retrieval_accuracy, retrieval_margin = _retrieval_metrics(
        prepared[evaluation_pairs[0]], prepared[evaluation_pairs[1]],
        prepared[evaluation_pairs[2]], encoder)
    phase_map = {"quiet": 0, "transition": 1, "burst": 2}
    known = np.asarray([label in phase_map for label in phases])
    train_label_mask = np.asarray([
        str(clip) in train_clips and bool(ok)
        for clip, ok in zip(clip_ids, known)
    ])
    validation_label_mask = np.asarray([
        str(clip) in validation_clips and bool(ok)
        for clip, ok in zip(clip_ids, known)
    ])
    train_labels = np.asarray(
        [phase_map[str(label)] for label in phases[train_label_mask]],
        dtype=np.int64)
    validation_labels = np.asarray(
        [phase_map[str(label)] for label in phases[validation_label_mask]],
        dtype=np.int64)
    embeddings = _l2_normalize(prepared @ encoder)
    phase_accuracy, phase_balanced, phase_f1 = _phase_metrics(
        embeddings[train_label_mask], train_labels,
        embeddings[validation_label_mask], validation_labels,
        seed=settings.seed)
    warnings: list[str] = []
    if len(validation_pairs[0]) == 0:
        warnings.append("没有独立验证片段：训练内自测，无独立验证；"
                        "独立视觉检索至少需要两个训练录像来源与一个留出来源")
        if not source_known:
            warnings.append("旧索引没有完整录像来源证据，建议按原有授权清单重建索引")
        elif len(set(groups.values())) == 1:
            warnings.append("单一录像来源：只用同片段中明显隔远的帧作训练内参照")
    if len(validation_labels) == 0:
        warnings.append("没有独立验证片段的弱相位标签，相位探针记为 0")
    result = VisualTrainResult(
        samples=int(len(features)),
        train_pairs=int(len(train_pairs[0])),
        validation_pairs=int(len(validation_pairs[0])),
        embedding_dim=int(encoder.shape[1]),
        loss=float(last_loss),
        retrieval_accuracy=retrieval_accuracy,
        retrieval_margin=retrieval_margin,
        phase_accuracy=phase_accuracy,
        phase_balanced_accuracy=phase_balanced,
        phase_macro_f1=phase_f1,
        validation_clips=len(validation_clips),
        evaluation_scope=evaluation_scope,
        train_sources=len({groups[c] for c in train_clips}) if source_known else 0,
        validation_sources=len({groups[c] for c in validation_clips}),
        split_basis="recording_source" if source_known else "unverified_origin",
        warnings=warnings,
    )
    target = Path(output_path)
    result.model_path = str(target)
    write_npz(
        target,
        _format=np.asarray([MODEL_FORMAT]),
        encoder=encoder.astype(np.float32),
        feature_mean=mean.astype(np.float32),
        feature_scale=scale.astype(np.float32),
        embedding_dim=np.asarray([encoder.shape[1]], dtype=np.int64),
        temperature=np.asarray([settings.temperature], dtype=np.float32),
        train_clip_ids=np.asarray(sorted(train_clips), dtype=str),
        validation_clip_ids=np.asarray(sorted(validation_clips), dtype=str),
        index_fingerprint=np.asarray([_source_fingerprint(features, clip_ids, times, refs,
                                                         groups, limits)]),
        metrics_json=np.asarray([json.dumps({**asdict(result), "model_path": target.name},
                                            ensure_ascii=False)]),
    )
    return result


def load_visual_encoder(path: str | Path) -> dict[str, Any]:
    """Strictly validate a saved visual encoder before use."""
    try:
        with np.load(Path(path), allow_pickle=False) as payload:
            format_value = str(np.asarray(payload["_format"]).reshape(-1)[0])
            if format_value != MODEL_FORMAT:
                raise ValueError(f"不是可用的视觉编码器：{format_value}")
            encoder = np.asarray(payload["encoder"], dtype=np.float64)
            mean = np.asarray(payload["feature_mean"], dtype=np.float64)
            scale = np.asarray(payload["feature_scale"], dtype=np.float64)
            dimension = int(np.asarray(payload["embedding_dim"]).reshape(-1)[0])
            temperature = float(
                np.asarray(payload["temperature"]).reshape(-1)[0])
            train_clip_ids = (
                [str(item) for item in payload["train_clip_ids"]]
                if "train_clip_ids" in payload else []
            )
            validation_clip_ids = (
                [str(item) for item in payload["validation_clip_ids"]]
                if "validation_clip_ids" in payload else []
            )
            fingerprint = (str(payload["index_fingerprint"].reshape(-1)[0])
                           if "index_fingerprint" in payload else "")
    except (OSError, ValueError, KeyError, IndexError, TypeError) as exc:
        raise ValueError(f"无法读取视觉编码器：{exc}") from exc
    if encoder.ndim != 2 or encoder.shape[1] != dimension or dimension < 2:
        raise ValueError("视觉编码器形状无效")
    if mean.shape != (encoder.shape[0],) or scale.shape != (encoder.shape[0],):
        raise ValueError("视觉编码器归一化参数形状无效")
    if not all(np.all(np.isfinite(item)) for item in (encoder, mean, scale)):
        raise ValueError("视觉编码器包含 NaN 或无穷大")
    if not np.isfinite(temperature) or temperature <= 0.0:
        raise ValueError("视觉编码器温度无效")
    if np.any(scale <= 0.0):
        raise ValueError("视觉编码器缩放值必须为正数")
    if encoder.shape[0] != mean.shape[0] or encoder.shape[0] < 1:
        raise ValueError("视觉编码器特征维度无效")
    if encoder.shape[0] != 192:
        raise ValueError(
            f"视觉编码器特征维度应为 192，实际为 {encoder.shape[0]}")
    if len(set(train_clip_ids)) != len(train_clip_ids) or len(
            set(validation_clip_ids)) != len(validation_clip_ids):
        raise ValueError("视觉编码器的片段 id 列表包含重复项")
    if set(train_clip_ids) & set(validation_clip_ids):
        raise ValueError("视觉编码器的训练片段与验证片段重叠")
    return {
        "encoder": encoder,
        "feature_mean": mean,
        "feature_scale": scale,
        "embedding_dim": dimension,
        "temperature": temperature,
        "train_clip_ids": train_clip_ids,
        "validation_clip_ids": validation_clip_ids,
        "index_fingerprint": fingerprint,
    }


def encode_visual_features(features: np.ndarray, model: dict[str, Any]) -> np.ndarray:
    values = np.asarray(features, dtype=np.float64)
    if values.ndim != 2 or values.shape[1] != model["feature_mean"].shape[0]:
        raise ValueError("视觉特征维度与编码器不匹配")
    if not np.all(np.isfinite(values)):
        raise ValueError("视觉特征包含 NaN 或无穷大")
    prepared = (values - model["feature_mean"]) / model["feature_scale"]
    return _l2_normalize(prepared @ model["encoder"]).astype(np.float32)


def evaluate_visual_encoder(model_path: str | Path, index_dir: str | Path
                            ) -> dict[str, Any]:
    """Report independent retrieval only for the exact source-verified holdout."""
    model = load_visual_encoder(model_path)
    directory = Path(index_dir)
    with np.load(directory / "features.npz", allow_pickle=False) as data:
        raw = np.asarray(data["features"], dtype=np.float64)
        clips = np.asarray(data["clip_ids"]).astype(str)
        times = np.asarray(data["times"], dtype=np.float64)
        groups, source_known, refs = _training_source_groups(data, clips)
        limits = _read_limits(data, len(clips), 1.5 / _index_sample_fps(directory))
    if (raw.ndim != 2 or raw.shape != (len(clips), len(model["feature_mean"]))
            or times.shape != (len(clips),) or not np.all(np.isfinite(raw))):
        raise ValueError("视觉索引的特征维度或时间与编码器不匹配")
    train = set(model.get("train_clip_ids") or [])
    validation = set(model.get("validation_clip_ids") or [])
    with np.load(directory / "contrastive_pairs.npz", allow_pickle=False) as stored:
        anchor, positive, negative = (np.asarray(stored[name], dtype=np.int64)
                                      for name in ("anchor", "positive", "negative"))
    if (not (anchor.ndim == positive.ndim == negative.ndim == 1)
            or not len(anchor) == len(positive) == len(negative)):
        raise ValueError("contrastive_pairs 数组长度不一致")
    if any(np.any((array < 0) | (array >= len(clips))) for array in (anchor, positive, negative)):
        raise ValueError("视觉索引的对比样本索引越界")
    if np.any(clips[anchor] != clips[positive]) or np.any(clips[anchor] == clips[negative]):
        raise ValueError("视觉索引的正例或负例片段不符合要求")
    fingerprint = model.get("index_fingerprint")
    matches = bool(fingerprint and fingerprint == _source_fingerprint(
        raw, clips, times, refs, groups, limits))
    common = {"pairs": int(len(anchor)), "clips": len(groups),
              "split_basis": "recording_source" if source_known else "unverified_origin"}

    def unavailable(note: str) -> dict[str, Any]:
        return {**common, "evaluated_pairs": 0, "evaluation_scope": "unavailable",
                "retrieval_accuracy": None, "retrieval_margin": None, "note": note}

    clip_sources = np.asarray([groups[str(c)] for c in clips])
    if validation:
        if (not matches or not source_known or not train
                or not (validation | train) <= groups.keys()
                or {groups[c] for c in validation} & {groups[c] for c in train}):
            return unavailable("无法证明当前索引的训练与留出录像独立；"
                               "请用原索引验证，或重新按录像来源训练")
        mask = (np.isin(clips[anchor], list(validation))
                & np.isin(clips[positive], list(validation))
                & np.isin(clips[negative], list(train))
                & (clip_sources[anchor] != clip_sources[negative]))
        if not np.any(mask):
            return unavailable("当前索引没有合格的留出源对比对，拒绝退回训练集评估")
        pairs = anchor[mask], positive[mask], negative[mask]
        scope = "held_out_clips"
    else:
        if fingerprint and not matches:
            return unavailable("当前索引与模型训练索引不同，不能复现训练内自测")
        if matches and len(set(groups.values())) == 1:
            pairs = _training_only_pairs(clips, times, limits, refs)
        else:
            mask = clip_sources[anchor] != clip_sources[negative]
            pairs = anchor[mask], positive[mask], negative[mask]
        if not len(pairs[0]):
            return unavailable("当前索引没有合格的时间对比样本")
        scope = "training_clips"
    features = (raw - model["feature_mean"]) / model["feature_scale"]
    accuracy, margin = _retrieval_metrics(
        features[pairs[0]], features[pairs[1]], features[pairs[2]], model["encoder"])
    return {
        **common, "evaluated_pairs": int(len(pairs[0])),
        "evaluation_scope": scope, "retrieval_accuracy": accuracy, "retrieval_margin": margin,
        "note": ("留出录像检索，不代表战斗操作准确率" if validation else
                 "训练内自测，无独立验证；检索不代表战斗操作准确率"),
    }


def encode_visual_index(model_path: str | Path, index_dir: str | Path,
                        output_path: str | Path) -> dict[str, Any]:
    """Encode all indexed frames for downstream stage/event classifiers."""
    model = load_visual_encoder(model_path)
    directory = Path(index_dir)
    with np.load(directory / "features.npz", allow_pickle=False) as data:
        features = np.asarray(data["features"], dtype=np.float64)
        clip_ids = np.asarray(data["clip_ids"]).astype(str)
        phases = np.asarray(data["phases"]).astype(str)
        times = np.asarray(data["times"], dtype=np.float32)
        frame_refs = np.asarray(data["frame_refs"]).astype(str)
    if (len(features) != len(clip_ids) or len(features) != len(phases)
            or len(features) != len(times) or len(features) != len(frame_refs)):
        raise ValueError("视觉索引的帧级数组长度不一致")
    embeddings = encode_visual_features(features, model)
    target = Path(output_path)
    write_npz(
        target,
        embeddings=embeddings,
        clip_ids=clip_ids,
        phases=phases,
        times=times,
        frame_refs=frame_refs,
        _format=np.asarray(["wwguide-visual-embeddings-v1"]),
    )
    return {
        "output_path": str(target),
        "samples": int(len(embeddings)),
        "embedding_dim": int(embeddings.shape[1]),
    }
