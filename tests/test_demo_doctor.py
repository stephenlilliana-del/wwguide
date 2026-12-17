"""The demo doctor verifies possibilities, never obtains physical input."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from wwguide import demo_doctor as doctor, first_run
from wwguide.rl import demo
from wwguide.ui import demo_status


def test_backend_symbol_bound_not_called_and_no_recorder_created(monkeypatch):
    sampler = Mock(side_effect=AssertionError("do not read keys"))
    library = Mock(return_value=SimpleNamespace(GetAsyncKeyState=sampler))
    monkeypatch.setattr(doctor, "ctypes", SimpleNamespace(WinDLL=library))
    holder = Mock(side_effect=AssertionError("do not instantiate key state"))
    recorder = Mock(side_effect=AssertionError("do not instantiate recorder"))
    monkeypatch.setattr(demo, "WindowsKeyState", holder)
    monkeypatch.setattr(demo, "HumanInputRecorder", recorder)
    doctor._probe_backend()
    library.assert_called_once_with("user32", use_last_error=True)
    sampler.assert_not_called()
    holder.assert_not_called()
    recorder.assert_not_called()


def test_default_session_dir_uses_existing_parent_does_not_reserve(tmp_path, monkeypatch):
    monkeypatch.setattr(doctor, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(doctor, "_probe_backend", Mock())
    reserve = Mock(side_effect=AssertionError("do not reserve any output"))
    monkeypatch.setattr(demo_status, "reserve_demo_file", reserve)
    data = tmp_path / "data"
    data.mkdir()
    unrelated = data / "private-synthetic-record.jsonl"
    unrelated.write_bytes(b"synthetic")
    lines, blocked = doctor.inspect_demo(tmp_path, frozen=False)
    report = "\n".join(lines)
    assert not blocked and "human-demo-sessions" in report
    assert "未创建目标目录" in report and "实际动作验证" in report
    assert list(data.iterdir()) == [unrelated] and unrelated.read_bytes() == b"synthetic"
    reserve.assert_not_called()


def test_write_blocker_does_not_touch_recordings(tmp_path, monkeypatch):
    monkeypatch.setattr(doctor, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(doctor, "_probe_backend", Mock())
    probe = Mock(side_effect=PermissionError("simulated permissions"))
    monkeypatch.setattr(doctor, "_probe_write", probe)
    target = tmp_path / "a" / "b"
    lines, blocked = doctor.inspect_demo(tmp_path, frozen=True, output=target)
    assert blocked and any("自己可写" in line for line in lines)
    assert not target.exists()
    probe.assert_called_once_with(tmp_path)


def test_demo_report_is_independent_of_ui_and_existing_recording(tmp_path, monkeypatch):
    other = Mock(side_effect=AssertionError("must not run first-start UI checks"))
    monkeypatch.setattr(first_run, "inspect", other)
    check = Mock(return_value=(["仅真人示范预检"], False))
    monkeypatch.setattr(doctor, "inspect_demo", check)
    target, report = tmp_path / "new output", tmp_path / "check.txt"
    assert first_run.main(["--check-gui", "--demo", "--demo-output", str(target),
                           "--report", str(report)]) == 0
    assert report.read_text(encoding="utf-8").strip() == "仅真人示范预检"
    other.assert_not_called()
    check.assert_called_once()
    assert check.call_args.kwargs["output"] == target


def test_network_path_rejected_before_probe(tmp_path, monkeypatch):
    probe = Mock(side_effect=AssertionError("must not probe network destinations"))
    monkeypatch.setattr(doctor, "_probe_write", probe)
    _, blocked = doctor._check_destination(tmp_path, Path(r"\\server\share\recordings"))
    assert blocked
    probe.assert_not_called()
