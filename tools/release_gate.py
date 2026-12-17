"""Static, read-only checks for a pristine Windows portable release."""
from __future__ import annotations

import os
from pathlib import Path
import stat
import types


RELEASE_DOCS = ("CUSTOM_AXIS.md", "RL.md", "VIDEO_TRAINING.md", "LIVE_CHECK.md")
FROZEN_MODULES = (
    "wwguide.vision.portrait_refine",
    "wwguide.vision.party_check",
    "wwguide.rl.demo",
    "wwguide.rl.live_data",
    "wwguide.rl.evaluation",
    "wwguide.rl.numpy_policy",
    "wwguide.rl.archive",
    "wwguide.file_io",
    "wwguide.demo_doctor",
    "wwguide.ui.demo_status",
    "wwguide.rl.video_manifest",
    "wwguide.rl.video_dataset",
    "wwguide.rl.visual_pretrain",
    "wwguide.rl.hud_world_model",
    "wwguide.rl.video_smoke",
    "wwguide.ui.video_training",
    "wwguide.video_doctor",
    "wwguide.offline_cli",
)
FORBIDDEN_MODULES = frozenset({"torch", "torchvision", "torchaudio"})
PRIVATE_SUFFIXES = frozenset({
    ".png", ".jpg", ".jpeg", ".bmp", ".webp", ".gif",
    ".mp4", ".mkv", ".mov", ".avi", ".webm", ".m4v", ".flv",
    ".wav", ".mp3", ".m4a", ".flac", ".ogg",
    ".jsonl", ".pt", ".ckpt", ".safetensors", ".npz",
})
PORTABLE_ENTRIES = frozenset({
    "_internal", "assets", "data", "docs", "Start-Check.cmd", "Axis-Tool.cmd",
    "Offline-Rehearsal.cmd", "Party-Check.cmd", "Sample-Check.cmd", "README.md", "LICENSE", "THIRD_PARTY_NOTICES.md",
    "BUILD_INFO.json", "RELEASE_CHECK.json",
})


def check_source_files(root: Path) -> list[str]:
    return [f"构建源码缺少 {name}。" for name in FROZEN_MODULES
            if not root.joinpath(*name.split(".")).with_suffix(".py").is_file()]


def _linked(path: Path) -> bool:
    meta = path.lstat()
    return (path.is_symlink() or bool(getattr(meta, "st_file_attributes", 0)
                                   & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)))


def check_public_files(package: Path, exe_name: str) -> list[str]:
    """Don't follow linked or junction directories even in a broken candidate."""
    issues = []
    allowed = PORTABLE_ENTRIES | {exe_name}
    required = set(RELEASE_DOCS)
    for entry in sorted(package.iterdir()):
        if entry.name not in allowed:
            issues.append(f"干净包根目录含非预期项目：{entry.name}")
    for name in sorted(required):
        if not (package / "docs" / name).is_file():
            issues.append(f"干净包缺少发布说明：docs/{name}")
    for base, directories, files in os.walk(package, topdown=True, followlinks=False):
        here = Path(base)
        for name in sorted(directories):
            path = here / name
            if _linked(path):
                issues.append(f"干净包包含链接目录：{path.relative_to(package)}")
                directories.remove(name)
            elif name.lower() in FORBIDDEN_MODULES:
                issues.append(f"干净包意外包含重依赖目录：{path.relative_to(package)}")
                directories.remove(name)
        for name in sorted(files):
            path = here / name
            relative = path.relative_to(package)
            if _linked(path):
                issues.append(f"干净包包含链接文件：{relative}")
            elif path.suffix.lower() in PRIVATE_SUFFIXES:
                issues.append(f"干净包包含不应分发的图片、录像、录制或模型：{relative}")
            elif relative.parent == Path("docs") and name not in required:
                issues.append(f"干净包包含不在白名单的说明：{relative}")
    return issues


def _opened_pyz(exe: Path):
    from PyInstaller.archive.readers import CArchiveReader

    archive = CArchiveReader(str(exe))
    name = next((key for key in archive.toc if key.lower().endswith(".pyz")), None)
    if name is None:
        raise ValueError("EXE 中没有 PYZ 模块表")
    return archive.open_embedded_archive(name)


def check_frozen_modules(exe: Path) -> list[str]:
    """Check presence and readable code without importing or executing it."""
    try:
        pyz = _opened_pyz(exe)
    except Exception as exc:
        return [f"无法读取冻结模块表（需同系列 Python/PyInstaller）：{exc}"]
    issues = []
    for name in FROZEN_MODULES:
        if name not in pyz.toc:
            issues.append(f"冻结包缺少模块：{name}")
            continue
        try:
            if not isinstance(pyz.extract(name), types.CodeType):
                issues.append(f"冻结模块不是可读代码：{name}")
        except Exception as exc:
            issues.append(f"冻结模块不能提取：{name}（{exc}）")
    for name in sorted(FORBIDDEN_MODULES):
        if name in pyz.toc or any(key.startswith(name + ".") for key in pyz.toc):
            issues.append(f"冻结包意外包含重依赖模块：{name}")
    return issues


def clean_windows_env(base: dict | None = None) -> dict:
    """Keep standard host variables, but no installed Python or Tcl search paths."""
    base = dict(os.environ) if base is None else base
    result = {}
    for key, value in base.items():
        name = key.upper()
        if name in {"TCL_LIBRARY", "TK_LIBRARY", "VIRTUAL_ENV", "CONDA_PREFIX", "CONDA_DEFAULT_ENV",
                    "PIP_CONFIG_FILE", "PYTHONEXECUTABLE", "__PYVENV_LAUNCHER__"}:
            continue
        if name.startswith(("PYTHON", "PYINSTALLER", "_PYI_")):
            continue
        result[name] = value
    windows = Path(result.get("SYSTEMROOT", r"C:\Windows"))
    result["SYSTEMROOT"] = str(windows)
    result["PATH"] = ";".join((str(windows / "System32"), str(windows)))
    return result
