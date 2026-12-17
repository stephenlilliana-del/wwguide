"""The default distributable must be clean; the batch CLI must preserve status."""
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from tools import build_app as builder


@pytest.mark.parametrize(("argv", "private"), [
    ([], False),
    (["--without-local-assets"], False),
    (["--include-local-assets"], True),
])
def test_cli_assets_policy(tmp_path, monkeypatch, argv, private):
    build = Mock(return_value=17)
    monkeypatch.setattr(builder, "build", build)
    assert builder.main(["--output-dir", str(tmp_path), *argv]) == 17
    build.assert_called_once_with(tmp_path, include_local_assets=private, verify=False)


def test_conflicting_asset_options_rejected(monkeypatch):
    build = Mock()
    monkeypatch.setattr(builder, "build", build)
    with pytest.raises(SystemExit) as exc:
        builder.main(["--include-local-assets", "--without-local-assets"])
    assert exc.value.code != 0
    build.assert_not_called()


def test_default_python_build_omits_private_material(tmp_path, monkeypatch):
    src, out = tmp_path / "source", tmp_path / "out"
    for name in ("roster", "templates", "user", "rl"):
        (src / "data" / name).mkdir(parents=True)
    for file in ("roster/hero.json", "templates/screen.png", "user/sample-axis.txt",
                 "user/my-axis.json", "rl/training.jsonl"):
        (src / "data" / file).write_text("fixture", encoding="utf-8")
    icon = src / "app.ico"
    icon.write_bytes(b"test")
    monkeypatch.setattr(builder, "ROOT", src)
    monkeypatch.setattr(builder, "ICON", icon)
    monkeypatch.setitem(sys.modules, "PyInstaller", SimpleNamespace())
    monkeypatch.setattr(builder, "git_source", lambda *_args, **_kwargs: (None, "unavailable"))

    def stage(cmd, **kw):
        payload = Path(cmd[cmd.index("--distpath") + 1]) / builder.APP_NAME
        payload.mkdir(parents=True)
        (payload / (builder.APP_NAME + ".exe")).write_bytes(b"fake exe")
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(builder.subprocess, "run", stage)
    assert builder.build(out) == 0
    data = out / builder.APP_NAME / "data"
    assert {p.relative_to(data).as_posix() for p in data.rglob("*") if p.is_file()} == {"roster/hero.json"}
    manifest = json.loads((data.parent / "BUILD_INFO.json").read_text(encoding="utf-8"))
    assert manifest["source_status"] == "unavailable" and manifest["source_commit"] is None
    assert not (data.parent / "RELEASE_CHECK.json").exists()


def test_tk_gallery_filter_requires_exact_destination_and_content(tmp_path, monkeypatch):
    gallery = tmp_path / "stock.gif"
    gallery.write_bytes(b"verified GIF fixture")
    disguised = tmp_path / "private.gif"
    disguised.write_bytes(b"different GIF fixture")
    monkeypatch.setattr(builder, "TK_GALLERY_SHA256", {"logo64.gif": builder.sha256(gallery)})
    removed = (r"_tk_data\images\logo64.gif", str(gallery), "DATA")
    retained = [
        ("_tk_data/images/logo64.gif", str(disguised), "DATA"),
        ("_tk_data/images/other.gif", str(gallery), "DATA"),
        ("_tk_data/images/subdir/logo64.gif", str(gallery), "DATA"),
        ("other/images/logo64.gif", str(gallery), "DATA"),
        ("_tk_data/images/logo64.gif", str(gallery), "BINARY"),
        ("_tk_data/tk.tcl", "tk.tcl", "DATA"),
    ]
    assert builder.omit_tk_gallery_images([removed, *retained]) == retained


@pytest.mark.skipif(sys.platform != "win32", reason="Windows launcher")
@pytest.mark.parametrize(("argument", "code"), [("--version", 0), ("--invalid-test-argument", 2)])
def test_batch_entrypoint_preserves_status_from_another_directory(tmp_path, argument, code):
    launcher = builder.ROOT / "run.bat"
    # stdin remains open so that a mistaken interactive PAUSE is detectable on a console.
    with subprocess.Popen(["cmd.exe", "/d", "/c", "call", str(launcher), argument],
                          stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, cwd=tmp_path) as child:
        try:
            assert child.wait(timeout=20) == code
        finally:
            if child.poll() is None:
                child.kill()



@pytest.mark.parametrize("source_changes", [False, True])
def test_failed_prepublication_verification_does_not_promote(tmp_path, monkeypatch, source_changes):
    monkeypatch.setattr(builder, "check_source_files", lambda _root: [])
    monkeypatch.setattr(builder, "verify_build_environment",
                        lambda _root: {"packaging": "26.4", "pyinstaller": "6.22.3"})
    src, out = tmp_path / "source", tmp_path / "out"
    for name in ("roster", "templates", "user"):
        (src / "data" / name).mkdir(parents=True)
    icon = src / "app.ico"
    icon.write_bytes(b"test")
    monkeypatch.setattr(builder, "ROOT", src)
    monkeypatch.setattr(builder, "ICON", icon)
    monkeypatch.setitem(sys.modules, "PyInstaller", SimpleNamespace())
    def source_revision(_root, *, staging=None):
        return ("2" if source_changes and staging else "1") * 40, "clean"

    monkeypatch.setattr(builder, "git_source", source_revision)
    calls = []

    def invoke(cmd, **kw):
        calls.append(cmd)
        assert cmd[:4] == [sys.executable, "-E", "-s", "-m"]
        if cmd[4] == "PyInstaller":
            payload = Path(cmd[cmd.index("--distpath") + 1]) / builder.APP_NAME
            payload.mkdir(parents=True)
            (payload / (builder.APP_NAME + ".exe")).write_bytes(b"fake exe")
            return SimpleNamespace(returncode=0)
        assert cmd[4] == "tools.check_release"
        info = json.loads((Path(cmd[-1]) / "BUILD_INFO.json").read_text(encoding="utf-8"))
        assert info["dependency_versions"] == {"packaging": "26.4"}
        return SimpleNamespace(returncode=19)

    monkeypatch.setattr(builder.subprocess, "run", invoke)
    assert builder.build(out, verify=True) == (1 if source_changes else 19)
    assert len(calls) == (1 if source_changes else 2)
    assert not list(out.iterdir())


