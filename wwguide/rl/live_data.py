"""Read-only planning and label filtering for live policy training.

Keep this module free of Torch/model initialization so a dry run can inspect
explicitly supplied recordings without the optional training backend.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import math
from pathlib import Path
import random

import numpy as np

from wwguide.rl.actions import (ACTION_COUNT, ACTION_TO_INDEX, action_index,
                                action_names_for_count, normalize_action)
from wwguide.rl.features import LIVE_OBSERVATION_DIM, read_transitions


def _normalize_team(value) -> str:
    if isinstance(value, (list, tuple)):
        return ",".join(str(item) for item in value)
    return str(value or "")


_WAIT_INDEX = ACTION_TO_INDEX["wait"]
_HINT_SOURCES = {"hint", "hint_unverified"}
_TrainRow = tuple[np.ndarray, int, float, str, str]


@dataclass
class _SessionEvidence:
    number: int
    input_sessions: dict[int, int] = field(default_factory=dict)
    candidates: int = 0
    eligible: int = 0
    executed_rows: int = 0
    executed_actions: int = 0
    nonwait: int = 0


def _select_training_rows(
    recordings, *, allow_hint: bool = False, team_ids: list[str] | None = None,
    action_count: int = ACTION_COUNT,
) -> tuple[list[_TrainRow], int, list[dict]]:
    """Apply label/HUD-vector filters before considering a session's action evidence.

    File ordinals describe rejection without publishing private file paths or
    original session IDs. Missing session metadata conservatively uses one
    session per input file (not one per line).
    """
    expected_team = _normalize_team(team_ids) if team_ids else None
    action_names_for_count(action_count)
    rows: list[_TrainRow] = []
    groups: dict[str, _SessionEvidence] = {}
    skipped = 0
    for number, fallback, items in recordings:
        local_order: dict[str, int] = {}
        for item in items:
            raw_session = item.metadata.get("session_id")
            token = (f"id:{raw_session.strip()}"
                     if isinstance(raw_session, str) and raw_session.strip()
                     else f"file:{fallback}")
            session = groups.get(token)
            if session is None:
                session = groups[token] = _SessionEvidence(len(groups) + 1)
            session.input_sessions[number] = local_order.setdefault(token, len(local_order) + 1)
            session.candidates += 1
            source = str(item.metadata.get("source", "") or "").strip().lower()
            is_hint = source in _HINT_SOURCES
            team_key = _normalize_team(item.metadata.get("team"))
            index = action_index(item.action)
            if ((is_hint and not allow_hint)
                    or (expected_team is not None and team_key != expected_team)
                    or index is None or index >= action_count):
                skipped += 1
                continue
            try:
                observation = np.asarray(item.observation, dtype=np.float32).reshape(-1)
                reward = float(item.reward)
            except (TypeError, ValueError, OverflowError):
                skipped += 1
                continue
            if (observation.size != LIVE_OBSERVATION_DIM
                    or not np.all(np.isfinite(observation)) or not np.isfinite(reward)):
                skipped += 1
                continue
            session.eligible += 1
            is_nonwait = index != _WAIT_INDEX
            session.nonwait += int(is_nonwait)
            if not is_hint:
                session.executed_rows += 1
                session.executed_actions += int(is_nonwait)
            rows.append((observation, index, reward, token, team_key))

    excluded = []
    rejected: set[str] = set()
    for token, session in groups.items():
        if not session.eligible:
            reason = "no_eligible_samples"
        elif not session.nonwait:
            reason = "wait_only"
        elif session.executed_rows and not session.executed_actions:
            # Even with --allow-hint, hints cannot turn a wait-only recorded
            # session into executed-action evidence. Pure hint experiments
            # remain possible when explicitly requested.
            reason = "unverified_actions_only"
        else:
            continue
        excluded.append({
            "session": session.number, "input_files": sorted(session.input_sessions),
            "input_sessions": [{"input": number, "session": ordinal}
                               for number, ordinal in sorted(session.input_sessions.items())],
            "reason": reason, "samples": session.candidates,
            "excluded_eligible_samples": session.eligible})
        rejected.add(token)
        skipped += session.eligible
    return [row for row in rows if row[3] not in rejected], skipped, excluded


def _load_training_rows(
    paths: list[str | Path], *, allow_hint: bool = False,
    team_ids: list[str] | None = None, action_count: int = ACTION_COUNT,
) -> tuple[list[_TrainRow], int, list[dict], int]:
    invalid_lines = 0

    def recordings():
        nonlocal invalid_lines
        for number, path in enumerate(paths, 1):
            target = Path(path)
            try:
                is_file = target.is_file()
            except OSError:
                raise ValueError(f"无法读取第 {number} 个录制输入") from None
            if not is_file:
                raise ValueError(f"第 {number} 个录制输入不存在或不是文件")
            try:
                items, invalid = read_transitions(target, strict=False)
                identity = str(target.resolve())
            except (OSError, RuntimeError, ValueError):
                raise ValueError(f"无法读取第 {number} 个录制输入") from None
            invalid_lines += invalid
            yield number, identity, items

    rows, skipped, excluded = _select_training_rows(
        recordings(), allow_hint=allow_hint, team_ids=team_ids, action_count=action_count)
    return rows, skipped + invalid_lines, excluded, invalid_lines


def _exclusions_message(excluded: list[dict]) -> str:
    reasons = {
        "wait_only": "有效样本只有等待（wait）",
        "no_eligible_samples": "没有符合本次筛选的有效样本",
        "unverified_actions_only": "已执行样本只有等待，其他动作只是未验证的提示",
    }
    return "；".join(
        f"会话 #{row['session']}（输入 {','.join(map(str, row['input_files']))}，"
        f"{row['samples']} 条）：{reasons[row['reason']]}" for row in excluded)


_SCOPE_NONE = "none"
_SCOPE_RECORDINGS = "held_out_recording_sessions"
_SCOPE_LEGACY_GROUPS = "grouped_unverified_origin"
_SCOPE_SAME = "within_recording_session"
_SCOPE_LEGACY_SAME = "within_legacy_input"


@dataclass
class _LiveTrainingPlan:
    training: list[_TrainRow]
    validation: list[_TrainRow]
    skipped: int
    invalid_lines: int
    excluded_sessions: list[dict]
    validation_scope: str
    validation_reason: str
    effective_fraction: float

    @property
    def validation_grouped(self) -> bool:
        return self.validation_scope in {_SCOPE_RECORDINGS, _SCOPE_LEGACY_GROUPS}

    @property
    def validation_sessions(self) -> int:
        return len({row[3] for row in self.validation})


def _prepare_live_training(
    paths: list[str | Path], *, validation_fraction: float = 0.2, seed: int = 7,
    allow_hint: bool = False, team_ids: list[str] | None = None,
    action_count: int = ACTION_COUNT,
) -> _LiveTrainingPlan:
    """Build exactly one shared deterministic data plan, without touching the model."""
    fraction = float(validation_fraction)
    if not math.isfinite(fraction):
        raise ValueError("验证集比例必须是有限数值")
    fraction = max(0.0, min(0.5, fraction))
    rows, skipped, excluded, invalid = _load_training_rows(
        paths, allow_hint=allow_hint, team_ids=team_ids, action_count=action_count)
    validation: list[_TrainRow] = []
    scope = _SCOPE_NONE
    if not rows:
        reason = "no_trainable_actions"
    elif fraction == 0.0:
        reason = "disabled"
    elif len(rows) < 5:
        reason = "too_few_samples"
    else:
        grouped: dict[str, list[_TrainRow]] = {}
        for row in rows:
            grouped.setdefault(row[3], []).append(row)
        provenance_known = all(key.startswith("id:") for key in grouped)
        if len(grouped) >= 2:
            keys = sorted(grouped)
            random.Random(seed).shuffle(keys)
            target = max(1, int(round(len(rows) * fraction)))
            chosen: set[str] = set()
            selected_count = 0
            for key in keys:
                if len(grouped[key]) > len(rows) * 0.6 and len(keys) > 1:
                    continue
                chosen.add(key)
                selected_count += len(grouped[key])
                if selected_count >= target:
                    break
            if not chosen:
                # Keep the large session for training rather than validating it.
                chosen.add(min(keys, key=lambda key: len(grouped[key])))
            validation = [row for row in rows if row[3] in chosen]
            rows = [row for row in rows if row[3] not in chosen]
            if provenance_known:
                scope, reason = _SCOPE_RECORDINGS, "distinct_explicit_session_ids"
            else:
                scope, reason = _SCOPE_LEGACY_GROUPS, "legacy_origin_not_verified"
        else:
            shuffled = list(rows)
            random.Random(seed).shuffle(shuffled)
            split = max(1, int(len(shuffled) * (1.0 - fraction)))
            validation, rows = shuffled[split:], shuffled[:split]
            if provenance_known:
                scope, reason = _SCOPE_SAME, "only_one_recording_session"
            else:
                scope, reason = _SCOPE_LEGACY_SAME, "only_one_legacy_input"

        if validation and (not any(row[1] != _WAIT_INDEX for row in rows)
                           or not any(row[1] != _WAIT_INDEX for row in validation)):
            # A row split can isolate the one real action. Never report a
            # side containing only wait as action validation.
            rows.extend(validation)
            validation = []
            scope, reason = _SCOPE_NONE, "one_split_has_only_wait"

    return _LiveTrainingPlan(rows, validation, skipped, invalid, excluded, scope,
                             reason, fraction)


def _split_counts(rows: list[_TrainRow], names: tuple[str, ...]) -> dict:
    counts = dict.fromkeys(names, 0)
    for row in rows:
        counts[names[row[1]]] += 1
    waiting = counts["wait"]
    groups = {row[3] for row in rows}
    return {
        "samples": len(rows), "nonwait_samples": len(rows) - waiting,
        "wait_samples": waiting, "action_counts": counts, "groups": len(groups),
        "explicit_recording_sessions": sum(key.startswith("id:") for key in groups),
        "legacy_file_groups": sum(key.startswith("file:") for key in groups),
    }


def preview_live_training(
    paths: list[str | Path], *, validation_fraction: float = 0.2, seed: int = 7,
    allow_hint: bool = False, team_ids: list[str] | None = None,
    action_count: int = ACTION_COUNT,
) -> dict:
    """Read explicit inputs only, without constructing a trainer or writing output."""
    names = action_names_for_count(action_count)
    plan = _prepare_live_training(
        paths, validation_fraction=validation_fraction, seed=seed,
        allow_hint=allow_hint, team_ids=team_ids, action_count=len(names))
    all_retained = _split_counts(plan.training + plan.validation, names)
    detached_session_rows = sum(row["excluded_eligible_samples"] for row in plan.excluded_sessions)
    scope_notes = {
        _SCOPE_NONE: "没有留出验证，不能据此评价泛化。",
        _SCOPE_RECORDINGS: "训练、留出使用不同显式会话 ID；这不是泛化结果，也不证明内容没有复制。",
        _SCOPE_LEGACY_GROUPS: "含无记录会话 ID 的旧文件；按组切分不证明来源独立。",
        _SCOPE_SAME: "训练与验证来自同一录制会话，不是独立留出。",
        _SCOPE_LEGACY_SAME: "训练与验证来自同一旧文件，且缺少来源证据，不是独立留出。",
    }
    return {
        "schema_version": 1, "dry_run": True,
        "status": "eligible" if plan.training else "no_trainable_actions",
        "message": ("仅预览数据，不代表样本已足够或模型已验证。" if plan.training else
                    "没有可用于动作训练的非等待样本；未创建模型。"),
        "input_files": len(paths), "action_count": len(names),
        "allow_hint": bool(allow_hint), "team_filter_applied": bool(team_ids),
        "validation_fraction": plan.effective_fraction,
        "retained": all_retained,
        "training": _split_counts(plan.training, names),
        "validation": {
            **_split_counts(plan.validation, names), "scope": plan.validation_scope,
            "reason": plan.validation_reason, "note": scope_notes[plan.validation_scope],
            "independent_by_session_id": plan.validation_scope == _SCOPE_RECORDINGS,
        },
        "skipped_samples": plan.skipped,
        "skipped_invalid_lines": plan.invalid_lines,
        "skipped_row_filters": plan.skipped - plan.invalid_lines - detached_session_rows,
        "skipped_session_filters": detached_session_rows,
        "excluded_sessions": plan.excluded_sessions,
    }


def summarize_recording(path: str | Path) -> dict:
    rows, invalid_lines = read_transitions(path, strict=False)
    trainable, _skipped, excluded_sessions = _select_training_rows(((1, "inspection", rows),))
    counts: dict[str, int] = {}
    sources: dict[str, int] = {}
    sessions: set[str] = set()
    teams: dict[str, int] = {}
    rewards: list[float] = []
    unverified_hint_samples = 0
    for item in rows:
        action = normalize_action(item.action) or "unknown"
        counts[action] = counts.get(action, 0) + 1
        source = str(item.metadata.get("source") or "unknown")
        sources[source] = sources.get(source, 0) + 1
        if source.strip().lower() in _HINT_SOURCES:
            unverified_hint_samples += 1
        session = item.metadata.get("session_id")
        if session:
            sessions.add(str(session))
        team = item.metadata.get("team")
        if isinstance(team, list) and team:
            key = ",".join(str(value) for value in team)
            teams[key] = teams.get(key, 0) + 1
        rewards.append(float(item.reward))
    reward_array = np.asarray(rewards, dtype=np.float32)
    return {
        "path": str(path),
        "samples": len(rows),
        "trainable_samples": len(trainable),
        "trainable_nonwait_samples": sum(row[1] != _WAIT_INDEX for row in trainable),
        "excluded_sessions": excluded_sessions,
        "unverified_hint_samples": unverified_hint_samples,
        "invalid_lines": invalid_lines,
        "sessions": len(sessions),
        "actions": counts,
        "action_coverage": len([name for name in counts if name != "unknown"]),
        "wait_ratio": (
            counts.get("wait", 0) / len(rows) if rows else 0.0),
        "sources": sources,
        "teams": teams,
        "session_count": len(sessions),
        "reward_mean": float(reward_array.mean()) if rows else 0.0,
        "reward_std": float(reward_array.std()) if rows else 0.0,
        "reward_min": float(reward_array.min()) if rows else 0.0,
        "reward_max": float(reward_array.max()) if rows else 0.0,
    }
