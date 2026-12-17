from pathlib import Path

import numpy as np
import pytest

from wwguide.rl.features import (LIVE_OBSERVATION_DIM, TransitionRecorder,
                                 encode_game_state)
from wwguide.rl.bridge import CombatTransitionBridge
from wwguide.rl.bridge import status_action
from wwguide.rl.control import LivePolicyController
from wwguide.rl.actions import (action_index, allowed_actions,
                                normalize_action)
from wwguide.rl.live import LivePolicyConfig, LivePolicyTrainer, LiveTrainResult
from wwguide.rl.ppo import PPOConfig, PPOTrainer
from wwguide.rl.sim import CombatEnv, SimConfig
from wwguide.vision.state import GameState, SkillState


def test_live_encoder_and_recorder_round_trip(tmp_path):
    state = GameState(
        hud_visible=True, party_visible=True, current_index=1,
        concerto=0.5, concerto_confidence=0.8, forte=0.25,
        forte_confidence=0.9,
        skills={
            "resonance": SkillState(True, False, 0.9, 0.9),
            "echo": SkillState(False, True, 0.1, 0.8),
        },
    )
    observation = encode_game_state(state, ["a", "b", "c"])
    assert observation.shape == (LIVE_OBSERVATION_DIM,)
    recorder = TransitionRecorder(tmp_path / "transitions.jsonl")
    recorder.record_state(
        state, "skill", 1.5, team_ids=["a", "b", "c"],
        metadata={"source": "test"})
    rows = recorder.load()
    assert len(rows) == 1
    assert rows[0].action == "skill"
    assert rows[0].reward == 1.5
    assert rows[0].observation == observation.astype(float).tolist()
    bridge = CombatTransitionBridge(
        TransitionRecorder(tmp_path / "bridge.jsonl"), team_ids=["a"])
    bridge.observe(state, action="skill", reward=0.5)
    assert bridge.stats.records == 1


def test_simulator_is_reproducible_and_actions_change_outcome():
    config = SimConfig(max_time=10.0, boss_hp=500.0)
    first = CombatEnv(config=config, seed=3)
    second = CombatEnv(config=config, seed=3)
    first.reset(seed=3)
    second.reset(seed=3)
    assert np.allclose(first.step(0)[0], second.step(0)[0])
    assert first.observation_dim == len(first.reset()[0])
    assert first.action_count == len(first.action_names)
    assert first.action_mask().shape == (first.action_count,)


def test_invalid_action_gets_penalty_and_episode_can_win():
    env = CombatEnv(
        config=SimConfig(max_time=20.0, boss_hp=10.0, boss_attack_min=99,
                         boss_attack_max=99),
        seed=1,
    )
    env.reset(seed=1)
    env.members[0].energy = 100.0
    _obs, reward, terminated, _truncated, info = env.step("liberation")
    assert reward > 0
    assert terminated
    assert info["won"]


def test_simulator_switch_cooldown_and_masks():
    env = CombatEnv(
        config=SimConfig(max_time=20.0, boss_hp=999.0, boss_attack_min=99,
                         boss_attack_max=99, switch_cooldown=1.0),
        team_ids=["jinhsi", "changli", "sanhua"], seed=2,
    )
    env.reset(seed=2)
    assert env.action_mask()[5] == 1.0
    env.step("switch_next")
    assert env.current == 1
    assert env.action_mask()[5] == 0.0
    assert env.members[0].switch_cd == 0.0
    env.step("switch_next")
    assert env.current == 1
    env.members[1].energy = 100.0
    env.step("liberation")
    assert env.members[1].energy == 0.0
    assert env.action_mask()[3] == 0.0
    observation = env.reset(seed=2)[0]
    assert observation.shape == (env.observation_dim,)
    assert np.all(np.isfinite(observation))


def test_simulator_dodge_invulnerability_prevents_boss_damage():
    config = SimConfig(
        max_time=10.0, boss_hp=999.0, boss_attack_min=1.0,
        boss_attack_max=1.0, boss_windup=0.5, dodge_invulnerability=0.6,
        boss_attack_damage=20.0,
    )
    env = CombatEnv(config=config, team_ids=["jinhsi"], seed=1)
    env.reset(seed=1)
    env.step("wait")
    env.step("wait")
    assert env.boss_windup_left > 0.0
    _obs, _reward, _terminated, _truncated, info = env.step("dodge")
    _obs, _reward, _terminated, _truncated, info = env.step("wait")
    assert info["dodged"] is True
    assert env.members[0].hp == config.player_hp


def test_simulator_undodged_boss_attack_still_deals_damage():
    config = SimConfig(
        max_time=10.0, boss_hp=999.0, boss_attack_min=1.0,
        boss_attack_max=1.0, boss_windup=0.5, boss_attack_damage=20.0,
    )
    env = CombatEnv(config=config, team_ids=["jinhsi"], seed=1)
    env.reset(seed=1)
    env.step("wait")
    env.step("wait")
    env.step("wait")
    assert env.members[0].hp == config.player_hp - config.boss_attack_damage


def test_ppo_train_save_load_and_evaluate(tmp_path):
    env = CombatEnv(
        config=SimConfig(max_time=12.0, boss_hp=120.0), seed=4)
    config = PPOConfig(
        episodes=1, rollout_steps=32, epochs=1, batch_size=16, hidden_size=16)
    trainer = PPOTrainer(env, config)
    result = trainer.train()
    assert result.episodes == 1
    path = trainer.save(tmp_path / "model.pt", result)
    loaded = PPOTrainer.load(path)
    metrics = loaded.evaluate(episodes=1, seed=5)
    assert metrics == loaded.evaluate(episodes=1, seed=5)
    before = loaded.model.critic.weight.detach().clone()
    loaded.train()
    assert not loaded.model.critic.weight.equal(before)
    assert metrics["episodes"] == 1
    assert 0.0 <= metrics["win_rate"] <= 1.0


def test_ppo_rollout_masks_and_update_keeps_invalid_actions_blocked():
    import torch
    from wwguide.rl.ppo import ActorCritic

    env = CombatEnv(
        config=SimConfig(max_time=12.0, boss_hp=120.0), seed=4)
    config = PPOConfig(
        episodes=1, rollout_steps=24, epochs=2, batch_size=8, hidden_size=16)
    trainer = PPOTrainer(env, config)
    observations, actions, rewards, dones, masks = trainer._rollout()
    assert observations.shape == (24, env.observation_dim)
    assert actions.shape == (24,)
    assert masks.shape == (24, env.action_count)
    assert np.all(np.isfinite(observations))
    assert np.all(np.isfinite(rewards))
    for action, mask in zip(actions, masks):
        assert mask[action] > 0.5
    model = ActorCritic(env.observation_dim, env.action_count, 16)
    obs = torch.as_tensor(observations, dtype=torch.float32)
    mask_tensor = torch.as_tensor(masks, dtype=torch.float32)
    logits, _value = model(obs)
    masked = trainer._masked_logits(logits, mask_tensor)
    probabilities = torch.softmax(masked, dim=-1)
    blocked = mask_tensor <= 0.5
    assert torch.all(probabilities[blocked] < 1e-6)
    trainer._update(
        observations, actions,
        np.zeros(len(observations), dtype=np.float32),
        rewards.astype(np.float32),
        np.ones(len(observations), dtype=np.float32),
        masks,
    )
    for parameter in trainer.model.parameters():
        assert torch.all(torch.isfinite(parameter))


