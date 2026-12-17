"""The preparer never inspects media, and exports the real training schema."""

import json
import os
from pathlib import Path

import pytest

from wwguide.rl import video_manifest
from wwguide.rl.video_dataset import MANIFEST_FORMAT, _source_groups, load_manifest


def _sample():
    return [
        ("clip-01", "hidden-media/unique-name.mp4", "00:12.5", "00:40", "recording-01"),
        ("clip-02", "hidden-media/./unique-name.mp4", "1:10", "1:30", "recording-01"),
    ]


def _args(rows):
    return [field for row in rows for field in ("--clip", *row)]


def test_default_preview_does_not_touch_media_or_file_tree(monkeypatch, capsys):
    def forbidden(*args, **kwargs):
        pytest.fail("preview attempted to inspect or modify files")

    with monkeypatch.context() as guard:
        for name in ("open", "stat", "read_bytes", "read_text", "glob", "iterdir", "resolve"):
            guard.setattr(Path, name, forbidden)
        guard.setattr(os, "scandir", forbidden)
        assert video_manifest.main(_args(_sample())) == 0
    r = capsys.readouterr()
    assert not r.err
    assert "已逐项确认 0" in r.out and "待确认 2" in r.out
    assert r.out.count("来源组 001") == 2
    assert "unique-name" not in r.out and "recording-01" not in r.out
    assert "未新建文件" in r.out


def test_export_makes_parent_directory_and_matches_consumer(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    rows = _sample()
    rows.append(("clip-03", str(tmp_path / "another-input.mov"), "00:01", "4", "recording-02"))
    output = Path("data/video/manifest.json")
    base = _args(rows)
    assert video_manifest.main([*base, "--output", str(output), "--confirm-rights", "clip-02"]) == 0
    captured = capsys.readouterr()
    assert "待确认 2" in captured.out
    assert "manifest.json" not in captured.out and str(tmp_path) not in captured.out
    assert output.exists() and not Path("hidden-media").exists()
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["format"] == MANIFEST_FORMAT
    assert [r["authorized"] for r in report["clips"]] == [False, True, False]
    assert report["clips"][0]["video"] == "../../hidden-media/unique-name.mp4"
    with pytest.raises(ValueError, match="authorized: true"):
        load_manifest(output)

    allowed = output.with_name("confirmed.json")
    assert video_manifest.main([
        *base, "--output", str(allowed), "--confirm-rights", "clip-01",
        "--confirm-rights", "clip-02", "--confirm-rights", "clip-03"]) == 0
    clips = load_manifest(allowed)
    assert all(clip.authorized is True for clip in clips)
    assert clips[0].video == clips[1].video == tmp_path / "hidden-media" / "unique-name.mp4"
    assert clips[2].video == tmp_path / "another-input.mov"
    assert [(clip.start_seconds, clip.end_seconds) for clip in clips] == [
        (12.5, 40.0), (70.0, 90.0), (1.0, 4.0)]
    groups = _source_groups([clip.clip_id for clip in clips], [str(clip.video) for clip in clips],
                            {clip.clip_id: clip.source_id for clip in clips})
    assert groups["clip-01"] == groups["clip-02"] != groups["clip-03"]


def test_no_overwrite_and_no_temporary_residue(tmp_path, capsys):
    p = tmp_path / "manifest.json"
    p.write_bytes(b"existing file")
    assert video_manifest.main([*_args(_sample()), "--output", str(p)]) == 2
    r = capsys.readouterr()
    assert "未覆盖" in r.err and "manifest.json" not in r.err
    assert p.read_bytes() == b"existing file"
    assert list(tmp_path.iterdir()) == [p]


@pytest.mark.parametrize(("change", "message"), [
    (("video", "https://example.test/private-token.mp4"), "本机"),
    (("video", r"\\server\secret-share\private-token.mp4"), "本机"),
    (("video", "//server/share/private-token.mp4"), "本机"),
    (("start", "nan"), "非负有限"),
    (("start", "-1"), "非负有限"),
    (("end", "00:61"), "非负有限"),
    (("end", "00:10"), "终点须大于起点"),
    (("id", "not-for-log@example.test"), "编号或来源组"),
])
def test_invalid_clip_does_not_log_original_arguments(change, message, capsys):
    offsets = {"id": 0, "video": 1, "start": 2, "end": 3}
    field, value = change
    sample = list(_sample()[0])
    sample[offsets[field]] = value
    assert video_manifest.main(_args([sample])) == 2
    r = capsys.readouterr()
    assert message in r.err and value not in r.err and not r.out


def test_unknown_rights_id_or_mixed_source_id_is_rejected(capsys):
    rows = _sample()
    assert video_manifest.main([*_args(rows), "--confirm-rights", "private-unmatched"]) == 2
    r = capsys.readouterr()
    assert "未匹配任何片段" in r.err and "private-unmatched" not in r.err
    rows[1] = (*rows[1][:-1], "different-source")
    assert video_manifest.main(_args(rows)) == 2
    r = capsys.readouterr()
    assert "同一个视频" in r.err and "unique-name" not in r.err


def test_parser_errors_do_not_echo_unused_sensitive_arguments(capsys):
    with pytest.raises(SystemExit) as error:
        video_manifest.main([*_args(_sample()), "--unexpected", "private-token-123"])
    assert error.value.code == 2
    r = capsys.readouterr()
    assert "参数格式有误" in r.err and "private-token-123" not in r.err
