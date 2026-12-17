"""NumPy-only inference for the local live policy.

Training stays in PyTorch.  This module reads the small ``wwguide-live-bc-v1``
weights directly so the packaged desktop app can use a trained model without
shipping the multi-hundred-megabyte Torch runtime.
"""

from __future__ import annotations

import json
import zipfile
import pickle
from pathlib import Path
from typing import Any

import numpy as np

from wwguide.rl.archive import write_npz
from wwguide.rl.actions import (ACTION_COUNT, action_name_for_count,
                                action_names_for_count)
from wwguide.rl.features import LIVE_OBSERVATION_DIM


class NumpyLiveModel:
    def __init__(self, weights: dict[str, np.ndarray],
                 observation_dim: int = LIVE_OBSERVATION_DIM,
                 action_count: int = ACTION_COUNT,
                 calibration_temperature: float = 1.0) -> None:
        if observation_dim != LIVE_OBSERVATION_DIM:
            raise ValueError(f"实时策略观测维度必须为 {LIVE_OBSERVATION_DIM}")
        if action_count <= 0:
            raise ValueError("实时策略维度必须为正整数")
        self.weights = {name: np.asarray(value, dtype=np.float32)
                        for name, value in weights.items()}
        self.observation_dim = int(observation_dim)
        self.action_count = int(action_count)
        action_names_for_count(self.action_count)
        temperature = float(calibration_temperature)
        if not np.isfinite(temperature) or temperature <= 0.0:
            raise ValueError("实时策略校准温度必须是正的有限数值")
        self.calibration_temperature = temperature
        self.training_summary: dict[str, Any] = {}
        required = {
            "backbone.0.weight", "backbone.0.bias",
            "backbone.2.weight", "backbone.2.bias",
            "actor.weight", "actor.bias",
        }
        missing = required - set(self.weights)
        if missing:
            raise ValueError("实时策略权重不完整：" + ", ".join(sorted(missing)))
        for name, value in self.weights.items():
            if not np.all(np.isfinite(value)):
                raise ValueError(f"实时策略权重包含 NaN 或无穷大：{name}")
        first = self.weights["backbone.0.weight"]
        second = self.weights["backbone.2.weight"]
        actor = self.weights["actor.weight"]
        if (first.ndim != 2 or second.ndim != 2 or actor.ndim != 2
                or first.shape[0] == 0 or second.shape[0] == 0
                or first.shape[1] != self.observation_dim
                or second.shape[1] != first.shape[0]
                or actor.shape != (self.action_count, second.shape[0])):
            raise ValueError("实时策略权重形状与观测/动作维度不匹配")
        if (self.weights["backbone.0.bias"].shape != (first.shape[0],)
                or self.weights["backbone.2.bias"].shape != (second.shape[0],)
                or self.weights["actor.bias"].shape != (self.action_count,)):
            raise ValueError("实时策略偏置形状不匹配")

    def probabilities(self, observation: np.ndarray) -> np.ndarray:
        values = np.asarray(observation, dtype=np.float32).reshape(-1)
        if values.size != self.observation_dim:
            raise ValueError(
                f"实时观测应为 {self.observation_dim} 维，实际 {values.size} 维")
        if not np.all(np.isfinite(values)):
            raise ValueError("实时观测包含 NaN 或无穷大")
        obs = values.reshape(1, self.observation_dim)
        hidden = np.tanh(
            obs @ self.weights["backbone.0.weight"].T
            + self.weights["backbone.0.bias"])
        hidden = np.tanh(
            hidden @ self.weights["backbone.2.weight"].T
            + self.weights["backbone.2.bias"])
        logits = (
            hidden @ self.weights["actor.weight"].T
            + self.weights["actor.bias"]).reshape(-1)
        logits = logits / self.calibration_temperature
        if not np.all(np.isfinite(logits)):
            raise ValueError("实时策略输出包含 NaN 或无穷大")
        logits = logits - float(np.max(logits))
        exp = np.exp(logits)
        total = float(np.sum(exp))
        if not np.isfinite(total) or total <= 0.0:
            raise ValueError("实时策略概率归一化失败")
        return exp / total

    def choose(self, observation: np.ndarray) -> tuple[str, float]:
        probabilities = self.probabilities(observation)
        index = int(np.argmax(probabilities))
        return (action_name_for_count(index, self.action_count),
                float(probabilities[index]))

    def training_diagnostics(self) -> dict[str, Any]:
        """Return portable, human-readable evidence from the last training run."""
        summary = dict(getattr(self, "training_summary", {}) or {})
        if not summary:
            return {
                "available": False,
                "reason": "模型没有嵌入训练摘要（可能是旧版本导出）",
            }
        warnings = [str(item) for item in (summary.get("warnings") or [])]
        per_class = summary.get("validation_per_class_accuracy") or {}
        weakest = None
        if isinstance(per_class, dict) and per_class:
            try:
                name, value = min(per_class.items(), key=lambda pair: float(pair[1]))
                weakest = {"action": str(name), "accuracy": float(value)}
            except (TypeError, ValueError):
                weakest = None
        return {
            "available": True,
            "validation_samples": int(summary.get("validation_samples", 0) or 0),
            "validation_accuracy": float(summary.get("validation_accuracy", 0.0) or 0.0),
            "validation_macro_f1": float(summary.get("validation_macro_f1", 0.0) or 0.0),
            "validation_balanced_accuracy": float(
                summary.get("validation_balanced_accuracy", 0.0) or 0.0),
            "validation_ece": float(summary.get("validation_ece", 0.0) or 0.0),
            "validation_low_confidence_rate": float(
                summary.get("validation_low_confidence_rate", 0.0) or 0.0),
            "validation_grouped": bool(summary.get("validation_grouped", False)),
            "validation_sessions": int(summary.get("validation_sessions", 0) or 0),
            "weakest_action": weakest,
            "warnings": warnings,
        }


