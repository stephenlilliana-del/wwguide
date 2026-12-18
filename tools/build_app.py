"""把 wwguide 打包成独立的 Windows 程序（PyInstaller onedir）。

用法：
    pip install pyinstaller
    python tools/build_app.py
    发布验收环境见 docs/RELEASE_INTEGRITY.md。

产物：dist/鸣潮手搓练习辅助/鸣潮手搓练习辅助.exe
      角色库和头像模板放在 exe 旁边的 data/ 里，可以直接改、按 F9 存的新模板也写在这里。
"""

from __future__ import annotations

import argparse
import ast
import importlib.metadata
import json
import os
import platform
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

if __package__:
    from tools.release_gate import (BUILD_INFO, BUILD_SCHEMA, CAPABILITIES, DEPENDENCIES,
                                    RELEASE_DOCS, RELEASE_REPORT, ROOT_DOCS,
                                    check_source_files, is_linked, payload_files, scan_package, sha256)
else:  # python tools/build_app.py
    from release_gate import (BUILD_INFO, BUILD_SCHEMA, CAPABILITIES, DEPENDENCIES,
                              RELEASE_DOCS, RELEASE_REPORT, ROOT_DOCS,
                              check_source_files, is_linked, payload_files, scan_package, sha256)

ROOT = Path(__file__).resolve().parents[1]
APP_NAME = "鸣潮手搓练习辅助"
ICON = ROOT / "assets" / "wwguide.ico"
BUILD_REQUIREMENTS = "requirements-build-windows-x64.txt"
BUILD_PYTHON = "3.11.18"

# Tcl/Tk 8.6 gallery assets verified against the PyInstaller collection source.
TK_GALLERY_SHA256 = {
    "logo100.gif": "72f6b34d3c8f424ff0a290a793fcfbf34fd5630a916cd02e0a5dda0144b5957f",
    "logo64.gif": "138c240382304f350383b02ed56c69103a9431c0544eb1ec5dcd7dec7a555dd9",
    "logoLarge.gif": "0f404764d07a6ae2ef9e1e0e8eaac278b7d488d61cf1c084146f2f33b485f2ed",
    "logoMed.gif": "4d0bd3228ab4cc3e5159f4337be969ec7b7334e265c99b7633e3daf3c3fcfb62",
    "pwrdLogo100.gif": "bcc0e6458249433e8cba6c58122b7c0efa9557cbc8fb5f9392eed5d2579fc70b",
    "pwrdLogo150.gif": "5fc25c30aee76477f1c4e922931cc806823df059525583ff5705705d9e913c1c",
    "pwrdLogo175.gif": "62866e95501c436b329a15432355743c6efd64a37cfb65bcece465ab63ecf240",
    "pwrdLogo200.gif": "bad9116386343f4a4c394bdb87146e49f674f687d52bb847bd9e8198fda382cc",
    "pwrdLogo75.gif": "462a8ff8fd051a8100e8c6c086f497e4056ace5b20b44791f4aab964b010a448",
    "tai-ku.gif": "e538f8f4934ca6e1ce29416d292171f28e67da6c72ed9d236ba42f37445ea41e",
}


def omit_tk_gallery_images(datas: list[tuple[str, str, str]]) -> list[tuple[str, str, str]]:
    """Drop verified Tk artwork from the input to PyInstaller's COLLECT stage."""
    kept = []
    for dest, source, kind in datas:
        directory, _, name = dest.replace("\\", "/").rpartition("/")
        expected = TK_GALLERY_SHA256.get(name) if directory == "_tk_data/images" else None
        if kind == "DATA" and expected and sha256(Path(source)) == expected:
            continue
        kept.append((dest, source, kind))
    return kept


def _check_copy_source(path: Path) -> None:
    current = ROOT
    for part in path.relative_to(ROOT).parts:
        current /= part
        meta = current.lstat()
        if is_linked(meta) or not (stat.S_ISREG(meta.st_mode) or stat.S_ISDIR(meta.st_mode)):
            raise ValueError(f"分发来源不是常规文件或目录：{current.relative_to(ROOT).as_posix()}")


