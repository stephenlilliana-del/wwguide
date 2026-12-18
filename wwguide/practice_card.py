"""Export a selected offline practice range without paths, notes or source metadata."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
from pathlib import Path
import sys

from wwguide import __version__
from wwguide.file_io import publish_bytes
from wwguide.lessons import LESSONS
from wwguide.practice import Track


TEMPLATE = Path(__file__).with_name("practice_card.html")


def _digest(content: str) -> str:
    return base64.b64encode(hashlib.sha256(content.encode("utf-8")).digest()).decode("ascii")


def render_card(track: Track, *, first: int = 0, last: int | None = None) -> str:
    """Return a standalone HTML document. Only export explicitly listed fields."""
    end = len(track.cues) - 1 if last is None else last
    if not 0 <= first <= end < len(track.cues):
        raise ValueError("请在练习范围内选择有效的起止步骤。")
    cues = [{
        "actor": c.actor, "slot": c.slot, "label": c.label, "key": c.key,
        "keyName": c.key_name, "count": c.count, "hold": c.hold,
        "duration": round(c.duration, 6), "condition": c.condition,
    } for c in track.cues[first:end + 1]]
    data = {"schema": 1, "version": __version__, "team": track.team,
            "first": first + 1, "steps": cues}
    # Only a built-in drill can supply a public reference. In particular, do
    # not turn arbitrary URLs or note text from imported axes into links.
    for lesson in LESSONS:
        if track.lesson == lesson.title and track.reference == lesson.reference:
            data["lesson"] = {"title": lesson.title, "reference": lesson.reference,
                              "guidance": lesson.prerequisite + lesson.guidance}
            break
    # The HTML parser recognizes closing tags even inside a JSON string.
    raw = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    safe = raw.replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e")
    template = TEMPLATE.read_text(encoding="utf-8")
    for tag, token in (("script", "@@SCRIPT@@"), ("style", "@@STYLE@@")):
        content = template.split(f"<{tag}>", 1)[1].split(f"</{tag}>", 1)[0]
        template = template.replace(token, _digest(content))
    return template.replace("@@DATA@@", safe)


def save_card(track: Track, path: str | Path, *, first: int = 0, last: int | None = None) -> Path:
    target = Path(path)
    if target.suffix.lower() != ".html":
        raise ValueError("练习卡的文件名需要以 .html 结尾。")
    html = render_card(track, first=first, last=last)
    return publish_bytes(target, html.encode("utf-8"))


def main(argv: list[str]) -> int:
    from wwguide.custom_axis import axis_to_plan, load_axes_file
    from wwguide.planner.planner import plan_team
    from wwguide.roster.loader import load_roster

    parser = argparse.ArgumentParser(prog="--axis-tool card",
                                     description="导出离线练习卡。未指定来源时使用内置示例。")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--axis", type=Path, help="本机的轴文件或合集")
    source.add_argument("--team", help="按头像位排列的角色名或 ID，以逗号分隔")
    source.add_argument("--lesson", choices=[lesson.hero for lesson in LESSONS],
                        help="带公开资料出处的分解练习")
    parser.add_argument("--index", type=int, help="合集成员，从 1 开始")
    parser.add_argument("--first", type=int, default=1, help="展开后的起始步，从 1 开始")
    parser.add_argument("--last", type=int, help="展开后的结束步，含该步")
    parser.add_argument("--output", type=Path, required=True, help="新的 .html 文件")
    args = parser.parse_args(argv)
    if args.index is not None and not args.axis:
        parser.error("--index 需要配合 --axis 使用")
    roster = load_roster()
    try:
        if args.lesson:
            track = next(lesson for lesson in LESSONS if lesson.hero == args.lesson).track(roster)
        elif args.axis:
            axes, _ = load_axes_file(args.axis, roster, for_editing=True)
            if len(axes) != 1 and args.index is None:
                parser.error(f"包含 {len(axes)} 条轴，请用 --index 指定其中一条。")
            member = args.index if args.index is not None else 1
            if not 1 <= member <= len(axes):
                parser.error(f"--index 需要在 1 和 {len(axes)} 之间。")
            track = Track.from_plan(axis_to_plan(axes[member-1], roster), roster)
        elif args.team is not None:
            raw = [s.strip() for s in args.team.replace("，", ",").split(",")]
            team = []
            for item in raw:
                matches = [c.id for c in roster.all() if item.casefold() in
                           {c.id.casefold(), c.name_cn.casefold(), c.name_en.casefold()}]
                if not item or len(matches) != 1:
                    parser.error("找不到该角色或名称不唯一，请用 --list 查看角色 ID。")
                team.append(matches[0])
            if not 1 <= len(team) <= 3 or len(set(team)) != len(team):
                parser.error("请选择 1 到 3 位不重复的角色。")
            track = Track.from_plan(plan_team(team, roster), roster)
        else:
            track = Track.example(roster)
        last = len(track.cues) if args.last is None else args.last
        save_card(track, args.output, first=args.first - 1, last=last - 1)
    except FileExistsError:
        print("练习卡未保存。输出文件已存在，请另选文件名。", file=sys.stderr)
        return 2
    except (OSError, ValueError) as exc:
        print(f"练习卡未保存。{exc}", file=sys.stderr)
        return 2
    print(f"已导出离线练习卡 · 第 {args.first}–{last} 步。分享前请核对角色和动作名。")
    return 0
