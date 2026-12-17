"""Live-observation policy and offline training for the local combat stack.

The 21-dimensional policy consumes only values the local vision pipeline can
actually observe.  It is intentionally separate from the richer 33-dimensional
simulator policy: weights are not interchangeable between the two encoders.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
import math
import os
from pathlib import Path
import random
import tempfile

import numpy as np
import torch
from torch import nn

from wwguide.rl.actions import (ACTION_ALIASES, ACTION_COUNT, ACTION_NAMES,
                                ACTION_TO_INDEX, INDEX_TO_ACTION, action_index,
                                action_name_for_count, action_names_for_count,
                                allowed_actions)
from wwguide.rl.features import LIVE_OBSERVATION_DIM
from wwguide.rl.live_data import (
    _SCOPE_LEGACY_GROUPS, _SCOPE_RECORDINGS, _WAIT_INDEX,
    _exclusions_message, _prepare_live_training, preview_live_training, summarize_recording,
)
from wwguide.rl.evaluation import (
    _balanced_accuracy, _confusion_and_per_class, _expected_calibration_error,
    _macro_f1, evaluate_live_policy,
)


@dataclass
class LivePolicyConfig:
    observation_dim: int = LIVE_OBSERVATION_DIM
    action_count: int = ACTION_COUNT
    hidden_size: int = 64
    epochs: int = 40
    batch_size: int = 64
    learning_rate: float = 3e-4
    weight_decay: float = 1e-4
    seed: int = 7
    confidence_threshold: float = 0.65

    def __post_init__(self) -> None:
        if self.observation_dim < 1 or self.action_count < 1:
            raise ValueError("实时策略观测维度和动作数必须为正整数")
        if self.hidden_size < 1 or self.epochs < 1 or self.batch_size < 1:
            raise ValueError("实时策略隐藏层、训练轮数和批大小必须为正整数")
        if (not math.isfinite(self.learning_rate)
                or self.learning_rate <= 0.0):
            raise ValueError("实时策略学习率必须是正的有限数值")
        if (not math.isfinite(self.weight_decay)
                or self.weight_decay < 0.0):
            raise ValueError("实时策略权重衰减必须是非负有限数值")
        if (not math.isfinite(self.confidence_threshold)
                or not 0.0 <= self.confidence_threshold <= 1.0):
            raise ValueError("实时策略置信度阈值必须在 0 到 1 之间")


class LiveActorCritic(nn.Module):
    def __init__(self, observation_dim: int = LIVE_OBSERVATION_DIM,
                 action_count: int = ACTION_COUNT,
                 hidden_size: int = 64) -> None:
        super().__init__()
        self.observation_dim = observation_dim
        self.action_count = action_count
        self.hidden_size = hidden_size
        self.backbone = nn.Sequential(
            nn.Linear(observation_dim, hidden_size),
            nn.Tanh(),
            nn.Linear(hidden_size, hidden_size),
            nn.Tanh(),
        )
        self.actor = nn.Linear(hidden_size, action_count)
        self.critic = nn.Linear(hidden_size, 1)

    def forward(self, observation: torch.Tensor):
        hidden = self.backbone(observation)
        return self.actor(hidden), self.critic(hidden).squeeze(-1)

    def probabilities(self, observation: np.ndarray) -> np.ndarray:
        values = np.asarray(observation, dtype=np.float32).reshape(-1)
        if values.size != self.observation_dim:
            raise ValueError(
                f"实时观测应为 {self.observation_dim} 维，实际 {values.size} 维")
        if not np.all(np.isfinite(values)):
            raise ValueError("实时观测包含 NaN 或无穷大")
        obs = torch.as_tensor(values, dtype=torch.float32).reshape(1, -1)
        with torch.no_grad():
            logits, _value = self(obs)
            temperature = float(getattr(self, "calibration_temperature", 1.0))
            if not math.isfinite(temperature) or temperature <= 0.0:
                raise ValueError("实时策略校准温度无效")
            logits = logits / temperature
            probabilities = torch.softmax(logits, dim=-1).numpy().reshape(-1)
            if not np.all(np.isfinite(probabilities)):
                raise ValueError("实时策略输出包含 NaN 或无穷大")
            return probabilities

    def choose(self, observation: np.ndarray) -> tuple[str, float]:
        probabilities = self.probabilities(observation)
        index = int(np.argmax(probabilities))
        return (action_name_for_count(index, self.action_count),
                float(probabilities[index]))


@dataclass
class LiveTrainResult:
    samples: int
    loss: float
    train_accuracy: float
    validation_accuracy: float
    validation_samples: int
    class_counts: dict[str, int]
    model_path: str
    skipped_samples: int = 0
    train_macro_f1: float = 0.0
    validation_macro_f1: float = 0.0
    warnings: list[str] | None = None
    validation_confidence_mean: float = 0.0
    validation_low_confidence_rate: float = 0.0
    validation_ece: float = 0.0
    validation_per_class_accuracy: dict[str, float] | None = None
    validation_confusion: dict[str, dict[str, int]] | None = None
    validation_grouped: bool = False
    validation_sessions: int = 0
    validation_teams: dict[str, int] | None = None
    validation_balanced_accuracy: float = 0.0
    calibration_temperature: float = 1.0
    confidence_threshold: float = 0.65
    training_missing_actions: list[str] | None = None
    excluded_sessions: list[dict] = field(default_factory=list)
    validation_scope: str = "none"
    validation_independent_by_session_id: bool = False


class LivePolicyTrainer:
    """Behavior-cloning trainer for recorded live observations.

    The recording must contain actions chosen by a competent player or by the
    scripted local combat stack.  Rewards are used as sample weights when they
    are positive; this is offline imitation, not on-policy PPO.
    """

    def __init__(self, config: LivePolicyConfig | None = None) -> None:
        self.config = config or LivePolicyConfig()
        if self.config.observation_dim != LIVE_OBSERVATION_DIM:
            raise ValueError(
                "实时策略固定使用 21 维观测")
        action_names_for_count(self.config.action_count)
        torch.manual_seed(self.config.seed)
        np.random.seed(self.config.seed)
        random.seed(self.config.seed)
        self.model = LiveActorCritic(
            self.config.observation_dim,
            self.config.action_count,
            self.config.hidden_size,
        )
        self.model.calibration_temperature = 1.0

    def train(self, paths: list[str | Path], *,
              validation_fraction: float = 0.2,
              allow_hint: bool = False,
              team_ids: list[str] | None = None) -> LiveTrainResult:
        plan = _prepare_live_training(
            paths, validation_fraction=validation_fraction, seed=self.config.seed,
            allow_hint=allow_hint, team_ids=team_ids, action_count=int(self.config.action_count))
        rows, validation_rows = plan.training, plan.validation
        skipped, excluded_sessions = plan.skipped, plan.excluded_sessions
        validation_grouped, validation_sessions = plan.validation_grouped, plan.validation_sessions
        discarded_idle_split = plan.validation_reason == "one_split_has_only_wait"
        if not rows:
            detail = _exclusions_message(excluded_sessions)
            raise ValueError(
                "没有可训练的实时样本：需要有效的 21 维观测和至少一个非等待动作"
                + (f"。已排除：{detail}" if detail else ""))
        if not any(row[1] != _WAIT_INDEX for row in rows):
            raise ValueError("验证切分后没有非等待训练动作；请增加录制动作")
        observations = np.stack([row[0] for row in rows])
        actions = np.asarray([row[1] for row in rows], dtype=np.int64)
        rewards = np.asarray([row[2] for row in rows], dtype=np.float32)
        weights = np.ones_like(rewards)
        positive = rewards > 0.0
        weights[positive] = 1.0 + np.minimum(rewards[positive], 5.0)
        action_count = int(self.config.action_count)
        action_names = action_names_for_count(action_count)
        counts = {
            action_names[index]: int(np.sum(actions == index))
            for index in range(action_count)
        }
        training_missing_classes = [
            action_names[index] for index in range(action_count)
            if counts[action_names[index]] == 0
        ]
        optimizer = torch.optim.Adam(
            self.model.parameters(),
            lr=self.config.learning_rate,
            weight_decay=self.config.weight_decay,
        )
        indices = np.arange(len(rows))
        self.model.train()
        last_loss = 0.0
        for _epoch in range(max(1, self.config.epochs)):
            random.shuffle(indices)
            for start in range(0, len(indices), max(1, self.config.batch_size)):
                batch = indices[start:start + max(1, self.config.batch_size)]
                obs = torch.as_tensor(observations[batch], dtype=torch.float32)
                action = torch.as_tensor(actions[batch], dtype=torch.int64)
                weight = torch.as_tensor(weights[batch], dtype=torch.float32)
                logits, value = self.model(obs)
                cross_entropy = nn.functional.cross_entropy(
                    logits, action, reduction="none")
                policy_loss = (cross_entropy * weight).mean()
                target_value = torch.as_tensor(rewards[batch], dtype=torch.float32)
                value_loss = nn.functional.mse_loss(value, target_value)
                loss = policy_loss + 0.1 * value_loss
                if not torch.isfinite(loss):
                    raise ValueError(
                        "实时策略训练出现 NaN/Inf；请检查录制中的奖励与观测")
                optimizer.zero_grad()
                loss.backward()
                nn.utils.clip_grad_norm_(self.model.parameters(), 0.5)
                optimizer.step()
                last_loss = float(loss.item())
        self.model.eval()
        calibration_temperature = 1.0
        # Fit temperature only on the training split. The validation split must
        # stay untouched so its accuracy/ECE remain an honest held-out estimate.
        with torch.no_grad():
            calibration_logits, _value = self.model(
                torch.as_tensor(observations, dtype=torch.float32))
        logits_for_temperature = calibration_logits.numpy().astype(np.float64)
        best_loss = float("inf")
        for candidate in np.geomspace(0.1, 5.0, 21):
            scaled = logits_for_temperature / float(candidate)
            scaled -= np.max(scaled, axis=1, keepdims=True)
            probabilities = np.exp(scaled)
            probabilities /= np.sum(probabilities, axis=1, keepdims=True)
            selected = probabilities[np.arange(len(actions)), actions]
            candidate_loss = float(-np.mean(np.log(
                np.clip(selected, 1e-9, 1.0))))
            if candidate_loss < best_loss:
                best_loss = candidate_loss
                calibration_temperature = float(candidate)
        self.model.calibration_temperature = calibration_temperature
        with torch.no_grad():
            logits, _value = self.model(
                torch.as_tensor(observations, dtype=torch.float32))
            predicted = logits.argmax(dim=-1).numpy()
        accuracy = float(np.mean(predicted == actions))
        train_macro_f1 = _macro_f1(predicted, actions)
        validation_accuracy = 0.0
        validation_macro_f1 = 0.0
        validation_confidence_mean = 0.0
        validation_low_confidence_rate = 0.0
        validation_ece = 0.0
        validation_per_class: dict[str, float] = {}
        validation_confusion: dict[str, dict[str, int]] = {}
        validation_teams: dict[str, int] = {}
        validation_balanced_accuracy = 0.0
        if validation_rows:
            validation_obs = np.stack([row[0] for row in validation_rows])
            validation_actions = np.asarray(
                [row[1] for row in validation_rows], dtype=np.int64)
            with torch.no_grad():
                validation_logits, _value = self.model(
                    torch.as_tensor(validation_obs, dtype=torch.float32))
                validation_logits = validation_logits / float(
                    calibration_temperature)
                validation_probabilities = torch.softmax(
                    validation_logits, dim=-1).numpy().astype(np.float64)
                validation_predicted = validation_probabilities.argmax(axis=-1)
                validation_accuracy = float(np.mean(
                    validation_predicted == validation_actions))
                validation_macro_f1 = _macro_f1(
                    validation_predicted, validation_actions)
                validation_confidences = validation_probabilities[
                    np.arange(len(validation_predicted)), validation_predicted
                ]
                validation_confidence_mean = float(
                    np.mean(validation_confidences))
                validation_low_confidence_rate = float(
                    np.mean(validation_confidences
                             < self.config.confidence_threshold))
                validation_ece = _expected_calibration_error(
                    validation_probabilities, validation_predicted,
                    validation_actions)
                (validation_confusion,
                 validation_per_class) = _confusion_and_per_class(
                    validation_predicted, validation_actions,
                    action_count)
                validation_balanced_accuracy = _balanced_accuracy(
                    validation_per_class)
            for row in validation_rows:
                team = row[4]
                validation_teams[team] = validation_teams.get(team, 0) + 1
        warnings: list[str] = []
        training_team_keys = {
            row[4] for row in rows if row[4]
        }
        validation_classes = {
            action_names[index] for index in np.unique(
                [row[1] for row in validation_rows])
        }
        basic_skips = skipped - sum(row["excluded_eligible_samples"] for row in excluded_sessions)
        if basic_skips:
            warnings.append(f"已跳过 {basic_skips} 条无效样本")
        if allow_hint:
            warnings.append("研究模式允许未验证的提示；指标不能视作真实动作验证")
        elif skipped:
            warnings.append("默认排除未验证的提示步骤；真实按键示范才用于策略训练")
        if excluded_sessions:
            warnings.append(f"已排除录制会话：{_exclusions_message(excluded_sessions)}")
        if discarded_idle_split:
            warnings.append("切分的一侧只有等待动作，已取消此次验证切分；不会给出验证分数")
        if len(rows) < 50:
            warnings.append("样本少于 50 条，模型泛化能力有限")
        if len(training_team_keys) > 1:
            warnings.append(
                "训练数据包含多套阵容，但 21 维观测不含角色身份；"
                "建议用 --team 为每套阵容单独训练，避免同一画面映射到不同动作")
        if len(counts) and sum(1 for value in counts.values() if value > 0) < 2:
            warnings.append("动作种类少于 2 种，策略无法学习有效决策")
        if validation_rows and validation_classes - set(counts):
            unseen = sorted(validation_classes - {
                name for name, count in counts.items() if count
            })
            warnings.append(
                "验证集含训练集中从未出现的动作（"
                + "、".join(unseen) + "），这些动作不可能被正确预测")
        if validation_rows and not validation_grouped:
            warnings.append(
                "只有一段录制会话，验证集为同一会话内随机切分，指标可能偏乐观")
        if plan.validation_scope == _SCOPE_LEGACY_GROUPS:
            warnings.append("无明确会话 ID 的旧录制按文件分组，不能据此认定留出来源独立")
        if not validation_rows:
            warnings.append(
                "没有留出验证集，当前只有训练集指标，不能据此判断泛化能力")
        if validation_rows and validation_ece > 0.15:
            warnings.append(
                f"验证集置信度校准误差较高（ECE={validation_ece:.3f}）")
        if any(row[4] == "" for row in validation_rows):
            warnings.append("部分验证样本缺少队伍标签")
        return LiveTrainResult(
            samples=len(rows) + len(validation_rows),
            loss=last_loss,
            train_accuracy=accuracy,
            validation_accuracy=validation_accuracy,
            validation_samples=len(validation_rows),
            class_counts=counts,
            model_path="",
            skipped_samples=skipped,
            train_macro_f1=train_macro_f1,
            validation_macro_f1=validation_macro_f1,
            warnings=warnings,
            validation_confidence_mean=validation_confidence_mean,
            validation_low_confidence_rate=validation_low_confidence_rate,
            validation_ece=validation_ece,
            validation_per_class_accuracy=validation_per_class,
            validation_confusion=validation_confusion,
            validation_grouped=validation_grouped,
            validation_sessions=validation_sessions,
            validation_teams=validation_teams,
            validation_balanced_accuracy=validation_balanced_accuracy,
            calibration_temperature=calibration_temperature,
            confidence_threshold=float(self.config.confidence_threshold),
            training_missing_actions=training_missing_classes,
            excluded_sessions=excluded_sessions,
            validation_scope=plan.validation_scope,
            validation_independent_by_session_id=plan.validation_scope == _SCOPE_RECORDINGS,
        )

    def save(self, path: str | Path, result: LiveTrainResult | None = None) -> Path:
        target = Path(path)
        if os.path.lexists(target):
            raise FileExistsError("目标模型已存在，未覆盖；请指定新的 --output 路径")
        target.parent.mkdir(parents=True, exist_ok=True)
        pending: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(mode="w+b", dir=target.parent, delete=False) as handle:
                pending = Path(handle.name)
                if target.suffix.lower() == ".npz":
                    summary = asdict(result) if result is not None else {}
                    np.savez_compressed(
                        handle,
                        **{name: value.detach().cpu().numpy()
                           for name, value in self.model.state_dict().items()},
                        _observation_dim=np.asarray([self.model.observation_dim]),
                        _action_count=np.asarray([self.model.action_count]),
                        _calibration_temperature=np.asarray([float(
                            getattr(self.model, "calibration_temperature", 1.0))]),
                        _training_summary_json=np.asarray([
                            json.dumps(summary, ensure_ascii=False, sort_keys=True)]),
                        _format=np.asarray(["wwguide-live-bc-v1"]),
                    )
                else:
                    torch.save({
                        "format": "wwguide-live-bc-v1",
                        "observation_dim": self.model.observation_dim,
                        "action_count": self.model.action_count,
                        "hidden_size": self.model.hidden_size,
                        "calibration_temperature": float(
                            getattr(self.model, "calibration_temperature", 1.0)),
                        "state_dict": self.model.state_dict(),
                        "config": asdict(self.config),
                        "result": asdict(result) if result is not None else {},
                    }, handle)
                handle.flush()
                os.fsync(handle.fileno())
            if os.name == "nt":
                os.rename(pending, target)  # Windows rename is exclusive.
            else:
                os.link(pending, target)  # POSIX rename could overwrite.
        except FileExistsError:
            raise FileExistsError("目标模型已存在，未覆盖；请指定新的 --output 路径") from None
        finally:
            if pending is not None:
                pending.unlink(missing_ok=True)
        return target

    @staticmethod
    def load(path: str | Path, *, device: str | torch.device = "cpu") -> "LivePolicyTrainer":
        if Path(path).suffix.lower() == ".npz":
            from wwguide.rl.numpy_policy import load_numpy_policy
            model = load_numpy_policy(path)
            trainer = LivePolicyTrainer(LivePolicyConfig(
                observation_dim=model.observation_dim,
                action_count=model.action_count,
                hidden_size=int(model.weights["backbone.0.weight"].shape[0]),
            ))
            trainer.model = model
            return trainer
        payload = torch.load(path, map_location=device, weights_only=True)
        if not isinstance(payload, dict):
            raise ValueError("实时策略模型格式不正确")
        if payload.get("format") != "wwguide-live-bc-v1":
            raise ValueError(
                "这不是 21 维实时策略模型；33 维仿真 PPO 模型不能直接控制游戏")
        if int(payload.get("observation_dim", 0)) != LIVE_OBSERVATION_DIM:
            raise ValueError(
                f"实时模型观测维度应为 {LIVE_OBSERVATION_DIM} 维")
        action_count = int(payload.get("action_count", 0))
        if not isinstance(payload.get("state_dict"), dict):
            raise ValueError("实时策略权重格式不正确")
        action_names_for_count(action_count)
        raw_config = dict(payload.get("config") or {})
        raw_config["action_count"] = action_count
        config = LivePolicyConfig(**raw_config)
        if int(config.observation_dim) != LIVE_OBSERVATION_DIM:
            raise ValueError("实时模型配置的观测维度不是 21")
        action_names_for_count(int(config.action_count))
        hidden_size = int(payload.get("hidden_size", 0))
        if hidden_size < 1:
            raise ValueError("实时模型隐藏层大小无效")
        trainer = LivePolicyTrainer(config)
        trainer.model = LiveActorCritic(
            int(payload["observation_dim"]),
            action_count,
            hidden_size,
        )
        temperature = float(payload.get("calibration_temperature", 1.0))
        if not math.isfinite(temperature) or temperature <= 0.0:
            raise ValueError("实时模型校准温度无效")
        trainer.model.calibration_temperature = temperature
        trainer.model.load_state_dict(payload["state_dict"])
        trainer.model.eval()
        return trainer


def load_live_policy(path: str | Path, *, device: str | torch.device = "cpu"):
    return LivePolicyTrainer.load(path, device=device)
