"""Offline startup diagnostics and distributable verification."""
import json

import pytest
from types import SimpleNamespace

from tools import check_release as check


def make_package(path):
    for directory in ("_internal", "data/user", "data/roster", "data/templates"):
        (path / directory).mkdir(parents=True)
    exe = path / f"{check.APP_NAME}.exe"
    exe.write_bytes(b"fresh build")
    (path / "data/roster/hero.json").write_text("{}", encoding="utf-8")
    (path / "BUILD_INFO.json").write_text(json.dumps({
        "schema": 1, "local_assets": False, "exe_sha256": check.sha256(exe),
    }), encoding="utf-8")
    return exe


def test_clean_package_static_checks(tmp_path, monkeypatch):
    make_package(tmp_path)
    monkeypatch.setattr(check, "smoke_package", lambda p: pytest.fail("unexpected EXE call"))
    assert check.main(["--package", str(tmp_path), "--static-only"]) == 0


def test_private_files_and_corrupt_executable_fail_checks(tmp_path):
    exe = make_package(tmp_path)
    exe.write_bytes(b"wrong build")
    (tmp_path / "data/templates/local.png").write_bytes(b"private template")
    (tmp_path / "data/user/my-axis.json").write_text("{}", encoding="utf-8")
    issues = check.check_package(tmp_path)
    assert any("SHA-256" in issue for issue in issues)
    assert any("local.png" in issue for issue in issues)
    assert any("my-axis.json" in issue for issue in issues)


def test_malformed_build_manifest_fails_clearly(tmp_path):
    make_package(tmp_path)
    (tmp_path / "BUILD_INFO.json").write_text("[]", encoding="utf-8")
    assert any("BUILD_INFO.json" in issue for issue in check.check_package(tmp_path))


def test_package_smoke_runs_only_safe_cases_from_unrelated_directory(tmp_path, monkeypatch):
    package = tmp_path / "build"
    exe = make_package(package)
    monkeypatch.setattr(check, "sys", SimpleNamespace(platform="win32"))
    received = []

    def fake_run(command, **kwargs):
        received.append((command, kwargs["cwd"]))
        assert "System32" in kwargs["env"]["PATH"]
        assert "PYTHONPATH" not in kwargs["env"]
        return SimpleNamespace(returncode=2 if "invalid" in command[1] else 0)

    monkeypatch.setattr(check.subprocess, "run", fake_run)
    assert check.smoke_package(package) == []
    external = received[0][1]
    assert external != package and external.name.startswith("wwguide-package-runtime-")
    assert not external.exists()
    assert received == [([str(exe), *case], external) for _, case, _ in check.SMOKE_CASES]

