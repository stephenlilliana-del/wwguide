"""No-video readiness diagnostics should describe scope without touching media."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from wwguide import first_run, video_doctor as doctor


def fake_modules(monkeypatch, *, cv2_missing=False):
    missing = ImportError("synthetic missing OpenCV")
    names = []
    capture = Mock(side_effect=AssertionError("never open a video"))
    fake = {name: SimpleNamespace(**{method: Mock() for method in names_for_module})
            for _, name, names_for_module in doctor.VISUAL_STAGES}
    fake.update(numpy=SimpleNamespace(__version__="test-np"),
                cv2=SimpleNamespace(__version__="test-cv", VideoCapture=capture))

    def resolve(name):
        names.append(name)
        if name == "cv2" and cv2_missing:
            raise missing
        return fake[name]

    monkeypatch.setattr(doctor, "importlib", SimpleNamespace(import_module=resolve))
    return capture, names


def test_frozen_checks_optional_torch_and_requires_no_manifest(tmp_path, monkeypatch):
    capture, names = fake_modules(monkeypatch)
    torch = Mock(side_effect=AssertionError("do not probe Torch in a frozen package"))
    monkeypatch.setattr(doctor, "_probe_torch", torch)
    output = tmp_path / "新训练结果" / "日期"
    lines, failed = doctor.inspect_video(tmp_path, frozen=True, output=output)
    report = "\n".join(lines)
    assert not failed
    assert "便携 EXE" in report and "不包含 Torch/PPO" in report
    assert "视觉编码器训练/评估入口可导入" in report
    assert "纯环境检查不需要任何素材" in report and "编解码器与可读性未验证" in report
    assert not output.exists() and not list(tmp_path.iterdir())
    assert "mss" not in names and "torch" not in names
    capture.assert_not_called()
    torch.assert_not_called()


def test_source_missing_opencv_has_exact_fix_and_skips_visual_imports(tmp_path, monkeypatch):
    capture, names = fake_modules(monkeypatch, cv2_missing=True)
    monkeypatch.setattr(doctor, "_probe_torch", lambda: False)
    lines, failed = doctor.inspect_video(tmp_path, frozen=False)
    report = "\n".join(lines)
    assert failed
    assert "python -m pip install -r requirements.txt" in report
    assert "纯视觉训练不需要 Torch" in report
    assert names == ["numpy", "cv2"]
    capture.assert_not_called()


def test_no_write_access_only_blocks_video_output(tmp_path, monkeypatch):
    fake_modules(monkeypatch)
    write = Mock(side_effect=PermissionError("fixture"))
    monkeypatch.setattr(doctor, "_check_write", write)
    lines, failed = doctor.inspect_video(tmp_path, frozen=True, output=tmp_path)
    assert failed and any("不能在输出位置写入" in line for line in lines)
    assert any("仅影响上述视频" in line for line in lines)
    write.assert_called_once_with(tmp_path)


def test_video_mode_does_not_use_general_doctor(tmp_path, monkeypatch):
    general = Mock(side_effect=AssertionError("do not run app/GUI readiness checks"))
    monkeypatch.setattr(first_run, "inspect", general)
    check = Mock(return_value=(["video environment only"], False))
    monkeypatch.setattr(doctor, "inspect_video", check)
    output, report = tmp_path / "out", tmp_path / "report.txt"
    assert first_run.main(["--check-gui", "--video", "--video-output", str(output),
                           "--report", str(report)]) == 0
    assert report.read_text(encoding="utf-8").strip() == "video environment only"
    assert check.call_args.kwargs["output"] == output
    general.assert_not_called()