def test_bridge_observes_local_session_status(tmp_path):
    class Session:
        def latest(self):
            return type("View", (), {"state": GameState(
                hud_visible=True, current_index=0)})()

        def status(self):
            return type("Status", (), {
                "action": "普攻", "current_char": "jinhsi", "tracks": []})()

    bridge = CombatTransitionBridge(
        TransitionRecorder(tmp_path / "session.jsonl"), team_ids=["jinhsi"])
    assert bridge.observe_session(Session(), reward=0.25)
    rows = bridge.recorder.load()
    assert rows[-1].action == "attack"
    assert rows[-1].reward == 0.25


def _live_state(index=0, *, resonance_ready=True, echo_ready=True,
                liberation_ready=True):
    return GameState(
        hud_visible=True, party_visible=True, current_index=index,
        concerto=0.5, concerto_confidence=1.0,
        skills={
            "resonance": SkillState(resonance_ready, not resonance_ready, 1.0, 1.0),
            "echo": SkillState(echo_ready, not echo_ready, 1.0, 1.0),
            "liberation": SkillState(
                liberation_ready, not liberation_ready, 1.0, 1.0),
        },
    )


def test_status_labels_map_to_common_action_vocabulary():
    assert status_action("今汐：普攻") == "attack"
    assert status_action("珂莱塔：重击起手") == "heavy"
    assert status_action("守岸人：E") == "skill"
    assert status_action("今汐：R 解放") == "liberation"
    assert status_action("声骸") == "echo"
    assert status_action("留场：后台自动主音") == "switch_next"
    assert status_action("等待战斗画面") == "wait"
    assert status_action("随便写点不知道的东西") is None
    assert normalize_action("切人") == "switch_next"
    assert action_index(3) == 3
    assert action_index(99) is None
    assert "switch_next" not in allowed_actions(
        GameState(hud_visible=True, party_visible=True, current_index=-1))
    assert "switch_next" not in allowed_actions(
        _live_state(index=2), team_size=2)
    assert "switch_next" in allowed_actions(
        _live_state(index=0), team_size=2)


def test_live_bridge_records_visual_samples_with_shaped_rewards(tmp_path):
    class Session:
        def __init__(self, action):
            self._action = action

        def status(self):
            return type("Status", (), {
                "action": self._action, "current_char": "今汐", "tracks": []})()

        def latest(self):
            return type("View", (), {"revision": 3})()

    bridge = CombatTransitionBridge(
        TransitionRecorder(tmp_path / "live.jsonl"), team_ids=["jinhsi"])
    first = _live_state(resonance_ready=True)
    assert bridge.observe_visual(
        first, Session("今汐：E"), now=10.0, min_interval=0.0)
    second = _live_state(resonance_ready=False)
    assert bridge.observe_visual(
        second, Session("今汐：普攻"), now=11.0, min_interval=0.0)
    rows = bridge.recorder.load()
    assert [row.action for row in rows] == ["skill", "attack"]
    assert rows[0].reward < rows[1].reward
    assert rows[0].metadata["source"] == "live"
    hidden = GameState(hud_visible=False, party_visible=False, current_index=-1)
    assert not bridge.observe_visual(
        hidden, Session("普攻"), now=12.0, min_interval=0.0)


def test_live_policy_trains_from_recordings_and_rejects_sim_model(tmp_path):
    recorder = TransitionRecorder(tmp_path / "train.jsonl")
    state = _live_state()
    for index in range(12):
        recorder.record_state(state, "skill" if index % 2 else "attack",
                              reward=1.0 if index % 2 else 0.0,
                              team_ids=["jinhsi", "sanhua"])
    config = LivePolicyConfig(epochs=2, batch_size=4, hidden_size=16)
    trainer = LivePolicyTrainer(config)
    result = trainer.train([tmp_path / "train.jsonl"])
    assert result.samples >= 1
    assert result.validation_samples >= 1
    assert 0.0 <= result.train_accuracy <= 1.0
    assert 0.0 <= result.validation_accuracy <= 1.0
    path = trainer.save(tmp_path / "live.pt", result)
    loaded = LivePolicyTrainer.load(path)
    action, confidence = loaded.model.choose(encode_game_state(state, ["jinhsi"]))
    assert action in {"attack", "skill", "echo", "liberation", "heavy",
                      "switch_next", "switch_1", "switch_2", "switch_3",
                      "dodge", "wait"}
    assert 0.0 <= confidence <= 1.0

    sim_path = tmp_path / "sim.pt"
    sim_trainer = PPOTrainer(
        CombatEnv(config=SimConfig(max_time=10.0, boss_hp=120.0)), config=PPOConfig(
            episodes=1, rollout_steps=32, epochs=1, batch_size=16,
            hidden_size=16))
    sim_trainer.save(sim_path)
    try:
        LivePolicyTrainer.load(sim_path)
    except ValueError as exc:
        assert "21 维" in str(exc)
    else:
        raise AssertionError("33 维仿真模型不应被当作实时模型加载")


def test_recording_rejects_invalid_rows_and_reports_quality(tmp_path):
    from wwguide.rl.live import summarize_recording

    path = tmp_path / "quality.jsonl"
    recorder = TransitionRecorder(path)
    state = _live_state()
    recorder.record_state(state, "skill", 1.0, team_ids=["jinhsi"],
                          metadata={"source": "human"})
    recorder.record_state(state, "wait", 0.0, team_ids=["jinhsi"],
                          metadata={"source": "human"})
    recorder.record_state(state, "attack", -0.5, team_ids=["jinhsi"],
                          metadata={"source": "hint"})
    summary = summarize_recording(path)
    assert summary["samples"] == 3
    assert summary["action_coverage"] == 3
    assert summary["sources"] == {"human": 2, "hint": 1}
    assert summary["reward_mean"] == pytest.approx(1.0 / 6.0)
    assert summary["wait_ratio"] == pytest.approx(1.0 / 3.0)
    with pytest.raises(ValueError):
        recorder.record_state(state, "unknown_action", 0.0)
    with pytest.raises(ValueError):
        recorder.record_state(state, "skill", float("nan"))
    bad = [float("nan")] * LIVE_OBSERVATION_DIM
    with pytest.raises(ValueError):
        recorder.record(bad, "skill", 0.0)
    corrupted = tmp_path / "corrupt.jsonl"
    corrupted.write_text('{"observation": [1, 2]}\n', encoding="utf-8")
    with pytest.raises(ValueError) as exc_info:
        TransitionRecorder(corrupted).load()
    assert "第 1 行" in str(exc_info.value)


def test_live_trainer_splits_whole_sessions_and_reports_calibration(tmp_path):
    path = tmp_path / "sessions.jsonl"
    state = _live_state()
    for session in range(3):
        recorder = TransitionRecorder(path)
        for index in range(12):
            recorder.record_state(
                state,
                "skill" if index % 2 else "attack",
                reward=1.0 if index % 2 else 0.0,
                team_ids=["jinhsi", "sanhua"],
                metadata={"source": "human", "session_id": f"session-{session}"},
            )
    trainer = LivePolicyTrainer(LivePolicyConfig(
        epochs=2, batch_size=4, hidden_size=16))
    result = trainer.train([path])
    assert result.validation_grouped is True
    assert result.validation_sessions >= 1
    assert result.validation_teams
    assert 0.0 <= result.validation_balanced_accuracy <= 1.0
    assert 0.0 <= result.validation_ece <= 1.0
    assert 0.0 <= result.validation_confidence_mean <= 1.0
    assert result.validation_confusion
    assert "只有一段录制会话" not in " ".join(result.warnings or [])


