"""Portable sample checks cannot discover files, train or save models."""
from pathlib import Path
import json
import sys
from unittest.mock import Mock

import pytest

from wwguide import __main__ as entry, offline_cli
from wwguide.rl import live_data


def test_dispatch_only_calls_dry_preview_on_explicit_paths(tmp_path, monkeypatch):
    first = tmp_path / "样本 & 甲!.jsonl"
    second = tmp_path / "第二段.JSONL"
    report = tmp_path / "报告.json"
    preview = Mock(return_value={"dry_run": True, "status": "eligible"})
    monkeypatch.setattr(live_data, "preview_live_training", preview)
    for name in ("wwguide.app", "wwguide.rl.live", "wwguide.rl.__main__", "torch"):
        monkeypatch.setitem(sys.modules, name, None)
    monkeypatch.setattr(sys, "argv", ["wwguide", "--sample-check", "--report", str(report),
                                    str(first), str(second), "--seed", "3", "--action-count", "8"])
    assert entry.main() == 0
    preview.assert_called_once_with([first, second], validation_fraction=.2, seed=3,
                                    allow_hint=False, action_count=8, team_ids=None)
    assert json.loads(report.read_text(encoding="utf-8"))["dry_run"]


@pytest.mark.parametrize("extra", [["--output", "秘密模型.pt"], ["--epochs", "8"],
                                   ["--allow-hint"], ["--validation-fraction", "nan"]])
def test_unapproved_or_invalid_parameters_never_open_input(tmp_path, monkeypatch, capsys, extra):
    preview = Mock(side_effect=AssertionError("must not open input"))
    monkeypatch.setattr(live_data, "preview_live_training", preview)
    path = tmp_path / "秘密录像名.jsonl"
    assert offline_cli.dispatch("--sample-check", [str(path), *extra]) == 2
    captured = capsys.readouterr()
    assert "秘密" not in captured.out + captured.err
    preview.assert_not_called()
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("argument", ("*.jsonl", "data/rl", "https://example.invalid/secret.jsonl",
                                      r"\\server\share\source.jsonl"))
def test_only_explicit_local_jsonl_is_passed_to_preview(argument, monkeypatch, capsys):
    preview = Mock(side_effect=AssertionError("must not discover input"))
    monkeypatch.setattr(live_data, "preview_live_training", preview)
    assert offline_cli.dispatch("--sample-check", [argument]) == 2
    assert json.loads(capsys.readouterr().out)["status"] == "input_error"
    preview.assert_not_called()
