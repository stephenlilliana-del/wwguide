"""Local visual-training environment check. Does not open manifests or media."""
from __future__ import annotations

import importlib
import importlib.util
from pathlib import Path
import tempfile


TITLE = "鸣潮手搓练习辅助 · 视频训练环境"
VISUAL_STAGES = (
    ("视觉索引与 HUD 观测", "wwguide.rl.video_dataset",
     ("build_video_index", "build_hud_observations")),
    ("NumPy 视觉编码器训练/评估", "wwguide.rl.visual_pretrain",
     ("train_visual_encoder", "evaluate_visual_encoder")),
    ("NumPy HUD 状态预测", "wwguide.rl.hud_world_model",
     ("train_hud_world_model", "predict_hud_errors")),
)


def _check_write(directory: Path) -> None:
    with tempfile.TemporaryFile(prefix=".wwguide-video-doctor-", dir=directory):
        pass


def _check_output(root: Path, output: Path | None) -> tuple[list[str], bool]:
    selected = (root / "data" if output is None else output).resolve()
    lines = (["[说明] 未指定输出目录，先检查程序 data 或其上级；实际选址仍需确认。"]
             if output is None else [])
    ancestor = selected
    try:
        while not ancestor.exists() and ancestor.parent != ancestor:
            ancestor = ancestor.parent
        if not ancestor.is_dir():
            lines.append(f"[阻碍] 输出位置或某一级上级不是文件夹：{ancestor}。请选新的文件夹。")
            return lines, True
        _check_write(ancestor)
    except OSError as exc:
        lines.append(f"[阻碍] 不能在输出位置写入：{ancestor}（{exc}）。请选「文档」等可写位置。")
        return lines, True
    if ancestor == selected:
        lines.append(f"[正常] 输出目录可写：{ancestor}。")
    else:
        lines.append(f"[正常] 输出上级可写：{ancestor}。未创建目标目录：{selected}。")
    return lines, False


def _probe_torch() -> bool | None:
    try:
        return importlib.util.find_spec("torch") is not None
    except (ImportError, AttributeError, ValueError):
        return None


def inspect_video(root: Path, *, frozen: bool, output: Path | None = None) -> tuple[list[str], bool]:
    """Report only local imports and a removable temporary write probe."""
    lines = [TITLE, f"环境：{'便携 EXE' if frozen else '源码 Python'}", ""]
    failed = False
    basic_failed = False
    modules = {}
    for module, display in (("numpy", "NumPy"), ("cv2", "OpenCV")):
        try:
            modules[module] = runtime = importlib.import_module(module)
        except (ImportError, OSError) as exc:
            fix = ("重新完整解压受信任的新包，确认 _internal 与 EXE 同目录。" if frozen
                   else "使用当前解释器运行 python -m pip install -r requirements.txt。")
            lines.append(f"[阻碍] {display} 无法导入（{exc}）。{fix}")
            basic_failed = failed = True
        else:
            lines.append(f"[正常] {display} {getattr(runtime, '__version__', '已载入')}。")
    if "cv2" in modules:
        has_capture = callable(getattr(modules["cv2"], "VideoCapture", None))
        if has_capture:
            lines.append("[说明] 有本地视频读取 API；特定视频的编解码器与可读性未验证。")
        else:
            lines.append("[注意] OpenCV 未提供 VideoCapture；只能先使用本地已授权的有序图片，"
                         "或重新使用包含视频支持的 OpenCV。")

    if basic_failed:
        lines.append("[未检查] 视觉功能导入；请先修复 NumPy/OpenCV。")
    else:
        for label, module, callables in VISUAL_STAGES:
            try:
                runtime = importlib.import_module(module)
                absent = [name for name in callables if not callable(getattr(runtime, name, None))]
                if absent:
                    raise ImportError("缺少 " + "、".join(absent))
            except (ImportError, OSError) as exc:
                failed = True
                action = ("检查便携包版本及完整性，或在源码环境运行对应视频命令。"
                          if frozen else "检查本地源码文件是否齐全，再运行本检查。")
                lines.append(f"[阻碍] {label}不可导入（{exc}）。{action}")
            else:
                lines.append(f"[正常] {label}入口可导入。")

    output_lines, output_failed = _check_output(root, output)
    lines.extend(output_lines)
    failed |= output_failed

    if frozen:
        lines.append("[边界] 便携包的视觉功能从主界面「视频训练」使用；不提供源码的 "
                     "python -m wwguide.rl 命令，不包含 Torch/PPO 或 Torch 实时策略训练。")
    else:
        available = _probe_torch()
        state = {True: "找到包（未导入验证）", False: "未找到包", None: "未确认"}[available]
        lines.append(f"[可选] Torch：{state}。纯视觉训练不需要 Torch。"
                     "仅需要 PPO 或 Torch 实时策略训练时，在支持 PyTorch 的源码环境"
                     "按 requirements-rl.txt 安装（python -m pip install -r requirements-rl.txt）。")

    lines.extend(("", "视频环境结果：" + ("有阻碍，仅影响上述视频检查项目。" if failed
                                      else "基础就绪，可以准备一份有真实授权的本地清单。"),
                  "没有读取清单、打开或解码录像、截图、联网或运行训练。纯环境检查不需要任何素材。"))
    return lines, failed
