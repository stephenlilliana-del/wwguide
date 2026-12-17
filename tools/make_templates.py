"""从战斗截图裁出队伍头像，制作识别模板。

用法：
    python -m tools.make_templates --image data/debug/team.png --team carlotta,sanhua,verina
    python -m tools.make_templates --image data/debug/team.png

给了 --team 就直接按角色 id 命名（头像位从上到下对应 --team 的顺序）：
在场的那一个存 char_<id>.png，不在场的存 char_<id>_off.png。
已经存在的模板不会覆盖，想重做先删旧文件或加 --force。

不给 --team 时只裁成 slot1/slot2/slot3.png，自己改名。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import cv2

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from wwguide.roster.loader import load_roster  # noqa: E402
from wwguide.vision.image_io import read_image, write_image  # noqa: E402
from wwguide.vision.layout import Layout  # noqa: E402
from wwguide.vision.state import read_frame  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="裁出队伍头像模板")
    parser.add_argument("--image", required=True, help="战斗画面截图")
    parser.add_argument("--team", help="三个头像位从上到下的角色 id，逗号分隔")
    parser.add_argument("--out", default=str(ROOT / "data" / "templates"),
                        help="输出目录")
    parser.add_argument("--force", action="store_true", help="覆盖已有模板")
    parser.add_argument("--save-debug", action="store_true",
                        help="把裁剪框画在原图上存一份，方便核对坐标")
    args = parser.parse_args(argv)

    image = read_image(args.image)
    if image is None:
        print(f"读不到图片: {args.image}", file=sys.stderr)
        return 1

    layout = Layout(image.shape[1], image.shape[0])
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    if args.save_debug:
        debug = image.copy()
        for i, rect in enumerate(layout.char_boxes, 1):
            cv2.rectangle(debug, (rect.x, rect.y),
                          (rect.x + rect.w, rect.y + rect.h), (0, 255, 0), 3)
            cv2.putText(debug, str(i), (rect.x + 5, rect.y + 35),
                        cv2.FONT_HERSHEY_SIMPLEX, 1.2, (0, 255, 0), 3)
        debug_path = out_dir.parent / "debug" / "template_boxes.png"
        write_image(debug_path, debug)
        print(f"标框图: {debug_path}")

    team = [part.strip() for part in (args.team or "").split(",") if part.strip()]
    if team and len(team) != len(layout.char_boxes):
        print(f"--team 要给 {len(layout.char_boxes)} 个角色 id（对应三个头像位），"
              f"现在给了 {len(team)} 个", file=sys.stderr)
        return 1

    state = read_frame(image, layout)
    if team and not state.hud_visible:
        print("这张图里 HUD 不在画面上（解放动画 / 菜单？），换一张战斗画面",
              file=sys.stderr)
        return 1

    for i, rect in enumerate(layout.char_boxes, 1):
        rows, cols = rect.as_slice()
        patch = image[rows, cols]
        if patch.size == 0:
            print(f"槽位 {i} 裁剪失败（坐标超出画面）", file=sys.stderr)
            continue
        if not team:
            path = out_dir / f"slot{i}.png"
            write_image(path, patch)
            print(f"槽位 {i}: {path}  ({rect.w}x{rect.h})")
            continue
        char_id = team[i - 1]
        on_field = state.current_index == i - 1
        path = out_dir / f"char_{char_id}{'' if on_field else '_off'}.png"
        if path.exists() and not args.force:
            print(f"槽位 {i}: {path.name} 已存在，跳过（要覆盖加 --force）")
            continue
        write_image(path, patch)
        print(f"槽位 {i}: {path.name}  ({rect.w}x{rect.h})"
              f"{'  在场' if on_field else ''}")

    roster = load_roster(ROOT / "data" / "roster")
    existing = {p.stem.removeprefix("char_").removesuffix("_off")
                for p in out_dir.glob("char_*.png")}
    # 漂泊者四个形态共用一套模板（头像是同一张图），有一套就不算缺
    has_rover = any(name.startswith("rover-") for name in existing)
    missing = [char for char in roster.all()
               if char.id not in existing
               and not (has_rover and char.id.startswith("rover-"))]
    print(f"\n角色库 {len(roster.chars)} 个，已有模板 {len(existing)} 个，"
          f"缺 {len(missing)} 个：")
    for char in missing:
        print(f"  char_{char.id}.png  ← {char.display}")
    if not team:
        print("\n把 slot1/2/3.png 改名成对应角色后重新运行即可"
              "（或用 --team 直接按 id 命名）。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
