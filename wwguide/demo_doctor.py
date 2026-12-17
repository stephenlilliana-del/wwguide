"""Preflight for local, opt-in demo recording. Never sample the keyboard."""
from __future__ import annotations

import ctypes
from pathlib import Path
import re
import sys
import tempfile


TITLE = "鸣潮手搓练习辅助 · 真人示范录制前检查"


def _probe_backend() -> None:
    from wwguide.rl.demo import HumanInputRecorder, WindowsKeyState

    if not callable(HumanInputRecorder) or not callable(WindowsKeyState):
        raise ImportError("真人示范类缺失")
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    # Resolving the export is not calling it. Never instantiate either recorder.
    if not callable(getattr(user32, "GetAsyncKeyState", None)):
        raise OSError("系统路径没有提供 GetAsyncKeyState")


def _probe_write(directory: Path) -> None:
    with tempfile.TemporaryFile(prefix=".wwguide-demo-doctor-", dir=directory):
        pass


def _check_destination(root: Path, output: Path | None) -> tuple[str, bool]:
    from wwguide.ui.demo_status import DEMO_SESSIONS_DIR

    target = output if output is not None else root / "data" / "rl" / DEMO_SESSIONS_DIR
    value = str(target)
    if value.startswith(("\\\\", "//")) or re.match(r"^[A-Za-z][A-Za-z0-9+.-]+:", value):
        return "[阻碍] 录制目录应为本机路径；不检查网络地址。", True
    try:
        target = target.absolute()
        parent = target
        while not parent.exists() and parent != parent.parent:
            parent = parent.parent
        if not parent.is_dir():
            return (f"[阻碍] 指定目录或其上级不是文件夹：{parent}。"
                    "请在 --demo-output 填文件夹，不要填 JSONL 文件。"), True
        _probe_write(parent)
    except (OSError, ValueError) as exc:
        return (f"[阻碍] 无法在目标目录或其现有上级写入（{exc}）。"
                "请改用自己可写的本机文件夹，例如「文档」。"), True
    if parent == target:
        return f"[正常] 录制目录可写：{target}。", False
    return f"[正常] 录制目录的现有上级可写：{parent}。未创建目标目录：{target}。", False


def inspect_demo(root: Path, *, frozen: bool, output: Path | None = None) -> tuple[list[str], bool]:
    lines = [TITLE, f"环境：{'便携 EXE' if frozen else '源码 Python'}", ""]
    blocked = False
    if sys.platform != "win32":
        lines.append("[阻碍] 真人示范采集后端仅支持 Windows；此结论不影响离线功能。")
        blocked = True
    else:
        try:
            _probe_backend()
        except (AttributeError, ImportError, OSError) as exc:
            hint = ("请确认完整解压并保留 EXE 旁的 _internal；必要时试源码自检。" if frozen
                    else "请用当前解释器安装 requirements.txt 中的基础依赖，再运行检查。")
            lines.append(f"[阻碍] Windows 采集后端或系统符号不可加载（{exc}）。{hint}")
            blocked = True
        else:
            lines.append("[正常] Windows 采集后端可导入，系统符号可解析；未读取按键。")
    try:
        location, location_blocked = _check_destination(root, output)
    except (ImportError, OSError) as exc:
        location, location_blocked = f"[阻碍] 无法核对录制目录配置（{exc}）。", True
    lines.append(location)
    blocked |= location_blocked
    lines.extend((
        "",
        "录制前环境：" + ("有阻碍；只涉及真人示范预检。" if blocked else "基础条件通过，尚未开始录制。"),
        "没有打开游戏、截图、读取按键、打开现有录制或启动录制；只做导入和即时删除的空文件写探针。",
        "这不能替代前台 HUD、阵容与实际动作验证。真实录制时须看到「真人示范已就绪」；"
        "结束后检查确有真人动作，只有等待不是有效示范。",
    ))
    return lines, blocked
