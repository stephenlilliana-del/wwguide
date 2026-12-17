"""First-run diagnostics without opening the application or capturing a screen."""
from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from wwguide import first_run


def sample_data(root):
    for name in ("_internal", "data/roster", "data/templates", "data/user"):
        (root / name).mkdir(parents=True)
    source = Path(__file__).resolve().parents[1] / "data/roster/jinhsi.json"
    shutil.copy2(source, root / "data/roster/jinhsi.json")


def test_clean_package_expected_empty_templates_and_no_leftover_probe(tmp_path, monkeypatch):
    sample_data(tmp_path)
    monkeypatch.setattr(first_run, "_check_gui", lambda **kwargs: "9.0")
    monkeypatch.setattr(first_run, "importlib", SimpleNamespace(import_module=lambda _: object()))
    lines, failed = first_run.inspect(tmp_path, frozen=True)
    report = "\n".join(lines)
    assert not failed
    assert "手动选阵容" in report and "可写" in report
    assert "1 个角色" in report
    assert not list(tmp_path.rglob(".wwguide-doctor-*"))
    assert not list((tmp_path / "data/templates").iterdir())


def test_partial_portable_install_names_real_problems(tmp_path, monkeypatch):
    monkeypatch.setattr(first_run, "_check_gui", lambda **kwargs: "9.0")
    monkeypatch.setattr(first_run, "importlib", SimpleNamespace(import_module=lambda _: object()))
    lines, failed = first_run.inspect(tmp_path, frozen=True)
    assert failed
    assert any("_internal" in line for line in lines)
    assert any("data/roster" in line for line in lines)
    assert any("data/user" in line for line in lines)


def test_gui_error_is_reported_without_hiding_manual_choice(tmp_path, monkeypatch):
    sample_data(tmp_path)
    gui = Mock(side_effect=RuntimeError("missing Tcl data"))
    monkeypatch.setattr(first_run, "_check_gui", gui)
    monkeypatch.setattr(first_run, "importlib", SimpleNamespace(import_module=lambda _: object()))
    lines, failed = first_run.inspect(tmp_path, frozen=True, check_window=True)
    assert failed
    gui.assert_called_once_with(check_window=True)
    assert any("missing Tcl data" in line for line in lines)
    assert any("手动选阵容" in line for line in lines)


def test_report_does_not_overwrite_existing_file(tmp_path, monkeypatch):
    path = tmp_path / "report.txt"
    path.write_text("已有内容", encoding="utf-8")
    monkeypatch.setattr(first_run, "inspect", lambda *_a, **_k: (["新报告"], False))
    assert first_run.main(["--report", str(path)]) == 1
    assert path.read_text(encoding="utf-8") == "已有内容"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows launcher")
def test_source_batch_doctor_writes_report_from_unrelated_directory(tmp_path):
    launcher = Path(__file__).resolve().parents[1] / "run.bat"
    report = tmp_path / "本机自检.txt"
    result = subprocess.run(["cmd.exe", "/d", "/c", "call", str(launcher),
                             "--doctor", "--report", str(report)], cwd=tmp_path, timeout=20)
    assert result.returncode == 0
    assert "没有启动游戏" in report.read_text(encoding="utf-8")



@pytest.mark.skipif(sys.platform != "win32", reason="Windows launcher")
def test_packaged_launcher_preflight_complete_and_partial(tmp_path):
    from tools.build_app import APP_NAME, write_start_check

    folder = tmp_path / "中文 文件夹"
    folder.mkdir()
    exe = folder / f"{APP_NAME}.exe"
    exe.touch()
    internal = folder / "_internal"
    internal.mkdir()
    dll = internal / f"python{sys.version_info.major}{sys.version_info.minor}.dll"
    dll.touch()
    write_start_check(folder)
    command = ["cmd.exe", "/d", "/c", "call", str(folder / "Start-Check.cmd"), "--check-files"]
    assert subprocess.run(command, cwd=tmp_path, timeout=10).returncode == 0
    dll.unlink()
    assert subprocess.run(command, cwd=tmp_path, timeout=10).returncode == 1