def copy_data(dist: Path, *, include_local_assets: bool) -> None:
    """只带运行时要用的数据（不带 research 素材和测试回归帧）。"""
    data_out = dist / "data"
    roster_out = data_out / "roster"
    templates_out = data_out / "templates"
    for target in (roster_out, templates_out):
        target.mkdir(parents=True, exist_ok=False)

    def copy(source: Path, target: Path) -> None:
        if not include_local_assets:
            _check_copy_source(source)
        shutil.copy2(source, target)

    roster = ROOT / "data" / "roster"
    templates = ROOT / "data" / "templates"
    if not include_local_assets:
        _check_copy_source(roster)
        _check_copy_source(templates)
    for path in sorted(roster.iterdir()):
        if path.suffix == ".json" or path.name == "SCHEMA.md":
            copy(path, roster_out / path.name)
    for path in sorted(templates.iterdir()):
        if (include_local_assets and path.suffix == ".png") or path.name == "README.md":
            copy(path, templates_out / path.name)
    user_out = data_out / "user"
    user_out.mkdir(parents=True, exist_ok=True)
    sample_axis = ROOT / "data" / "user" / "sample-axis.txt"
    if include_local_assets and sample_axis.exists():
        copy(sample_axis, user_out / sample_axis.name)
    docs_out = dist / "docs"
    docs_out.mkdir(parents=True, exist_ok=True)
    for name in RELEASE_DOCS:
        source = ROOT / "docs" / name
        if source.exists():
            copy(source, docs_out / name)
    for name in ROOT_DOCS:
        src = ROOT / ("PORTABLE.md" if name == "README.md" else name)
        if src.exists():
            copy(src, dist / name)
    icon_out = dist / "assets"
    icon_out.mkdir(parents=True, exist_ok=True)
    copy(ICON, icon_out / ICON.name)
    write_start_check(dist)
    write_offline_launchers(dist)


def write_start_check(dist: Path) -> None:
    # Check for incomplete copies before the frozen bootloader starts Python.
    helper = (
        '@echo off\r\n'
        'setlocal\r\n'
        'chcp 65001 >nul\r\n'
        'if not exist "%~dp0鸣潮手搓练习辅助.exe" goto noexe\r\n'
        'if not exist "%~dp0_internal\\python{major}{minor}.dll" if not exist "%~dp0_internal\\python{major}{minor}t.dll" goto nodll\r\n'
        'if /i "%~1"=="--check-files" goto checked\r\n'
        'if "%~1"=="" goto interactive\r\n'
        '"%~dp0鸣潮手搓练习辅助.exe" --doctor --check-gui %*\r\n'
        'exit /b %errorlevel%\r\n'
        '\r\n'
        ':interactive\r\n'
        'start "" "%~dp0鸣潮手搓练习辅助.exe" --doctor --check-gui\r\n'
        'if errorlevel 1 goto failed\r\n'
        'exit /b 0\r\n'
        '\r\n'
        ':checked\r\n'
        'echo [正常] EXE 与 Python 运行库已找到。\r\n'
        'exit /b 0\r\n'
        '\r\n'
        ':noexe\r\n'
        'echo 找不到 EXE。请将整个程序文件夹完整解压到「文档」等可写位置，再运行本检查。\r\n'
        'goto failed\r\n'
        '\r\n'
        ':nodll\r\n'
        'echo 找不到 _internal 运行库。请将整个程序文件夹完整解压，再运行本检查。\r\n'
        '\r\n'
        ':failed\r\n'
        'if "%~1"=="" pause\r\n'
        'exit /b 1\r\n'
    )
    helper = helper.format(major=sys.version_info.major, minor=sys.version_info.minor)
    (dist / "Start-Check.cmd").write_bytes(helper.encode("utf-8"))

