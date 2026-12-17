"""NumPy metrics shared by training and portable live policy evaluation."""

from __future__ import annotations

import math

import numpy as np

from wwguide.rl.actions import ACTION_COUNT, action_names_for_count
from wwguide.rl.live_data import _select_training_rows


def _macro_f1(predicted: np.ndarray, expected: np.ndarray) -> float:
    labels = np.unique(expected)
    if labels.size == 0:
        return 0.0
    scores: list[float] = []
    for label in labels:
        true_positive = int(np.sum((predicted == label) & (expected == label)))
        false_positive = int(np.sum((predicted == label) & (expected != label)))
        false_negative = int(np.sum((predicted != label) & (expected == label)))
        denominator = 2 * true_positive + false_positive + false_negative
        scores.append(2.0 * true_positive / denominator if denominator else 0.0)
    return float(np.mean(scores))


def _expected_calibration_error(
    probabilities: np.ndarray,
    predicted: np.ndarray,
    expected: np.ndarray,
    *,
    bins: int = 10,
) -> float:
    """Top-label ECE: lower is better calibrated confidence."""
    if len(expected) == 0:
        return 0.0
    confidence = probabilities[np.arange(len(predicted)), predicted]
    correct = (predicted == expected).astype(np.float32)
    edges = np.linspace(0.0, 1.0, bins + 1)
    error = 0.0
    for index in range(bins):
        low, high = edges[index], edges[index + 1]
        if index == bins - 1:
            selected = (confidence >= low) & (confidence <= high)
        else:
            selected = (confidence >= low) & (confidence < high)
        if not np.any(selected):
            continue
        error += float(np.mean(selected)) * abs(
            float(np.mean(confidence[selected]))
            - float(np.mean(correct[selected]))
        )
    return float(error)


def _confusion_and_per_class(
    predicted: np.ndarray,
    expected: np.ndarray,
    action_count: int = ACTION_COUNT,
) -> tuple[dict[str, dict[str, int]], dict[str, float]]:
    names = action_names_for_count(action_count)
    confusion: dict[str, dict[str, int]] = {}
    per_class: dict[str, float] = {}
    for expected_index in range(action_count):
        mask = expected == expected_index
        if not np.any(mask):
            continue
        name = names[expected_index]
        row: dict[str, int] = {}
        for predicted_index in range(action_count):
            count = int(np.sum(mask & (predicted == predicted_index)))
            if count:
                row[names[predicted_index]] = count
        confusion[name] = row
        per_class[name] = float(np.mean(predicted[mask] == expected_index))
    return confusion, per_class


def _balanced_accuracy(per_class: dict[str, float]) -> float:
    if not per_class:
        return 0.0
    return float(np.mean(list(per_class.values())))


def evaluate_live_policy(model, rows, *, allow_hint: bool = False,
                         confidence_threshold: float = 0.65,
                         team_ids: list[str] | None = None) -> dict:
    """Evaluate a live policy on executed-action rows.

    Hint-only planner output is excluded by default for the same reason it is
    excluded from training: it was never verified as an executed action.
    """
    threshold = float(confidence_threshold)
    if not math.isfinite(threshold) or not 0.0 <= threshold <= 1.0:
        raise ValueError("置信度阈值必须是 0 到 1 之间的有限数值")
    model_action_count = int(getattr(model, "action_count", ACTION_COUNT))
    names = action_names_for_count(model_action_count)
    eligible, _skipped, excluded = _select_training_rows(
        ((1, "evaluation", rows),), allow_hint=allow_hint, team_ids=team_ids,
        action_count=model_action_count)
    observations = [row[0] for row in eligible]
    expected = [row[1] for row in eligible]
    if not observations:
        return {
            "samples": 0,
            "accuracy": 0.0,
            "balanced_accuracy": 0.0,
            "macro_f1": 0.0,
            "mean_confidence": 0.0,
            "low_confidence_rate": 0.0,
            "ece": 0.0,
            "action_coverage": 0,
            "per_class_accuracy": {},
            "confusion": {},
            "predicted_distribution": {},
            "expected_distribution": {},
            "confidence_threshold": threshold,
            "excluded_sessions": excluded,
            "evaluation_scope": "unavailable",
        }
    probability_rows_list: list[np.ndarray] = []
    for observation in observations:
        probabilities = np.asarray(
            model.probabilities(observation), dtype=np.float64).reshape(-1)
        if (probabilities.size != model_action_count
                or not np.all(np.isfinite(probabilities))
                or np.any(probabilities < 0.0)
                or np.any(probabilities > 1.0)
                or abs(float(np.sum(probabilities)) - 1.0) > 1e-4):
            raise ValueError("实时策略输出的概率分布无效")
        probability_rows_list.append(probabilities)
    probability_rows = np.stack(probability_rows_list)
    predicted = np.argmax(probability_rows, axis=1).astype(np.int64)
    expected_array = np.asarray(expected, dtype=np.int64)
    confidence = probability_rows[np.arange(len(predicted)), predicted]
    confusion, per_class = _confusion_and_per_class(
        predicted, expected_array, model_action_count)
    predicted_distribution = {
        names[index]: int(np.sum(predicted == index))
        for index in range(model_action_count)
        if np.any(predicted == index)
    }
    expected_distribution = {
        names[index]: int(np.sum(expected_array == index))
        for index in range(model_action_count)
        if np.any(expected_array == index)
    }
    return {
        "samples": len(expected),
        "accuracy": float(np.mean(predicted == expected_array)),
        "balanced_accuracy": _balanced_accuracy(per_class),
        "macro_f1": _macro_f1(predicted, expected_array),
        "mean_confidence": float(np.mean(confidence)),
        "low_confidence_rate": float(np.mean(confidence < threshold)),
        "ece": _expected_calibration_error(
            probability_rows, predicted, expected_array),
        "action_coverage": int(len(set(expected))),
        "per_class_accuracy": per_class,
        "confusion": confusion,
        "predicted_distribution": predicted_distribution,
        "expected_distribution": expected_distribution,
        "confidence_threshold": threshold,
        "excluded_sessions": excluded,
        "evaluation_scope": "provided_recording",
    }