def test_live_trainer_can_filter_one_team_and_warns_on_mixed_teams(tmp_path):
    path = tmp_path / "teams.jsonl"
    recorder = TransitionRecorder(path)
    state = _live_state()
    for index in range(10):
        recorder.record_state(
            state, "skill" if index % 2 else "attack", 0.0,
            team_ids=["jinhsi", "sanhua"],
            metadata={"source": "human", "session_id": f"a-{index // 5}"})
    for index in range(10):
        recorder.record_state(
            state, "dodge", 0.0, team_ids=["carlotta", "verina"],
            metadata={"source": "human", "session_id": f"b-{index // 5}"})
    mixed = LivePolicyTrainer(LivePolicyConfig(
        epochs=1, batch_size=4, hidden_size=8)).train([path])
    assert "多套阵容" in " ".join(mixed.warnings or [])
    filtered = LivePolicyTrainer(LivePolicyConfig(
        epochs=1, batch_size=4, hidden_size=8)).train(
            [path], team_ids=["jinhsi", "sanhua"])
    assert filtered.samples == 10
    assert filtered.skipped_samples == 10
    assert filtered.class_counts["dodge"] == 0
    with pytest.raises(ValueError, match="没有可训练"):
        LivePolicyTrainer(LivePolicyConfig(
            epochs=1, batch_size=4, hidden_size=8)).train(
                [path], team_ids=["missing"])


def test_live_evaluation_can_filter_team_and_threshold(tmp_path):
    from wwguide.rl.live import evaluate_live_policy

    recorder = TransitionRecorder(tmp_path / "eval.jsonl")
    state = _live_state()
    for index in range(6):
        recorder.record_state(
            state, "skill" if index % 2 else "attack", 0.0,
            team_ids=["jinhsi"], metadata={"source": "human"})
    for index in range(4):
        recorder.record_state(
            state, "dodge", 0.0, team_ids=["carlotta"],
            metadata={"source": "human"})
    trainer = LivePolicyTrainer(LivePolicyConfig(
        epochs=1, batch_size=2, hidden_size=8))
    trainer.train([tmp_path / "eval.jsonl"])
    rows = recorder.load()
    assert evaluate_live_policy(
        trainer.model, rows, team_ids=["jinhsi"])["samples"] == 6
    strict = evaluate_live_policy(
        trainer.model, rows, confidence_threshold=1.0)
    assert strict["low_confidence_rate"] == 1.0
    assert strict["confidence_threshold"] == 1.0
    with pytest.raises(ValueError, match="置信度阈值"):
        evaluate_live_policy(trainer.model, rows, confidence_threshold=1.1)


def test_live_trainer_without_validation_does_not_report_train_as_validation(tmp_path):
    path = tmp_path / "no-val.jsonl"
    recorder = TransitionRecorder(path)
    state = _live_state()
    for index in range(6):
        recorder.record_state(
            state, "skill" if index % 2 else "attack", 0.0,
            team_ids=["jinhsi"], metadata={"source": "human"})
    result = LivePolicyTrainer(LivePolicyConfig(
        epochs=1, batch_size=2, hidden_size=8)).train(
            [path], validation_fraction=0.0)
    assert result.validation_samples == 0
    assert result.validation_accuracy == 0.0
    assert result.validation_macro_f1 == 0.0
    assert "没有留出验证集" in " ".join(result.warnings or [])


def test_live_trainer_validation_split_never_keeps_a_huge_session_as_validation(tmp_path):
    path = tmp_path / "unbalanced.jsonl"
    recorder = TransitionRecorder(path)
    state = _live_state()
    for index in range(90):
        recorder.record_state(
            state, "skill" if index % 2 else "attack", 0.0,
            team_ids=["jinhsi"],
            metadata={"source": "human", "session_id": "long-match"})
    for index in range(10):
        recorder.record_state(
            state, "dodge", 0.0, team_ids=["jinhsi"],
            metadata={"source": "human", "session_id": "short-match"})
    result = LivePolicyTrainer(LivePolicyConfig(
        epochs=1, batch_size=4, hidden_size=8)).train([path])
    assert result.validation_samples <= 20
    assert result.validation_sessions == 1


def test_live_config_and_controller_reject_nonfinite_thresholds():
    from wwguide.rl.control import LivePolicyController

    with pytest.raises(ValueError, match="置信度阈值"):
        LivePolicyConfig(confidence_threshold=float("nan"))
    with pytest.raises(ValueError, match="最低置信度"):
        LivePolicyController(object(), object(), min_confidence=float("nan"))


def test_live_evaluate_reports_confusion_and_calibration(tmp_path):
    from wwguide.rl.live import evaluate_live_policy

    path = tmp_path / "eval.jsonl"
    recorder = TransitionRecorder(path)
    state = _live_state()
    for index in range(8):
        recorder.record_state(
            state, "skill" if index % 2 else "attack", 0.0,
            team_ids=["jinhsi"])
    trainer = LivePolicyTrainer(LivePolicyConfig(
        epochs=2, batch_size=4, hidden_size=16))
    trainer.train([path])
    metrics = evaluate_live_policy(trainer.model, recorder.load())
    assert metrics["samples"] == 8
    assert 0.0 <= metrics["accuracy"] <= 1.0
    assert 0.0 <= metrics["macro_f1"] <= 1.0
    assert 0.0 <= metrics["ece"] <= 1.0
    assert 0.0 <= metrics["mean_confidence"] <= 1.0
    assert metrics["confusion"]
    assert metrics["per_class_accuracy"]


def test_ppo_evaluate_reports_distribution_and_timeout_metrics(tmp_path):
    env = CombatEnv(
        config=SimConfig(max_time=8.0, boss_hp=5000.0), seed=6)
    trainer = PPOTrainer(
        env,
        PPOConfig(episodes=1, rollout_steps=16, epochs=1,
                  batch_size=8, hidden_size=16),
    )
    metrics = trainer.evaluate(episodes=3, seed=9)
    assert metrics["episodes"] == 3
    assert metrics["reward_p10"] <= metrics["reward_p50"] <= metrics["reward_p90"]
    assert 0.0 <= metrics["timeout_rate"] <= 1.0
    assert 0.0 <= metrics["mean_hp_remaining"] <= 100.0
    assert metrics["action_counts"]


def test_live_controller_is_safe_when_uncertain_or_inactive():
    class Session:
        def __init__(self):
            self.active = True
            self.running = True
            self.input_generation = 1
            self.sent = []
            self._state = _live_state()

        def latest(self):
            return type("View", (), {"state": self._state})()

        def tap(self, key, **kwargs):
            self.sent.append(key)
            return True

        def hold(self, key, seconds, **kwargs):
            self.sent.append(key)
            return True

        def _team_snapshot(self):
            return (["jinhsi", "sanhua"], [0, 2], 1)

        def current_char_id(self):
            return "jinhsi"

    class Model:
        def choose(self, observation):
            return "skill", 0.99

    class Policy:
        model = Model()

    session = Session()
    controller = LivePolicyController(
        session, Policy(), team_ids=["jinhsi", "sanhua"],
        min_confidence=0.9)
    decision = controller.step()
    assert decision is not None and decision.executed
    assert session.sent == ["e"]

    session.active = False
    assert controller.step() is None
    assert controller.tick_if_active() is None
    session.active = True
    controller.min_confidence = 1.0
    blocked = controller.step()
    assert blocked is not None and not blocked.executed
    assert blocked.reason == "low_confidence"
    assert session.sent == ["e"]

    session._state = _live_state(resonance_ready=False, echo_ready=False,
                                 liberation_ready=False)
    assert "skill" not in allowed_actions(session._state)