def write_offline_launchers(dist: Path) -> None:
    shim = (
        '@echo off\r\n'
        'setlocal DisableDelayedExpansion\r\n'
        'chcp 65001 >nul\r\n'
        'if not exist "%~dp0Start-Check.cmd" goto incomplete\r\n'
        'call "%~dp0Start-Check.cmd" --check-files >nul\r\n'
        'if errorlevel 1 goto incomplete\r\n'
        'if not defined TEMP goto no_temp\r\n'
        'set "scratch=%TEMP%\\wwguide-offline-%RANDOM%-%RANDOM%"\r\n'
        'mkdir "%scratch%" 2>nul\r\n'
        'if errorlevel 1 goto no_temp\r\n'
        '"%~dp0{app}.exe" {mode} --report "%scratch%\\report.txt" %*\r\n'
        'set "rc=%errorlevel%"\r\n'
        'if not exist "%scratch%\\report.txt" goto no_report\r\n'
        'type "%scratch%\\report.txt"\r\n'
        'del "%scratch%\\report.txt"\r\n'
        'rmdir "%scratch%" 2>nul\r\n'
        'exit /b %rc%\r\n'
        '\r\n'
        ':no_report\r\n'
        'rmdir "%scratch%" 2>nul\r\n'
        'echo 离线工具没生成报告。请先完整解压，再运行 Start-Check.cmd。\r\n'
        'exit /b 2\r\n'
        '\r\n'
        ':incomplete\r\n'
        'echo 找不到程序文件或运行库。请完整解压整个程序文件夹，并运行 Start-Check.cmd。\r\n'
        'exit /b 1\r\n'
        '\r\n'
        ':no_temp\r\n'
        'echo 无法在 TEMP 新建诊断目录。请检查 TEMP 位置或写权限。\r\n'
        'exit /b 1\r\n'
    )
    for name, mode in (("Offline-Rehearsal.cmd", "--rehearsal"),
                       ("Axis-Tool.cmd", "--axis-tool"), ("Party-Check.cmd", "--party-check"),
                       ("Sample-Check.cmd", "--sample-check")):
        (dist / name).write_bytes(shim.format(app=APP_NAME, mode=mode).encode("utf-8"))


def _app_version() -> str:
    try:
        tree = ast.parse((ROOT / "wwguide" / "__init__.py").read_text(encoding="utf-8"))
        for node in tree.body:
            if isinstance(node, ast.Assign) and any(
                    isinstance(target, ast.Name) and target.id == "__version__" for target in node.targets):
                if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                    return node.value.value
    except (OSError, SyntaxError, UnicodeError):
        pass
    return "unknown"


def git_source(root: Path, *, staging: Path | None = None) -> tuple[str | None, str]:
    """Identify this checkout without writing Git metadata or recording host paths."""
    git = ["git", "--no-optional-locks", "-C", str(root)]
    try:
        revision = subprocess.check_output(
            [*git, "rev-parse", "--show-prefix", "--verify", "HEAD^{commit}"],
            stderr=subprocess.DEVNULL, timeout=15).splitlines()
        if len(revision) != 2 or revision[0]:
            return None, "unavailable"
        commit = revision[1].decode("ascii")
        excluded = []
        if staging is not None and staging.is_relative_to(root):
            excluded.append(f":(exclude,top,literal){staging.relative_to(root).as_posix()}")
        changes = subprocess.check_output(
            [*git, "status", "--porcelain=v1", "--untracked-files=all", "--", ".", *excluded],
            stderr=subprocess.DEVNULL, timeout=15)
        if not changes:
            # Local ignore rules must not hide files the build will read or distribute.
            inputs = (*ROOT_DOCS, *(f"docs/{name}" for name in RELEASE_DOCS), BUILD_REQUIREMENTS,
                      "assets/wwguide.ico", "data/roster/SCHEMA.md", "data/templates/README.md", ":(glob)data/roster/*.json",
                      "PORTABLE.md", "wwguide/practice_card.html", ":(glob)wwguide/**/*.py")
            changes = subprocess.check_output(
                [*git, "ls-files", "--others", "--ignored", "--exclude-standard", "--", *inputs, *excluded],
                stderr=subprocess.DEVNULL, timeout=15)
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return None, "unavailable"
    return commit, "dirty" if changes else "clean"


