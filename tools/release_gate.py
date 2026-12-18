"""Static, read-only checks for a pristine Windows portable release."""
from __future__ import annotations

from dataclasses import dataclass, field
import dis
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import types


LEGACY_RELEASE_DOCS = ("CUSTOM_AXIS.md", "RL.md", "VIDEO_TRAINING.md", "LIVE_CHECK.md")
RELEASE_DOCS = (*LEGACY_RELEASE_DOCS, "RELEASE_INTEGRITY.md", "PRACTICE.md", "MANUAL.md",
                "PARTY_CHECK.md", "VIDEO_MANIFEST.md", "VIDEO_SMOKE.md", "LIVE_TRAINING_GATE.md")
BUILD_SCHEMA = 2
BUILD_INFO = "BUILD_INFO.json"
RELEASE_REPORT = "RELEASE_CHECK.json"
INVENTORY_EXCLUSIONS = {BUILD_INFO, RELEASE_REPORT}
CAPABILITIES = ("first_run_check", "offline_tools", "party_check", "sample_check",
                "video_doctor", "demo_doctor", "release_gate")
DEPENDENCIES = ("mss", "numpy", "opencv-python", "pyinstaller-hooks-contrib")
LAUNCHERS = ("Start-Check.cmd", "Axis-Tool.cmd", "Offline-Rehearsal.cmd",
             "Party-Check.cmd", "Sample-Check.cmd")
ROOT_DOCS = ("README.md", "LICENSE", "THIRD_PARTY_NOTICES.md")
CLEAN_DATA = {"data/roster", "data/templates", "data/user"}
VERSION_PATTERN = r"[0-9]+(?:\.[0-9]+)+(?:[A-Za-z0-9.+!-]*)"
FROZEN_MODULES = (
    "wwguide.practice",
    "wwguide.lessons",
    "wwguide.team_library",
    "wwguide.ui.team_picker",
    "wwguide.practice_card",
    "wwguide.ui.overview",
    "wwguide.ui.practice_room",
    "wwguide.ui.practice_stage",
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
# Only the original workbench artwork is shipped inside the frozen app.
# Both location and content must match. User screenshots remain excluded.
UI_ART = {
    "tide.png": "1725d0bbdd3aff4aa952f60fd89c3d63296e9d9b77ef9499477785f52ad5d6f2",
    "wwguide.png": "747842b1112da9986b0fd43a18fa76945d5c6f4cede9a10c70e0959c6aea992f",
}
PORTABLE_ENTRIES = frozenset({
    "_internal", "assets", "data", "docs", *LAUNCHERS, *ROOT_DOCS, *INVENTORY_EXCLUSIONS,
})


def check_source_files(root: Path) -> list[str]:
    return [f"构建源码缺少 {name}。" for name in FROZEN_MODULES
            if not root.joinpath(*name.split(".")).with_suffix(".py").is_file()]


@dataclass
class PackageContents:
    files: dict[str, Path] = field(default_factory=dict)
    directories: set[str] = field(default_factory=set)
    issues: list[str] = field(default_factory=list)


def is_linked(meta: os.stat_result) -> bool:
    return (stat.S_ISLNK(meta.st_mode) or bool(getattr(meta, "st_file_attributes", 0)
                                             & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)))


def scan_package(package: Path) -> PackageContents:
    """Record regular payload files without following links or junctions."""
    contents = PackageContents()
    meta = package.lstat()
    if is_linked(meta) or not stat.S_ISDIR(meta.st_mode):
        contents.issues.append("发布包路径必须是常规目录。")
        return contents
    pending = [package]
    while pending:
        for path in sorted(pending.pop().iterdir()):
            relative = path.relative_to(package).as_posix()
            meta = path.lstat()
            if is_linked(meta):
                contents.issues.append(f"干净包包含链接或重解析点：{relative}")
            elif stat.S_ISDIR(meta.st_mode):
                contents.directories.add(relative)
                pending.append(path)
            elif stat.S_ISREG(meta.st_mode):
                contents.files[relative] = path
            else:
                contents.issues.append(f"干净包包含非常规文件：{relative}")
    return contents