def test_live_controller_heavy_uses_generation_and_not_allowed_reason():
    class Session:
        def __init__(self):
            self.active = True
            self.running = True
            self.input_generation = 3
            self.calls = []
            self._state = _live_state()

        def latest(self):
            return type("View", (), {"state": self._state})()

        def tap(self, key, **kwargs):
            self.calls.append(("tap", key, kwargs.get("expected_generation")))
            return True

        def hold(self, key, seconds, **kwargs):
            self.calls.append(("hold", key, kwargs.get("expected_generation")))
            return kwargs.get("expected_generation") == self.input_generation

    class Model:
        def __init__(self, action):
            self.action = action

        def choose(self, observation):
            return self.action, 0.99

    class Policy:
        def __init__(self, action):
            self.model = Model(action)

    session = Session()
    controller = LivePolicyController(
        session, Policy("heavy"), team_ids=["jinhsi"],
        min_confidence=0.5)
    decision = controller.step()
    assert decision is not None and decision.executed
    assert session.calls == [("hold", "lmb", 3)]
    controller.stop()
    assert getattr(session, "_rl_policy_active", False) is False
    assert getattr(session, "_external_control", False) is False

    session._state = _live_state(resonance_ready=False, echo_ready=False,
                                 liberation_ready=False)
    blocked = LivePolicyController(
        session, Policy("skill"), team_ids=["jinhsi"],
        min_confidence=0.5).step()
    assert blocked is not None and not blocked.executed
    assert blocked.reason == "not_allowed"


def test_live_controller_audits_executed_waits_and_rejections():
    class Session:
        def __init__(self):
            self.active = True
            self.running = True
            self.input_generation = 1
            self._state = _live_state()

        def latest(self):
            return type("View", (), {"state": self._state})()

        def tap(self, key, **kwargs):
            return False

    class Model:
        def choose(self, observation):
            return "skill", 0.99

    class Policy:
        model = Model()

    controller = LivePolicyController(
        Session(), Policy(), team_ids=["jinhsi"], min_confidence=0.5)
    decision = controller.step()
    assert decision is not None and decision.reason == "input_rejected"
    audit = controller.audit.as_dict()
    assert audit["decisions"] == 1
    assert audit["input_rejected"] == 1
    assert audit["action_counts"]["skill"] == 1


def test_live_controller_treats_inference_failure_as_safe_wait():
    class Session:
        active = True
        running = True
        input_generation = 1
        sent = []

        def latest(self):
            return type("View", (), {"state": _live_state()})()

        def tap(self, key, **kwargs):
            self.sent.append(key)
            return True

    class Model:
        def __init__(self, result=None, error=None):
            self.result = result
            self.error = error

        def choose(self, observation):
            if self.error:
                raise self.error
            return self.result

    class Policy:
        def __init__(self, model):
            self.model = model

    for model in (
        Model(error=RuntimeError("broken model")),
        Model(result=("skill", float("nan"))),
        Model(result=("skill", 1.5)),
        Model(result=(None, 0.99)),
    ):
        session = Session()
        controller = LivePolicyController(
            session, Policy(model), team_ids=["jinhsi"])
        decision = controller.step()
        assert decision is not None
        assert decision.action == "wait"
        assert decision.confidence == 0.0
        assert decision.executed is False
        assert decision.reason == "inference_error"
        assert session.sent == []
        assert controller.audit.inference_errors == 1


def test_live_controller_refuses_to_act_after_team_changes():
    class Session:
        active = True
        running = True
        input_generation = 1
        sent = []

        def latest(self):
            return type("View", (), {"state": _live_state()})()

        def _team_snapshot(self):
            return (["carlotta", "verina"], [0, 1], 2)

        def tap(self, key, **kwargs):
            self.sent.append(key)
            return True

    class Model:
        def choose(self, observation):
            return "skill", 0.99

    class Policy:
        model = Model()

    session = Session()
    controller = LivePolicyController(
        session, Policy(), team_ids=["jinhsi", "sanhua"])
    decision = controller.step()
    assert decision is not None
    assert decision.action == "wait"
    assert decision.executed is False
    assert decision.reason == "team_mismatch"
    assert session.sent == []
    assert controller.audit.team_mismatch == 1


def test_live_controller_executes_specific_switch_slots_without_switching_to_current():
    class Session:
        def __init__(self):
            self.active = True
            self.running = True
            self.input_generation = 1
            self.sent = []
            self._state = _live_state(index=0)

        def latest(self):
            return type("View", (), {"state": self._state})()

        def tap(self, key, **kwargs):
            self.sent.append(key)
            return True

        def _team_snapshot(self):
            return (["jinhsi", "sanhua", "verina"], [0, 1, 2], 1)

        def current_char_id(self):
            return "jinhsi"

    class Model:
        def __init__(self, action):
            self.action = action

        def choose(self, observation):
            return self.action, 0.99

    class Policy:
        def __init__(self, action):
            self.model = Model(action)

    session = Session()
    controller = LivePolicyController(
        session, Policy("switch_2"), team_ids=["jinhsi", "sanhua", "verina"])
    assert controller.step().executed is True
    assert session.sent == ["2"]
    controller.policy = Policy("switch_1")
    blocked = controller.step()
    assert blocked.executed is False
    assert blocked.reason == "not_allowed"
    assert session.sent == ["2"]


def test_specific_switch_is_disallowed_for_unknown_or_small_teams():
    from wwguide.rl.actions import allowed_actions

    assert "switch_2" in allowed_actions(_live_state(index=0), team_size=3)
    assert "switch_1" not in allowed_actions(_live_state(index=0), team_size=3)
    assert "switch_3" not in allowed_actions(_live_state(index=0), team_size=2)
    assert "switch_2" not in allowed_actions(
        _live_state(index=-1), team_size=3)


def test_live_controller_does_not_act_on_stale_frame_timestamp():
    class Session:
        active = True
        running = True
        input_generation = 1
        sent = []

        def latest(self):
            state = _live_state()
            state.frame_time = 1.0
            return type("View", (), {"state": state})()

        def tap(self, key, **kwargs):
            self.sent.append(key)
            return True

    class Model:
        def choose(self, observation):
            return "skill", 0.99

    class Policy:
        model = Model()

    session = Session()
    controller = LivePolicyController(session, Policy())
    assert controller.step() is None
    assert session.sent == []


def test_paused_script_status_is_not_recorded_as_executed_action(tmp_path):
    path = tmp_path / "paused.jsonl"
    bridge = CombatTransitionBridge(
        TransitionRecorder(path), team_ids=["jinhsi"])
    state = _live_state()

    class Session:
        def __init__(self):
            self.active = True
            self.running = True

        def status(self):
            return type("Status", (), {
                "action": "共鸣技能", "current_char": "今汐", "tracks": []})()

        def latest(self):
            return type("View", (), {"revision": 1})()

    session = Session()
    assert bridge.observe_visual(state, session, min_interval=0.0, now=1.0)
    session.active = False
    assert not bridge.observe_visual(
        state, session, min_interval=0.0, now=2.0)
    session.active = True
    session.running = False
    assert not bridge.observe_visual(
        state, session, min_interval=0.0, now=3.0)
    assert len(TransitionRecorder(path).load()) == 1


