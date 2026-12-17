"""Compact PPO implementation for the local combat simulator.

No gymnasium/stable-baselines dependency is required.  The policy is small
enough to train on the available CPU and can later be exported/evaluated in
the same package.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np
import torch
from torch import nn
from torch.distributions import Categorical

from wwguide.file_io import atomic_output
from wwguide.rl.sim import SIM_ACTION_COUNT, SIM_OBSERVATION_DIM, CombatEnv
from wwguide.rl.actions import SIM_ACTION_NAMES


@dataclass
class PPOConfig:
    episodes: int = 120
    rollout_steps: int = 256
    epochs: int = 4
    batch_size: int = 64
    gamma: float = 0.99
    gae_lambda: float = 0.95
    clip_epsilon: float = 0.2
    learning_rate: float = 3e-4
    entropy_coef: float = 0.01
    value_coef: float = 0.5
    hidden_size: int = 64
    max_grad_norm: float = 0.5
    seed: int = 7


class ActorCritic(nn.Module):
    def __init__(
        self,
        observation_dim: int = SIM_OBSERVATION_DIM,
        action_count: int = SIM_ACTION_COUNT,
        hidden_size: int = 64,
    ) -> None:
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

    @torch.no_grad()
    def act(self, observation: np.ndarray, mask: np.ndarray | None = None, *,
            generator: torch.Generator | None = None):
        device = self.actor.weight.device
        obs = torch.as_tensor(observation, dtype=torch.float32, device=device).unsqueeze(0)
        logits, value = self(obs)
        if mask is not None:
            blocked = torch.as_tensor(mask <= 0.5, dtype=torch.bool, device=device)
            logits = logits.masked_fill(blocked.unsqueeze(0), -1e9)
        distribution = Categorical(logits=logits)
        action = torch.multinomial(distribution.probs, 1, generator=generator).squeeze(-1)
        return int(action.item()), float(distribution.log_prob(action).item()), float(value.item())


@dataclass
class TrainResult:
    mean_reward: float
    win_rate: float
    mean_episode_time: float
    episodes: int
    model_path: str


class PPOTrainer:
    def __init__(
        self,
        env: CombatEnv | None = None,
        config: PPOConfig | None = None,
        *,
        device: str | torch.device = "cpu",
    ) -> None:
        self.config = config or PPOConfig()
        self.env = env or CombatEnv(seed=self.config.seed)
        self.device = torch.device(device)
        torch.manual_seed(self.config.seed)
        self._rng = np.random.default_rng(self.config.seed)
        self.model = ActorCritic(
            self.env.observation_dim, self.env.action_count,
            self.config.hidden_size,
        ).to(self.device)
        self.optimizer = torch.optim.Adam(
            self.model.parameters(), lr=self.config.learning_rate)

    def _rollout(
        self,
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        observations = []
        actions = []
        rewards = []
        dones = []
        masks = []
        observation, _info = self.env.reset()
        for _ in range(self.config.rollout_steps):
            mask = np.asarray(self.env.action_mask(), dtype=np.float32)
            action, _log_prob, _value = self.model.act(
                observation, mask)
            next_observation, reward, terminated, truncated, _info = (
                self.env.step(action))
            observations.append(observation)
            actions.append(action)
            rewards.append(float(reward))
            dones.append(float(terminated or truncated))
            masks.append(mask)
            observation = next_observation
            if terminated or truncated:
                observation, _info = self.env.reset()
        return (
            np.asarray(observations, dtype=np.float32),
            np.asarray(actions, dtype=np.int64),
            np.asarray(rewards, dtype=np.float32),
            np.asarray(dones, dtype=np.float32),
            np.asarray(masks, dtype=np.float32),
        )

    def _masked_logits(self, logits: torch.Tensor,
                       masks: torch.Tensor) -> torch.Tensor:
        blocked = masks <= 0.5
        return logits.masked_fill(blocked, -1e9)

    def _update(
        self,
        observations: np.ndarray,
        actions: np.ndarray,
        old_log_probs: np.ndarray,
        returns: np.ndarray,
        advantages: np.ndarray,
        masks: np.ndarray,
    ) -> None:
        count = len(observations)
        indices = np.arange(count)
        for _ in range(self.config.epochs):
            self._rng.shuffle(indices)
            for start in range(0, count, self.config.batch_size):
                batch = indices[start:start + self.config.batch_size]
                obs = torch.as_tensor(
                    observations[batch], dtype=torch.float32, device=self.device)
                action = torch.as_tensor(
                    actions[batch], dtype=torch.int64, device=self.device)
                old_log_prob = torch.as_tensor(
                    old_log_probs[batch], dtype=torch.float32, device=self.device)
                advantage = torch.as_tensor(
                    advantages[batch], dtype=torch.float32, device=self.device)
                target_return = torch.as_tensor(
                    returns[batch], dtype=torch.float32, device=self.device)
                mask = torch.as_tensor(
                    masks[batch], dtype=torch.float32, device=self.device)
                logits, value = self.model(obs)
                logits = self._masked_logits(logits, mask)
                distribution = Categorical(logits=logits)
                new_log_prob = distribution.log_prob(action)
                ratio = torch.exp(new_log_prob - old_log_prob)
                clipped = torch.clamp(
                    ratio, 1.0 - self.config.clip_epsilon,
                    1.0 + self.config.clip_epsilon)
                policy_loss = -torch.min(
                    ratio * advantage, clipped * advantage).mean()
                value_loss = nn.functional.mse_loss(value, target_return)
                entropy = distribution.entropy().mean()
                loss = (
                    policy_loss
                    + self.config.value_coef * value_loss
                    - self.config.entropy_coef * entropy
                )
                self.optimizer.zero_grad()
                loss.backward()
                nn.utils.clip_grad_norm_(
                    self.model.parameters(), self.config.max_grad_norm)
                self.optimizer.step()

    def train(self, *, log: bool = False) -> TrainResult:
        self.model.train()
        rewards: list[float] = []
        wins: list[bool] = []
        episode_times: list[float] = []
        for episode in range(self.config.episodes):
            observation, _info = self.env.reset()
            total_reward = 0.0
            done = False
            info: dict = {}
            while not done:
                action, _log_prob, _value = self.model.act(
                    observation, self.env.action_mask())
                observation, reward, terminated, truncated, info = (
                    self.env.step(action))
                total_reward += reward
                done = terminated or truncated
            rewards.append(total_reward)
            wins.append(bool(info.get("won")))
            episode_times.append(float(info.get("time", 0.0)))
            if log and (episode + 1) % 20 == 0:
                print(
                    f"episode {episode + 1}/{self.config.episodes} "
                    f"reward={np.mean(rewards[-20:]):.2f} "
                    f"win={np.mean(wins[-20:]):.2f}")

            observations, actions, rollout_rewards, dones, masks = self._rollout()
            with torch.no_grad():
                obs_tensor = torch.as_tensor(
                    observations, dtype=torch.float32, device=self.device)
                logits, values = self.model(obs_tensor)
                mask_tensor = torch.as_tensor(
                    masks, dtype=torch.float32, device=self.device)
                logits = self._masked_logits(logits, mask_tensor)
                distribution = Categorical(logits=logits)
                old_log_probs = distribution.log_prob(
                    torch.as_tensor(actions, dtype=torch.int64, device=self.device)
                ).cpu().numpy()
                values = values.cpu().numpy()
                # A rollout boundary need not be an episode boundary.
                bootstrap = 0.0
                if not dones[-1]:
                    final_obs = torch.as_tensor(
                        self.env.observe(), dtype=torch.float32, device=self.device)
                    bootstrap = self.model(final_obs.unsqueeze(0))[1].item()
            advantages = np.zeros_like(rollout_rewards)
            last_advantage = 0.0
            for index in range(len(rollout_rewards) - 1, -1, -1):
                next_value = values[index + 1] if index + 1 < len(values) else bootstrap
                nonterminal = 1.0 - dones[index]
                delta = (
                    rollout_rewards[index]
                    + self.config.gamma * next_value * nonterminal
                    - values[index]
                )
                last_advantage = (
                    delta
                    + self.config.gamma * self.config.gae_lambda
                    * nonterminal * last_advantage
                )
                advantages[index] = last_advantage
            returns = advantages + values
            advantages = (advantages - advantages.mean()) / (
                advantages.std() + 1e-8)
            self._update(
                observations, actions, old_log_probs, returns, advantages,
                masks)

        return TrainResult(
            mean_reward=float(np.mean(rewards[-20:])) if rewards else 0.0,
            win_rate=float(np.mean(wins[-20:])) if wins else 0.0,
            mean_episode_time=(
                float(np.mean(episode_times[-20:])) if episode_times else 0.0),
            episodes=self.config.episodes,
            model_path="",
        )

    def save(self, path: str | Path, result: TrainResult | None = None) -> Path:
        target = Path(path)
        with atomic_output(target, mode="wb") as handle:
            torch.save({
                "format": "wwguide-ppo-v1",
                "observation_dim": self.model.observation_dim,
                "action_count": self.model.action_count,
                "hidden_size": self.model.hidden_size,
                "state_dict": self.model.state_dict(),
                "config": asdict(self.config),
                "result": asdict(result) if result is not None else {},
            }, handle)
        return target

    @staticmethod
    def load(path: str | Path, *, device: str | torch.device = "cpu") -> "PPOTrainer":
        payload = torch.load(path, map_location=device, weights_only=True)
        if not isinstance(payload, dict) or payload.get("format") != "wwguide-ppo-v1":
            raise ValueError("不支持的 PPO 模型格式")
        if (payload.get("observation_dim") != SIM_OBSERVATION_DIM
                or payload.get("action_count") != SIM_ACTION_COUNT):
            raise ValueError("PPO 模型与仿真环境的观测或动作维度不匹配")
        config = PPOConfig(**dict(payload.get("config") or {}))
        config.hidden_size = int(payload["hidden_size"])
        # Keep the same parameter objects that the optimizer was built with.
        trainer = PPOTrainer(config=config, device=device)
        trainer.model.load_state_dict(payload["state_dict"])
        trainer.model.eval()
        return trainer

    def evaluate(self, episodes: int = 20, *, seed: int = 1000) -> dict:
        if self.model.action_count != self.env.action_count:
            raise ValueError("仿真模型动作数与仿真环境不一致，不能用于评估")
        rewards = []
        wins = []
        times = []
        timeouts = []
        hp_remaining = []
        action_counts: dict[str, int] = {}
        generator = torch.Generator(device=self.device).manual_seed(seed)
        for episode in range(episodes):
            observation, _info = self.env.reset(seed=seed + episode)
            total = 0.0
            done = False
            info: dict = {}
            truncated = False
            while not done:
                action_index, _log_prob, _value = self.model.act(
                    observation, self.env.action_mask(), generator=generator)
                observation, reward, terminated, truncated, info = (
                    self.env.step(action_index))
                total += reward
                name = self.env.action_names[action_index]
                if name not in SIM_ACTION_NAMES:
                    raise ValueError(f"仿真环境输出了未知动作：{name}")
                action_counts[name] = action_counts.get(name, 0) + 1
                done = terminated or truncated
            rewards.append(total)
            wins.append(bool(info.get("won")))
            times.append(float(info.get("time", 0.0)))
            timeouts.append(bool(truncated))
            hp_remaining.append(float(info.get("player_hp", 0.0)))
        reward_array = np.asarray(rewards, dtype=np.float32)
        return {
            "episodes": episodes,
            "mean_reward": float(reward_array.mean()) if rewards else 0.0,
            "win_rate": float(np.mean(wins)) if wins else 0.0,
            "mean_episode_time": float(np.mean(times)) if times else 0.0,
            "reward_p10": float(np.quantile(reward_array, 0.10)) if rewards else 0.0,
            "reward_p50": float(np.quantile(reward_array, 0.50)) if rewards else 0.0,
            "reward_p90": float(np.quantile(reward_array, 0.90)) if rewards else 0.0,
            "timeout_rate": float(np.mean(timeouts)) if timeouts else 0.0,
            "mean_hp_remaining": float(np.mean(hp_remaining)) if hp_remaining else 0.0,
            "action_counts": action_counts,
        }
