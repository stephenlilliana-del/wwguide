"""Read-only dry-run regression with synthetic JSONL, never real recordings."""

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from wwguide.rl.__main__ import main
from wwguide.rl.features import TransitionRecorder
from wwguide.rl.live_data import preview_live_training


def _record(path, session, actions, *, team=("synthetic-a",), source="human"):
    writer = TransitionRecorder(path)
    for index, action in enumerate(actions, 1):
        writer.record([index / 20.] * 21, action, 0., metadata={
            "session_id": session, "team": list(team), "source": source,
            "key": "raw-key-not-for-report",
        })


def test_dry_run_merges_real_session_fragments_and_keeps_its_waits(tmp_path):
    waits, activity = tmp_path / "part-a.jsonl", tmp_path / "part-b.jsonl"
    _record(waits, "private-session-stable", ["wait"] * 3)
    _record(activity, "private-session-stable", ["attack", "skill", "dodge"] * 3)
    report = preview_live_training([waits, activity], seed=7, validation_fraction=.4)
    assert report["retained"]["samples"] == 12
    assert (report["retained"]["nonwait_samples"], report["retained"]["wait_samples"]) == (9, 3)
    assert report["retained"]["explicit_recording_sessions"] == 1
    assert report["retained"]["legacy_file_groups"] == 0
    assert not report["excluded_sessions"]
    assert report["validation"]["scope"] == "within_recording_session"
    assert not report["validation"]["independent_by_session_id"]


def test_dry_run_matches_real_in_memory_plan_for_distinct_sessions(tmp_path):
    from wwguide.rl.live import LivePolicyConfig, LivePolicyTrainer

    first, second, idle = (tmp_path / name for name in ("a.jsonl", "b.jsonl", "away.jsonl"))
    _record(first, "private-real-one", ["attack", "skill", "wait"] * 3)
    _record(second, "private-real-two", ["skill", "wait", "attack"] * 2)
    _record(idle, "private-idle-segment", ["wait"] * 10)
    paths = [first, second, idle]
    cfg = LivePolicyConfig(epochs=1, batch_size=8, hidden_size=8, seed=19)
    report = preview_live_training(paths, seed=cfg.seed, validation_fraction=.4)
    result = LivePolicyTrainer(cfg).train(paths, validation_fraction=.4)
    assert report["validation"]["scope"] == result.validation_scope == "held_out_recording_sessions"
    assert report["validation"]["independent_by_session_id"] is True
    assert result.validation_independent_by_session_id
    assert report["validation"]["samples"] == result.validation_samples
    assert report["training"]["action_counts"] == result.class_counts
    assert report["retained"]["samples"] == result.samples == 15
    assert report["skipped_samples"] == report["skipped_session_filters"] == 10
    assert report["excluded_sessions"][0]["input_files"] == [3]


def test_legacy_file_copies_are_not_claimed_to_be_independent(tmp_path):
    first, copy = tmp_path / "one.jsonl", tmp_path / "copy.jsonl"
    _record(first, "", ["attack", "wait", "skill"] * 3)
    copy.write_bytes(first.read_bytes())
    result = preview_live_training([first, copy])
    assert result["retained"]["legacy_file_groups"] == 2
    assert result["validation"]["scope"] == "grouped_unverified_origin"
    assert result["validation"]["samples"] > 0
    assert not result["validation"]["independent_by_session_id"]
    assert "不证明来源独立" in result["validation"]["note"]


