"""启动前检查依赖。

新用户第一次跑最常见的问题就是缺依赖：直接甩一屏 traceback 没人看得下去，
这里换成一句人话，告诉他该装什么。
"""

from __future__ import annotations

import importlib.util
import sys

MIN_PYTHON = (3, 9)

# (import 名, pip 包名, 用来干什么)；pip 包名为 None 表示不是 pip 装的
REQUIRED = (
    ("numpy", "numpy", "图像数组运算"),
    ("cv2", "opencv-python", "读写截图、模板匹配"),
)

# 只有开界面才用得到的（--list / --plan-only / --identify 这些不该因为缺它而跑不了）
GUI_REQUIRED = (
    ("tkinter", None, "叠加层窗口（Python 自带，Microsoft Store 版可能没装）"),
)


def _missing(entries) -> list[tuple[str, str | None, str]]:
    missing = []
    for name, package, purpose in entries:
        try:
            found = importlib.util.find_spec(name) is not None
        except (ImportError, ValueError):
            found = False
        if not found:
            missing.append((name, package, purpose))
    return missing


def missing_dependencies(need_gui: bool = False) -> list[tuple[str, str | None, str]]:
    """当前环境里缺的依赖：[(import 名, pip 包名, 用途)]。"""
    entries = REQUIRED + GUI_REQUIRED if need_gui else REQUIRED
    return _missing(entries)


def tkinter_hint() -> str:
    """缺 tkinter 时给人看的一句话。"""
    return ("tkinter 没有 pip 包：换 python.org 的安装包重装 Python"
            "（安装时别取消 tcl/tk）；Microsoft Store 版不带 tkinter。")


def ensure_dependencies(need_gui: bool = False) -> None:
    """缺依赖或 Python 版本太低时，用一句人话退出（不甩堆栈）。"""
    if getattr(sys, "frozen", False):
        # 打包后的程序自带 Python 和依赖，find_spec 在冻结环境里也可能误报
        return
    if sys.version_info < MIN_PYTHON:
        need = f"{MIN_PYTHON[0]}.{MIN_PYTHON[1]}"
        have = f"{sys.version_info[0]}.{sys.version_info[1]}"
        raise SystemExit(f"需要 Python {need} 以上，现在用的是 {have}，换个新一点的 Python。")

    missing = missing_dependencies(need_gui)
    if not missing:
        return
    lines = ["缺少运行依赖："]
    for name, _package, purpose in missing:
        lines.append(f"  - {name}：{purpose}")
    if any(package for _name, package, _purpose in missing):
        lines.append("装一下：pip install -r requirements.txt")
    if any(name == "tkinter" for name, _package, _purpose in missing):
        lines.append(tkinter_hint())
    raise SystemExit("\n".join(lines))
