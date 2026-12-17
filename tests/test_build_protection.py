"""Package rebuilds must never clean a working installation."""
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from tools import build_app as builder


def test_existing_output_is_not_modified(tmp_path, monkeypatch):
    dest = tmp_path / builder.APP_NAME
    dest.mkdir()
    data = dest / "user-session.json"
    data.write_bytes(b"private")
    invoke = Mock()
    monkeypatch.setattr(builder.subprocess, "run", invoke)
    assert builder.build(tmp_path) != 0
    invoke.assert_not_called()
    assert data.read_bytes() == b"private"


def test_build_failure_does_not_publish_partial_payload(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "PyInstaller", SimpleNamespace())
    monkeypatch.setattr(builder, "git_source", lambda *_args, **_kwargs: (None, "unavailable"))
    def fail_after_exe(cmd, **kwargs):
        stage = Path(cmd[cmd.index("--distpath") + 1]) / builder.APP_NAME
        stage.mkdir(parents=True)
        (stage / (builder.APP_NAME + ".exe")).write_bytes(b"partial")
        return SimpleNamespace(returncode=2)
    monkeypatch.setattr(builder.subprocess, "run", fail_after_exe)
    assert builder.build(tmp_path) == 2
    assert not list(tmp_path.iterdir())


def test_clean_package_does_not_copy_user_data(tmp_path, monkeypatch):
    source = tmp_path / "source"
    for directory in ("roster", "templates", "user", "rl"):
        (source / "data" / directory).mkdir(parents=True)
    for filename, content in {
        "roster/char.json": "{}", "templates/char.png": "capture",
        "user/sample-axis.txt": "edited", "user/another.json": "user",
        "rl/recording.jsonl": "recording",
    }.items():
        (source / "data" / filename).write_text(content, encoding="utf-8")
    (source / "docs").mkdir()
    (source / "docs/LIVE_CHECK.md").write_text("release readme", encoding="utf-8")
    (source / "docs/real-match.txt").write_text("private local notes", encoding="utf-8")
    icon = source / "icon.ico"
    icon.write_bytes(b"icon")
    monkeypatch.setattr(builder, "ROOT", source)
    monkeypatch.setattr(builder, "ICON", icon)
    dist = tmp_path / "out"
    builder.copy_data(dist, include_local_assets=False)
    assert (dist / "data/roster/char.json").is_file()
    assert list((dist / "data/templates").iterdir()) == []
    assert list((dist / "data/user").iterdir()) == []
    assert not (dist / "data/rl").exists()
    assert (dist / "docs/LIVE_CHECK.md").read_text(encoding="utf-8") == "release readme"
    assert not (dist / "docs/real-match.txt").exists()


def test_clean_package_does_not_follow_links_to_private_documents(tmp_path, monkeypatch):
    source = tmp_path / "source"
    for name in ("data/roster", "data/templates"):
        (source / name).mkdir(parents=True)
    private = tmp_path / "private"
    private.mkdir()
    (private / "LIVE_CHECK.md").write_text("private", encoding="utf-8")
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(private), str(source / "docs"))
    else:
        (source / "docs").symlink_to(private, target_is_directory=True)
    dist = tmp_path / "out"
    monkeypatch.setattr(builder, "ROOT", source)
    with pytest.raises(ValueError, match="docs"):
        builder.copy_data(dist, include_local_assets=False)
    assert not (dist / "docs/LIVE_CHECK.md").exists()
