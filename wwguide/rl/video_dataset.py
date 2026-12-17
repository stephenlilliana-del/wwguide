"""Build a rights-aware visual index for authorized combat clips.

Public gameplay videos rarely carry synchronized key labels.  Treating frames
as if they contained keyboard actions creates noisy supervision.  This module
therefore produces *visual* data only:

* compact descriptors with explicit HUD-region features,
* robust temporal activity and candidate event segments,
* pseudo phase labels (quiet/burst/transition), never action labels,
* temporal contrastive pairs for self-supervised encoder pretraining,
* deterministic diverse-clip selection for human review or annotation.

The caller supplies a manifest of local files they are allowed to process.
No downloader, login, captcha bypass or platform-specific extractor lives
here.  Action labels remain the job of ``--rl-demo`` and other synchronized
human recordings.
"""

from __future__ import annotations

from array import array
from collections import deque
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import hashlib
import json
import math
import os
import random
from pathlib import Path
from typing import Any, Callable, Iterator, Sequence
from zipfile import BadZipFile, ZipFile

import numpy as np

try:  # keep importing the RL package possible on minimal machines
    import cv2  # type: ignore
except ImportError:  # pragma: no cover - exercised only without OpenCV
    cv2 = None  # type: ignore

from wwguide.file_io import atomic_output
from wwguide.rl.archive import write_npz
from wwguide.vision.state import read_frame
from wwguide.vision.layout import Layout
from wwguide.rl.features import LIVE_OBSERVATION_DIM, encode_game_state


INDEX_FORMAT = "wwguide-video-index-v1"
MANIFEST_FORMAT = "wwguide-video-manifest-v1"
DESCRIPTOR_DIM = 16 * 9 + 3 * 12 + 4 + 4 + 3 + 1
ProgressCallback = Callable[[int, int, int], None]


def _write_json(target: Path, payload: dict[str, Any]) -> None:
    with atomic_output(target) as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2, allow_nan=False)


def _markdown_cell(value: object) -> str:
    return (str(value).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace("|", "&#124;")
            .replace("\r", " ").replace("\n", " "))


@dataclass
class VideoClipSpec:
    """One local clip or ordered image sequence from a user manifest."""

    clip_id: str
    frames: list[Path] | None = None
    video: Path | None = None
    start_seconds: float = 0.0
    end_seconds: float | None = None
    authorized: bool = False
    source: str = ""
    labels: dict[str, Any] | None = None
    key_events: list[dict[str, Any]] | None = None
    source_id: str = ""
    effective_fps: float | None = None
    unreadable_frames: int = 0
    gap_limit_seconds: float | None = None


@dataclass
class FrameRecord:
    clip_id: str
    time_seconds: float
    feature: np.ndarray
    activity: float = 0.0
    phase: str = "quiet"
    frame_ref: str = ""


@dataclass
class ClipIndex:
    clip_id: str
    source: str
    authorized: bool
    frame_count: int
    duration_seconds: float
    sample_fps: float
    feature_start: int
    feature_end: int
    segments: list[dict[str, Any]]
    labels: dict[str, Any]
    key_events: list[dict[str, Any]]
    error: str = ""
    source_id: str = ""
    reached_frame_limit: bool = False
    unreadable_frames: int = 0
    gap_limit_seconds: float | None = None


@dataclass
class DatasetBuildResult:
    output_dir: str
    clips: list[ClipIndex]
    feature_shape: tuple[int, int]
    contrastive_pairs: int
    diverse_clips: list[str]


@dataclass
class HudObservationResult:
    output_dir: str
    clips: int
    frames: int
    readable_frames: int
    invalid_frames: int

    failed_clips: int = 0
    capped_clips: int = 0


def _source_groups(clip_ids: Sequence[str], frame_refs: Sequence[str],
                   source_ids: dict[str, str]) -> dict[str, str]:
    """Keep clips sharing any frame, video or recording identifier together."""
    parents: dict[str, str] = {}
    owners: dict[tuple[str, str], str] = {}

    def root(clip: str) -> str:
        parents.setdefault(clip, clip)
        while parents[clip] != clip:
            parents[clip] = parents[parents[clip]]
            clip = parents[clip]
        return clip

    def join(clip: str, key: tuple[str, str]) -> None:
        first = root(owners.setdefault(key, clip))
        second = root(clip)
        if first != second:
            parents[max(first, second)] = min(first, second)

    for clip, source_id in source_ids.items():
        if source_id:
            join(clip, ("source", source_id))
    if len(clip_ids) != len(frame_refs):
        raise ValueError("片段编号与帧引用的数量不一致")
    for clip_id, frame_ref in zip(clip_ids, frame_refs):
        clip = str(clip_id)
        parents.setdefault(clip, clip)
        ref = str(frame_ref)
        if ref:
            path, marker, number = ref.rpartition("#frame=")
            if marker and number.isdecimal() and path:
                ref = path
            join(clip, ("file", os.path.normcase(os.path.normpath(ref))))
    return {clip: root(clip) for clip in parents}


@dataclass
class _HudRow:
    clip_id: str
    values: np.ndarray
    time: float
    frame_ref: str
    source_id: str
    hud: bool
    control: bool
    current_index: int
    gap_limit: float


def _hud_path(path: str | Path) -> Path:
    source = Path(path)
    return source / "hud-observations.jsonl" if source.is_dir() else source


def _iter_hud(path: str | Path) -> Iterator[_HudRow | None]:
    source = _hud_path(path)
    if not source.is_file():
        raise FileNotFoundError(f"找不到 HUD 观测文件：{source}")
    with source.open(encoding="utf-8-sig", errors="replace") as handle:
        for raw in handle:
            if not raw.strip():
                continue
            try:
                item = json.loads(raw)
                if not isinstance(item, dict):
                    raise ValueError("观测必须是对象")
                values = np.asarray(item["observation"], dtype=np.float64)
                if (values.shape != (LIVE_OBSERVATION_DIM,)
                        or not np.all(np.isfinite(values))
                        or np.max(np.abs(values)) > np.finfo(np.float32).max / 2):
                    raise ValueError("观测必须包含 21 个有限值")
                clip_id = item.get("clip_id")
                stamp = item.get("time_seconds")
                if (not isinstance(clip_id, str) or not clip_id.strip()
                        or isinstance(stamp, bool)):
                    raise ValueError("片段名或时间戳无效")
                if stamp is not None:
                    stamp = float(stamp)
                    if not math.isfinite(stamp) or stamp < 0.0:
                        raise ValueError("时间戳无效")
                sample_fps = item.get("sample_fps")
                if sample_fps is not None:
                    _sampling_interval(sample_fps)
                    sample_fps = float(sample_fps)
                gap_limit = float(item.get("gap_limit_seconds", 1.5 / sample_fps if sample_fps else 1.5))
                if not math.isfinite(gap_limit) or gap_limit <= 0:
                    raise ValueError("时间间隔无效")
                hud = item.get("hud_visible", False)
                control = item.get("input_visible", False)
                current = item.get("current_index", -1)
                if (not isinstance(hud, bool) or not isinstance(control, bool)
                        or type(current) is not int or current not in (-1, 0, 1, 2)):
                    raise ValueError("HUD 标记或在场槽位无效")
                row = _HudRow(
                    clip_id.strip(), values, np.nan if stamp is None else stamp,
                    str(item.get("frame_ref") or ""), str(item.get("source_id") or ""),
                    hud, control, current, gap_limit)
            except (KeyError, TypeError, ValueError, OverflowError, RecursionError):
                yield None
            else:
                yield row


@dataclass
class _HudTable:
    values: np.ndarray
    clips: np.ndarray
    times: np.ndarray
    refs: np.ndarray
    visible: np.ndarray
    adjacent: np.ndarray
    limits: np.ndarray
    source_ids: dict[str, str]
    invalid: int


def _time_neighbors(clips: np.ndarray, times: np.ndarray,
                    gap_limit: float | np.ndarray = 1.5) -> np.ndarray:
    gaps = np.diff(times)
    return ((clips[:-1] == clips[1:]) & np.isfinite(gaps)
            & (gaps > 0.0) & (gaps <= gap_limit + 1e-6))


