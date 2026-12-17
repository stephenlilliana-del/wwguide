"""Pristine build gates must catch missing lazy code and accidental data leaks."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from tools import release_gate as gate, check_release as check


def test_missing_lazy_modules_and_torch_fail_static_archive_check(monkeypatch, tmp_path):
    present = set(gate.FROZEN_MODULES) - {"wwguide.vision.portrait_refine", "wwguide.rl.demo"}
    code = compile("x = 1", "<fixture>", "exec")
    fake = SimpleNamespace(toc={k: object() for k in present | {"torch.vendor"}},
                           extract=lambda name: code if name != "wwguide.rl.video_smoke" else b"invalid")
    monkeypatch.setattr(gate, "_opened_pyz", lambda _path: fake)
    issues = gate.check_frozen_modules(tmp_path / "app.exe")
    assert any("portrait_refine" in item for item in issues)
    assert any("wwguide.rl.demo" in item for item in issues)
    assert any("video_smoke" in item and "代码" in item for item in issues)
    assert any("torch" in item for item in issues)


def test_frozen_version_is_read_from_real_archive_without_running_code(tmp_path):
    writers = pytest.importorskip("PyInstaller.archive.writers")
    pyz = tmp_path / "PYZ.pyz"
    archive = tmp_path / "fixture.exe"
    sources = {"wwguide": "__init__.py", **{name: "module.py" for name in gate.FROZEN_MODULES}}
    code = {name: compile("raise RuntimeError('must not execute')", filename, "exec")
            for name, filename in sources.items()}
    code["wwguide"] = compile("__version__ = '9.8.7'\nraise RuntimeError('must not execute')", "__init__.py", "exec")
    entries = [(name, filename, "PYMODULE") for name, filename in sources.items()]
    writers.ZlibArchiveWriter(str(pyz), entries, code_dict=code)
    writers.CArchiveWriter(str(archive), [(pyz.name, str(pyz), False, "z")], "python.dll")
    assert gate.check_frozen_modules(archive, expected_version="9.8.7") == []
    assert any("9.8.7" in issue for issue in gate.check_frozen_modules(archive, expected_version="9.8.6"))


def test_interface_art_requires_both_known_path_and_content(tmp_path):
    art = tmp_path / "_internal" / "art"
    art.mkdir(parents=True)
    docs = tmp_path / "docs"
    docs.mkdir()
    for doc in gate.RELEASE_DOCS:
        (docs / doc).touch()
    for name in gate.UI_ART:
        (art / name).write_bytes((Path(__file__).parents[1] / "assets" / name).read_bytes())
    assert not gate.check_public_files(gate.scan_package(tmp_path), "app.exe")
    (art / "other.png").write_bytes((art / "tide.png").read_bytes())
    (art / "tide.png").write_bytes(b"other image")
    assert len(gate.check_public_files(gate.scan_package(tmp_path), "app.exe")) == 2


def test_private_payload_detected_even_outside_data_dir(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    for name in gate.RELEASE_DOCS:
        (docs / name).touch()
    resource = tmp_path / "_internal"
    resource.mkdir()
    for name in ("hidden.MP4", "example.PNG", "raw.jsonl", "checkpoint.npz"):
        (resource / name).touch()
    (docs / "private-notes.txt").touch()
    (tmp_path / "private-material").mkdir()
    assert len(gate.check_public_files(gate.scan_package(tmp_path), "app.exe")) == 6


def test_preflight_notices_missing_source_for_required_lazy_module(tmp_path):
    omitted = "wwguide.rl.video_manifest"
    for name in gate.FROZEN_MODULES:
        if name == omitted:
            continue
        target = tmp_path.joinpath(*name.split(".")).with_suffix(".py")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.touch()
    assert gate.check_source_files(tmp_path) == [f"构建源码缺少 {omitted}。"]


def test_portable_environment_drops_user_interpreter_and_tcl_paths():
    result = gate.clean_windows_env({
        "SystemRoot": r"C:\Windows", "Path": r"C:\custom-python",
        "PYTHONHOME": "private", "pythonpath": "private", "TCL_LIBRARY": "private",
        "_PYI_APPLICATION_HOME_DIR": "prior", "TEMP": "kept", "UserProfile": "kept",
    })
    assert "custom-python" not in result["PATH"] and "System32" in result["PATH"]
    assert not set(result) & {"PYTHONHOME", "PYTHONPATH", "TCL_LIBRARY", "_PYI_APPLICATION_HOME_DIR"}
    assert result["TEMP"] == "kept" and result["USERPROFILE"] == "kept"


def test_report_saves_version_hash_command_scope_and_refuses_overwrite(tmp_path):
    path = tmp_path / "release.json"
    args = dict(mode="runtime", info={"app_version": "0.3.7", "exe_sha256": "1" * 64},
                issues=[], audit=[{"command": ["Offline-Rehearsal.cmd", "--max-steps", "2"],
                                   "actual_exit": 0, "ok": True}])
    check.write_report(path, **args)
    value = json.loads(path.read_text(encoding="utf-8"))
    assert value["build"]["app_version"] == "0.3.7"
    assert value["build"]["exe_sha256"] == "1" * 64
    assert value["checks"][0]["actual_exit"] == 0
    assert "不等于实机验证" in value["scope"]
    assert str(tmp_path) not in path.read_text(encoding="utf-8")
    try:
        check.write_report(path, **args)
    except FileExistsError:
        pass
    else:
        raise AssertionError("must not overwrite a release report")
