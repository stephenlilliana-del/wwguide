"""Windowed binary bridge for explicitly selected, no-input offline tools."""
from __future__ import annotations

import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Callable


AXIS_HELP = """离线轴工具（不打开主程序或游戏）
  preflight FILE [FILE ...] [--json]             检查单轴或合集
  compare BEFORE AFTER [--index N] [--against-index N] [--json]
                                                比较两条轴；输入文件不改
  remap-batch FILE --replace "成员号:旧ID=新ID" [--output NEW.json] [--json]
                                                预览角色校正，或明确另存新文件
  card [--axis FILE | --team TEAM | --lesson ID] --output NEW.html
                                                导出离线练习卡，省略来源则使用内置示例
成员号从 1 开始，用 preflight 查看。校正不会覆盖已有文件。"""
AXIS_COMMANDS = {"preflight", "compare", "remap-batch"}


def _axis_main(argv: list[str]) -> int:
    if not argv or argv[0] in {"--help", "-h"}:
        print(AXIS_HELP)
        return 0
    if argv[0] == "card":
        from wwguide.practice_card import main as export_card

        return export_card(argv[1:])
    if argv[0] not in AXIS_COMMANDS:
        print(f"不支持的离线轴子命令：{argv[0]}。可运行 Axis-Tool.cmd --help。", file=sys.stderr)
        return 2
    from wwguide.custom_axis import main

    return main(argv)


def _sample_main(argv: list[str]) -> int:
    """The packaged entry intentionally cannot route to a trainer or a model writer."""
    import argparse
    import json
    import math
    import re

    from wwguide.rl.actions import ACTION_COUNT, SIM_ACTION_COUNT

    class PrivateParser(argparse.ArgumentParser):
        def error(self, _message: str) -> None:
            # argparse normally echoes invalid positional arguments or values.
            # Do not publish filenames in diagnostic and error output.
            self.print_usage(sys.stderr)
            self.exit(2, "只接受显式本机 JSONL 和筛选参数；不接受 --output、训练参数或自动发现。详见 --help。\n")

    def input_error(message: str) -> int:
        print(json.dumps({"dry_run": True, "status": "input_error", "message": message},
                         ensure_ascii=False, indent=2))
        return 2

    parser = PrivateParser(prog="Sample-Check.cmd", allow_abbrev=False,
                           description="只读预览真人示范样本筛选、会话拆分和留出风险；不训练或保存模型")
    parser.add_argument("recordings", nargs="+", metavar="本机JSONL")
    parser.add_argument("--validation-fraction", type=float, default=0.2, help="留出比例（0 到 0.5）")
    parser.add_argument("--seed", type=int, default=7, help="会话拆分随机种子")
    parser.add_argument("--team", default="", help="按阵容顺序筛选，逗号分隔角色 ID")
    parser.add_argument("--action-count", type=int, choices=(SIM_ACTION_COUNT, ACTION_COUNT),
                        default=ACTION_COUNT, help="动作维数：旧 8 动作或当前完整动作")
    opts = parser.parse_args(argv)
    if not math.isfinite(opts.validation_fraction) or not 0 <= opts.validation_fraction <= 0.5:
        return input_error("留出比例必须是 0 到 0.5 之间的有限数值。")
    paths = []
    for index, value in enumerate(opts.recordings, 1):
        if (value.startswith(("\\\\", "//")) or re.match(r"^[A-Za-z][A-Za-z0-9+.-]+:", value)
                or any(char in value for char in "*?\x00") or Path(value).suffix.lower() != ".jsonl"):
            return input_error(f"第 {index} 个输入必须是单个本机 JSONL 文件，不能是目录、网址或通配符。")
        paths.append(Path(value))
    from wwguide.rl.live_data import preview_live_training

    try:
        report = preview_live_training(paths, validation_fraction=opts.validation_fraction,
                                       seed=opts.seed, allow_hint=False, action_count=opts.action_count,
                                       team_ids=[i.strip() for i in opts.team.split(",") if i.strip()] or None)
    except ValueError:
        return input_error("无法读取或筛选所选录制文件；请确认每个 JSONL 存在、可读且格式正确。")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


def _run(tool: Callable[[list[str]], int], argv: list[str]) -> int:
    try:
        return tool(argv)
    except SystemExit as exc:
        if exc.code is None:
            return 0
        if isinstance(exc.code, int):
            return exc.code
        print(str(exc.code), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        # Diagnostics never call the GUI startup failure dialog.
        print(f"离线工具失败：{exc}", file=sys.stderr)
        return 1


def dispatch(flag: str, argv: list[str]) -> int:
    if flag == "--axis-tool":
        tool = _axis_main
    elif flag == "--sample-check":
        tool = _sample_main
    elif flag == "--party-check":
        def tool(args: list[str]) -> int:
            from wwguide.vision.party_check import main

            return main(args)
    elif flag == "--rehearsal":
        # Import inside _run so missing-library errors still go to the report.
        def tool(args: list[str]) -> int:
            from wwguide.combat.rehearsal import main

            return main(args)
    else:
        raise ValueError(f"Unknown offline mode: {flag}")

    if argv[:1] != ["--report"]:
        if sys.stdout is None:
            # A windowed EXE has no stdout. Require an explicit report or CMD shim.
            return 2
        return _run(tool, argv)
    if len(argv) < 2 or argv[1].startswith("--"):
        if sys.stderr is not None:
            print("离线路径需要 --report 后跟一个新的 UTF-8 文件。", file=sys.stderr)
        return 2
    try:
        with Path(argv[1]).open("x", encoding="utf-8", newline="\n") as report:
            with redirect_stdout(report), redirect_stderr(report):
                return _run(tool, argv[2:])
    except OSError as exc:
        if sys.stderr is not None:
            print(f"不能写入新的离线报告：{exc}", file=sys.stderr)
        return 1
