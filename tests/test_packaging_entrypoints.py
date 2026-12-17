"""The default distributable must be clean; the batch CLI must preserve status."""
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

    def stage(cmd, **kw):
        payload = Path(cmd[cmd.index("--distpath") + 1]) / builder.APP_NAME
        payload.mkdir(parents=True)
        (payload / (builder.APP_NAME + ".exe")).write_bytes(b"fake exe")
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(builder.subprocess, "run", stage)
    assert builder.build(out) == 0
    data = out / builder.APP_NAME / "data"
    assert {p.relative_to(data).as_posix() for p in data.rglob("*") if p.is_file()} == {"roster/hero.json"}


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



def test_failed_prepublication_verification_does_not_promote(tmp_path, monkeypatch):
    monkeypatch.setattr(builder, "check_source_files", lambda _root: [])
    src, out = tmp_path / "source", tmp_path / "out"
    for name in ("roster", "templates", "user"):
        (src / "data" / name).mkdir(parents=True)
    icon = src / "app.ico"
    icon.write_bytes(b"test")
    monkeypatch.setattr(builder, "ROOT", src)
    monkeypatch.setattr(builder, "ICON", icon)
    monkeypatch.setitem(sys.modules, "PyInstaller", SimpleNamespace())
    calls = []

    def invoke(cmd, **kw):
        calls.append(cmd)
        if cmd[2] == "PyInstaller":
            payload = Path(cmd[cmd.index("--distpath") + 1]) / builder.APP_NAME
            payload.mkdir(parents=True)
            (payload / (builder.APP_NAME + ".exe")).write_bytes(b"fake exe")
            return SimpleNamespace(returncode=0)
        assert cmd[2] == "tools.check_release"
        assert (Path(cmd[-1]) / "BUILD_INFO.json").is_file()
        return SimpleNamespace(returncode=19)

    monkeypatch.setattr(builder.subprocess, "run", invoke)
    assert builder.build(out, verify=True) == 19
    assert len(calls) == 2
    assert not list(out.iterdir())


def test_personal_package_cannot_claim_clean_verification(tmp_path, monkeypatch):
    invoke = Mock()
    monkeypatch.setattr(builder.subprocess, "run", invoke)
    assert builder.build(tmp_path, include_local_assets=True, verify=True) == 1
    invoke.assert_not_called()