def check_data(contents: PackageContents) -> list[str]:
    issues = [f"缺少常规目录：{name}" for name in sorted({"data", *CLEAN_DATA} - contents.directories)]
    for name in sorted(contents.directories - CLEAN_DATA):
        if name.startswith("data/"):
            issues.append(f"发布包包含非预期的数据目录：{name}")
    roster_found = False
    for name in sorted(contents.files):
        if not name.startswith("data/"):
            continue
        entry = PurePosixPath(name)
        if entry.parent.as_posix() == "data/roster" and entry.suffix == ".json":
            roster_found = True
        elif name not in {"data/roster/SCHEMA.md", "data/templates/README.md"}:
            issues.append(f"发布包包含非预期的数据项：{name}")
    if not roster_found:
        issues.append("发布包没有角色 JSON。")
    return issues


def check_public_files(contents: PackageContents, exe_name: str, *, legacy: bool = False) -> list[str]:
    issues = []
    allowed = PORTABLE_ENTRIES | {exe_name}
    docs = {f"docs/{name}" for name in (LEGACY_RELEASE_DOCS if legacy else RELEASE_DOCS)}
    for name in sorted(docs - contents.files.keys()):
        issues.append(f"干净包缺少发布说明：{name}")
    for name in sorted(set(contents.files) | contents.directories):
        entry = PurePosixPath(name)
        if entry.parts[0] not in allowed:
            if len(entry.parts) == 1:
                issues.append(f"干净包根目录含非预期项目：{name}")
        elif name in contents.directories and entry.name.lower() in FORBIDDEN_MODULES:
            issues.append(f"干净包意外包含重依赖目录：{name}")
        elif name in contents.files and entry.suffix.lower() in PRIVATE_SUFFIXES:
            if (name == f"_internal/art/{entry.name}" and entry.name in UI_ART
                    and sha256(contents.files[name]) == UI_ART[entry.name]):
                continue
            issues.append(f"干净包包含不应分发的图片、录像、录制或模型：{name}")
        elif name.startswith("docs/") and name not in docs:
            issues.append(f"干净包包含不在白名单的说明：{name}")
        elif not legacy and name.startswith("assets/") and name != "assets/wwguide.ico":
            issues.append(f"干净包包含非预期的资源：{name}")
        elif not legacy and len(entry.parts) == 1:
            is_directory = name in contents.directories
            if is_directory != (name in {"_internal", "assets", "data", "docs"}):
                issues.append(f"干净包根目录项目类型有误：{name}")
    return issues


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def payload_files(contents: PackageContents) -> dict[str, Path]:
    return {name: path for name, path in contents.files.items() if name not in INVENTORY_EXCLUSIONS}