def verify_build_environment(root: Path) -> dict[str, str]:
    """Check the isolated interpreter and the exact set from the wheel lock."""
    if (sys.platform != "win32" or platform.machine().upper() != "AMD64" or sys.maxsize <= 2**32
            or platform.python_implementation() != "CPython" or platform.python_version() != BUILD_PYTHON):
        raise ValueError(f"需要 Windows x64 CPython {BUILD_PYTHON}。")
    if sys.prefix == sys.base_prefix:
        raise ValueError("需要独立的构建虚拟环境。")

    pinned = {}
    for raw in (root / BUILD_REQUIREMENTS).read_text(encoding="utf-8").splitlines():
        line = raw.partition("#")[0].strip()
        if not line:
            continue
        match = re.fullmatch(r"([a-z0-9-]+)==(\S+)\s+--hash=sha256:[0-9a-f]{64}", line)
        if not match or match[1] in pinned:
            raise ValueError(f"依赖锁定文件含无效或重复条目：{line}")
        pinned[match[1]] = match[2]
    if not {"pyinstaller", *DEPENDENCIES} <= pinned.keys():
        raise ValueError("依赖锁定文件缺少构建所需的版本。")

    installed = {}
    for dist in importlib.metadata.distributions():
        name = re.sub(r"[-_.]+", "-", dist.metadata.get("Name", "").lower())
        if not name or name in installed:
            raise ValueError("构建虚拟环境含无效或重复的依赖元数据。")
        installed[name] = dist.version
    mismatches = [f"{name}：需要 {version}，检测到 {installed.get(name, '未安装')}"
                  for name, version in pinned.items() if installed.get(name) != version]
    extras = sorted(installed.keys() - pinned.keys())
    if extras:
        mismatches.append("锁定列表之外的依赖：" + ", ".join(extras))
    if mismatches:
        raise ValueError("\n".join(mismatches))
    return installed


def write_build_info(staged: Path, *, include_local_assets: bool, pyinstaller_version: str,
                     source_commit: str | None, source_status: str,
                     verified_environment: dict[str, str] | None = None) -> None:
    exe_name = f"{APP_NAME}.exe"
    if verified_environment is None:
        dependency_versions = {}
        for package in DEPENDENCIES:
            try:
                dependency_versions[package] = importlib.metadata.version(package)
            except importlib.metadata.PackageNotFoundError:
                dependency_versions[package] = "not installed"
    else:
        dependency_versions = {name: version for name, version in sorted(verified_environment.items())
                               if name != "pyinstaller"}
    info = {
        "schema": BUILD_SCHEMA,
        "source_commit": source_commit,
        "source_status": source_status,
        "app_version": _app_version(),
        "build_python": platform.python_version(),
        "build_platform": sys.platform,
        "build_architecture": platform.machine(),
        "pyinstaller": pyinstaller_version,
        "dependency_versions": dependency_versions,
        "local_assets": include_local_assets,
        **dict.fromkeys(CAPABILITIES, 1),
    }
    if include_local_assets:
        info["exe_sha256"] = sha256(staged / exe_name)
    else:
        contents = scan_package(staged)
        if contents.issues:
            raise ValueError("\n".join(contents.issues))
        files = {name: sha256(path) for name, path in sorted(payload_files(contents).items())}
        info["files"] = files
        info["exe_sha256"] = files[exe_name]
    with (staged / BUILD_INFO).open("x", encoding="utf-8", newline="\n") as handle:
        json.dump(info, handle, indent=2, ensure_ascii=False)
        handle.write("\n")


