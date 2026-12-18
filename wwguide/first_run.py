"""本地首次启动自检：不打开主程序、截图或发送输入。"""
from __future__ import annotations

import argparse
import importlib
import sys
import tempfile
from pathlib import Path

from wwguide import __version__
from wwguide.deps import MIN_PYTHON, tkinter_hint


TITLE = "鸣潮手搓练习辅助 · 首次使用检查"


def _check_gui(*, check_window: bool) -> str:
    import tkinter as tk

    interpreter = tk.Tcl()
    if check_window:
        # No event loop or visible application window.
        interpreter.loadtk()
        try:
            interpreter.withdraw()
        finally:
            interpreter.destroy()
    return str(interpreter.tk.call("info", "patchlevel"))


def _check_write(folder: Path) -> None:
    # A unique empty probe is deleted on close. It cannot replace user files.
    with tempfile.TemporaryFile(prefix=".wwguide-doctor-", dir=folder):
        pass


def inspect(root: Path, *, frozen: bool, check_window: bool = False) -> tuple[list[str], bool]:
    lines = [TITLE, f"版本 {__version__} · {'独立 EXE' if frozen else '源码'} · Python {sys.version.split()[0]}", ""]
    failed = False
    needs_writable_folder = False

    if not frozen and sys.version_info < MIN_PYTHON:
        minimum = ".".join(map(str, MIN_PYTHON))
        lines.append(f"[错误] Python 版本过低；需要 {minimum} 或更新。")
        failed = True
    if frozen and not (root / "_internal").is_dir():
        lines.append("[错误] 缺少 _internal 运行库。请重新解压整个程序文件夹，不要只复制 EXE。")
        failed = True
    for module in ("numpy", "cv2", "mss"):
        try:
            importlib.import_module(module)
        except (ImportError, OSError) as exc:
            fix = "请重新解压整个程序文件夹。" if frozen else "运行 python -m pip install -r requirements.txt。"
            lines.append(f"[错误] {module} 载入失败：{exc}。{fix}")
            failed = True

    try:
        tcl_version = _check_gui(check_window=check_window)
    except Exception as exc:
        fix = "请解压完整程序文件夹；不要把 EXE 与 _internal 分开。" if frozen else tkinter_hint()
        lines.append(f"[错误] 窗口运行库检查失败：{exc}。{fix}")
        failed = True
    else:
        scope = "Tcl/Tk 窗口运行库" if check_window else "Tcl 运行库（不创建窗口）"
        lines.append(f"[正常] {scope} {tcl_version}。")

    data = root / "data"
    chars = set()
    try:
        from wwguide.roster.loader import load_roster

        roster = load_roster(data / "roster")
        chars = {character.id for character in roster.all()}
        if not chars:
            lines.append("[错误] 没找到角色库；确认完整的 data/roster 与程序在一起。")
            failed = True
        else:
            lines.append(f"[正常] 角色库：{len(chars)} 个角色。")
        for error in roster.errors[:5]:
            lines.append(f"[错误] 角色库：{error}")
        if roster.errors:
            failed = True
            if len(roster.errors) > 5:
                lines.append(f"[错误] 另有 {len(roster.errors) - 5} 个角色库问题未列出。")
    except (ImportError, OSError, ValueError) as exc:
        lines.append(f"[错误] 角色库加载失败：{exc}。检查 data/roster 是否完整。")
        failed = True

    templates = data / "templates"
    template_chars = set()
    invalid_names = 0
    try:
        if templates.is_dir():
            for item in templates.glob("char_*.png"):
                if not item.is_file():
                    continue
                char = item.stem.removeprefix("char_").removesuffix("_off")
                if char in chars:
                    template_chars.add(char)
                else:
                    invalid_names += 1
    except OSError:
        lines.append("[注意] 无法读取 data/templates 里的文件名。")
    if template_chars:
        lines.append(f"[正常] {len(template_chars)} 个角色有命名匹配的头像文件；未读取图片内容。")
    elif chars:
        lines.append("[注意] 没有已匹配的头像模板，干净包首次使用时正常。可直接点「练习示例」，或手动选阵容。")
    if invalid_names:
        lines.append(f"[注意] {invalid_names} 个模板文件名没有对应角色；参见 data/templates/README.md。")

    for folder in (root, data / "user", templates):
        label = "." if folder == root else folder.relative_to(root).as_posix()
        if not folder.is_dir():
            lines.append(f"[注意] 缺少 {label}；请保留完整目录结构。")
            needs_writable_folder = True
            continue
        try:
            _check_write(folder)
        except OSError:
            lines.append(f"[注意] {label} 不可写；该位置的设置、编辑稿或头像可能无法保存。")
            needs_writable_folder = True
    if needs_writable_folder:
        lines.append("建议：重新完整解压到自己可写的本地文件夹，例如「文档」，再运行自检。")
    else:
        lines.append("[正常] 程序目录、data/user 和 data/templates 可写。")

    lines.extend(("", "结果：" + ("有启动阻碍，请先处理错误。" if failed else "通过启动准备检查。"),
                  "没有启动游戏、截取画面或发送输入。"))
    return lines, failed


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="--doctor", description=__doc__)
    parser.add_argument("--check-gui", action="store_true", help="额外检查不可见窗口的初始化")
    parser.add_argument("--report", type=Path, help="将结果写入指定的新 UTF-8 文件，不覆盖旧文件")
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--video", action="store_true", help="只检查视频训练环境，不读清单和录像")
    scope.add_argument("--demo", action="store_true", help="预检首次真人示范录制；不读按键或录制文件")
    parser.add_argument("--video-output", type=Path, help="预检视频结果保存目录（可尚未创建）")
    parser.add_argument("--demo-output", type=Path, help="预检本机录制文件夹，不创建目录或录制")
    args = parser.parse_args(argv)
    if args.demo_output is not None and not args.demo:
        parser.error("--demo-output 需要同时指定 --demo。")
    if args.video_output is not None and not args.video:
        parser.error("--video-output 需要同时指定 --video。")
    frozen = getattr(sys, "frozen", False)
    root = Path(sys.executable).resolve().parent if frozen else Path(__file__).resolve().parents[1]
    title = TITLE
    if args.video:
        from wwguide.video_doctor import TITLE as video_title, inspect_video

        title = video_title
        lines, failed = inspect_video(root, frozen=frozen, output=args.video_output)
    elif args.demo:
        from wwguide.demo_doctor import TITLE as demo_title, inspect_demo

        title = demo_title
        lines, failed = inspect_demo(root, frozen=frozen, output=args.demo_output)
    else:
        lines, failed = inspect(root, frozen=frozen, check_window=args.check_gui)
    report = "\n".join(lines) + "\n"
    if args.report is not None:
        try:
            with args.report.open("x", encoding="utf-8") as f:
                f.write(report)
        except OSError as exc:
            if sys.stderr is not None:
                print(f"不能写入新的诊断文件：{exc}", file=sys.stderr)
            return 1
    elif sys.stdout is not None:
        print(report, end="")
    elif sys.platform == "win32":
        import ctypes

        ctypes.windll.user32.MessageBoxW(None, report, title, 0x30 if failed else 0x40)
    return int(failed)
