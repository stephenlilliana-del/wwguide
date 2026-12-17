"""Unsupervised HUD state clusters for unlabeled combat footage.

The module summarizes observable states and transitions.  It does not infer
which key was pressed or assign rewards.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import math
from pathlib import Path
from typing import Any

import numpy as np


REPORT_FORMAT = "wwguide-hud-state-map-v1"


@dataclass(frozen=True)
class HudStateMapConfig:
    clusters: int = 8
    iterations: int = 20
    seed: int = 7
    min_cluster_fraction: float = 0.01

    def __post_init__(self) -> None:
        if (not isinstance(self.clusters, int) or isinstance(self.clusters, bool)
                or self.clusters < 1):
            raise ValueError("clusters 必须是正整数")
        if (not isinstance(self.iterations, int)
                or isinstance(self.iterations, bool) or self.iterations < 1):
            raise ValueError("iterations 必须是正整数")
        if (not math.isfinite(self.min_cluster_fraction)
                or not 0.0 <= self.min_cluster_fraction <= 1.0):
            raise ValueError("min_cluster_fraction 必须在 0 到 1 之间")


def _load_observations(path: str | Path
                       ) -> tuple[np.ndarray, np.ndarray, np.ndarray, list[dict[str, Any]]]:
    source = Path(path)
    if source.is_dir():
        source = source / "hud-observations.jsonl"
    if not source.exists():
        raise FileNotFoundError(f"找不到 HUD 观测文件：{source}")
    values: list[list[float]] = []
    clips: list[str] = []
    times: list[float] = []
    records: list[dict[str, Any]] = []
    for raw in source.read_text(encoding="utf-8", errors="replace").splitlines():
        if not raw.strip():
            continue
        try:
            item = json.loads(raw)
            if not isinstance(item, dict):
                continue
            observation = np.asarray(item["observation"], dtype=np.float64)
            if observation.shape != (21,) or not np.all(np.isfinite(observation)):
                continue
            time_value = float(item.get("time_seconds", 0.0))
            if not math.isfinite(time_value):
                continue
        except (KeyError, TypeError, ValueError, json.JSONDecodeError):
            continue
        values.append([float(value) for value in observation])
        clips.append(str(item.get("clip_id") or "unknown"))
        times.append(time_value)
        records.append(item)
    if not values:
        raise ValueError("没有可用的 HUD 观测")
    return (np.asarray(values, dtype=np.float64), np.asarray(clips),
            np.asarray(times, dtype=np.float64), records)


def _kmeans(values: np.ndarray, count: int, iterations: int,
            seed: int) -> tuple[np.ndarray, np.ndarray, float]:
    """Deterministic k-means++ initialization followed by Lloyd iterations."""
    rng = np.random.default_rng(seed)
    count = min(count, len(values))
    centers = [values[int(rng.integers(len(values)))]]
    distances = np.sum((values - centers[0]) ** 2, axis=1)
    for _ in range(1, count):
        total = float(np.sum(distances))
        if total <= 1e-12:
            index = int(rng.integers(len(values)))
        else:
            index = int(rng.choice(len(values),
                                   p=distances / total))
        centers.append(values[index])
        distances = np.minimum(
            distances, np.sum((values - centers[-1]) ** 2, axis=1))
    center_matrix = np.stack(centers)
    labels = np.zeros(len(values), dtype=np.int64)
    inertia = 0.0
    for _ in range(iterations):
        distances = np.sum(
            (values[:, None, :] - center_matrix[None, :, :]) ** 2, axis=2)
        labels = np.argmin(distances, axis=1).astype(np.int64)
        inertia = float(np.mean(np.min(distances, axis=1)))
        updated = center_matrix.copy()
        for cluster in range(count):
            members = values[labels == cluster]
            if len(members):
                updated[cluster] = np.mean(members, axis=0)
        if np.allclose(updated, center_matrix, rtol=0.0, atol=1e-6):
            center_matrix = updated
            break
        center_matrix = updated
    return labels, center_matrix, inertia


def build_hud_state_map(observations: str | Path,
                        output_dir: str | Path | None = None,
                        *, config: HudStateMapConfig | None = None) -> dict[str, Any]:
    """Cluster observable HUD states and summarize transitions by clip."""
    config = config or HudStateMapConfig()
    values, clips, times, records = _load_observations(observations)
    if len(values) < 2:
        raise ValueError("至少需要 2 条 HUD 观测")
    # HUD visibility/current index are useful context, but the state map is
    # built from the continuous gameplay fields only.
    features = values[:, 4:]
    labels, centers, inertia = _kmeans(
        features, config.clusters, config.iterations, config.seed)
    count = int(len(centers))
    fractions = [
        float(np.mean(labels == cluster)) for cluster in range(count)
    ]
    transitions: dict[tuple[int, int], int] = {}
    for index in range(len(labels) - 1):
        if clips[index] != clips[index + 1]:
            continue
        if times[index + 1] - times[index] > 5.0:
            continue
        key = (int(labels[index]), int(labels[index + 1]))
        transitions[key] = transitions.get(key, 0) + 1
    clusters = []
    for cluster in range(count):
        mask = labels == cluster
        cluster_times = times[mask]
        clusters.append({
            "id": cluster,
            "frames": int(np.sum(mask)),
            "fraction": round(fractions[cluster], 6),
            "mean_observation": [round(float(value), 6)
                                 for value in np.mean(values[mask], axis=0)],
            "mean_time_seconds": round(float(np.mean(cluster_times)), 3),
            "min_time_seconds": round(float(np.min(cluster_times)), 3),
            "max_time_seconds": round(float(np.max(cluster_times)), 3),
            "rare": bool(fractions[cluster] < config.min_cluster_fraction),
            "clips": sorted(set(str(clip) for clip in clips[mask])),
        })
    transitions_rows = [
        {"from": source, "to": target, "count": amount}
        for (source, target), amount in sorted(
            transitions.items(), key=lambda item: (-item[1], item[0]))
    ]
    report = {
        "format": REPORT_FORMAT,
        "frames": int(len(values)),
        "clips": len(set(str(clip) for clip in clips)),
        "clusters_requested": config.clusters,
        "clusters_found": count,
        "inertia": round(inertia, 6),
        "clusters": clusters,
        "transitions": transitions_rows,
        "has_action_labels": False,
        "note": "无标签 HUD 状态聚类；簇与转移不是按键动作或奖励",
    }
    if output_dir is not None:
        target = Path(output_dir)
        target.mkdir(parents=True, exist_ok=True)
        (target / "hud-state-map.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        lines = [
            "# HUD 状态地图",
            "",
            "以下簇只表示可见 HUD 状态相似，不是按键动作或奖励标签。",
            "",
            "| 簇 | 帧数 | 占比 | 出现片段 | 是否稀有 |",
            "|---:|---:|---:|---|---|",
        ]
        for row in clusters:
            lines.append(
                f"| {row['id']} | {row['frames']} | {row['fraction']:.1%} | "
                f"{', '.join(row['clips'])} | {'是' if row['rare'] else '否'} |")
        lines.extend([
            "",
            "## 常见转移",
            "",
            "| 从 | 到 | 次数 |",
            "|---:|---:|---:|",
        ])
        for row in transitions_rows[:30]:
            lines.append(f"| {row['from']} | {row['to']} | {row['count']} |")
        (target / "hud-state-map.md").write_text(
            "\n".join(lines) + "\n", encoding="utf-8")
    return report
