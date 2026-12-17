"""Source dispatch to the same packaged local-only screenshot CLI."""
import json
import sys
from unittest.mock import Mock

from wwguide import __main__ as entry, offline_cli
from wwguide.vision import party_check


def test_party_check_receives_original_arguments_without_app(tmp_path, monkeypatch):
    path = str(tmp_path / "第三格 & 观测!.png")
    second = str(tmp_path / "第二个观察.png")
    report = tmp_path / "体检报告.json"
    command = [path, "--against", second, "--json"]
    called = []

    def fake(argv):
        called.append(argv)
        print(json.dumps({"ready_to_start": False}))
        return 0

    monkeypatch.setattr(party_check, "main", fake)
    monkeypatch.setitem(sys.modules, "wwguide.app", None)
    crash = Mock()
    monkeypatch.setattr(entry, "_report_crash", crash)
    monkeypatch.setattr(sys, "argv", ["wwguide", "--party-check", "--report", str(report), *command])
    assert entry.main() == 0
    assert called == [command] and json.loads(report.read_text(encoding="utf-8"))["ready_to_start"] is False
    crash.assert_not_called()


def test_party_check_help_and_safe_error_stay_in_cli(capsys):
    assert offline_cli.dispatch("--party-check", ["--help"]) == 0
    assert "不采集" in capsys.readouterr().out
    assert offline_cli.dispatch("--party-check", ["https://example.invalid/capture.png", "--json"]) == 2
    data = json.loads(capsys.readouterr().out)
    assert not data["ready_to_start"] and "URL" not in data["error"]
