"""Offline entry routing, protected reports and source/frozen data resolution."""
from pathlib import Path
import json
import sys
from types import SimpleNamespace
from unittest.mock import Mock

from wwguide import __main__ as app_entry, offline_cli
from wwguide.roster import loader


def test_rehearsal_report_does_not_load_app(tmp_path, monkeypatch):
    report = tmp_path / "模拟.json"
    monkeypatch.setattr(sys, "argv", ["wwguide", "--rehearsal", "--report", str(report),
                                     "--max-steps", "1", "--format", "json"])
    monkeypatch.setitem(sys.modules, "wwguide.app", None)
    crash = Mock()
    monkeypatch.setattr(app_entry, "_report_crash", crash)
    assert app_entry.main() == 0
    data = json.loads(report.read_text(encoding="utf-8"))
    assert data["simulated"] and data["status"] == "limit" and len(data["steps"]) == 1
    crash.assert_not_called()


def test_command_errors_are_saved_without_gui(tmp_path, monkeypatch):
    report = tmp_path / "error.txt"
    monkeypatch.setattr(sys, "argv", ["wwguide", "--axis-tool", "--report", str(report),
                                     "compare", "missing.json", "other.json"])
    crash = Mock()
    monkeypatch.setattr(app_entry, "_report_crash", crash)
    assert app_entry.main() == 2
    assert "missing.json" in report.read_text(encoding="utf-8")
    crash.assert_not_called()


def test_existing_report_is_not_overwritten_or_tool_dispatched(tmp_path, monkeypatch):
    report = tmp_path / "已有报告.txt"
    report.write_text("原记录", encoding="utf-8")
    invoke = Mock(return_value=0)
    monkeypatch.setattr(offline_cli, "_axis_main", invoke)
    assert offline_cli.dispatch("--axis-tool", ["--report", str(report), "preflight", "a.json"]) == 1
    assert report.read_text(encoding="utf-8") == "原记录"
    invoke.assert_not_called()


def test_frozen_data_defaults_to_exe_sibling_and_explicit_dir_wins(tmp_path, monkeypatch):
    fake_exe = tmp_path / "Package" / "app.exe"
    sock = SimpleNamespace(frozen=True, executable=str(fake_exe))
    monkeypatch.setattr(loader, "sys", sock)
    assert loader._default_data_dir() == fake_exe.parent / "data"
    monkeypatch.setattr(loader, "DEFAULT_DATA_DIR", loader._default_data_dir())
    other_roster = Path(loader.__file__).resolve().parents[2] / "data" / "roster"
    assert loader.load_roster(other_roster).get("jinhsi") is not None
    assert loader.load_roster().errors
    monkeypatch.setattr(loader, "sys", SimpleNamespace(frozen=False))
    assert loader._default_data_dir() == other_roster.parent


def test_windowed_exe_without_report_does_not_run_command(monkeypatch):
    invoke = Mock(return_value=0)
    monkeypatch.setattr(offline_cli, "_axis_main", invoke)
    monkeypatch.setattr(offline_cli, "sys", SimpleNamespace(stdout=None))
    assert offline_cli.dispatch("--axis-tool", ["preflight", "anything"]) == 2
    invoke.assert_not_called()