def test_personal_package_cannot_claim_clean_verification(tmp_path, monkeypatch):
    invoke = Mock()
    monkeypatch.setattr(builder.subprocess, "run", invoke)
    assert builder.build(tmp_path, include_local_assets=True, verify=True) == 1
    invoke.assert_not_called()


def test_git_provenance_requires_checkout_root_and_ignores_own_stage(tmp_path):
    def git(*args):
        return subprocess.check_output(["git", "-C", str(tmp_path), *args], stderr=subprocess.DEVNULL)

    if builder.shutil.which("git") is None:
        pytest.skip("Git is required for the checkout fixture")
    git("init", "--quiet")
    (tmp_path / "source.txt").write_text("source", encoding="utf-8")
    git("add", "source.txt")
    git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "fixture")
    commit = git("rev-parse", "HEAD").decode("ascii").strip()
    stage = tmp_path / "out" / ".wwguide-stage"
    stage.mkdir(parents=True)
    (stage / "build.exe").write_bytes(b"fixture")
    assert builder.git_source(stage) == (None, "unavailable")
    assert builder.git_source(tmp_path) == (commit, "dirty")
    assert builder.git_source(tmp_path, staging=stage) == (commit, "clean")
    local_roster = tmp_path / "data/roster/personal.json"
    local_roster.parent.mkdir(parents=True)
    (tmp_path / ".git/info/exclude").write_text("personal.json\n", encoding="utf-8")
    local_roster.write_text("{}", encoding="utf-8")
    assert git("status", "--short", "--", "data") == b""
    assert builder.git_source(tmp_path, staging=stage) == (commit, "dirty")
    local_roster.unlink()
    (tmp_path / "source.txt").write_text("local edits", encoding="utf-8")
    assert builder.git_source(tmp_path, staging=stage) == (commit, "dirty")


@pytest.mark.parametrize("status", ["dirty", "unavailable"])
def test_verify_blocks_unverified_source_before_build(tmp_path, monkeypatch, capsys, status):
    monkeypatch.setattr(builder, "check_source_files", lambda _: [])
    monkeypatch.setattr(builder, "git_source", lambda _: (None, status))
    monkeypatch.setitem(sys.modules, "PyInstaller", SimpleNamespace())
    invoke = Mock()
    monkeypatch.setattr(builder.subprocess, "run", invoke)
    assert builder.build(tmp_path, verify=True) == 1
    assert status in capsys.readouterr().out
    assert not list(tmp_path.iterdir())
    invoke.assert_not_called()


@pytest.mark.parametrize(("change", "problem"), [
    (None, None),
    ("python", "CPython 3.11.18"),
    ("architecture", "Windows x64"),
    ("venv", "虚拟环境"),
    ("version", "pefile：需要"),
    ("missing", "pefile：需要"),
    ("extra", "pytest"),
])
def test_verified_build_requires_locked_windows_environment(monkeypatch, change, problem):
    monkeypatch.setattr(builder, "sys", SimpleNamespace(
        platform="win32", maxsize=2**63 - 1, base_prefix="system",
        prefix="system" if change == "venv" else "build"))
    monkeypatch.setattr(builder.platform, "machine", lambda: "ARM64" if change == "architecture" else "AMD64")
    monkeypatch.setattr(builder.platform, "python_implementation", lambda: "CPython")
    monkeypatch.setattr(builder.platform, "python_version", lambda: "3.11.17" if change == "python" else "3.11.18")
    versions = {}
    for line in (builder.ROOT / builder.BUILD_REQUIREMENTS).read_text(encoding="utf-8").splitlines():
        if line and not line.startswith("#"):
            name, version = line.split()[0].split("==")
            versions[name] = version
    assert {"altgraph", "packaging", "pefile", "pywin32-ctypes", "setuptools"} <= versions.keys()
    if change == "missing":
        del versions["pefile"]
    elif change == "version":
        versions["pefile"] = "1.2.3"
    elif change == "extra":
        versions["pytest"] = "9.2.0"
    installed = [SimpleNamespace(metadata={"Name": name.replace("-", "_")}, version=version)
                 for name, version in versions.items()]
    monkeypatch.setattr(builder.importlib.metadata, "distributions", lambda: installed)
    if problem is None:
        assert builder.verify_build_environment(builder.ROOT) == versions
    else:
        with pytest.raises(ValueError, match=problem):
            builder.verify_build_environment(builder.ROOT)