class _Storage:
    def __init__(self, data: bytes, dtype: str = "float32") -> None:
        self.data = data
        self.dtype = np.dtype(dtype)


class _TorchUnpickler(pickle.Unpickler):
    """Small, read-only Torch checkpoint reader for plain tensor state dicts."""

    def __init__(self, handle, archive: zipfile.ZipFile, prefix: str) -> None:
        super().__init__(handle)
        self.archive = archive
        self.prefix = prefix

    def find_class(self, module: str, name: str):
        if module == "torch._utils" and name == "_rebuild_tensor_v2":
            def rebuild(storage, offset, size, stride, *_args, **_kwargs):
                # The ndarray constructor checks that the view fits its buffer.
                if not isinstance(storage, _Storage) or type(offset) is not int or offset < 0:
                    raise ValueError("Torch 张量存储或偏移量无效")
                itemsize = storage.dtype.itemsize
                return _Tensor(np.ndarray(
                    shape=size, dtype=storage.dtype, buffer=storage.data,
                    offset=offset * itemsize, strides=tuple(step * itemsize for step in stride)))
            return rebuild
        if module == "collections" and name == "OrderedDict":
            from collections import OrderedDict
            return OrderedDict
        if module == "builtins" and name in {
                "dict", "list", "tuple", "set", "float", "int", "str",
                "bool", "NoneType"}:
            return getattr(__builtins__, name) if not isinstance(
                __builtins__, dict) else __builtins__[name]
        if module == "torch" and name == "FloatStorage":
            return "float32"
        if module == "torch" and name == "DoubleStorage":
            return "float64"
        if module == "torch" and name == "LongStorage":
            return "int64"
        if module == "torch" and name == "IntStorage":
            return "int32"
        raise pickle.UnpicklingError(
            f"不允许加载的 Torch 类型：{module}.{name}")

    def persistent_load(self, pid):
        tag, storage_type, key, _location, numel = pid
        if (tag != "storage" or storage_type not in ("float32", "float64", "int32", "int64")
                or type(numel) is not int or numel < 0):
            raise ValueError("不支持的 Torch 权重存储")
        raw = self.archive.read(f"{self.prefix}data/{key}")
        if len(raw) != numel * np.dtype(storage_type).itemsize:
            raise ValueError("Torch 权重存储长度无效")
        return _Storage(raw, storage_type)


class _Tensor:
    def __init__(self, value: np.ndarray) -> None:
        self.value = np.asarray(value, dtype=np.float32)

    def detach(self):
        return self

    def cpu(self):
        return self

    def numpy(self) -> np.ndarray:
        return self.value