def _hud_table(path: str | Path) -> _HudTable:
    values = array("f")
    times = array("d")
    visible = bytearray()
    clips: list[str] = []
    refs: list[str] = []
    names: dict[str, str] = {}
    source_ids: dict[str, str] = {}
    limits = array("d")
    invalid = 0
    for row in _iter_hud(path):
        if row is None:
            invalid += 1
            continue
        if row.source_id:
            if source_ids.setdefault(row.clip_id, row.source_id) != row.source_id:
                raise ValueError(f"片段 {row.clip_id} 同时对应多条原始录像")
        clips.append(names.setdefault(row.clip_id, row.clip_id))
        times.append(row.time)
        values.extend(row.values)
        visible.append(row.hud)
        refs.append(row.frame_ref)
        limits.append(row.gap_limit)
    clip_array = np.asarray(clips, dtype=object)
    stamps = np.frombuffer(times, dtype=np.float64)
    order = np.lexsort((stamps, clip_array))
    clip_array = clip_array[order]
    stamps = stamps[order]
    gap_limits = np.frombuffer(limits, dtype=np.float64)[order]
    adjacent = _time_neighbors(clip_array, stamps,
                               np.minimum(gap_limits[:-1], gap_limits[1:]))
    return _HudTable(
        values=np.frombuffer(values, dtype=np.float32).reshape(-1, LIVE_OBSERVATION_DIM)[order],
        clips=clip_array, times=stamps, refs=np.asarray(refs, dtype=object)[order],
        visible=np.frombuffer(visible, dtype=np.int8)[order],
        adjacent=adjacent, limits=gap_limits, source_ids=source_ids, invalid=invalid)


def audit_hud_observations(path: str | Path) -> dict[str, Any]:
    """Summarize observable HUD coverage without inventing action labels."""
    records_path = _hud_path(path)
    total = readable = hud_visible = input_visible = reliable_team = invalid = 0
    timed_records = 0
    clips: dict[str, int] = {}
    clip_quality: dict[str, list[int]] = {}
    mean = np.zeros(LIVE_OBSERVATION_DIM, dtype=np.float64)
    variance_sum = np.zeros_like(mean)
    for row in _iter_hud(records_path):
        total += 1
        if row is None:
            invalid += 1
            continue
        reliable = row.hud and row.current_index >= 0
        readable += 1
        hud_visible += row.hud
        input_visible += row.control
        reliable_team += reliable
        timed_records += math.isfinite(row.time)
        clips[row.clip_id] = clips.get(row.clip_id, 0) + 1
        quality = clip_quality.setdefault(row.clip_id, [0, 0, 0])
        quality[0] += 1
        quality[1] += row.hud
        quality[2] += reliable
        delta = row.values - mean
        mean += delta / readable
        variance_sum += delta * (row.values - mean)
    diversity = None
    if readable >= 2:
        span = float(np.mean(np.sqrt(np.maximum(variance_sum / readable, 0.0))))
        diversity = round(span, 6)
    coverage = round(readable / total, 4) if total else 0.0
    hud_ratio = round(hud_visible / readable, 4) if readable else 0.0
    team_ratio = round(reliable_team / readable, 4) if readable else 0.0
    if readable < 30:
        readiness, advice = "insufficient", "有效 HUD 观测少于 30 条，先补录或换更清晰的片段"
    elif coverage < 0.8:
        readiness, advice = "review", "损坏记录比例偏高，先检查提取失败片段和清单格式"
    elif hud_ratio < 0.8 or team_ratio < 0.6:
        readiness, advice = "review", "HUD 可见率或队伍可靠率偏低，建议先筛选清晰片段再训练视觉模型"
    elif diversity == 0.0:
        readiness, advice = "review", "HUD 状态没有变化，请检查静止画面或重复帧"
    elif timed_records < 0.8 * readable:
        readiness, advice = "review", "缺少足够的时间戳，请重建 HUD 观测后再做时序训练"
    else:
        readiness, advice = "ready", "HUD 观测覆盖良好，可作为视觉状态预训练数据；仍需真人示范提供动作标签"
    per_clip_quality = {
        clip_id: {
            "records": counts[0],
            "hud_visible_ratio": round(counts[1] / counts[0], 4) if counts[0] else 0.0,
            "team_reliable_ratio": round(counts[2] / counts[0], 4) if counts[0] else 0.0,
        }
        for clip_id, counts in sorted(clip_quality.items())
    }
    weakest_clip = None
    if per_clip_quality:
        weakest_id, weakest = min(
            per_clip_quality.items(),
            key=lambda pair: (pair[1]["hud_visible_ratio"],
                              pair[1]["team_reliable_ratio"], pair[0]))
        weakest_clip = {"clip_id": weakest_id, **weakest}
    report = {
        "format": "wwguide-video-hud-audit-v1",
        "records": total,
        "valid_records": readable,
        "invalid_records": invalid,
        "timed_records": timed_records,
        "clips": len(clips),
        "per_clip_records": dict(sorted(clips.items())),
        "per_clip_quality": per_clip_quality,
        "weakest_clip": weakest_clip,
        "hud_visible_ratio": hud_ratio,
        "input_visible_ratio": round(input_visible / readable, 4) if readable else 0.0,
        "team_reliable_ratio": team_ratio,
        "valid_record_ratio": coverage,
        "state_diversity": diversity,
        "has_action_labels": False,
        "readiness": readiness,
        "advice": advice,
        "note": "只审计可见状态，不包含动作或奖励；不能直接作为行为克隆训练标签",
    }
    _write_json(records_path.with_name("hud-audit.json"), report)
    return report


def build_hud_sequences(path: str | Path, output_dir: str | Path | None = None
                        ) -> dict[str, Any]:
    """Convert valid HUD records into time-sorted features and source boundaries."""
    table = _hud_table(path)
    output = Path(output_dir) if output_dir is not None else _hud_path(path).parent
    count = len(table.values)
    matrix = np.zeros((count, 43), dtype=np.float32)
    matrix[:, :21] = table.values
    np.subtract(table.values[1:], table.values[:-1], out=matrix[1:, 21:42],
                where=table.adjacent[:, None])
    np.subtract(table.visible[1:], table.visible[:-1], out=matrix[1:, 42],
                where=table.adjacent)
    groups = _source_groups(table.clips, table.refs, table.source_ids)
    write_npz(
        output / "hud-sequences.npz", features=matrix,
        clip_ids=table.clips.astype(str), times=table.times,
        frame_refs=table.refs.astype(str), gap_limits=table.limits,
        source_groups_json=np.asarray([json.dumps(groups, ensure_ascii=False)]))
    possible = np.count_nonzero(table.clips[1:] == table.clips[:-1])
    adjacent_count = int(np.count_nonzero(table.adjacent))
    summary = {
        "format": "wwguide-video-hud-sequences-v1",
        "feature_dim": 43,
        "frames": count,
        "clips": len(groups),
        "source_groups": len(set(groups.values())),
        "invalid_records": table.invalid,
        "valid_transitions": adjacent_count,
        "skipped_time_gap_transitions": int(possible) - adjacent_count,
        "has_action_labels": False,
        "note": "观测变化特征，不包含动作或奖励；只能用于视觉/阶段模型",
    }
    _write_json(output / "hud-sequences.json", summary)
    return summary


def _cv() -> Any:
    if cv2 is None:
        raise RuntimeError("视频索引需要 OpenCV（pip install opencv-python）")
    return cv2


def _media_path(base: Path, value: str) -> Path:
    text = value.strip()
    if (not text or "://" in text or text.startswith(("\\\\", "//"))
            or "\0" in text):
        raise ValueError("视频和图片必须来自本机文件")
    # Resolve equivalent local aliases before indexing so disjoint slices
    # of the same video remain one source even if paths were spelled differently.
    return (base / text).resolve()


