"""Synthetic recordings for the live-policy action-evidence gate."""

import numpy as np
import pytest

from wwguide.rl.__main__ import main
from wwguide.rl.features import TransitionRecorder
from wwguide.rl.live import (
    LivePolicyConfig, LivePolicyTrainer, evaluate_live_policy, summarize_recording,
)


def record(path, actions, session, *, source="human", team=("actor-a",)):
    writer = TransitionRecorder(path)
    for index, action in enumerate(actions):
        writer.record([index / 20.] * 21, action, 0.,
                      metadata={"source": source, "session_id": session, "team": list(team)})


def trainer():
    return LivePolicyTrainer(LivePolicyConfig(epochs=1, batch_size=4, hidden_size=8))


def test_wait_only_cli_refuses_before_optimizer_or_output(tmp_path, monkeypatch):
    import torch

    demo = tmp_path / "explicit.jsonl"
    record(demo, ["wait"] * 10, "private-wait-session")
    def forbidden(*args, **kwargs):
        pytest.fail("optimizer must not be constructed for wait-only input")
    monkeypatch.setattr(torch.optim, "Adam", forbidden)
    out = tmp_path / "new-model-dir" / "policy.pt"
    with pytest.raises(ValueError, match="有效样本只有等待") as caught:
        main(["live-train", str(demo), "--output", str(out), "--epochs", "1"])
    assert not out.parent.exists()
    assert "private-wait-session" not in str(caught.value)
    info = summarize_recording(demo)
    assert info["samples"] == 10 and info["wait_ratio"] == 1.
    assert info["trainable_samples"] == info["trainable_nonwait_samples"] == 0
    assert info["excluded_sessions"][0]["reason"] == "wait_only"


def test_wait_session_never_enters_either_split_but_valid_waits_are_preserved(tmp_path):
    waiting, a, b = (tmp_path / name for name in ("waiting.jsonl", "a.jsonl", "b.jsonl"))
    record(waiting, ["wait"] * 10, "possibly-an-inert-capture")
    record(a, ["wait", "attack", "wait", "skill", "attack", "wait"], "active-one")
    record(b, ["wait", "attack", "skill", "attack", "wait", "skill"], "active-two")
    result = trainer().train([waiting, a, b])
    assert result.samples == 12 and result.skipped_samples == 10
    assert result.validation_grouped and result.validation_sessions == 1
    assert result.class_counts["wait"] > 0
    assert "wait" in result.validation_confusion
    assert set(result.validation_confusion) & {"attack", "skill"}
    assert result.excluded_sessions == [{
        "session": 1, "input_files": [1], "input_sessions": [{"input": 1, "session": 1}],
        "reason": "wait_only", "samples": 10, "excluded_eligible_samples": 10}]
    assert "只有等待" in " ".join(result.warnings)


def test_gate_uses_selected_team_and_does_not_count_hint_as_human_action(tmp_path):
    path = tmp_path / "same-file.jsonl"
    record(path, ["wait"] * 4, "selected-team")
    record(path, ["attack"], "selected-team", team=("different-team",))
    record(path, ["skill"], "selected-team", source="hint")
    with pytest.raises(ValueError, match="其他动作只是未验证的提示"):
        trainer().train([path], team_ids=["actor-a"], allow_hint=True)
    with pytest.raises(ValueError, match="有效样本只有等待"):
        trainer().train([path], team_ids=["actor-a"])
    experimental = tmp_path / "hints-only.jsonl"
    record(experimental, ["wait", "attack"], "research", source="hint")
    assert trainer().train([experimental], allow_hint=True,
                           validation_fraction=0.).samples == 2


def test_session_is_shared_across_explicit_fragments_and_no_name_guess(tmp_path):
    a, b = tmp_path / "unlabeled fragment.jsonl", tmp_path / "test-recording.jsonl"
    record(a, ["wait", "wait", "wait"], "shared-recording-id")
    record(b, ["dodge", "wait"], "shared-recording-id")
    result = trainer().train([a, b], validation_fraction=0.)
    assert not result.excluded_sessions
    assert result.samples == 5 and result.class_counts["wait"] == 4


def test_lone_real_action_is_never_hidden_in_wait_only_split(tmp_path):
    path = tmp_path / "one-recording.jsonl"
    record(path, ["wait"] * 11 + ["attack"], "sparse")
    result = trainer().train([path], validation_fraction=.5)
    assert result.validation_samples == result.validation_sessions == 0
    assert result.class_counts["attack"] == 1 and result.class_counts["wait"] == 11
    assert any("取消此次验证切分" in warning for warning in result.warnings)


def test_standalone_evaluation_cannot_report_success_from_all_wait(tmp_path):
    path = tmp_path / "evaluation.jsonl"
    record(path, ["wait"] * 8, "sleeping")
    class Model:
        action_count = 11
        calls = 0

        def probabilities(self, _obs):
            self.calls += 1
            return np.full(self.action_count, 1. / self.action_count)
    model = Model()
    ids = TransitionRecorder(path).load()
    empty = evaluate_live_policy(model, ids)
    assert empty["evaluation_scope"] == "unavailable" and model.calls == 0
    assert empty["samples"] == 0 and empty["excluded_sessions"][0]["reason"] == "wait_only"
    record(path, ["attack", "wait"], "working")
    result = evaluate_live_policy(model, TransitionRecorder(path).load())
    assert result["samples"] == model.calls == 2
    assert result["expected_distribution"] == {"attack": 1, "wait": 1}


@pytest.mark.parametrize("suffix", [".pt", ".npz"])
def test_model_creation_is_valid_but_never_overwrites_existing_output(tmp_path, suffix):
    path = tmp_path / "demo.jsonl"
    record(path, ["wait", "attack", "skill", "wait"], "mixed")
    policy = trainer()
    result = policy.train([path], validation_fraction=0.)
    target = tmp_path / f"model{suffix}"
    assert policy.save(target, result) == target
    assert LivePolicyTrainer.load(target).model.action_count == policy.model.action_count
    original = target.read_bytes()
    with pytest.raises(FileExistsError, match="未覆盖"):
        policy.save(target, result)
    assert target.read_bytes() == original
    assert sorted(p.name for p in tmp_path.iterdir()) == [path.name, target.name]