def load_numpy_policy(path: str | Path) -> NumpyLiveModel:
    """Load either a native ``.npz`` export or a PyTorch ``.pt`` archive."""
    file_path = Path(path)
    if not file_path.is_file():
        raise ValueError("实时策略模型文件不存在")
    if file_path.suffix.lower() == ".npz":
        try:
            with np.load(file_path, allow_pickle=False) as archive:
                weights = {name: archive[name] for name in archive.files}
        except (OSError, TypeError, ValueError, EOFError, zipfile.BadZipFile) as exc:
            raise ValueError("无法读取 NPZ 实时策略权重") from exc
        fmt = weights.pop("_format", None)
        if fmt is None or fmt.size != 1 or str(fmt.item()) != "wwguide-live-bc-v1":
            raise ValueError("NPZ 缺少或不支持实时策略格式标记")
        obs_raw = weights.pop("_observation_dim", None)
        act_raw = weights.pop("_action_count", None)
        if obs_raw is None or act_raw is None:
            raise ValueError("NPZ 缺少观测/动作维度信息")
        try:
            if any(a.size != 1 or a.dtype.kind not in "iu" for a in (obs_raw, act_raw)):
                raise ValueError("维度必须为单个整数")
            observation_dim = int(obs_raw.item())
            action_count = int(act_raw.item())
        except (IndexError, TypeError, ValueError, OverflowError) as exc:
            raise ValueError("NPZ 维度信息损坏") from exc
        temperature_raw = weights.pop("_calibration_temperature", None)
        temperature = 1.0
        if temperature_raw is not None:
            try:
                temperature = float(temperature_raw.item())
            except (IndexError, TypeError, ValueError, OverflowError) as exc:
                raise ValueError("NPZ 校准温度损坏") from exc
        summary_raw = weights.pop("_training_summary_json", None)
        summary: dict[str, Any] = {}
        if summary_raw is not None:
            try:
                decoded = json.loads(str(np.asarray(summary_raw).reshape(-1)[0]))
                if isinstance(decoded, dict):
                    summary = decoded
            except (IndexError, TypeError, ValueError, json.JSONDecodeError):
                summary = {}
        model = NumpyLiveModel(
            weights, observation_dim, action_count,
            calibration_temperature=temperature)
        model.training_summary = summary
        return model
    try:
        with zipfile.ZipFile(file_path) as archive:
            pickle_name = next(
                (name for name in archive.namelist() if name.endswith("data.pkl")),
                None)
            if pickle_name is None:
                raise KeyError("data.pkl")
            prefix = pickle_name[: -len("data.pkl")]
            with archive.open(pickle_name) as handle:
                payload = _TorchUnpickler(handle, archive, prefix).load()
    except (OSError, KeyError, EOFError, TypeError, IndexError, OverflowError, zipfile.BadZipFile,
            pickle.UnpicklingError, ValueError) as exc:
        raise ValueError(
            "实时模型既不是本地 NPZ，也不是兼容的 PyTorch 权重") from exc
    if not isinstance(payload, dict) or payload.get("format") != "wwguide-live-bc-v1":
        raise ValueError("这不是 21 维实时策略模型")
    state = payload.get("state_dict")
    if not isinstance(state, dict):
        raise ValueError("实时策略权重格式不正确")
    weights: dict[str, np.ndarray] = {}
    for name, value in state.items():
        if hasattr(value, "detach"):
            weights[name] = value.detach().cpu().numpy()
        else:
            weights[name] = np.asarray(value, dtype=np.float32)
    try:
        model = NumpyLiveModel(
            weights,
            int(payload.get("observation_dim", LIVE_OBSERVATION_DIM)),
            int(payload.get("action_count", ACTION_COUNT)),
            calibration_temperature=float(payload.get(
                "calibration_temperature", 1.0)),
        )
        raw_summary = payload.get("result")
        if isinstance(raw_summary, dict):
            model.training_summary = raw_summary
        return model
    except (TypeError, ValueError) as exc:
        raise ValueError(f"实时策略权重损坏：{exc}") from exc


def export_numpy_policy(source: str | Path, output: str | Path) -> Path:
    """Convert a live Torch or NPZ checkpoint into the portable NPZ format."""
    model = load_numpy_policy(source)
    target = Path(output)
    if target.suffix.lower() != ".npz":
        target = Path(str(target) + ".npz")
    summary = getattr(model, "training_summary", {}) or {}
    write_npz(
        target,
        **model.weights,
        _observation_dim=np.asarray([model.observation_dim]),
        _action_count=np.asarray([model.action_count]),
        _calibration_temperature=np.asarray(
            [model.calibration_temperature]),
        _training_summary_json=np.asarray([
            json.dumps(summary, ensure_ascii=False, sort_keys=True)]),
        _format=np.asarray(["wwguide-live-bc-v1"]),
    )
    return target
