"""Offline startup diagnostics and distributable verification."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from tools import build_app as builder, check_release as check, release_gate as gate


VERSION = "9.8.7"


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
    assert check.main(["--package", str(tmp_path), "--static-only"]) == 1
    assert check.main(["--package", str(tmp_path), "--static-only", "--allow-legacy"]) == 0


def test_private_files_and_corrupt_executable_fail_checks(tmp_path):
    exe = make_package(tmp_path)
    exe.write_bytes(b"wrong build")
    (tmp_path / "data/templates/local.png").write_bytes(b"private template")
    (tmp_path / "data/user/my-axis.json").write_text("{}", encoding="utf-8")
    issues = check.check_package(tmp_path, allow_legacy=True)
    assert any("SHA-256" in issue for issue in issues)
    assert any("local.png" in issue for issue in issues)
    assert any("my-axis.json" in issue for issue in issues)


def test_malformed_build_manifest_fails_clearly(tmp_path):
    make_package(tmp_path)
    (tmp_path / "BUILD_INFO.json").write_text("[]", encoding="utf-8")
    assert any("BUILD_INFO.json" in issue for issue in check.check_package(tmp_path))


@pytest.fixture
def current_candidate(tmp_path, monkeypatch):
    tmp_path = tmp_path / "candidate"
    for name in ("_internal", "data/user", "data/roster", "data/templates", "docs", "assets"):
        (tmp_path / name).mkdir(parents=True)
    for name in (*gate.LAUNCHERS, *gate.ROOT_DOCS, f"{check.APP_NAME}.exe", "_internal/python311.dll",
                 "_internal/extra.dll", "assets/wwguide.ico", "data/roster/hero.json",
                 "data/roster/SCHEMA.md", "data/templates/README.md", *(f"docs/{doc}" for doc in gate.RELEASE_DOCS)):
        (tmp_path / name).write_bytes(b"clean fixture")
    monkeypatch.setattr(builder, "_app_version", lambda: VERSION)
    monkeypatch.setattr(builder.platform, "python_version", lambda: "3.11.1")
    monkeypatch.setattr(builder.platform, "machine", lambda: "AMD64")
    monkeypatch.setattr(builder, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(builder.importlib.metadata, "version", lambda _: "1.2.3")
    monkeypatch.setattr(gate, "_opened_pyz", lambda _: SimpleNamespace(
        toc=gate.FROZEN_MODULES,
        extract=lambda name: compile(f"__version__ = {VERSION!r}" if name == "wwguide" else "pass",
                                     "<fixture>", "exec")))
    (tmp_path / gate.RELEASE_REPORT).write_text("previous report", encoding="utf-8")
    builder.write_build_info(tmp_path, include_local_assets=False, pyinstaller_version="6.1.0",
                             source_commit="1" * 40, source_status="clean")
    return tmp_path


def change_info(package, **updates):
    manifest = package / gate.BUILD_INFO
    info = json.loads(manifest.read_text(encoding="utf-8"))
    info.update(updates)
    manifest.write_text(json.dumps(info), encoding="utf-8")


def test_current_candidate_records_exact_payload_and_report_binding(current_candidate, tmp_path):
    manifest = current_candidate / gate.BUILD_INFO
    info = json.loads(manifest.read_text(encoding="utf-8"))
    actual = {path.relative_to(current_candidate).as_posix(): check.sha256(path)
              for path in current_candidate.rglob("*") if path.is_file() and path.name not in gate.INVENTORY_EXCLUSIONS}
    assert info["files"] == actual
    assert info["dependency_versions"] == dict.fromkeys(gate.DEPENDENCIES, "1.2.3")
    assert info["app_version"] == VERSION and info["source_commit"] == "1" * 40
    assert str(tmp_path) not in manifest.read_text(encoding="utf-8")
    (current_candidate / gate.RELEASE_REPORT).unlink()
    report = current_candidate / gate.RELEASE_REPORT
    assert check.main(["--package", str(current_candidate), "--static-only", "--report", str(report)]) == 0
    written = json.loads(report.read_text(encoding="utf-8"))
    assert written["build_info_sha256"] == check.sha256(manifest)
    assert written["build"]["source_commit"] == "1" * 40
    assert check.check_package(current_candidate) == []


@pytest.mark.parametrize(("relative", "change", "problem"), [
    ("README.md", "replace", "SHA-256 不一致"),
    ("_internal/extra.dll", "remove", "分发文件缺失"),
    ("data/roster/hero.json", "replace", "SHA-256 不一致"),
    ("Sample-Check.cmd", "remove", "缺少必需文件"),
    ("_internal/unlisted.dll", "replace", "未列入清单"),
])
def test_changes_to_payload_block_verification(current_candidate, relative, change, problem):
    target = current_candidate / relative
    if change == "remove":
        target.unlink()
    else:
        target.write_bytes(b"changed bytes")
    assert any(problem in issue and relative in issue for issue in check.check_package(current_candidate))


@pytest.mark.parametrize("name", ["logo64.gif", "another.gif", "other.PNG"])
def test_private_images_in_tk_gallery_are_rejected_even_if_listed(current_candidate, name):
    relative = f"_internal/_tk_data/images/{name}"
    path = current_candidate / relative
    path.parent.mkdir(parents=True)
    path.write_bytes(b"private image fixture")
    files = gate.read_build_info((current_candidate / gate.BUILD_INFO).read_bytes())["files"]
    change_info(current_candidate, files={**files, relative: gate.sha256(path)})
    assert any("不应分发" in issue and relative in issue for issue in check.check_package(current_candidate))


@pytest.mark.parametrize("field", gate.CAPABILITIES)
def test_missing_capability_cannot_downgrade_verification(current_candidate, field):
    manifest = current_candidate / gate.BUILD_INFO
    info = json.loads(manifest.read_text(encoding="utf-8"))
    del info[field]
    manifest.write_text(json.dumps(info), encoding="utf-8")
    assert any(field in issue and "必需能力" in issue
               for issue in check.check_package(current_candidate, allow_legacy=True))


def test_manifest_version_must_match_frozen_application(current_candidate):
    change_info(current_candidate, app_version="9.8.6")
    assert any(f"应用版本 {VERSION}" in issue and "9.8.6" in issue
               for issue in check.check_package(current_candidate))


def test_current_candidate_without_git_provenance_cannot_pass(current_candidate):
    change_info(current_candidate, source_status="unavailable", source_commit=None)
    assert any("构建来源未经验证" in issue for issue in check.check_package(current_candidate))


def test_build_info_rejects_duplicate_fields(current_candidate):
    manifest = current_candidate / gate.BUILD_INFO
    manifest.write_text(manifest.read_text(encoding="utf-8").replace("{", '{"schema":1,', 1), encoding="utf-8")
    assert any("重复 JSON 字段" in issue for issue in check.check_package(current_candidate, allow_legacy=True))


@pytest.mark.parametrize(("version_line", "gui_ok", "passed"), [
    (f"版本 {VERSION} · 独立 EXE · Python 3.11.1", True, True),
    (f"版本 {VERSION} · 独立 EXE · Python 3.11.1", False, False),
    ("版本 9.8.6 · 独立 EXE · Python 3.11.1", True, False),
    (f"版本 {VERSION} · 独立 EXE · Python 3.11.0", True, False),
    (None, True, False),
])
def test_runtime_startup_uses_report_with_no_exe_stdout(current_candidate, monkeypatch, version_line, gui_ok, passed):
    info = gate.read_build_info((current_candidate / gate.BUILD_INFO).read_bytes())
    calls = []
    audit = []

    def probe(command, cwd, *, timeout=30, capture=False):
        calls.append(command)
        assert not capture
        if "--doctor" in command and version_line is not None:
            detail = "Tcl/Tk 窗口运行库" if gui_ok else "Tcl 运行库（不创建窗口）"
            Path(command[-1]).write_text(f"首次使用检查\n{version_line}\n[正常] {detail} 8.6.15。\n",
                                         encoding="utf-8")
        return SimpleNamespace(returncode=0, stdout=None)

    monkeypatch.setattr(check, "_probe", probe)
    issues = check._smoke_startup(current_candidate, current_candidate.parent, info, audit=audit)
    assert (not issues) == passed
    assert calls[0][-1] == "--check-files" and calls[1][1:4] == ["--doctor", "--check-gui", "--report"]
    assert audit[-1]["actual_exit"] == 0 and audit[-1]["ok"] == passed


def test_candidate_is_rechecked_after_runtime(current_candidate, monkeypatch):
    def successful_smoke(package, *, info, audit):
        assert info["schema"] == gate.BUILD_SCHEMA
        (package / "README.md").write_text("changed during smoke", encoding="utf-8")
        return []

    report = current_candidate.parent / "report.json"
    monkeypatch.setattr(check, "smoke_package", successful_smoke)
    assert check.main(["--package", str(current_candidate), "--report", str(report)]) == 1
    result = json.loads(report.read_text(encoding="utf-8"))
    assert not result["ok"] and not result["checks"][-1]["ok"]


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
    assert check.smoke_package(package, info={"schema": 1}) == []
    external = received[0][1]
    assert external != package and external.name.startswith("wwguide-package-runtime-")
    assert not external.exists()
    assert received == [([str(exe), *case], external) for _, case, _ in check.SMOKE_CASES]