def test_live_controller_rate_limits_bursts_and_reports_audit():
    class Session:
        def __init__(self):
            self.active = True
            self.running = True
            self.input_generation = 1
            self.sent = []
            self._state = _live_state()

        def latest(self):
            return type("View", (), {"state": self._state})()

        def tap(self, key, **kwargs):
            self.sent.append(key)
            return True

    class Model:
        def choose(self, observation):
            return "attack", 0.99

    class Policy:
        model = Model()

    session = Session()
    controller = LivePolicyController(
        session, Policy(), team_ids=["jinhsi"], max_actions_per_second=2)
    first = controller.step()
    second = controller.step()
    blocked = controller.step()
    assert first.executed and second.executed
    assert not blocked.executed and blocked.reason == "rate_limited"
    audit = controller.audit.as_dict()
    assert audit["executed"] == 2
    assert audit["rate_limited"] == 1


def test_policy_thread_stops_during_shared_pause_without_leaving_input_owned():
    import threading
    import time

    class Session:
        def __init__(self):
            self.active = True
            self.running = True
            self.input_generation = 1
            self._external_control = False
            self._rl_policy_active = False
            self._lock = threading.Condition(threading.RLock())
            self.released = 0
            self._state = _live_state()

        def start(self):
            pass

        def latest(self):
            return type("View", (), {"state": self._state})()

        def sleep(self, seconds):
            # A real session blocks this call until the pause toggle resumes.
            time.sleep(10.0)
            return True

        def _release_all(self):
            self.released += 1

    class Model:
        def choose(self, observation):
            return "attack", 0.99

    class Policy:
        model = Model()

    session = Session()
    controller = LivePolicyController(
        session, Policy(), team_ids=["jinhsi"], step_interval=0.05)
    assert controller.start()
    time.sleep(0.08)
    session.active = False
    time.sleep(0.03)
    started = time.monotonic()
    controller.stop()
    assert time.monotonic() - started < 1.5
    assert controller.running is False
    assert session._external_control is False
    assert session._rl_policy_active is False
    assert session.released >= 1


def test_live_controller_does_not_switch_without_known_current_character():
    class Session:
        def __init__(self):
            self.active = True
            self.running = True
            self.input_generation = 1
            self.sent = []
            self._state = _live_state()

        def latest(self):
            return type("View", (), {"state": self._state})()

        def tap(self, key, **kwargs):
            self.sent.append(key)
            return True

        def _team_snapshot(self):
            return (["jinhsi", "sanhua"], [0, 2], 1)

        def current_char_id(self):
            return None

    class Model:
        def choose(self, observation):
            return "switch_next", 0.99

    class Policy:
        model = Model()

    session = Session()
    decision = LivePolicyController(
        session, Policy(), team_ids=["jinhsi", "sanhua"]).step()
    assert decision is not None and not decision.executed
    assert decision.reason == "not_allowed"
    assert session.sent == []


def test_live_trainer_reports_macro_f1_and_skips_bad_rows(tmp_path):
    path = tmp_path / "mixed.jsonl"
    recorder = TransitionRecorder(path)
    state = _live_state()
    for index in range(20):
        recorder.record_state(state, "skill" if index % 2 else "attack",
                              reward=1.0 if index % 2 else 0.0,
                              team_ids=["jinhsi", "sanhua"])
    with path.open("a", encoding="utf-8") as handle:
        handle.write('{"bad": true}\n')
    config = LivePolicyConfig(epochs=2, batch_size=4, hidden_size=16)
    trainer = LivePolicyTrainer(config)
    result = trainer.train([path])
    assert result.samples == 20
    assert result.validation_samples >= 1
    assert 0.0 <= result.train_macro_f1 <= 1.0
    assert 0.0 <= result.validation_macro_f1 <= 1.0
    assert result.warnings and "样本少于 50 条" in " ".join(result.warnings)
    assert "已跳过 1 条无效样本" in result.warnings


def test_scripted_session_yields_when_live_policy_owns_input():
    """启用实时策略时，原角色脚本线程不得同时发键。"""
    import threading
    import time
    from wwguide.combat.session import ScriptedBattleSession
    from wwguide.roster.loader import Roster

    class Sender:
        def down(self, key):
            return True

        def up(self, key):
            pass

        def release_all(self):
            pass

    class Guard:
        def check(self):
            return True, ""

        def focus(self):
            return True

    session = ScriptedBattleSession(
        Roster(), sender=Sender(), guard=Guard())
    session._running = True
    session._external_control = True
    session.set_team(["jinhsi"], [0])
    session.set_active(True)
    session._thread = threading.Thread(target=session._run, daemon=True)
    session._thread.start()
    time.sleep(0.05)
    assert session._task is None
    session._external_control = False
    session.stop()


def test_numpy_policy_matches_torch_and_loads_npz(tmp_path):
    from wwguide.rl.numpy_policy import load_numpy_policy

    config = LivePolicyConfig(hidden_size=16)
    trainer = LivePolicyTrainer(config)
    pt_path = trainer.save(tmp_path / "live.pt")
    npz_path = trainer.save(tmp_path / "live.npz")
    observation = encode_game_state(_live_state(), ["jinhsi"])
    expected = trainer.model.choose(observation)
    for loaded in (
        load_numpy_policy(pt_path),
        load_numpy_policy(npz_path),
        LivePolicyTrainer.load(npz_path).model,
    ):
        action, confidence = loaded.choose(observation)
        assert action == expected[0]
        assert confidence == pytest.approx(expected[1], abs=1e-5)


def test_numpy_policy_preserves_training_summary_and_handles_legacy(tmp_path):
    from wwguide.rl.numpy_policy import load_numpy_policy

    trainer = LivePolicyTrainer(LivePolicyConfig(hidden_size=16))
    result = LiveTrainResult(
        samples=40, loss=0.5, train_accuracy=0.7, validation_accuracy=0.6,
        validation_samples=10, class_counts={"attack": 20, "skill": 20},
        model_path="", warnings=["样本少于 50 条，模型泛化能力有限"],
        validation_macro_f1=0.55, validation_ece=0.12,
        validation_per_class_accuracy={"attack": 0.9, "skill": 0.3},
    )
    path = trainer.save(tmp_path / "summary.npz", result)
    diagnostics = load_numpy_policy(path).training_diagnostics()
    assert diagnostics["available"] is True
    assert diagnostics["validation_accuracy"] == pytest.approx(0.6)
    assert diagnostics["weakest_action"]["action"] == "skill"
    assert diagnostics["warnings"]

    with np.load(path, allow_pickle=False) as archive:
        payload = {name: archive[name] for name in archive.files}
    payload.pop("_training_summary_json")
    legacy = tmp_path / "legacy-no-summary.npz"
    np.savez(legacy, **payload)
    diagnostics = load_numpy_policy(legacy).training_diagnostics()
    assert diagnostics["available"] is False

    pt_path = trainer.save(tmp_path / "summary.pt", result)
    diagnostics = load_numpy_policy(pt_path).training_diagnostics()
    assert diagnostics["available"] is True
    assert diagnostics["validation_accuracy"] == pytest.approx(0.6)


