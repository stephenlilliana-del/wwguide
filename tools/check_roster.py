"""角色库自检：加载校验 + 合理性检查。

用法：
    python -m tools.check_roster                 # 全部角色
    python -m tools.check_roster jinhsi sanhua   # 只看指定角色

加载失败（硬错误）退出码为 1；合理性警告只打印，方便人工判断要不要改数据。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from wwguide.roster.loader import (Character, Roster, Step,  # noqa: E402
                                   estimate_concerto, load_roster)

SKILL_KEYS = ("resonance", "forte", "liberation", "intro", "outro")
ICON_OPS = ("skill", "echo", "liberation")   # 这几个靠图标冷却识别推进
CONCERTO_TOLERANCE = 0.2                     # 声明值与估算值允许的差


def _steps_warnings(char: Character, steps: list[Step], where: str,
                    check_damage: bool = True) -> list[str]:
    out: list[str] = []
    damage = sum(step.damage for step in steps)
    if check_damage and not 0.8 <= damage <= 1.2:
        out.append(f"{where} damage 合计 {damage:.2f}，应接近 1.0")
    for i, step in enumerate(steps):
        if step.op in ICON_OPS and step.until:
            out.append(f"{where}[{i}] {step.op} 靠图标识别推进，until 不会生效")
        if step.duration <= 0 and not step.until:
            out.append(f"{where}[{i}] duration 为 0 且没有 until，会立刻跳步")
        if step.op in ICON_OPS and step.duration <= 0:
            out.append(f"{where}[{i}] {step.op} 缺 duration，识别失败时没有超时兜底")
    return out


def check_character(char: Character) -> list[str]:
    """返回这个角色的合理性警告（空列表表示没问题）。"""
    out: list[str] = []

    for key in SKILL_KEYS:
        if key not in char.skills:
            out.append(f"skills 缺少 {key}")
    # cd / animation 只作记录（页面没给就填 0），不参与排轴和推进判定，所以不检查
    if "outro" not in char.skills:
        out.append("没有 outro，规划器拿不到延奏增益时长")

    out.extend(_steps_warnings(char, char.rotation, "rotation"))
    if char.rotation_alt:
        out.extend(_steps_warnings(char, char.rotation_alt, "rotation_alt"))
    if char.rotation_first:
        # 第一次入场的短轴本来就只打一部分，不要求 damage 合计接近 1
        out.extend(_steps_warnings(char, char.rotation_first, "rotation_first",
                                   check_damage=False))

    total = sum(step.duration for step in char.rotation)
    if total > 0 and abs(char.field_time - total) > max(1.0, total * 0.2):
        out.append(f"field_time {char.field_time:.1f}s 与 rotation 累计 "
                   f"{total:.1f}s 差太多（规划器按累计时长算）")
    estimated = min(1.0, estimate_concerto(char.rotation) / 100.0)
    if abs(char.concerto_per_rotation - estimated) > CONCERTO_TOLERANCE:
        out.append(f"concerto_per_rotation 写 {char.concerto_per_rotation:.2f}，"
                   f"按 rotation 各步估算只有 {estimated:.2f}"
                   f"（规划器按估算值算，会在切人前插垫刀步骤）")
    if char.double_intro and not char.rotation_first:
        out.append("double_intro 为 true 但没有 rotation_first")
    if char.free_outro:
        triggers = [i for i, step in enumerate(char.rotation)
                    if step.op in ("liberation", "forte")]
        if not triggers:
            out.append("free_outro 为 true 但 rotation 里没有解放或回路动作，触发不了同奏")
        elif triggers[-1] < len(char.rotation) - 1:
            out.append(f"同奏触发动作（rotation[{triggers[-1]}]）后面还有 "
                       f"{len(char.rotation) - 1 - triggers[-1]} 步：同奏只持续几秒，"
                       "拖太久就白拿了")
    if char.confidence == "low" and not char.notes.strip():
        out.append("confidence 为 low 但 notes 没写哪里不确定")
    return out


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass

    parser = argparse.ArgumentParser(description="角色库自检")
    parser.add_argument("ids", nargs="*", help="只检查这些角色 id（默认全部）")
    parser.add_argument("--dir", default=str(ROOT / "data" / "roster"))
    args = parser.parse_args(argv)

    roster: Roster = load_roster(Path(args.dir))
    for error in roster.errors:
        print(f"[错误] {error}", file=sys.stderr)

    chars = roster.all()
    if args.ids:
        wanted = {cid.lower() for cid in args.ids}
        chars = [c for c in chars if c.id.lower() in wanted]
        missing = wanted - {c.id.lower() for c in chars}
        for cid in sorted(missing):
            print(f"[错误] 角色库没有 {cid}", file=sys.stderr)
            roster.errors.append(cid)

    print(f"{'id':13s} {'中文名':6s} {'元素':9s} {'定位':9s} {'可信':6s} "
          f"{'步':>3s} {'累计':>5s} {'站场':>5s} {'伤害':>5s} {'延奏':>5s} "
          f"{'延奏语义':10s} {'协奏':>5s} {'估算':>5s}  警告")
    warn_total = 0
    for char in chars:
        warnings = check_character(char)
        warn_total += len(warnings)
        total = sum(step.duration for step in char.rotation)
        damage = sum(step.damage for step in char.rotation)
        mark = "WARN" if warnings else "ok"
        print(f"{char.id:13s} {char.name_cn:6s} {char.element:9s} {char.role:9s} "
              f"{char.confidence:6s} {len(char.rotation):3d} {total:5.1f} "
              f"{char.field_time:5.1f} {damage:5.2f} {char.outro_buff_time:5.0f} "
              f"{char.outro_scope:10s} {char.concerto_per_rotation:5.2f} "
              f"{char.estimated_concerto:5.2f}  {mark}")
        for warning in warnings:
            print(f"    - {warning}")

    print(f"\n共 {len(chars)} 个角色，{warn_total} 条警告，"
          f"{len(roster.errors)} 个加载错误")
    return 1 if roster.errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