def test_team_and_legacy_head_exclude_the_same_rows_as_training_cli(tmp_path, capsys):
    evidence, only_wait, outgroup = (tmp_path / name for name in
                                     ("evidence.jsonl", "old-head.jsonl", "outgroup.jsonl"))
    _record(evidence, "source-1", ["attack", "wait", "dodge"])
    _record(only_wait, "source-2", ["switch_1", "wait", "wait"])
    _record(outgroup, "source-3", ["skill"] * 4, team=("synthetic-b",))
    assert main(["live-train", *map(str, (evidence, only_wait, outgroup)), "--dry-run",
                 "--team", "synthetic-a", "--action-count", "8",
                 "--validation-fraction", "0"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["action_count"] == 8 and report["team_filter_applied"]
    assert report["retained"]["nonwait_samples"] == 2
    assert report["retained"]["wait_samples"] == 1
    assert report["skipped_row_filters"] == 5 and report["skipped_session_filters"] == 2
    assert [(item["input_files"], item["reason"]) for item in report["excluded_sessions"]] == [
        ([2], "wait_only"), ([3], "no_eligible_samples")]
    assert "switch_1" not in report["training"]["action_counts"]


def test_no_action_and_invalid_counts_are_reported_without_writing_output(tmp_path, capsys):
    idle = tmp_path / "sensitive-input-name.jsonl"
    _record(idle, "private-session-string", ["wait"] * 6)
    with idle.open("a", encoding="utf-8") as handle:
        handle.write("malformed raw-key-not-for-report\n")
    out = tmp_path / "existing-model.pt"
    out.write_bytes(b"old-model")
    rc = main(["live-train", str(idle), "--dry-run", "--output", str(out)])
    capture = capsys.readouterr()
    report = json.loads(capture.out)
    assert rc == 0 and report["status"] == "no_trainable_actions"
    assert report["validation"]["reason"] == "no_trainable_actions"
    assert report["retained"]["nonwait_samples"] == report["retained"]["wait_samples"] == 0
    assert report["skipped_invalid_lines"] == 1
    assert report["skipped_session_filters"] == 6
    assert report["excluded_sessions"][0]["reason"] == "wait_only"
    assert "sensitive-input" not in capture.out and "private-session" not in capture.out
    assert "raw-key-not-for-report" not in capture.out and str(tmp_path) not in capture.out
    assert out.read_bytes() == b"old-model"
    assert list((tmp_path / "nonexistent").glob("*")) == []


def test_dry_run_does_not_construct_writer_or_read_unselected_file(tmp_path, monkeypatch, capsys):
    chosen, unrelated = tmp_path / "chosen.jsonl", tmp_path / "unrelated.jsonl"
    _record(chosen, "uid", ["attack", "wait"] * 4)
    _record(unrelated, "other-uid", ["skill"] * 20)
    out = tmp_path / "never-created" / "some.pt"
    old_open = Path.open
    def guard_open(self, *args, **kwargs):
        mode = kwargs.get("mode", args[0] if args else "r")
        if self != chosen or any(marker in mode for marker in "wax+"):
            pytest.fail("dry run touched a non-input or opened a writer")
        return old_open(self, *args, **kwargs)
    def forbidden(*_args, **_kwargs):
        pytest.fail("dry run must not construct the recorder writer or prepare output")
    with monkeypatch.context() as guard:
        guard.setattr(Path, "open", guard_open)
        guard.setattr(Path, "mkdir", forbidden)
        guard.setattr(TransitionRecorder, "__init__", forbidden)
        assert main(["live-train", str(chosen), "--dry-run", "--output", str(out)]) == 0
    assert not out.parent.exists()
    report = json.loads(capsys.readouterr().out)
    assert report["retained"]["samples"] == 8
    assert report["retained"]["action_counts"]["skill"] == 0


def test_fresh_cli_dry_run_does_not_import_torch_or_model_module(tmp_path):
    project = Path(__file__).resolve().parents[1]
    p = tmp_path / "capture.jsonl"
    _record(p, "sample-recorder", ["attack", "wait", "skill"] * 2)
    script = """import sys
from wwguide.rl.__main__ import main
assert 'torch' not in sys.modules
rc = main(['live-train', sys.argv[1], '--dry-run'])
assert 'torch' not in sys.modules and 'wwguide.rl.live' not in sys.modules
raise SystemExit(rc)
"""
    proc = subprocess.run([sys.executable, "-B", "-c", script, str(p)], cwd=project,
                          capture_output=True, encoding="utf-8", timeout=25,
                          env=dict(os.environ, PYTHONIOENCODING="utf-8"))
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)["status"] == "eligible"
    assert list(tmp_path.iterdir()) == [p]


def test_active_training_requires_explicit_output_but_dry_run_does_not(tmp_path, capsys):
    p = tmp_path / "readable.jsonl"
    _record(p, "session", ["attack", "wait"])
    with pytest.raises(SystemExit) as stop:
        main(["live-train", str(p)])
    assert stop.value.code == 2 and "显式指定 --output" in capsys.readouterr().err
    assert main(["live-train", str(p), "--dry-run"]) == 0
    assert json.loads(capsys.readouterr().out)["retained"]["nonwait_samples"] == 1


def test_missing_input_cli_error_is_sanitized(tmp_path, capsys):
    path = tmp_path / "missing-private-name.jsonl"
    assert main(["live-train", str(path), "--dry-run"]) == 2
    report = capsys.readouterr().out
    assert json.loads(report)["status"] == "input_error"
    assert "第 1 个录制输入" in report
    assert str(path) not in report and "missing-private-name" not in report


def test_permission_failure_reports_only_input_ordinal(tmp_path, monkeypatch, capsys):
    private = tmp_path / "private-output-must-not-log.jsonl"
    ordinary = Path.is_file

    def blocked(self):
        if self == private:
            raise PermissionError(f"Permission denied: {private}")
        return ordinary(self)

    monkeypatch.setattr(Path, "is_file", blocked)
    assert main(["live-train", str(private), "--dry-run"]) == 2
    out = capsys.readouterr().out
    assert json.loads(out)["status"] == "input_error"
    assert "无法读取第 1 个录制输入" in out and str(private) not in out