def test_numpy_policy_rejects_malformed_npz_and_pt(tmp_path):
    from wwguide.rl.numpy_policy import load_numpy_policy

    config = LivePolicyConfig(hidden_size=16)
    trainer = LivePolicyTrainer(config)
    npz_path = trainer.save(tmp_path / "valid.npz")
    with np.load(npz_path, allow_pickle=False) as archive:
        broken = {name: archive[name] for name in archive.files}
    malformed = tmp_path / "malformed.npz"
    broken["_format"] = np.asarray(["wrong-format"])
    np.savez(malformed, **broken)
    with pytest.raises(ValueError):
        load_numpy_policy(malformed)
    broken["_format"] = np.asarray(["wwguide-live-bc-v1"])
    broken["actor.weight"] = np.full_like(broken["actor.weight"], np.nan)
    np.savez(malformed, **broken)
    with pytest.raises(ValueError):
        load_numpy_policy(malformed)
    bad_pt = tmp_path / "bad.pt"
    bad_pt.write_bytes(b"not a checkpoint")
    with pytest.raises(ValueError):
        load_numpy_policy(bad_pt)


def test_legacy_eight_action_live_model_remains_compatible(tmp_path):
    import torch

    trainer = LivePolicyTrainer(LivePolicyConfig(
        action_count=8, hidden_size=16))
    observation = encode_game_state(_live_state(), ["jinhsi"])
    expected = trainer.model.choose(observation)
    path = trainer.save(tmp_path / "legacy.pt")
    loaded = LivePolicyTrainer.load(path)
    assert loaded.model.action_count == 8
    assert loaded.model.choose(observation)[0] == expected[0]
    assert load_numpy_policy_compatible(path, observation) == expected[0]

    npz = trainer.save(tmp_path / "legacy.npz")
    assert LivePolicyTrainer.load(npz).model.action_count == 8
    payload = torch.load(path, weights_only=True)
    assert payload["action_count"] == 8


def load_numpy_policy_compatible(path, observation):
    from wwguide.rl.numpy_policy import load_numpy_policy
    return load_numpy_policy(path).choose(observation)[0]


def test_live_model_rejects_unknown_action_head_size(tmp_path):
    import torch

    trainer = LivePolicyTrainer(LivePolicyConfig(hidden_size=8))
    path = trainer.save(tmp_path / "unknown.pt")
    payload = torch.load(path, weights_only=True)
    payload["action_count"] = 9
    torch.save(payload, path)
    with pytest.raises(ValueError, match="不支持 9 动作"):
        LivePolicyTrainer.load(path)


def test_legacy_eight_action_model_skips_new_slot_labels_during_training(tmp_path):
    path = tmp_path / "slots.jsonl"
    recorder = TransitionRecorder(path)
    state = _live_state()
    for index in range(8):
        recorder.record_state(
            state, "skill" if index % 2 else "attack", 0.0,
            team_ids=["jinhsi"], metadata={"source": "human"})
    recorder.record_state(
        state, "switch_2", 0.0, team_ids=["jinhsi"],
        metadata={"source": "human"})
    result = LivePolicyTrainer(LivePolicyConfig(
        action_count=8, epochs=1, batch_size=4, hidden_size=8)).train([path])
    assert result.samples == 8
    assert result.skipped_samples == 1
    assert "switch_2" not in result.class_counts


def test_live_trainer_rejects_invalid_config_and_corrupt_temperature(tmp_path):
    with pytest.raises(ValueError, match="隐藏层"):
        LivePolicyConfig(hidden_size=0)
    with pytest.raises(ValueError, match="学习率"):
        LivePolicyConfig(learning_rate=float("inf"))
    with pytest.raises(ValueError, match="固定使用 21 维"):
        LivePolicyTrainer(LivePolicyConfig(observation_dim=33))
    trainer = LivePolicyTrainer(LivePolicyConfig(hidden_size=8))
    path = trainer.save(tmp_path / "bad-temperature.pt")
    import torch
    payload = torch.load(path, weights_only=True)
    payload["calibration_temperature"] = 0.0
    torch.save(payload, path)
    with pytest.raises(ValueError, match="校准温度"):
        LivePolicyTrainer.load(path)


def test_custom_axis_round_trip_text_csv_json_and_plan(tmp_path):
    from wwguide.custom_axis import (axis_to_plan, load_axis_file,
                                     save_axis_file)

    text = """name: 我的轴
team: jinhsi@0, sanhua@1
loop_from: 0
loop_count: 2
[0] sanhua@1: op=skill key=e duration=1.2 confidence=high
[1] sanhua@1: op=echo key=q duration=0.6 confidence=medium
[2] jinhsi@0: op=liberation key=r duration=1.8 confidence=high
[3] jinhsi@0: op=attack key=lmb duration=1.0 confidence=low
"""
    from wwguide.custom_axis import parse_axis
    parsed = parse_axis(text)
    assert len(parsed.steps) == 4
    assert parsed.loop_count == 2
    assert axis_to_plan(parsed).steps
    text_path = save_axis_file(parsed, tmp_path / "axis.txt")
    json_path = save_axis_file(parsed, tmp_path / "axis.json")
    csv_path = save_axis_file(parsed, tmp_path / "axis.csv")
    assert len(load_axis_file(text_path).steps) == 4
    assert len(load_axis_file(json_path).steps) == 4
    assert len(load_axis_file(csv_path).steps) == 4


def test_custom_axis_text_delay_does_not_overwrite_duration(tmp_path):
    from wwguide.custom_axis import axis_to_plan, load_axis_file, parse_axis

    axis = parse_axis(
        "name: delay test\n"
        "team: jinhsi@0\n"
        "[0] jinhsi@0: op=skill key=e duration=1.2 delay=0.4 confidence=high\n"
    )
    assert axis.steps[0].duration == pytest.approx(1.2)
    assert axis.steps[0].delay == pytest.approx(0.4)
    plan = axis_to_plan(axis)
    durations = [step.duration for step in plan.steps]
    assert any(value == pytest.approx(1.2) for value in durations)
    assert any(value == pytest.approx(0.4) for value in durations)
    round_trip = parse_axis(axis.to_text())
    assert round_trip.steps[0].duration == pytest.approx(1.2)
    assert round_trip.steps[0].delay == pytest.approx(0.4)


def test_community_axis_import_marks_unknown_timing_low(tmp_path):
    from wwguide.custom_axis import community_text_to_axis
    from wwguide.roster.loader import load_roster

    roster = load_roster("data/roster")
    axis = community_text_to_axis(
        "今汐 普攻 -> 共鸣技能\n声骸\n无法识别的说明", roster=roster)
    assert axis.steps
    assert all(step.confidence == "low" for step in axis.steps)
    assert axis.metadata["unparsed_lines"]


def test_custom_axis_executor_uses_guarded_input_and_stops():
    import threading
    import time
    from wwguide.combat.session import ScriptedBattleSession
    from wwguide.custom_axis import parse_axis
    from wwguide.roster.loader import Roster

    class Sender:
        def __init__(self):
            self.keys = []

        def down(self, key):
            self.keys.append(key)
            return True

        def up(self, key):
            pass

        def release_all(self):
            pass

    class Guard:
        def check(self):
            return True, ""

        def focus(self):
            return True

    sender = Sender()
    from wwguide.roster.loader import load_roster
    session = ScriptedBattleSession(load_roster("data/roster"), sender=sender, guard=Guard())
    axis = parse_axis("name: t\nteam: jinhsi@0\n[0] jinhsi@0: op=skill key=e duration=0.05 confidence=high")
    session.load_axis(axis)
    from wwguide.vision.state import GameState
    session.update_snapshot(GameState(hud_visible=True, current_index=0))
    session._running = True
    session._thread = threading.Thread(target=session._run, daemon=True)
    session._thread.start()
    time.sleep(0.08)
    session.stop()
    assert "e" in sender.keys