def build(output_root: Path | None = None, *, include_local_assets: bool = False,
          verify: bool = False) -> int:
    if verify and include_local_assets:
        print("干净包验收不能与加入本机素材同时使用。")
        return 1
    output_root = (output_root or ROOT / "dist").resolve()
    dist = output_root / APP_NAME
    if dist.exists() or dist.is_symlink():
        print(f"保留现有程序及用户数据：{dist}。请通过 --output-dir 指定新的输出目录。")
        return 1
    if not ICON.exists():
        print(f"找不到图标: {ICON}")
        return 1

    if verify:
        missing = check_source_files(ROOT)
        if missing:
            for problem in missing:
                print(problem)
            return 1
    source_commit, source_status = git_source(ROOT)
    if verify and source_status != "clean":
        print(f"构建来源未验证（{source_status}）。请从干净的 Git 工作区运行 --verify。")
        return 1
    verified_environment = None
    if verify:
        try:
            verified_environment = verify_build_environment(ROOT)
        except (OSError, ValueError) as exc:
            print(f"构建环境验收失败：{exc}\n安装步骤见 docs/RELEASE_INTEGRITY.md。")
            return 1
    try:
        import PyInstaller
    except ImportError:
        print("缺少 PyInstaller：pip install pyinstaller")
        return 1
    python = [sys.executable, "-E", "-s"] if verify else [sys.executable]
    output_root.mkdir(parents=True, exist_ok=True)
    # Build privately on the destination volume before making the complete
    # bundle visible. PyInstaller must never clean an installed application.
    with tempfile.TemporaryDirectory(prefix=".wwguide-build-", dir=output_root) as folder:
        work = Path(folder)
        stage_root = work / "out"
        cmd = [
            *python, "-m", "PyInstaller",
            "--distpath", str(stage_root),
            "--workpath", str(work),
            str(ROOT / "tools" / "windows.spec"),
        ]
        print("打包中…")
        env = {**os.environ, "PYINSTALLER_CONFIG_DIR": str(work / "cache")}
        result = subprocess.run(cmd, cwd=ROOT, env=env)
        if result.returncode != 0:
            print("打包失败")
            return result.returncode

        staged = stage_root / APP_NAME
        if not (staged / f"{APP_NAME}.exe").is_file():
            print("构建未生成预期的可执行文件")
            return 1
        try:
            copy_data(staged, include_local_assets=include_local_assets)
            final_commit, final_status = git_source(ROOT, staging=work)
            if final_commit != source_commit:
                source_status = "changed" if source_commit and final_commit else "unavailable"
            elif source_status == "clean":
                source_status = final_status
            if verify and source_status != "clean":
                print(f"构建期间无法确认源 Git 提交与工作区状态（{source_status}）；未生成可交付目录。")
                return 1
            write_build_info(staged, include_local_assets=include_local_assets,
                             pyinstaller_version=str(getattr(PyInstaller, "__version__", "unknown")),
                             source_commit=source_commit, source_status=source_status,
                             verified_environment=verified_environment)
        except (OSError, ValueError) as exc:
            print(f"无法完成分发文件与构建记录：{exc}")
            return 1
        if source_status != "clean":
            print(f"构建来源未验证（{source_status}）；此产物仅供本地使用。")
        if verify:
            print("发布前离线验收…", flush=True)
            checked = subprocess.run(
                [*python, "-m", "tools.check_release",
                 "--report", str(staged / RELEASE_REPORT), "--package", str(staged)],
                cwd=ROOT)
            if checked.returncode:
                print("离线验收失败，未生成可交付目录。")
                return checked.returncode
        if dist.exists() or dist.is_symlink():
            print(f"输出目录已出现，不覆盖：{dist}")
            return 1
        # Windows rename refuses existing destinations, including a concurrent build.
        try:
            staged.rename(dist)
        except FileExistsError:
            print(f"输出目录已出现，不覆盖：{dist}")
            return 1
    exe = dist / f"{APP_NAME}.exe"
    print(f"完成: {exe}")
    print(f"大小: {sum(p.stat().st_size for p in dist.rglob('*') if p.is_file()) / 1024 / 1024:.1f} MB")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="打包本地版；不会覆盖现有安装。")
    parser.add_argument("--output-dir", type=Path, help="目标父目录（默认为 dist）")
    assets = parser.add_mutually_exclusive_group()
    assets.add_argument("--include-local-assets", dest="include_local_assets", action="store_true",
                        help="仅供个人使用：加入本机头像截图和可编辑示例轴，不适合直接分享")
    assets.add_argument("--without-local-assets", dest="include_local_assets", action="store_false",
                        help="不复制本机头像截图和可编辑示例轴（默认；保留旧命令兼容性）")
    parser.add_argument("--verify", action="store_true",
                        help="使用锁定的 Windows 构建环境并离线验收干净包；失败则不生成目标目录")
    parser.set_defaults(include_local_assets=False)
    args = parser.parse_args(argv)
    return build(args.output_dir, include_local_assets=args.include_local_assets,
                 verify=args.verify)


if __name__ == "__main__":
    raise SystemExit(main())