def _valid_digest(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _valid_relative(name: str) -> bool:
    return (not any(char in name for char in '\\:"<>|?*')
            and all(part not in {"", ".", ".."} and part == part.rstrip(". ")
                    for part in name.split("/"))
            and not any(ord(char) < 32 for char in name))


def _valid_version(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(VERSION_PATTERN, value) is not None


def _unique_object(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("构建记录含重复 JSON 字段")
        result[key] = value
    return result


def read_build_info(raw: bytes) -> dict:
    info = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object)
    if not isinstance(info, dict) or type(info.get("schema")) is not int or info["schema"] not in (1, BUILD_SCHEMA):
        raise ValueError("BUILD_INFO.json 版本或结构无效")
    return info


def check_build_info(info: dict, contents: PackageContents, exe_name: str) -> list[str]:
    """Require the current package contract even when manifest fields are absent."""
    issues = []
    if info.get("source_status") != "clean":
        issues.append("构建来源未经验证：需要干净、可追溯的 Git 工作区。")
    commit = info.get("source_commit")
    if not isinstance(commit, str) or not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", commit):
        issues.append("构建记录缺少完整的源 Git 提交哈希。")
    for key in ("app_version", "build_python", "pyinstaller"):
        if not _valid_version(info.get(key)):
            issues.append(f"构建记录中的 {key} 版本无效。")
    if info.get("build_platform") != "win32" or info.get("build_architecture") not in (
            "AMD64", "ARM64", "x86", "x86_64", "aarch64", "i386", "i686"):
        issues.append("构建记录缺少有效的 Windows 平台及架构。")
    deps = info.get("dependency_versions")
    for name in DEPENDENCIES:
        if not isinstance(deps, dict) or not _valid_version(deps.get(name)):
            issues.append(f"构建记录缺少有效的依赖版本：{name}")
    for name in CAPABILITIES:
        if type(info.get(name)) is not int or info[name] != 1:
            issues.append(f"构建记录缺少必需能力：{name}")

    required = {*LAUNCHERS, *ROOT_DOCS, "assets/wwguide.ico", "data/roster/SCHEMA.md", "data/templates/README.md"}
    for name in sorted(required - contents.files.keys()):
        issues.append(f"干净包缺少必需文件：{name}")
    if _valid_version(info.get("build_python")):
        major, minor, *_ = info["build_python"].split(".")
        if not {f"_internal/python{major}{minor}.dll", f"_internal/python{major}{minor}t.dll"} & contents.files.keys():
            issues.append("干净包缺少与构建 Python 版本匹配的运行库。")

    recorded = info.get("files")
    if (not isinstance(recorded, dict) or not recorded
            or any(not _valid_relative(name) or not _valid_digest(digest) for name, digest in recorded.items())):
        return [*issues, "构建记录缺少有效的分发文件 SHA-256 清单。"]
    if recorded.keys() & INVENTORY_EXCLUSIONS:
        issues.append("分发文件清单必须排除构建记录和验收报告自身。")
    if recorded.get(exe_name) != info.get("exe_sha256") or not _valid_digest(info.get("exe_sha256")):
        issues.append("构建记录中的 EXE SHA-256 与文件清单不一致。")
    actual = payload_files(contents)
    for name in sorted(recorded.keys() - actual.keys() - INVENTORY_EXCLUSIONS):
        issues.append(f"分发文件缺失：{name}")
    for name in sorted(actual.keys() - recorded.keys()):
        issues.append(f"分发文件未列入清单：{name}")
    if not issues:
        for name, path in sorted(actual.items()):
            if sha256(path) != recorded[name]:
                issues.append(f"分发文件 SHA-256 不一致：{name}")
    return issues


def _opened_pyz(exe: Path):
    from PyInstaller.archive.readers import CArchiveReader

    archive = CArchiveReader(str(exe))
    name = next((key for key in archive.toc if key.lower().endswith(".pyz")), None)
    if name is None:
        raise ValueError("EXE 中没有 PYZ 模块表")
    return archive.open_embedded_archive(name)


def _frozen_version(pyz) -> str:
    code = pyz.extract("wwguide")
    if not isinstance(code, types.CodeType):
        raise ValueError("wwguide 冻结包不是可读代码")
    versions = []
    previous = None
    for instruction in dis.get_instructions(code):
        if instruction.opname == "STORE_NAME" and instruction.argval == "__version__":
            if previous is None or previous.opname != "LOAD_CONST" or not isinstance(previous.argval, str):
                raise ValueError("wwguide 冻结包版本不是字符串常量")
            versions.append(previous.argval)
        previous = instruction
    if len(versions) != 1:
        raise ValueError("wwguide 冻结包缺少唯一的应用版本")
    return versions[0]


def check_frozen_modules(exe: Path, *, expected_version: str | None = None) -> list[str]:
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
    if expected_version is not None:
        try:
            version = _frozen_version(pyz)
        except Exception as exc:
            issues.append(f"无法读取冻结的应用版本：{exc}")
        else:
            if version != expected_version:
                issues.append(f"冻结的应用版本 {version} 与构建记录 {expected_version} 不一致。")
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