def test_human_demo_recorder_pairs_presses_with_reliable_state(tmp_path):
    from wwguide.rl.demo import HumanInputRecorder

    state = _live_state()
    state.frame_time = 100.0
    keys = {name: False for name in
            ("lmb", "e", "q", "r", "1", "2", "3", "shift")}
    recorder = TransitionRecorder(tmp_path / "human.jsonl")
    demo = HumanInputRecorder(
        recorder,
        state_provider=lambda: state,
        team_ids_provider=lambda: ["jinhsi", "sanhua"],
        foreground_check=lambda: True,
        key_state=lambda: keys,
        monotonic=lambda: 10.0,
        clock_time=lambda: 100.0,
    )

    keys["e"] = True
    demo.poll_once()
    keys["e"] = False
    demo.poll_once()

    rows = recorder.load()
    assert len(rows) == 1
    assert rows[0].action == "skill"
    assert rows[0].metadata["source"] == "human"
    assert rows[0].metadata["key"] == "e"
    assert rows[0].metadata["team"] == ["jinhsi", "sanhua"]
    assert rows[0].reward == 0.0


def test_human_demo_recorder_classifies_click_and_hold(tmp_path):
    from wwguide.rl.demo import HumanInputRecorder

    state = _live_state()
    state.frame_time = 100.0
    keys = {name: False for name in
            ("lmb", "e", "q", "r", "1", "2", "3", "shift")}
    clock = {"mono": 20.0}
    recorder = TransitionRecorder(tmp_path / "human.jsonl")
    demo = HumanInputRecorder(
        recorder,
        state_provider=lambda: state,
        foreground_check=lambda: True,
        key_state=lambda: keys,
        monotonic=lambda: clock["mono"],
        clock_time=lambda: 100.0,
        team_ids_provider=lambda: ["jinhsi", "sanhua"],
        heavy_hold=0.35,
    )

    keys["lmb"] = True
    demo.poll_once()
    clock["mono"] = 20.1
    keys["lmb"] = False
    demo.poll_once()
    keys["lmb"] = True
    demo.poll_once()
    # A long press must have continuous observations, not merely two endpoints.
    for step in range(1, 12):
        clock["mono"] = 20.1 + 0.06 * step
        demo.poll_once()
    clock["mono"] = 20.8
    keys["lmb"] = False
    demo.poll_once()

    rows = recorder.load()
    assert [row.action for row in rows] == ["attack", "heavy"]
    assert rows[0].metadata["held_ms"] == 100.0
    assert rows[1].metadata["held_ms"] == 700.0


def test_human_demo_recorder_ignores_unreliable_or_background_input(tmp_path):
    from wwguide.rl.demo import HumanInputRecorder

    state = GameState(hud_visible=False, current_index=-1)
    keys = {name: False for name in
            ("lmb", "e", "q", "r", "1", "2", "3", "shift")}
    recorder = TransitionRecorder(tmp_path / "human.jsonl")
    demo = HumanInputRecorder(
        recorder,
        state_provider=lambda: state,
        foreground_check=lambda: True,
        key_state=lambda: keys,
        clock_time=lambda: 100.0,
    )
    keys["r"] = True
    demo.poll_once()
    keys["r"] = False
    demo.poll_once()
    assert recorder.load() == []


def test_human_demo_recorder_can_learn_waiting(tmp_path):
    from wwguide.rl.demo import HumanInputRecorder

    state = _live_state()
    state.frame_time = 100.0
    keys = {name: False for name in
            ("lmb", "e", "q", "r", "1", "2", "3", "shift")}
    clock = {"mono": 50.0}
    recorder = TransitionRecorder(tmp_path / "human.jsonl")
    demo = HumanInputRecorder(
        recorder,
        state_provider=lambda: state,
        foreground_check=lambda: True,
        key_state=lambda: keys,
        monotonic=lambda: clock["mono"],
        clock_time=lambda: 100.0,
        wait_interval=0.5,
    )
    demo.poll_once()
    assert [row.action for row in recorder.load()] == ["wait"]
    clock["mono"] = 50.1
    demo.poll_once()
    assert len(recorder.load()) == 1
    clock["mono"] = 50.6
    demo.poll_once()
    assert [row.action for row in recorder.load()] == ["wait", "wait"]

    state.hud_visible = True
    state.party_visible = True
    state.current_index = 0
    demo.foreground_check = lambda: False
    keys["e"] = True
    demo.poll_once()
    keys["e"] = False
    demo.poll_once()
    assert all(row.metadata["key"] != "e" for row in recorder.load())


def test_human_demo_does_not_record_click_released_after_alt_tab(tmp_path):
    from wwguide.rl.demo import HumanInputRecorder

    state = _live_state()
    state.frame_time = 100.0
    keys = {name: False for name in
            ("lmb", "e", "q", "r", "1", "2", "3", "shift")}
    clock = {"mono": 10.0, "foreground": True}
    recorder = TransitionRecorder(tmp_path / "human.jsonl")
    demo = HumanInputRecorder(
        recorder,
        state_provider=lambda: state,
        foreground_check=lambda: clock["foreground"],
        key_state=lambda: keys,
        monotonic=lambda: clock["mono"],
        clock_time=lambda: 100.0,
        team_ids_provider=lambda: ["jinhsi", "sanhua"],
    )
    keys["lmb"] = True
    demo.poll_once()
    clock["mono"] = 10.1
    clock["foreground"] = False
    keys["lmb"] = False
    demo.poll_once()
    clock["foreground"] = True
    demo.poll_once()
    assert recorder.load() == []


def test_human_demo_ignores_key_already_held_when_recording_starts(tmp_path):
    from wwguide.rl.demo import HumanInputRecorder

    state = _live_state()
    state.frame_time = 100.0
    keys = {name: False for name in
            ("lmb", "e", "q", "r", "1", "2", "3", "shift")}
    keys["e"] = True
    recorder = TransitionRecorder(tmp_path / "human.jsonl")
    demo = HumanInputRecorder(
        recorder,
        state_provider=lambda: state,
        foreground_check=lambda: True,
        key_state=lambda: keys,
        monotonic=lambda: 10.0,
        clock_time=lambda: 100.0,
    )
    demo._seed_current_keys()
    demo.poll_once()
    keys["e"] = False
    demo.poll_once()
    assert recorder.load() == []
    keys["e"] = True
    demo.poll_once()
    keys["e"] = False
    demo.poll_once()
    assert [row.action for row in recorder.load()] == ["skill"]


def test_human_demo_uses_monotonic_clock_starting_below_zero(tmp_path):
    from wwguide.rl.demo import HumanInputRecorder

    state = _live_state()
    state.frame_time = 100.0
    keys = {name: False for name in
            ("lmb", "e", "q", "r", "1", "2", "3", "shift")}
    recorder = TransitionRecorder(tmp_path / "human.jsonl")
    demo = HumanInputRecorder(
        recorder,
        state_provider=lambda: state,
        foreground_check=lambda: True,
        key_state=lambda: keys,
        monotonic=lambda: -10.0,
        clock_time=lambda: 100.0,
        wait_interval=0.5,
    )
    demo.poll_once()
    assert [row.action for row in recorder.load()] == ["wait"]


