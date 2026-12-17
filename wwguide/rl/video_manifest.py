"""Prepare a local video manifest without opening, scanning, or downloading media."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import math
import ntpath
import os
from pathlib import Path
import re
import sys
import tempfile
from typing import Iterable, Sequence


MANIFEST_FORMAT = "wwguide-video-manifest-v1"
MAX_CLIPS = 1000
_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,47}")
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_VIDEO_EXTENSIONS = frozenset({
    ".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v", ".wmv",
    ".mpeg", ".mpg", ".ts", ".mts", ".m2ts", ".3gp", ".flv",
})
_WINDOWS_DEVICES = frozenset({"CON", "PRN", "AUX", "NUL"} | {
    f"{family}{number}" for family in ("COM", "LPT") for number in range(1, 10)
})


@dataclass(frozen=True)
class ClipDraft:
    id: str
    video: Path
    start_seconds: float
    end_seconds: float
    source_id: str
    authorized: bool = False


class _PrivateParser(argparse.ArgumentParser):
    def error(self, _message: str) -> None:
        # argparse's default error can show unmatched arguments verbatim.
        self.print_usage(sys.stderr)
        self.exit(2, "参数格式有误；请看 --help。未在日志中打印输入值。\n")


def _seconds(text: str) -> float:
    try:
        if ":" not in text:
            value = float(text)
        else:
            parts = text.split(":")
            if len(parts) not in (2, 3) or any(
                    not re.fullmatch(r"[0-9]+", part) for part in parts[:-1]):
                raise ValueError
            if not re.fullmatch(r"[0-9]{2}(?:\.[0-9]+)?", parts[-1]):
                raise ValueError
            fields = [int(part) for part in parts[:-1]] + [float(parts[-1])]
            if fields[-1] >= 60 or (len(fields) == 3 and fields[1] >= 60):
                raise ValueError
            value = sum(field * (60 ** power) for power, field in enumerate(reversed(fields)))
        if not math.isfinite(value) or value < 0:
            raise ValueError
    except (ValueError, OverflowError):
        raise ValueError("时间必须是非负有限的秒数或 MM:SS / HH:MM:SS") from None
    return value


def _local_path(text: str, base: Path) -> Path:
    # Lexical validation only. No resolve/stat/directory lookup on an input clip.
    drive, tail = ntpath.splitdrive(text)
    if (not text or text != text.strip() or _CONTROL.search(text)
            or text.startswith(("\\\\", "//")) or "://" in text or ":" in tail
            or (drive and (os.name != "nt" or not re.fullmatch(r"[a-zA-Z]:", drive)
                           or not tail.startswith(("/", "\\"))))
            or (not drive and text.startswith("\\"))):
        raise ValueError("只接受明确的本机绝对路径或相对路径")
    path = Path(text)
    absolute = Path(os.path.normpath(path if path.is_absolute() else base / path))
    if str(absolute).startswith(("\\\\", "//")):
        raise ValueError("不接受网络共享或设备路径")
    if os.name == "nt" and any(part.split(".", 1)[0].upper() in _WINDOWS_DEVICES
                              for part in absolute.parts[1:]):
        raise ValueError("不接受设备路径")
    return absolute


def draft_clips(
    rows: Sequence[Sequence[str]], confirmations: Iterable[str] = (), *,
    base: Path | None = None,
) -> list[ClipDraft]:
    """Build inert metadata from supplied arguments. Confirmations name individual IDs."""
    if not 1 <= len(rows) <= MAX_CLIPS:
        raise ValueError(f"请提供 1 至 {MAX_CLIPS} 个片段")
    base = Path.cwd() if base is None else base
    if not base.is_absolute():
        raise ValueError("路径基准必须是本机绝对目录")
    approved_list = tuple(confirmations)
    if any(not _ID.fullmatch(item) for item in approved_list):
        raise ValueError("请使用有效且不含个人信息的片段编号确认授权")
    approved = set(approved_list)
    if len(approved_list) != len(approved):
        raise ValueError("请不要重复确认同一个片段")
    seen: set[str] = set()
    group_by_path: dict[str, str] = {}
    clips: list[ClipDraft] = []
    for number, row in enumerate(rows, 1):
        if len(row) != 5:
            raise ValueError(f"第 {number} 个片段必须包含编号、视频、起点、终点和来源组")
        clip_id, raw_video, raw_start, raw_end, source_id = row
        if not _ID.fullmatch(clip_id) or not _ID.fullmatch(source_id):
            raise ValueError(f"第 {number} 个片段的编号或来源组格式无效；请用不含个人信息的小写编号")
        if clip_id in seen:
            raise ValueError(f"第 {number} 个片段编号重复")
        seen.add(clip_id)
        try:
            video = _local_path(raw_video, base)
            start, end = _seconds(raw_start), _seconds(raw_end)
        except ValueError as exc:
            raise ValueError(f"第 {number} 个片段：{exc}") from None
        if video.suffix.lower() not in _VIDEO_EXTENSIONS:
            raise ValueError(f"第 {number} 个片段不是受支持的视频扩展名")
        if end <= start:
            raise ValueError(f"第 {number} 个片段的终点须大于起点")
        key = os.path.normcase(str(video))
        previous_group = group_by_path.setdefault(key, source_id)
        if previous_group != source_id:
            raise ValueError(f"第 {number} 个片段与先前片段引用同一个视频，须使用同一来源组")
        clips.append(ClipDraft(clip_id, video, start, end, source_id, clip_id in approved))
    if not approved <= seen:
        raise ValueError("有授权确认未匹配任何片段；请按本批次的片段编号逐项确认")
    return clips


def _payload(clips: Sequence[ClipDraft], output: Path) -> dict:
    rows = []
    for item in clips:
        try:
            # The consumer resolves relative video paths from the manifest itself.
            video = Path(os.path.relpath(item.video, output.parent)).as_posix()
        except ValueError:  # distinct Windows drives
            video = item.video.as_posix()
        rows.append({
            "id": item.id, "video": video,
            "start_seconds": item.start_seconds, "end_seconds": item.end_seconds,
            "source_id": item.source_id, "authorized": item.authorized,
        })
    return {"format": MANIFEST_FORMAT, "clips": rows}


def _publish(output: Path, payload: dict) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    pending: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
                mode="w", dir=output.parent, encoding="utf-8", newline="\n", delete=False) as f:
            pending = Path(f.name)
            json.dump(payload, f, ensure_ascii=False, indent=2, allow_nan=False)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        if os.name == "nt":
            os.rename(pending, output)  # Windows rename refuses an existing destination.
        else:
            os.link(pending, output)  # POSIX rename would replace; link refuses.
    finally:
        if pending is not None:
            pending.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    parser = _PrivateParser(description="准备授权视频片段清单：不扫描、不读取视频、默认只脱敏预览")
    parser.add_argument(
        "--clip", action="append", nargs=5, required=True,
        metavar=("ID", "VIDEO", "START", "END", "SOURCE_ID"),
        help="可重复；视频路径相对当前目录，来源组使用不含个人信息的小写编号")
    parser.add_argument(
        "--confirm-rights", metavar="ID", action="append", default=[],
        help="仅在你确有处理权时确认这一片段；每项必须分别给出")
    parser.add_argument("--output", metavar="JSON", help="显式新建 JSON 清单，拒绝覆盖")
    args = parser.parse_args(argv)
    try:
        clips = draft_clips(args.clip, args.confirm_rights)
        output = None
        if args.output is not None:
            output = _local_path(args.output, Path.cwd())
            if output.suffix.lower() != ".json":
                raise ValueError("输出必须是本机 .json 文件")
    except ValueError as exc:
        print(f"未准备清单：{exc}", file=sys.stderr)
        return 2
    count = sum(clip.authorized for clip in clips)
    groups: dict[str, int] = {}
    print(f"片段 {len(clips)} 项 · 已逐项确认 {count} · 待确认 {len(clips) - count} · 未打开视频")
    for ordinal, clip in enumerate(clips, 1):
        group = groups.setdefault(clip.source_id, len(groups) + 1)
        print(f"{ordinal:03d} 来源组 {group:03d} · "
              f"{clip.start_seconds:g}–{clip.end_seconds:g} 秒 · "
              + ("本人已确认" if clip.authorized else "未确认"))
    if output is None:
        print("仅预览；未新建文件。用 --output 指定本机 JSON 后才保存。")
        return 0
    try:
        _publish(output, _payload(clips, output))
    except FileExistsError:
        print("未保存：目标文件已存在，未覆盖。", file=sys.stderr)
        return 2
    except OSError:
        print("未保存：无法写入指定的本机目录。", file=sys.stderr)
        return 2
    print("已新建指定的本机清单。"
          + ("仍有未确认片段；请逐项审阅，训练入口会拒绝未确认清单。"
             if count < len(clips) else "所有授权均来自你的逐项确认，未自动核实。"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
