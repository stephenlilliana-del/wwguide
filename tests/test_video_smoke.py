"""Exercise the real training chain without input media or permanent output."""

import json
from pathlib import Path
import tempfile

import pytest

from wwguide.rl import video_smoke, visual_pretrain


@pytest.fixture
def temp_area(tmp_path, monkeypatch):
    scratch = tmp_path / "system-temp"
    scratch.mkdir()
    project = tmp_path / "unrelated-project"
    project.mkdir()
    checkpoint = project / "models" / "personal.npz"
    checkpoint.parent.mkdir()
    checkpoint.write_bytes(b"untouched personal model placeholder")
    manifest = project / "data" / "video" / "manifest.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_bytes(b"untouched personal manifest placeholder")
    monkeypatch.chdir(project)
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))
    return scratch, checkpoint, manifest


def test_synthetic_pipeline_loads_real_model_and_checks_independent_holdout(temp_area):
    scratch, checkpoint, manifest = temp_area
    stages = []
    result = video_smoke.run_video_smoke(stages.append)
    assert result["ok"] and result["synthetic"] and result["independent_holdout"]
    assert result["failed_stage"] is None and not result["error"]
    assert stages == ["检查依赖", "生成合成帧", "建立视觉索引", "训练视觉编码器",
                      "重新加载", "验证独立留出"]
    details = {row["stage"]: row["details"] for row in result["stages"]}
    assert details["generate"] == {"clips": 5, "sources": 4, "frames": 40}
    assert details["index"]["frames"] == 40 and details["index"]["pairs"] > 0
    assert details["train"]["train_pairs"] > 0 and details["train"]["validation_pairs"] > 0
    assert details["load"]["embedding_dim"] == 8
    assert details["evaluate"]["held_out_sources"] == 1
    assert details["evaluate"]["train_sources"] == 3
    assert details["evaluate"]["evaluated_pairs"] > 0
    assert list(scratch.iterdir()) == []
    assert checkpoint.read_bytes() == b"untouched personal model placeholder"
    assert manifest.read_bytes() == b"untouched personal manifest placeholder"


def test_failing_stage_reports_error_and_cleans_up(temp_area, monkeypatch, capsys):
    scratch, _, _ = temp_area

    def fail(_index, output, _configuration):
        assert Path(output).parent.parent == scratch
        Path(output).write_bytes(b"incomplete model scratch")
        raise ValueError(f"模拟训练错误：{output}")

    monkeypatch.setattr(visual_pretrain, "train_visual_encoder", fail)
    assert video_smoke.main(["--format", "json"]) == 1
    result = json.loads(capsys.readouterr().out)
    assert not result["ok"] and not result["independent_holdout"]
    assert result["failed_stage"] == "train" and "模拟训练错误" in result["error"]
    assert str(scratch) not in result["error"]
    assert result["stages"][-1]["stage"] == "train"
    assert not result["stages"][-1]["ok"]
    assert list(scratch.iterdir()) == []


def test_training_fallback_is_not_counted_as_independent(temp_area, monkeypatch):
    scratch, _, _ = temp_area

    def training_only(*_args):
        return {"evaluation_scope": "training_clips", "split_basis": "recording_source",
                "evaluated_pairs": 8}

    monkeypatch.setattr(visual_pretrain, "evaluate_visual_encoder", training_only)
    result = video_smoke.run_video_smoke()
    assert not result["ok"] and result["failed_stage"] == "evaluate"
    assert "来源独立" in result["error"] and not result["independent_holdout"]
    assert list(scratch.iterdir()) == []


def test_cancellation_is_reported_and_cleans_up(temp_area, monkeypatch, capsys):
    scratch, _, _ = temp_area

    def interrupt(*_args):
        raise KeyboardInterrupt

    monkeypatch.setattr(visual_pretrain, "train_visual_encoder", interrupt)
    assert video_smoke.main(["--format", "json"]) == 130
    result = json.loads(capsys.readouterr().out)
    assert not result["ok"] and result["cancelled"] and result["failed_stage"] == "train"
    assert list(scratch.iterdir()) == []