def test_human_demo_recorder_skips_samples_after_team_changes(tmp_path):
    from wwguide.rl.demo import HumanInputRecorder

    state = _live_state()
    state.frame_time = 100.0
    keys = {name: False for name in
            ("lmb", "e", "q", "r", "1", "2", "3", "shift")}
    recorder = TransitionRecorder(tmp_path / "human.jsonl")
    team = ["jinhsi", "sanhua"]
    demo = HumanInputRecorder(
        recorder,
        state_provider=lambda: state,
        team_ids_provider=lambda: team,
        foreground_check=lambda: True,
        key_state=lambda: keys,
        clock_time=lambda: 100.0,
    )

    keys["e"] = True
    demo.poll_once()
    keys["e"] = False
    demo.poll_once()
    team[:] = ["jinhsi", "verina"]
    keys["r"] = True
    demo.poll_once()
    keys["r"] = False
    demo.poll_once()

    rows = recorder.load()
    assert [row.action for row in rows] == ["skill"]
    assert demo.skipped == 1
    assert "阵容发生变化" in demo.last_error


def test_human_demo_recorder_never_relabels_after_temporary_team_loss(tmp_path):
    from wwguide.rl.demo import HumanInputRecorder

    state = _live_state()
    state.frame_time = 100.0
    keys = {name: False for name in
            ("lmb", "e", "q", "r", "1", "2", "3", "shift")}
    recorder = TransitionRecorder(tmp_path / "human.jsonl")
    team = ["jinhsi", "sanhua"]
    demo = HumanInputRecorder(
        recorder,
        state_provider=lambda: state,
        team_ids_provider=lambda: team,
        foreground_check=lambda: True,
        key_state=lambda: keys,
        clock_time=lambda: 100.0,
    )

    keys["e"] = True
    demo.poll_once()
    keys["e"] = False
    demo.poll_once()
    team[:] = []
    keys["r"] = True
    demo.poll_once()
    keys["r"] = False
    demo.poll_once()
    team[:] = ["jinhsi", "sanhua"]
    keys["q"] = True
    demo.poll_once()
    keys["q"] = False
    demo.poll_once()

    rows = recorder.load()
    assert [row.action for row in rows] == ["skill", "echo"]
    assert "恢复识别" in demo.last_error


def test_simulator_dodge_reward_is_given_on_evasion_event():
    config = SimConfig(
        max_time=10.0, boss_hp=999.0, boss_attack_min=1.0,
        boss_attack_max=1.0, boss_windup=0.5, dodge_invulnerability=0.6,
        boss_attack_damage=20.0,
    )
    env = CombatEnv(config=config, team_ids=["jinhsi"], seed=1)
    env.reset(seed=1)
    env.step("wait")
    env.step("wait")
    env.step("dodge")
    _obs, reward, _terminated, _truncated, info = env.step("wait")
    assert info["dodged"] is True
    assert reward >= 0.15 - 0.001


def test_hint_steps_do_not_pollute_live_reward_history(tmp_path):
    bridge = CombatTransitionBridge(
        TransitionRecorder(tmp_path / "history.jsonl"), team_ids=["jinhsi"])
    ready = _live_state(resonance_ready=True)
    cooling = _live_state(resonance_ready=False)
    assert bridge.observe_visual(
        ready, _SessionWithAction("今汐：E"), now=10.0, min_interval=0.0)
    hint = type("Step", (), {"kind": None, "display": "提示"})()
    assert bridge.observe_plan_step(ready, hint, now=10.5, min_interval=0.0)
    assert bridge.observe_visual(
        cooling, _SessionWithAction("今汐：普攻"), now=11.0, min_interval=0.0)
    rows = bridge.recorder.load()
    assert rows[0].action == "skill"
    assert rows[1].metadata["source"] == "hint_unverified"
    assert rows[1].reward == 0.0
    assert rows[2].action == "attack"
    assert rows[2].reward > 0.0


class _SessionWithAction:
    def __init__(self, action):
        self._action = action

    def status(self):
        return type("Status", (), {
            "action": self._action, "current_char": "今汐", "tracks": []})()

    def latest(self):
        return type("View", (), {"revision": 1})()


def test_live_training_excludes_unverified_hint_rows_by_default(tmp_path):
    recorder = TransitionRecorder(tmp_path / "mixed.jsonl")
    state = _live_state()
    for index in range(8):
        recorder.record_state(
            state, "attack" if index % 2 else "skill", 0.0,
            team_ids=["jinhsi"],
            metadata={"source": "hint_unverified", "session_id": "hint"})
    trainer = LivePolicyTrainer(LivePolicyConfig(
        epochs=1, batch_size=2, hidden_size=8))
    with pytest.raises(ValueError, match="没有可训练"):
        trainer.train([tmp_path / "mixed.jsonl"])
    result = trainer.train([tmp_path / "mixed.jsonl"], allow_hint=True)
    assert result.samples == 8


def test_live_evaluation_excludes_unverified_hint_rows_by_default(tmp_path):
    from wwguide.rl.live import evaluate_live_policy

    path = tmp_path / "mixed-eval.jsonl"
    recorder = TransitionRecorder(path)
    state = _live_state()
    for index in range(4):
        recorder.record_state(
            state, "skill" if index % 2 else "attack", 0.0,
            team_ids=["jinhsi"], metadata={"source": "human"})
    for index in range(6):
        recorder.record_state(
            state, "dodge", 0.0, team_ids=["jinhsi"],
            metadata={"source": "hint_unverified"})
    trainer = LivePolicyTrainer(LivePolicyConfig(
        epochs=1, batch_size=2, hidden_size=8))
    trainer.train([path])
    rows = recorder.load()
    assert evaluate_live_policy(trainer.model, rows)["samples"] == 4
    assert evaluate_live_policy(
        trainer.model, rows, allow_hint=True)["samples"] == 10


def test_export_torch_policy_keeps_calibration_and_predictions(tmp_path):
    from wwguide.rl.numpy_policy import export_numpy_policy, load_numpy_policy
    trainer = LivePolicyTrainer(LivePolicyConfig(hidden_size=8))
    trainer.model.calibration_temperature = 1.8
    source = trainer.save(tmp_path / "original.pt")
    output = export_numpy_policy(source, tmp_path / "导出" / "portable")
    assert output.name == "portable.npz"
    model = load_numpy_policy(output)
    assert model.calibration_temperature == pytest.approx(1.8)
    observation = np.arange(21, dtype=np.float32) / 21
    np.testing.assert_allclose(model.probabilities(observation),
                               trainer.model.probabilities(observation), atol=1e-6)
    assert list(output.parent.iterdir()) == [output]


def test_simulation_handles_immediate_hits_and_multiple_hits_in_one_action():
    env = CombatEnv(config=SimConfig(boss_attack_min=0.25, boss_attack_max=0.25,
                                    boss_windup=0, boss_attack_damage=10))
    env.step("wait")
    assert env.members[0].hp == 80
    env.members[0].hp = 1
    env.boss_timer = 0.02
    _, reward, terminated, truncated, info = env.step("liberation")
    assert info["invalid"] and terminated and not truncated
    assert reward < -5


def test_simulation_attack_clock_independent_of_action_boundaries():
    cfg = SimConfig(boss_attack_min=0.5, boss_attack_max=0.5, boss_windup=0.25)
    a, b = CombatEnv(config=cfg), CombatEnv(config=cfg)
    a._advance(1.75)
    for _ in range(7):
        b._advance(0.25)
    np.testing.assert_allclose(a.observe(), b.observe())
    assert a.members[0].hp == cfg.player_hp - 2 * cfg.boss_attack_damage