def load_manifest(path: str | Path, *, allow_unverified: bool = False) -> list[VideoClipSpec]:
    """Read a local manifest and enforce explicit processing permission."""
    source_path = Path(path).resolve()
    raw = json.loads(source_path.read_text(encoding="utf-8-sig"))
    entries = raw.get("clips") if isinstance(raw, dict) else raw
    if not isinstance(entries, list) or not entries:
        raise ValueError("清单必须包含非空 clips 数组或条目数组")
    base = source_path.parent
    result: list[VideoClipSpec] = []
    seen: set[str] = set()
    for index, item in enumerate(entries):
        if not isinstance(item, dict):
            raise ValueError(f"第 {index + 1} 个片段不是对象")
        raw_id = item.get("id") or item.get("clip_id")
        clip_id = raw_id.strip() if isinstance(raw_id, str) else ""
        if not clip_id:
            raise ValueError(f"第 {index + 1} 个片段缺少 id")
        if clip_id in seen:
            raise ValueError(f"片段 id 重复：{clip_id}")
        seen.add(clip_id)
        # A truthy string such as "false" must never be treated as permission.
        authorized_raw = item.get("authorized", False)
        if not isinstance(authorized_raw, bool):
            raise ValueError(f"片段 {clip_id} 的 authorized 必须是布尔值 true 或 false")
        authorized = authorized_raw
        if not authorized and not allow_unverified:
            raise ValueError(
                f"片段 {clip_id} 没有 authorized: true；请确认你有权处理该片段，"
                "或仅使用 --allow-unverified 做本地临时测试")
        frames_raw = item.get("frames")
        frames = None
        if frames_raw is not None:
            if (not isinstance(frames_raw, list) or not frames_raw
                    or any(not isinstance(frame, str) or not frame.strip()
                           for frame in frames_raw)):
                raise ValueError(f"片段 {clip_id} 的 frames 必须是非空路径字符串数组")
            frames = [_media_path(base, frame) for frame in frames_raw]
        video_raw = item.get("video")
        if video_raw is not None and (not isinstance(video_raw, str)
                                      or not video_raw.strip()):
            raise ValueError(f"片段 {clip_id} 的 video 必须是非空路径字符串")
        video = _media_path(base, video_raw) if video_raw else None
        if bool(frames) == bool(video):
            raise ValueError(f"片段 {clip_id} 需要且只能选择 video 或 frames")
        try:
            start_raw = item.get("start_seconds", 0.0)
            end_raw = item.get("end_seconds")
            if isinstance(start_raw, bool) or isinstance(end_raw, bool):
                raise ValueError("时间范围不能是布尔值")
            start_seconds = float(start_raw)
            end_seconds = None if end_raw is None else float(end_raw)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError(f"片段 {clip_id} 的时间范围必须是数字") from exc
        if not math.isfinite(start_seconds) or start_seconds < 0.0:
            raise ValueError(f"片段 {clip_id} 的 start_seconds 必须是非负有限数字")
        if end_seconds is not None and (
                not math.isfinite(end_seconds) or end_seconds < start_seconds):
            raise ValueError(
                f"片段 {clip_id} 的 end_seconds 必须是有限数字且不早于 start_seconds")
        labels_raw = item.get("labels")
        labels = {} if labels_raw is None else labels_raw
        if not isinstance(labels, dict):
            raise ValueError(f"片段 {clip_id} 的 labels 必须是对象")
        team_ids = labels.get("team_ids", [])
        if (not isinstance(team_ids, list) or len(team_ids) > 3
                or any(not isinstance(name, str) or not name.strip() for name in team_ids)
                or len(set(team_ids)) != len(team_ids)):
            raise ValueError(f"片段 {clip_id} 的 team_ids 需为不重复的角色列表，最多 3 个")
        source_id = item.get("source_id", "")
        if not isinstance(source_id, str):
            raise ValueError(f"片段 {clip_id} 的 source_id 必须为字符串")
        events_raw = item.get("key_events")
        events = [] if events_raw is None else events_raw
        if (not isinstance(events, list)
                or any(not isinstance(event, dict) for event in events)):
            raise ValueError(f"片段 {clip_id} 的 key_events 必须是对象数组")
        result.append(VideoClipSpec(
            clip_id=clip_id,
            frames=frames,
            video=video,
            start_seconds=start_seconds,
            end_seconds=end_seconds,
            authorized=authorized,
            source=str(item.get("source", "")),
            source_id=source_id.strip(),
            labels=dict(labels),
            key_events=list(events),
        ))
    return result


def _sampling_interval(sample_fps: float) -> float:
    try:
        fps = float(sample_fps)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("sample_fps 必须是正数") from exc
    if (isinstance(sample_fps, bool) or not math.isfinite(fps) or fps <= 0.0
            or not math.isfinite(1.5 / fps)):
        raise ValueError("sample_fps 必须是有限正数")
    return 1.0 / fps


def _frame_limit(max_frames: int) -> int:
    try:
        limit = int(max_frames)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("max_frames 必须是正整数") from exc
    if isinstance(max_frames, bool) or limit < 1 or limit != max_frames:
        raise ValueError("max_frames 必须是正整数")
    return limit


def _iter_image_frames(spec: VideoClipSpec, sample_fps: float,
                       max_frames: int) -> Iterator[tuple[float, str, np.ndarray]]:
    """Yield ordered images at a deterministic sampling cadence."""
    cv = _cv()
    assert spec.frames is not None
    interval = _sampling_interval(sample_fps)
    frame_limit = _frame_limit(max_frames)
    spec.effective_fps = float(sample_fps)
    spec.gap_limit_seconds = 1.5 * interval
    emitted = 0
    for index, frame_path in enumerate(spec.frames):
        if emitted >= frame_limit:
            break
        time_seconds = spec.start_seconds + index * interval
        if spec.end_seconds is not None and time_seconds > spec.end_seconds:
            break
        try:
            encoded = np.fromfile(frame_path, dtype=np.uint8)
            image = cv.imdecode(encoded, cv.IMREAD_COLOR) if encoded.size else None
        except InterruptedError:
            raise
        except (OSError, cv.error):
            image = None
        if image is None:
            spec.unreadable_frames += 1
        else:
            yield time_seconds, str(frame_path), image
            emitted += 1


def _iter_video_frames(spec: VideoClipSpec, sample_fps: float,
                       max_frames: int) -> Iterator[tuple[float, str, np.ndarray]]:
    cv = _cv()
    assert spec.video is not None
    interval = _sampling_interval(sample_fps)
    frame_limit = _frame_limit(max_frames)
    cap = cv.VideoCapture(str(spec.video))
    try:
        if not cap.isOpened():
            raise ValueError(f"无法打开视频：{spec.video}")
        fps = float(cap.get(cv.CAP_PROP_FPS) or 0.0)
        if not math.isfinite(fps) or fps <= 0:
            raise ValueError("无法确定视频帧率，不能可靠生成时间戳")
        spec.effective_fps = min(float(sample_fps), fps)
        interval = max(interval, 1.0 / fps)
        spec.gap_limit_seconds = max(1.5 * interval, math.ceil(fps * interval) / fps)
        initial = int(spec.start_seconds * fps)
        frame_index = 0
        if initial > 0 and cap.set(cv.CAP_PROP_POS_FRAMES, initial):
            frame_index = int(cap.get(cv.CAP_PROP_POS_FRAMES))
            if frame_index < 0 or frame_index > initial + 1:
                raise ValueError("无法准确定位视频起始帧")
        emitted = 0
        while emitted < frame_limit:
            time_seconds = frame_index / fps
            if spec.end_seconds is not None and time_seconds > spec.end_seconds:
                break
            if not cap.grab():
                break
            if time_seconds + 1e-6 >= spec.start_seconds + emitted * interval:
                ok, frame = cap.retrieve()
                if not ok or frame is None:
                    raise ValueError(f"无法解码视频第 {frame_index} 帧")
                yield time_seconds, f"{spec.video}#frame={frame_index}", frame
                emitted += 1
            frame_index += 1
    finally:
        cap.release()


def extract_frames(spec: VideoClipSpec, sample_fps: float = 1.0,
                   max_frames: int = 600) -> Iterator[tuple[float, str, np.ndarray]]:
    """Yield sampled BGR frames without downloading or writing source video."""
    spec.unreadable_frames = 0
    spec.effective_fps = None
    spec.gap_limit_seconds = None
    if spec.frames:
        yield from _iter_image_frames(spec, sample_fps, max_frames)
    elif spec.video is not None:
        yield from _iter_video_frames(spec, sample_fps, max_frames)


def _sample_clip(spec: VideoClipSpec, sample_fps: float, max_frames: int,
                 ordinal: int, total: int, progress: ProgressCallback | None
                 ) -> Iterator[tuple[float, str, np.ndarray]]:
    if progress:
        progress(ordinal, total, 0)
    count = 0
    for count, sample in enumerate(extract_frames(spec, sample_fps, max_frames), 1):
        yield sample
        if progress and count % 10 == 0:
            progress(ordinal, total, count)
    if progress and count % 10:
        progress(ordinal, total, count)


def frame_descriptor(frame_bgr: np.ndarray) -> np.ndarray:
    """Return a compact, deterministic visual descriptor.

    Layout: 16x9 luminance thumbnail (144), 12-bin BGR histograms (36),
    four HUD-region statistics, four quadrant luminance means, three
    brightness/saturation/contrast values and one edge-density value.
    """
    cv = _cv()
    image = np.asarray(frame_bgr)
    if image.ndim == 2:
        image = cv.cvtColor(image, cv.COLOR_GRAY2BGR)
    if image.ndim != 3 or image.shape[2] < 3:
        raise ValueError("帧必须是 BGR 三通道图像")
    if image.shape[0] < 2 or image.shape[1] < 2:
        raise ValueError("帧尺寸至少需要 2x2")
    image = image[:, :, :3].astype(np.uint8, copy=False)
    resized = cv.resize(image, (96, 54), interpolation=cv.INTER_AREA)
    gray = cv.cvtColor(resized, cv.COLOR_BGR2GRAY)
    thumbnail = cv.resize(gray, (16, 9), interpolation=cv.INTER_AREA)
    luminance = thumbnail.astype(np.float32).reshape(-1) / 255.0
    histogram = []
    for channel in range(3):
        values = resized[:, :, channel].reshape(-1)
        hist, _ = np.histogram(values, bins=12, range=(0, 256))
        hist = hist.astype(np.float32)
        hist /= max(1.0, float(hist.sum()))
        histogram.extend(hist.tolist())
    edges = cv.Sobel(gray, cv.CV_32F, 1, 0, ksize=3)
    edges_y = cv.Sobel(gray, cv.CV_32F, 0, 1, ksize=3)
    edge_density = float(np.mean(np.hypot(edges, edges_y)) / 255.0)
    h, w = gray.shape
    hud_values = [
        float(np.mean(gray[:max(1, h // 5), :]) / 255.0),
        float(np.std(gray[:max(1, h // 5), :]) / 255.0),
        float(np.mean(gray[int(h * 0.78):, :]) / 255.0),
        float(np.std(gray[int(h * 0.78):, :]) / 255.0),
    ]
    quadrants = [
        float(np.mean(gray[:h // 2, :w // 2]) / 255.0),
        float(np.mean(gray[:h // 2, w // 2:]) / 255.0),
        float(np.mean(gray[h // 2:, :w // 2]) / 255.0),
        float(np.mean(gray[h // 2:, w // 2:]) / 255.0),
    ]
    hsv = cv.cvtColor(resized, cv.COLOR_BGR2HSV)
    summary = [
        float(np.mean(gray) / 255.0),
        float(np.mean(hsv[:, :, 1]) / 255.0),
        float(np.std(gray) / 255.0),
    ]
    values = np.concatenate([
        luminance,
        np.asarray(histogram, dtype=np.float32),
        np.asarray(hud_values, dtype=np.float32),
        np.asarray(quadrants, dtype=np.float32),
        np.asarray(summary, dtype=np.float32),
        np.asarray([edge_density], dtype=np.float32),
    ]).astype(np.float32)
    if values.size != DESCRIPTOR_DIM:
        raise AssertionError(f"descriptor dim {values.size} != {DESCRIPTOR_DIM}")
    return values


def normalize_features(features: np.ndarray) -> np.ndarray:
    values = np.asarray(features, dtype=np.float32)
    if values.ndim != 2:
        raise ValueError("features 必须是二维数组")
    norms = np.linalg.norm(values, axis=1, keepdims=True)
    return values / np.maximum(norms, 1e-6)


def compute_activity(features: np.ndarray) -> np.ndarray:
    """Cosine distance to the previous frame, robustly scaled to 0..1."""
    values = np.asarray(features, dtype=np.float32)
    if values.ndim != 2:
        raise ValueError("features 必须是二维数组")
    if len(values) == 0:
        return np.zeros(0, dtype=np.float32)
    if not np.all(np.isfinite(values)):
        raise ValueError("features 包含 NaN 或无穷大")
    norms = np.linalg.norm(values, axis=1)
    normalized = values / np.maximum(norms[:, None], 1e-6)
    distance = np.zeros(len(normalized), dtype=np.float32)
    if len(normalized) > 1:
        similarity = np.sum(normalized[1:] * normalized[:-1], axis=1)
        # Two all-zero descriptors are identical.  Dividing them by epsilon
        # above leaves both vectors zero, so cosine similarity is zero even
        # though the correct distance is zero rather than one.
        both_zero = (norms[1:] <= 1e-6) & (norms[:-1] <= 1e-6)
        similarity = np.where(both_zero, 1.0, similarity)
        distance[1:] = 1.0 - np.clip(similarity, -1.0, 1.0)
    return distance


def pseudo_phase_labels(activity: np.ndarray) -> list[str]:
    """Weak temporal phases; deliberately never called action labels."""
    values = np.asarray(activity, dtype=np.float32)
    if values.size == 0:
        return []
    low = float(np.quantile(values, 0.33))
    high = float(np.quantile(values, 0.72))
    labels: list[str] = []
    for value in values:
        if value <= low:
            labels.append("quiet")
        elif value >= high:
            labels.append("burst")
        else:
            labels.append("transition")
    return labels


def segment_activity(activity: np.ndarray, times: np.ndarray,
                     *, threshold: float | None = None,
                     min_gap_seconds: float = 0.5,
                     max_gap_seconds: float | None = None) -> list[dict[str, Any]]:
    """Return coarse candidate event windows from visual change peaks."""
    values = np.asarray(activity, dtype=np.float64)
    stamps = np.asarray(times, dtype=np.float64)
    if (values.ndim != 1 or values.shape != stamps.shape
            or not np.all(np.isfinite(values)) or np.any(values < 0.0)
            or not np.all(np.isfinite(stamps)) or np.any(stamps < 0.0)
            or np.any(np.diff(stamps) <= 0.0)):
        raise ValueError("活动度需要非负有限值和对应的严格递增时间戳")
    if (not math.isfinite(min_gap_seconds) or min_gap_seconds < 0.0
            or (threshold is not None and (not math.isfinite(threshold) or threshold < 0))
            or (max_gap_seconds is not None and
                (not math.isfinite(max_gap_seconds) or max_gap_seconds <= 0))):
        raise ValueError("活动度阈值或时间间隔无效")
    if values.size == 0 or np.max(values) <= 1e-6:
        return []
    if threshold is None:
        median = float(np.median(values))
        mad = float(np.median(np.abs(values - median)))
        threshold = min(float(np.max(values)), median + max(0.025, 2.0 * mad))
    hot = np.flatnonzero((values >= threshold) & (values > 1e-6))
    if hot.size == 0:
        return []
    segments: list[dict[str, Any]] = []
    start = end = int(hot[0])
    for index in hot[1:]:
        index = int(index)
        if (stamps[index] - stamps[end] <= min_gap_seconds
                and (max_gap_seconds is None or not np.any(
                    np.diff(stamps[end:index + 1]) > max_gap_seconds + 1e-6))):
            end = index
        else:
            segments.append(_segment_dict(values, stamps, start, end, threshold))
            start = end = index
    segments.append(_segment_dict(values, stamps, start, end, threshold))
    return segments


def _segment_dict(values: np.ndarray, stamps: np.ndarray, start: int,
                  end: int, threshold: float) -> dict[str, Any]:
    return {
        "start_seconds": round(float(stamps[start]), 6),
        "end_seconds": round(float(stamps[end]), 6),
        "frame_start": int(start),
        "frame_end": int(end),
        "mean_activity": round(float(np.mean(values[start:end + 1])), 6),
        "peak_activity": round(float(np.max(values[start:end + 1])), 6),
        "threshold": round(float(threshold), 6),
    }


def build_candidate_clips(
    index_path: str | Path,
    output_dir: str | Path,
    *,
    pad_seconds: float = 2.0,
    merge_gap_seconds: float = 1.0,
    max_candidates_per_clip: int = 40,
) -> dict[str, Any]:
    """Expand activity peaks into reviewable clip windows with source refs.

    The result is deliberately a *candidate* manifest, not an action dataset.
    Each window keeps the original source path, absolute time range and frame
    references so a reviewer can jump straight to the relevant footage.
    """
    try:
        pad_value = float(pad_seconds)
        merge_value = float(merge_gap_seconds)
    except (TypeError, ValueError) as exc:
        raise ValueError("候选片段时间参数必须是非负有限数") from exc
    if (not math.isfinite(pad_value) or pad_value < 0.0
            or not math.isfinite(merge_value) or merge_value < 0.0):
        raise ValueError("候选片段时间参数必须是非负有限数")
    if (isinstance(max_candidates_per_clip, bool)
            or int(max_candidates_per_clip) != max_candidates_per_clip
            or max_candidates_per_clip <= 0):
        raise ValueError("max_candidates_per_clip 必须是正整数")
    max_candidates_per_clip = int(max_candidates_per_clip)
    source = Path(index_path)
    if source.is_dir():
        source = source / "index.json"
    try:
        payload = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"无法读取视觉索引：{exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError("不是可用的视觉索引")
    if payload.get("format") != INDEX_FORMAT:
        raise ValueError("不是可用的视觉索引")
    index_dir = source.parent
    with np.load(index_dir / "features.npz", allow_pickle=False) as data:
        times = np.asarray(data["times"], dtype=np.float64)
        clip_ids = np.asarray(data["clip_ids"]).astype(str)
        refs = (np.asarray(data["frame_refs"]).astype(str)
                if "frame_refs" in data else np.asarray([""] * len(times)))
    if (times.ndim != 1 or clip_ids.shape != times.shape
            or refs.shape != times.shape or not np.all(np.isfinite(times))):
        raise ValueError("视觉索引的帧时间、片段 id 或帧引用数组无效")
    valid_ranges: dict[str, tuple[int, int]] = {}
    for row in payload.get("clips", []):
        if not isinstance(row, dict) or row.get("error"):
            continue
        clip_id = str(row.get("clip_id") or "")
        try:
            start_index = int(row.get("feature_start", -1))
            end_index = int(row.get("feature_end", -1))
        except (TypeError, ValueError):
            continue
        if (not clip_id or clip_id in valid_ranges
                or start_index < 0 or end_index <= start_index
                or end_index > len(times)
                or not np.all(clip_ids[start_index:end_index] == clip_id)):
            raise ValueError(f"视觉索引片段 {clip_id or '?'} 的范围与帧数组不一致")
        valid_ranges[clip_id] = (start_index, end_index)
    candidates: list[dict[str, Any]] = []
    per_clip: dict[str, int] = {}
    for clip in payload.get("clips", []):
        if not isinstance(clip, dict) or clip.get("error"):
            continue
        clip_id = str(clip.get("clip_id") or "")
        if clip_id not in valid_ranges:
            continue
        start_index, end_index = valid_ranges[clip_id]
        windows: list[tuple[float, float, int, int]] = []
        for segment in clip.get("segments", []) or []:
            if not isinstance(segment, dict):
                continue
            try:
                left = float(segment["start_seconds"]) - pad_value
                right = float(segment["end_seconds"]) + pad_value
                frame_start = int(segment.get("frame_start", 0))
                frame_end = int(segment.get("frame_end", frame_start))
            except (KeyError, TypeError, ValueError):
                continue
            if (not math.isfinite(left) or not math.isfinite(right)
                    or right < left):
                continue
            left = max(0.0, left)
            if right < left:
                continue
            # The indices in a clip's segments are relative to that clip's
            # sampled frames.  Translate them back to the global arrays.
            frame_start = max(start_index, min(end_index - 1,
                                              start_index + frame_start))
            frame_end = max(frame_start, min(end_index - 1,
                                            start_index + frame_end))
            clip_left = float(times[start_index])
            clip_right = float(times[end_index - 1])
            left = max(left, clip_left)
            right = min(right, clip_right)
            if right < left:
                continue
            while frame_start < end_index - 1 and times[frame_start] < left:
                frame_start += 1
            while frame_end > frame_start and times[frame_end] > right:
                frame_end -= 1
            if windows and left <= windows[-1][1] + merge_value:
                previous = windows[-1]
                windows[-1] = (previous[0], max(previous[1], right),
                               previous[2], frame_end)
            else:
                windows.append((left, right, frame_start, frame_end))
        for ordinal, (left, right, frame_start, frame_end) in enumerate(
                windows[:max_candidates_per_clip], 1):
            count = per_clip.get(clip_id, 0) + 1
            per_clip[clip_id] = count
            candidates.append({
                "id": f"{clip_id}-candidate-{ordinal:03d}",
                "clip_id": clip_id,
                "start_seconds": round(left, 3),
                "end_seconds": round(right, 3),
                "frame_start": int(frame_start),
                "frame_end": int(frame_end),
                "frame_ref_start": str(refs[frame_start]) if frame_start < len(refs) else "",
                "frame_ref_end": str(refs[frame_end]) if frame_end < len(refs) else "",
                "source": clip.get("source", ""),
                "labels": clip.get("labels", {}) or {},
                "authorized": bool(clip.get("authorized")),
                "needs_review": True,
            })
    for row in candidates:
        if not row["authorized"]:
            raise ValueError(
                f"候选片段 {row['clip_id']} 未确认授权；拒绝生成可训练候选清单")
        if not row["source"]:
            raise ValueError(f"候选片段 {row['clip_id']} 缺少原始 source")
        for field in ("clip_id", "source", "frame_ref_start", "frame_ref_end"):
            value = str(row.get(field, ""))
            if "|" in value or "\n" in value or "\r" in value:
                raise ValueError(
                    f"候选片段 {row['clip_id']} 的 {field} 含无法安全导出的字符")
    output = Path(output_dir)
    output.mkdir(parents=True, exist_ok=True)
    report = {
        "format": "wwguide-video-candidates-v1",
        "source_index": str(source),
        "pad_seconds": pad_value,
        "merge_gap_seconds": merge_value,
        "candidates": candidates,
        "totals": {
            "clips": len(per_clip),
            "candidates": len(candidates),
        },
        "note": "视觉活动度候选窗口，不是动作标签；必须人工确认起止和授权",
    }
    _write_json(output / "candidates.json", report)
    lines = [
        "# 视频候选战斗片段",
        "",
        "以下区间由视觉活动度峰值扩展而来，只用于快速复核，不是动作标签。",
        "",
        "| 片段 | 起始秒 | 结束秒 | 起始帧引用 | 结束帧引用 |",
        "|---|---:|---:|---|---|",
    ]
    for row in candidates:
        lines.append(
            f"| {row['clip_id']} | {row['start_seconds']:.3f} | "
            f"{row['end_seconds']:.3f} | {row['frame_ref_start'] or '—'} | "
            f"{row['frame_ref_end'] or '—'} |")
    with atomic_output(output / "candidates.md") as handle:
        handle.write("\n".join(lines) + "\n")
    return report


def _read_groups(data: Any, clip_ids: np.ndarray, refs: np.ndarray) -> dict[str, str]:
    stored: dict[str, str] = {}
    if "source_groups_json" in data:
        raw = data["source_groups_json"]
        if raw.shape != (1,):
            raise ValueError("录像分组元数据格式错误")
        stored = json.loads(str(raw[0]))
        if (not isinstance(stored, dict) or set(stored) != set(clip_ids)
                or not all(isinstance(group, str) and group.strip()
                           for group in stored.values())):
            raise ValueError("录像分组元数据与片段编号不一致")
    return _source_groups(clip_ids, refs, stored)


def _training_source_groups(data: Any, clip_ids: np.ndarray
                            ) -> tuple[dict[str, str], bool, np.ndarray]:
    if clip_ids.ndim != 1:
        raise ValueError("片段编号必须是一维数组")
    refs = (np.asarray(data["frame_refs"]).astype(str)
            if "frame_refs" in data else np.full(len(clip_ids), "", dtype=str))
    if refs.shape != clip_ids.shape:
        raise ValueError("帧引用与片段编号长度不一致")
    groups = _read_groups(data, clip_ids, refs)
    verified = ("source_groups_json" in data or bool(len(refs) and np.all(refs != "")))
    # Old datasets without provenance cannot certify an independent split.
    if not verified:
        groups = {clip: "unverified-recording" for clip in groups}
    return groups, verified, refs


def _split_recordings(clip_ids: np.ndarray, groups: dict[str, str], fraction: float,
                      seed: int, *, min_train_sources: int
                      ) -> tuple[set[str], set[str]]:
    clips = set(map(str, clip_ids))
    sources = sorted({groups[clip] for clip in clips})
    if fraction <= 0.0 or len(sources) <= min_train_sources:
        return clips, set()
    random.Random(seed).shuffle(sources)
    count = min(max(1, int(round(len(sources) * fraction))),
                len(sources) - min_train_sources)
    held_out = set(sources[:count])
    validation = {clip for clip in clips if groups[clip] in held_out}
    return clips - validation, validation


def _read_limits(data: Any, count: int, default: float = 1.5) -> np.ndarray:
    limits = (np.asarray(data["gap_limits"], dtype=np.float64)
              if "gap_limits" in data else np.full(count, default, dtype=np.float64))
    if (limits.shape != (count,) or np.any(limits <= 0.0)
            or not np.all(np.isfinite(limits))):
        raise ValueError("帧采样时间间隔无效")
    return limits


def _temporal_pairs(
    clip_ids: Sequence[str], anchor_clips: set[str], negative_clips: set[str], *,
    max_pairs: int = 100000, seed: int = 7,
    times: Sequence[float] | np.ndarray | None = None,
    max_gap_seconds: float | np.ndarray | None = None,
    source_groups: dict[str, str] | None = None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    empty = np.zeros(0, dtype=np.int64)
    if max_pairs <= 0 or len(clip_ids) < 2 or not anchor_clips or not negative_clips:
        return empty, empty.copy(), empty.copy()
    stamps = None if times is None else np.asarray(times, dtype=np.float64)
    if stamps is not None and (stamps.shape != (len(clip_ids),)
            or not np.all(np.isfinite(stamps)) or np.any(stamps < 0.0)):
        raise ValueError("times 必须是与 clip_ids 等长的一维非负有限数组")
    limits = None
    if max_gap_seconds is not None:
        limits = np.asarray(max_gap_seconds, dtype=np.float64)
        if (limits.shape not in ((), (len(clip_ids),))
                or not np.all(np.isfinite(limits)) or np.any(limits <= 0.0)):
            raise ValueError("max_gap_seconds 必须为有限正数或每帧的正数数组")
        limits = np.broadcast_to(limits, (len(clip_ids),))
    groups = source_groups or {}
    pool: dict[str, list[int]] = {}
    previous: dict[str, int] = {}
    anchors = array("q")
    positives = array("q")
    for index, value in enumerate(clip_ids):
        clip = str(value)
        if clip in negative_clips:
            pool.setdefault(groups.get(clip, clip), []).append(index)
        if clip not in anchor_clips:
            continue
        anchor = previous.get(clip)
        previous[clip] = index
        if anchor is None:
            continue
        if stamps is not None:
            gap = stamps[index] - stamps[anchor]
            if gap <= 0.0 or (limits is not None and
                    gap > min(limits[anchor], limits[index]) + 1e-6):
                continue
        anchors.append(anchor)
        positives.append(index)
    if not pool or not anchors:
        return empty, empty.copy(), empty.copy()
    rng = np.random.default_rng(seed)
    anchor_array = np.frombuffer(anchors, dtype=np.int64)
    positive_array = np.frombuffer(positives, dtype=np.int64)
    sources = sorted(pool)
    positions = {source: index for index, source in enumerate(sources)}
    if len(sources) == 1:
        available = np.fromiter(
            (groups.get(clip, clip) != sources[0] for clip in anchor_clips),
            dtype=bool, count=len(anchor_clips))
        if not available.any():
            return empty, empty.copy(), empty.copy()
        valid = np.fromiter(
            (groups.get(str(clip_ids[index]), str(clip_ids[index])) != sources[0]
             for index in anchor_array), dtype=bool, count=len(anchor_array))
        anchor_array, positive_array = anchor_array[valid], positive_array[valid]
    if len(anchor_array) > max_pairs:
        selected = rng.choice(len(anchor_array), size=max_pairs, replace=False)
        anchor_array, positive_array = anchor_array[selected], positive_array[selected]
    excluded = np.fromiter(
        (positions.get(groups.get(clip, clip), -1)
         for clip in (str(clip_ids[index]) for index in anchor_array)),
        dtype=np.int64, count=len(anchor_array))
    chosen = rng.integers(len(sources) - (excluded >= 0).astype(np.int64))
    chosen += (excluded >= 0) & (chosen >= excluded)
    lengths = np.asarray([len(pool[source]) for source in sources], dtype=np.int64)
    offsets = lengths.cumsum() - lengths
    ordered = np.fromiter((index for source in sources for index in pool[source]),
                          dtype=np.int64, count=int(lengths.sum()))
    negatives = ordered[offsets[chosen] + rng.integers(lengths[chosen])]
    return anchor_array, positive_array, negatives


def build_temporal_pairs(clip_ids: Sequence[str], *, max_pairs: int = 100000,
                         seed: int = 7,
                         times: Sequence[float] | np.ndarray | None = None,
                         max_gap_seconds: float | np.ndarray | None = None,
                         source_groups: dict[str, str] | None = None
                         ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Pair chronological neighbors and sample negatives from other recordings."""
    clips = {str(item) for item in clip_ids}
    return _temporal_pairs(clip_ids, clips, clips, max_pairs=max_pairs,
                           seed=seed, times=times, max_gap_seconds=max_gap_seconds,
                           source_groups=source_groups)


def select_diverse_clips(embeddings: np.ndarray, clip_ids: Sequence[str],
                         count: int, *, seed: int = 7) -> list[str]:
    """Deterministic farthest-point sampling over per-clip mean embeddings."""
    if count <= 0 or len(clip_ids) == 0:
        return []
    ids = list(dict.fromkeys(str(item) for item in clip_ids))
    if count >= len(ids):
        return ids
    values = np.asarray(embeddings, dtype=np.float32)
    if (values.ndim != 2 or len(values) != len(clip_ids)
            or not np.all(np.isfinite(values))):
        raise ValueError("多样性采样需要有限的二维特征，且每帧对应一个片段 id")
    matrix = normalize_features(values)
    by_id: dict[str, list[int]] = {}
    for index, clip_id in enumerate(clip_ids):
        by_id.setdefault(str(clip_id), []).append(index)
    means = np.stack([
        matrix[by_id[clip_id]].mean(axis=0) for clip_id in ids
    ])
    means = normalize_features(means)
    selected = [int(seed) % len(ids)]
    distances = 1.0 - means @ means[selected[0]]
    distances[selected[0]] = -1.0
    while len(selected) < count:
        next_index = int(np.argmax(distances))
        selected.append(next_index)
        distances = np.minimum(distances, 1.0 - means @ means[next_index])
        distances[next_index] = -1.0
    return [ids[index] for index in selected]


def _clip_summary(spec: VideoClipSpec, times: np.ndarray, activity: np.ndarray,
                  sample_fps: float, start_index: int, limit: int,
                  error: str = "") -> ClipIndex:
    segments = segment_activity(activity, times, max_gap_seconds=spec.gap_limit_seconds)
    for segment in segments:
        segment["phase"] = "burst"
    duration = float(times[-1] - times[0]) if len(times) > 1 else 0.0
    return ClipIndex(
        clip_id=spec.clip_id, source=_clip_source(spec),
        source_id=spec.source_id, authorized=spec.authorized,
        frame_count=len(times), duration_seconds=round(duration, 6),
        sample_fps=spec.effective_fps or sample_fps,
        gap_limit_seconds=spec.gap_limit_seconds, feature_start=start_index,
        feature_end=start_index + len(times), segments=segments,
        labels=dict(spec.labels or {}), key_events=list(spec.key_events or []),
        error=error, reached_frame_limit=len(times) >= limit,
        unreadable_frames=spec.unreadable_frames)


def _clip_source(spec: VideoClipSpec) -> str:
    if spec.source:
        return spec.source
    return "video" if spec.video is not None else "frames"


def build_video_index(
    manifest: str | Path,
    output_dir: str | Path,
    *,
    sample_fps: float = 1.0,
    max_frames_per_clip: int = 600,
    allow_unverified: bool = False,
    diverse_count: int = 30,
    progress: ProgressCallback | None = None,
) -> DatasetBuildResult:
    """Index local footage and preserve previous results on cancellation."""
    interval = _sampling_interval(sample_fps)
    sample_fps = float(sample_fps)
    limit = _frame_limit(max_frames_per_clip)
    specs = load_manifest(manifest, allow_unverified=allow_unverified)
    output = Path(output_dir)
    all_features: list[np.ndarray] = []
    all_times: list[np.ndarray] = []
    all_activities: list[np.ndarray] = []
    all_limits: list[np.ndarray] = []
    all_phases: list[str] = []
    all_clip_ids: list[str] = []
    all_refs: list[str] = []
    clip_rows: list[ClipIndex] = []
    for ordinal, spec in enumerate(specs, 1):
        start_index = len(all_clip_ids)
        features: list[np.ndarray] = []
        times: list[float] = []
        refs: list[str] = []
        try:
            for time_seconds, frame_ref, frame in _sample_clip(
                    spec, sample_fps, limit, ordinal, len(specs), progress):
                features.append(frame_descriptor(frame))
                times.append(float(time_seconds))
                refs.append(frame_ref)
            if not features:
                raise ValueError("没有可读取的采样帧")
            matrix = np.stack(features)
            stamps = np.asarray(times, dtype=np.float64)
            activity = compute_activity(matrix)
            gap_limit = spec.gap_limit_seconds or 1.5 * interval
            activity[1:][np.diff(stamps) > gap_limit + 1e-6] = 0.0
            activity[activity < 1e-6] = 0.0
            row = _clip_summary(spec, stamps, activity, sample_fps, start_index, limit)
        except (InterruptedError, MemoryError):
            raise
        except Exception as exc:
            empty = np.empty(0)
            clip_rows.append(_clip_summary(
                spec, empty, empty, sample_fps, start_index, limit,
                error=f"{type(exc).__name__}: {exc}"))
            continue
        clip_rows.append(row)
        all_features.append(matrix)
        all_times.append(stamps)
        all_activities.append(activity)
        all_limits.append(np.full(len(stamps), gap_limit))
        all_phases.extend(pseudo_phase_labels(activity))
        all_clip_ids.extend([spec.clip_id] * len(stamps))
        all_refs.extend(refs)
    if not all_features:
        raise ValueError(f"全部素材均无法建立索引，{clip_rows[0].clip_id}：{clip_rows[0].error}")
    feature_matrix = np.concatenate(all_features)
    all_features.clear()
    times_array = np.concatenate(all_times)
    limits = np.concatenate(all_limits)
    groups = _source_groups(all_clip_ids, all_refs, {
        row.clip_id: row.source_id for row in clip_rows if not row.error})
    anchor, positive, negative = build_temporal_pairs(
        all_clip_ids, times=times_array, max_gap_seconds=limits, source_groups=groups)
    diverse = select_diverse_clips(feature_matrix, all_clip_ids, diverse_count)
    payload = {
        "format": INDEX_FORMAT,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "descriptor_dim": DESCRIPTOR_DIM,
        "sample_fps": sample_fps,
        "source_groups": groups,
        "clips": [asdict(row) for row in clip_rows],
        "totals": {
            "clips": sum(1 for row in clip_rows if not row.error),
            "failed_clips": sum(1 for row in clip_rows if row.error),
            "capped_clips": sum(row.reached_frame_limit for row in clip_rows),
            "unreadable_frames": sum(row.unreadable_frames for row in clip_rows),
            "frames": int(len(feature_matrix)),
            "segments": sum(len(row.segments) for row in clip_rows),
            "source_groups": len(set(groups.values())),
        },
        "contrastive_pairs": int(len(anchor)),
        "diverse_clips": diverse,
        "has_action_labels": False,
        "pseudo_label_note": "quiet/burst/transition 只描述视觉变化，不代表按键或动作",
    }
    write_npz(
        output / "features.npz", features=feature_matrix,
        normalized=normalize_features(feature_matrix),
        times=times_array, gap_limits=limits, activity=np.concatenate(all_activities),
        phases=np.asarray(all_phases, dtype="<U10"),
        clip_ids=np.asarray(all_clip_ids, dtype=str),
        frame_refs=np.asarray(all_refs, dtype=str),
        source_groups_json=np.asarray([json.dumps(groups, ensure_ascii=False)]))
    write_npz(output / "contrastive_pairs.npz",
               anchor=anchor, positive=positive, negative=negative)
    _write_json(output / "index.json", payload)
    return DatasetBuildResult(
        output_dir=str(output), clips=clip_rows,
        feature_shape=tuple(feature_matrix.shape),
        contrastive_pairs=int(len(anchor)), diverse_clips=diverse)


def _inspect_temporal_sources(path: Path, *, fallback_gap: float,
                              hud: bool = False) -> dict[str, Any]:
    """Read only sample IDs, timestamps and grouping metadata, never pixels."""
    if not path.is_file():
        return {"status": "missing", "reason": ("尚未提供 HUD 时序文件" if hud else
                                                "找不到视觉特征索引，需重建索引")}
    try:
        with np.load(path, allow_pickle=False) as data:
            clips = np.asarray(data["clip_ids"]).astype(str)
            times = np.asarray(data["times"], dtype=np.float64)
            groups, verified, _ = _training_source_groups(data, clips)
            limits = _read_limits(data, len(clips), fallback_gap)
        if times.shape != clips.shape or not np.all(np.isfinite(times)) or np.any(times < 0):
            raise ValueError("invalid time shape")
        if hud:
            # HUD predictor currently uses a 1.5-second ceiling as well.
            limits = np.minimum(limits, 1.5)
        counters = {group: {"clips": 0, "frames": 0, "adjacent_pairs": 0}
                    for group in groups.values()}
        for clip, group in groups.items():
            counters[group]["clips"] += 1
        for clip in clips:
            counters[groups[str(clip)]]["frames"] += 1
        # Visual pairing tracks the previous sample within a clip even if rows
        # interleave. HUD sequences are stored consecutively within each clip.
        previous: dict[str, tuple[int, float]] = {}
        for n, item in enumerate(clips):
            clip = str(item)
            prior = previous.get(clip)
            previous[clip] = (n, float(times[n]))
            if prior is None:
                continue
            old, stamp = prior
            if hud and old != n - 1:
                continue
            if 0 < times[n] - stamp <= min(limits[n], limits[old]) + 1e-6:
                counters[groups[clip]]["adjacent_pairs"] += 1
        return {"status": "verified" if verified else "unverified",
                "groups": groups, "counts": counters}
    except (OSError, KeyError, ValueError, IndexError, TypeError, EOFError):
        # Technical exceptions can include local paths; keep this shareable
        # report limited to clip identifiers and actionable diagnostics.
        return {"status": "invalid", "reason": ("HUD 时序元数据无效，请重建序列" if hud else
                                                "视觉源分组或时间元数据无效，请重建索引")}


def _recording_readiness(info: dict[str, Any], *, required: int) -> dict[str, Any]:
    counters = info.get("counts", {})
    verified = info["status"] == "verified"
    sources = len(counters) if verified else None
    temporal = sum(c["adjacent_pairs"] > 0 for c in counters.values()) if verified else None
    if sources is None:
        state = "not_verified"
        advice = info.get("reason", "缺少可信的录像来源分组，请用授权清单重建索引或 HUD 时序")
        missing = None
    elif not sources or not temporal:
        state = "insufficient"
        advice = "补含连续采样帧的授权录像，检查采样频率、损坏文件和截断"
        missing = max(0, required - sources)
    elif sources < required or temporal < 2:
        state = "training_only"
        missing = max(0, required - sources)
        advice = (f"至少再补 {missing} 段不同原始录像；同一录像再切片不会增加来源数"
                  if missing else "来源数够，但至少两个不同来源需有连续采样帧；补齐连续片段")
    else:
        state = "possible"
        missing = 0
        advice = "具备分组留出的数据条件；仍以实际训练的留出结果为准，不是模型性能评分"
    return {"independent_validation": state, "required_sources": required,
            "recording_sources": sources, "sources_with_adjacent_pairs": temporal,
            "missing_sources": missing, "advice": advice}


_REPEAT_FRAME_BUDGET = 16_000
_REPEAT_NPY_BUDGET = 16 * 1024 * 1024
_REPEAT_WINDOW = 4


def _inspect_repeated_descriptors(path: Path, temporal: dict[str, Any], *,
                                  fallback_gap: float) -> dict[str, Any]:
    """Flag exact dynamic descriptor sequences across existing recording groups.

    Descriptors are not pixel hashes. Read the bounded index only; never open
    frames, group automatically or infer that two recordings are identical.
    """
    result = {
        "method": "exact_dynamic_descriptor_windows", "status": "not_applicable",
        "frames_checked": 0, "windows_checked": 0, "cross_source_signatures": 0,
        "affected_groups": [], "window_frames": _REPEAT_WINDOW,
        "frame_budget": _REPEAT_FRAME_BUDGET,
        "note": "只比较索引描述符，不是像素或同源证明；不会修改现有训练分组。",
    }
    if temporal["status"] != "verified":
        result.update(status="unavailable", advice="需有可靠来源分组方能比较跨来源重复项")
        return result
    groups = temporal["groups"]
    sources = sorted(set(groups.values()))
    if len(sources) < 2:
        result["advice"] = "只有一个来源组，不需要做跨来源重复检查"
        return result
    try:
        # np.load reads an entire compressed member even when followed by a
        # slice. Enforce size before decoding any of the added probe's arrays.
        with ZipFile(path) as archive:
            info = {entry.filename: entry.file_size for entry in archive.infolist()}
            packed = sum(info.get(key, 0) for key in
                         ("features.npy", "clip_ids.npy", "times.npy", "gap_limits.npy"))
            if packed > _REPEAT_NPY_BUDGET:
                result.update(status="skipped_budget", advice=(
                    "索引超过只读重复检查预算；可用少量代表性已授权片段另建小索引复核"))
                return result
        with np.load(path, allow_pickle=False) as data:
            clips = np.asarray(data["clip_ids"]).astype(str)
            if len(clips) > _REPEAT_FRAME_BUDGET:
                result.update(status="skipped_budget", advice=(
                    "索引超过只读重复检查帧数上限；可用少量代表性已授权片段另建小索引复核"))
                return result
            features = np.asarray(data["features"], dtype=np.float32)
            times = np.asarray(data["times"], dtype=np.float64)
            limits = _read_limits(data, len(clips), fallback_gap)
        if (features.shape != (len(clips), DESCRIPTOR_DIM)
                or times.shape != clips.shape or not np.all(np.isfinite(features))
                or not np.all(np.isfinite(times)) or not set(clips) <= groups.keys()):
            raise ValueError("invalid descriptor metadata")
    except (BadZipFile, OSError, KeyError, TypeError, ValueError, EOFError):
        result.update(status="unavailable", advice="描述符索引不完整，请用已授权清单重建索引")
        return result
    # Exclude empty/flat views and visually static sequences even when file
    # compression is different but has left the same descriptor.
    thumbnails = features[:, :144]
    informative = (np.std(thumbnails, axis=1) >= 0.05) & (features[:, -1] >= 0.025)
    recent: dict[str, deque[int]] = {}
    owners: dict[bytes, dict[str, int]] = {}
    windows_checked = 0
    for n, item in enumerate(clips):
        clip = str(item)
        chain = recent.setdefault(clip, deque(maxlen=_REPEAT_WINDOW))
        if chain:
            previous = chain[-1]
            gap = float(times[n] - times[previous])
            if gap <= 0.0 or gap > min(limits[n], limits[previous]) + 1e-6:
                chain.clear()
        if not informative[n]:
            chain.clear()
            continue
        chain.append(n)
        if len(chain) < _REPEAT_WINDOW:
            continue
        indices = list(chain)
        samples = thumbnails[indices]
        # All four frames must differ, and each transition must have a
        # meaningful luminance change, not just a footer/timestamp flicker.
        if (len({row.tobytes() for row in samples}) != _REPEAT_WINDOW
                or np.any(np.mean(np.abs(np.diff(samples, axis=0)), axis=1) < 0.018)):
            continue
        windows_checked += 1
        signature = hashlib.sha256(features[indices].astype("<f4", copy=False).tobytes()).digest()
        counts = owners.setdefault(signature, {})
        group = groups[clip]
        counts[group] = counts.get(group, 0) + 1
    counters: dict[str, dict[str, int]] = {}
    matches = 0
    for counts in owners.values():
        if len(counts) < 2:
            continue
        matches += 1
        for group, occurrences in counts.items():
            rolled = counters.setdefault(group, {"matching_windows": 0, "matching_signatures": 0})
            rolled["matching_windows"] += occurrences
            rolled["matching_signatures"] += 1
    affected = [{"group": f"source-{n:02d}", **counters[group]}
                for n, group in enumerate(sources, 1) if group in counters]
    if matches:
        status = "review"
        advice = ("这些源组的动态片段有逐值相同描述符；请人工核对是否重复截取，"
                  "如确为同一录像再在清单中填相同 source_id 后重建。")
    elif windows_checked:
        status = "no_match"
        advice = "未发现满足条件的完全相同描述符序列；不排除裁切或重编码后的重复。"
    else:
        status = "insufficient"
        advice = "没有足够连续且有变化的帧，无法判断跨来源重复；可补清晰动态片段。"
    result.update(status=status, frames_checked=len(clips), windows_checked=windows_checked,
                  cross_source_signatures=matches, affected_groups=affected, advice=advice)
    return result


def summarize_index(path: str | Path, *, hud_sequences: str | Path | None = None) -> dict[str, Any]:
    """Summarize a visual index plus optional independent HUD training readiness."""
    source = Path(path)
    if source.is_dir():
        source = source / "index.json"
    payload = json.loads(source.read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or payload.get("format") != INDEX_FORMAT:
        raise ValueError("不是可用的视频视觉索引，请传入 index.json 或索引目录")
    totals = payload.get("totals", {})
    rate = payload.get("sample_fps", 1.0)
    fallback_gap = (1.5 / rate if isinstance(rate, (int, float)) and not isinstance(rate, bool)
                    and math.isfinite(rate) and rate > 0 else 1.5)
    visual = _inspect_temporal_sources(source.with_name("features.npz"), fallback_gap=fallback_gap)
    hud_path = Path(hud_sequences) if hud_sequences is not None else source.with_name("hud-sequences.npz")
    if hud_path.is_dir():
        hud_path = hud_path / "hud-sequences.npz"
    hud = _inspect_temporal_sources(hud_path, fallback_gap=1.5, hud=True)
    visual_readiness = _recording_readiness(visual, required=3)
    hud_readiness = _recording_readiness(hud, required=2)
    group_details = {}
    bad = []
    unverified = []
    groups = visual.get("groups", {}) if visual["status"] == "verified" else {}
    rows = payload.get("clips", [])
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or not isinstance(row.get("clip_id"), str):
            continue
        cid = row["clip_id"]
        item = {"clip_id": cid, "frames": row.get("frame_count", 0),
                "unreadable_frames": row.get("unreadable_frames", 0),
                "reached_frame_limit": row.get("reached_frame_limit") is True}
        if row.get("error"):
            bad.append(item)
        elif cid in groups:
            group_details.setdefault(groups[cid], []).append(item)
        else:
            unverified.append(item)
    coverage = []
    for n, (group, counts) in enumerate(sorted(visual.get("counts", {}).items()), 1):
        if visual["status"] != "verified":
            break
        members = group_details.get(group, [])
        coverage.append({"group": f"source-{n:02d}", **counts, "members": members,
                         "unreadable_frames": sum(m["unreadable_frames"] for m in members),
                         "capped_clips": sum(m["reached_frame_limit"] for m in members)})
    repeats = _inspect_repeated_descriptors(source.with_name("features.npz"), visual,
                                             fallback_gap=fallback_gap)
    quality_advice = []
    if repeats["status"] == "review":
        quality_advice.append(repeats["advice"])
    if bad:
        quality_advice.append("检查失败片段是否仍在本机且可读取，再重建索引")
    if totals.get("unreadable_frames", 0):
        quality_advice.append("替换损坏或无法解码的帧，保留连续时间段")
    if totals.get("capped_clips", 0):
        quality_advice.append("若要覆盖后半段，复核取帧上限或选择更短的训练片段")
    return {
        "format": payload.get("format"),
        "clips": totals.get("clips", 0),
        "failed_clips": totals.get("failed_clips", 0),
        "frames": totals.get("frames", 0),
        "segments": totals.get("segments", 0),
        "capped_clips": totals.get("capped_clips", 0),
        "unreadable_frames": totals.get("unreadable_frames", 0),
        "source_groups": totals.get("source_groups"),
        "contrastive_pairs": payload.get("contrastive_pairs", 0),
        "diverse_clips": len(payload.get("diverse_clips", [])),
        "source_coverage": coverage, "failed_clip_details": bad,
        "unverified_clip_details": unverified, "quality_advice": quality_advice,
        "cross_source_repetition": repeats,
        "training_readiness": {
            "visual": visual_readiness, "hud": hud_readiness,
            "action_labels": {"available": False, "reason": (
                "视频索引只有视觉变化和可见 HUD，不含已验证的同步按键与奖励；"
                "训练动作策略需另采真人同步示范")},
        },
    }


def _hud_record(spec: VideoClipSpec, frame: np.ndarray, time_seconds: float,
                frame_ref: str, sample_fps: float) -> dict[str, Any]:
    from wwguide.vision.character import has_detector, read_character_state

    team = (spec.labels or {}).get("team_ids", [])
    layout = Layout(frame.shape[1], frame.shape[0])
    state = read_frame(frame, layout, frame_time=time_seconds)
    current = int(state.current_index)
    if state.hud_visible and 0 <= current < len(team) and has_detector(team[current]):
        reading = read_character_state(frame, layout, team[current])
        state.forte = reading.forte
        state.forte_confidence = reading.confidence
    observation = encode_game_state(state, team)
    if (observation.shape != (LIVE_OBSERVATION_DIM,)
            or not np.all(np.isfinite(observation))
            or not math.isfinite(time_seconds) or time_seconds < 0):
        raise ValueError("HUD 观测维数、数值或时间戳异常")
    return {
        "observation": observation.tolist(),
        "time_seconds": float(time_seconds),
        "sample_fps": spec.effective_fps or sample_fps,
        "gap_limit_seconds": spec.gap_limit_seconds or 1.5 / sample_fps,
        "frame_ref": str(frame_ref),
        "clip_id": spec.clip_id,
        "source_id": spec.source_id,
        "source": "video_hud_unlabeled",
        "team": team,
        "hud_visible": bool(state.hud_visible),
        "input_visible": bool(state.input_visible),
        "current_index": current,
    }


def build_hud_observations(
    manifest: str | Path,
    output_dir: str | Path,
    *,
    sample_fps: float = 4.0,
    max_frames_per_clip: int = 2000,
    allow_unverified: bool = False,
    progress: ProgressCallback | None = None,
) -> HudObservationResult:
    """Stream observable HUD states to disk without inferring actions or rewards."""
    _sampling_interval(sample_fps)
    sample_fps = float(sample_fps)
    limit = _frame_limit(max_frames_per_clip)
    specs = load_manifest(manifest, allow_unverified=allow_unverified)
    output = Path(output_dir)
    clip_rows: list[dict[str, Any]] = []
    with atomic_output(output / "hud-observations.jsonl") as handle:
        for ordinal, spec in enumerate(specs, 1):
            records = invalid = 0
            error = first_invalid = ""
            samples = _sample_clip(spec, sample_fps, limit, ordinal, len(specs), progress)
            while True:
                try:
                    time_seconds, frame_ref, frame = next(samples)
                except StopIteration:
                    break
                except (InterruptedError, MemoryError):
                    raise
                except Exception as exc:
                    error = f"{type(exc).__name__}: {exc}"
                    break
                try:
                    record = _hud_record(spec, frame, time_seconds, frame_ref, sample_fps)
                except (InterruptedError, MemoryError):
                    raise
                except Exception as exc:
                    invalid += 1
                    first_invalid = first_invalid or f"{type(exc).__name__}: {exc}"
                    continue
                handle.write(json.dumps(record, ensure_ascii=False, allow_nan=False) + "\n")
                records += 1
            if not records and not error:
                error = first_invalid or "没有可读取的采样帧"
            clip_rows.append({
                "clip_id": spec.clip_id,
                "sample_fps": spec.effective_fps or sample_fps,
                "readable_frames": records,
                "invalid_frames": invalid + spec.unreadable_frames,
                "unreadable_frames": spec.unreadable_frames,
                "reached_frame_limit": records + invalid >= limit,
                "first_invalid": first_invalid,
                "error": error,
            })
        readable = sum(row["readable_frames"] for row in clip_rows)
        if not readable:
            first = clip_rows[0]
            raise ValueError(f"全部素材均无有效观测，{first['clip_id']}：{first['error']}")
    invalid = sum(row["invalid_frames"] for row in clip_rows)
    result = HudObservationResult(
        output_dir=str(output), clips=len(specs),
        frames=readable + invalid, readable_frames=readable, invalid_frames=invalid,
        failed_clips=sum(bool(row["error"]) for row in clip_rows),
        capped_clips=sum(row["reached_frame_limit"] for row in clip_rows))
    _write_json(output / "hud-observations.json", {
        "format": "wwguide-video-hud-observations-v1",
        "sample_fps": sample_fps,
        **asdict(result),
        "has_action_labels": False,
        "note": "包含 HUD 可见性与观测，不含按键或奖励，不能直接作为 PPO 或行为克隆标签",
        "per_clip": clip_rows,
    })
    return result
