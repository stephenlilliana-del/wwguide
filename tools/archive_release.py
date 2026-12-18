"""Create a portable ZIP, curated source ZIP, practice cards and SHA256SUMS.

Run against a pristine, verified package using the isolated build interpreter.
All outputs are staged outside the package. Nothing is uploaded or replaced.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import tempfile
from zipfile import ZIP_DEFLATED, ZipFile

from tools.build_app import APP_NAME, ROOT, git_source
from tools.check_release import check_package
from tools.release_gate import BUILD_INFO, RELEASE_REPORT, read_build_info, scan_package, sha256
from wwguide import __version__
from wwguide.lessons import LESSONS
from wwguide.practice import Track
from wwguide.practice_card import save_card
from wwguide.roster.loader import load_roster


SOURCE_ROOT = {
    ".gitignore", "LICENSE", "README.md", "README.en.md", "CHANGELOG.md", "CONTRIBUTING.md",
    "THIRD_PARTY_NOTICES.md", "PROJECT_VARIANT.txt", "run.bat", "PORTABLE.md",
    "requirements-build-windows-x64.txt", "requirements.txt", "requirements-dev.txt",
    "requirements-rl.txt", "wwguide/practice_card.html", "tools/windows.spec",
    "data/roster/SCHEMA.md", "data/templates/README.md", "data/user/sample-axis.txt",
    "examples/WWGuide.html", "assets/wwguide.png", "assets/wwguide.ico", "assets/wwguide.svg",
    "assets/tide.png",
}


def public_source(name: str) -> bool:
    path = PurePosixPath(name)
    if path.is_absolute() or ".." in path.parts or "\\" in name:
        return False
    if name in SOURCE_ROOT:
        return True
    if path.parent.as_posix() == "data/roster" and path.suffix == ".json":
        return True
    if name.startswith(("wwguide/", "tests/", "tools/")):
        return path.suffix == ".py"
    if path.parent.as_posix() == "docs":
        return path.suffix == ".md"
    return name in {f"docs/images/{stem}.png" for stem in ("overview", "practice", "review", "axis")}


def _verify_zip(path: Path, expected: set[str]) -> None:
    with ZipFile(path) as archive:
        files = [item.filename for item in archive.infolist() if not item.is_dir()]
        if len(files) != len(expected) or set(files) != expected or archive.testzip() is not None:
            raise ValueError(f"压缩包校验失败：{path.name}")


def _source_zip(target: Path, revision: str, folder: str):
    # Read blobs from the commit, never user-modified copies or ignored files.
    names = subprocess.check_output(
        ["git", "ls-tree", "-r", "--name-only", "-z", revision], cwd=ROOT).decode("utf-8").split("\0")
    names = [name for name in names if public_source(name)]
    missing = SOURCE_ROOT.difference(names)
    if missing:
        raise ValueError(f"缺少源码文件：{sorted(missing)}")
    with tempfile.TemporaryDirectory(dir=target.parent) as temp:
        raw = Path(temp) / "git.zip"
        subprocess.run(["git", "archive", "--format=zip", f"--output={raw}", revision, "--", *[
            ".", ":(exclude)data/frames", ":(exclude)data/research", ":(exclude)data/roster/research",
            ":(exclude,glob)data/templates/*.png"]], cwd=ROOT, check=True)
        with ZipFile(raw) as src, ZipFile(target, "x", compression=ZIP_DEFLATED, compresslevel=6) as out:
            for name in names:
                payload = src.read(name)
                if name == "run.bat":
                    payload = payload.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
                out.writestr(f"{folder}/{name}", payload)
            out.writestr(f"{folder}/SOURCE_COMMIT.txt", revision + "\n")
            out.writestr(f"{folder}/SOURCE_PACKAGE.txt", (
                "此源码包不含 Git 历史、实机截图、个人头像模板、研究抓取物、录制和模型。\n"
                "完整的真实帧测试需要原始仓库的 data/frames 与 data/templates 测试夹具。\n"
                "启动和离线练习无需这些素材。请先阅读 README.md。\n"))
    _verify_zip(target, {f"{folder}/{name}" for name in [*names, "SOURCE_COMMIT.txt", "SOURCE_PACKAGE.txt"]})


def _portable_zip(package: Path, target: Path):
    contents = scan_package(package)
    if contents.issues:
        raise ValueError("\n".join(contents.issues))
    with ZipFile(target, "x", compression=ZIP_DEFLATED, compresslevel=6) as out:
        for name in sorted(contents.directories):
            out.writestr(f"{APP_NAME}/{name}/", b"")
        for name, path in sorted(contents.files.items()):
            out.write(path, f"{APP_NAME}/{name}")
    _verify_zip(target, {f"{APP_NAME}/{name}" for name in contents.files})


def require_verified(package: Path, revision: str) -> None:
    issues = check_package(package)
    if issues:
        raise ValueError("\n".join(issues))
    info = read_build_info((package / BUILD_INFO).read_bytes())
    report = json.loads((package / RELEASE_REPORT).read_text(encoding="utf-8"))
    if (info.get("app_version") != __version__ or info.get("source_commit") != revision
            or report.get("ok") is not True or report.get("mode") != "runtime"
            or report.get("build_info_sha256") != sha256(package / BUILD_INFO)
            or not report.get("checks") or any(item.get("ok") is not True for item in report["checks"])):
        raise ValueError("需要与本次干净提交对应的完整运行验收报告。")


def archive_release(package: Path, destination: Path) -> None:
    package, destination = package.absolute(), destination.absolute()
    if destination.exists() or destination.resolve().is_relative_to(package.resolve()):
        raise ValueError("请指定包外的新目录。")
    revision, status = git_source(ROOT)
    if status != "clean" or not revision:
        raise ValueError("请在干净 Git 提交中创建发布文件。")
    require_verified(package, revision)
    destination.parent.mkdir(parents=True, exist_ok=True)
    stem = f"WWGuide-v{__version__}"
    with tempfile.TemporaryDirectory(prefix="wwguide-archive-", dir=destination.parent) as work:
        out = Path(work) / "artifacts"
        out.mkdir()
        _portable_zip(package, out / f"{stem}-windows-x64.zip")
        _source_zip(out / f"{stem}-source.zip", revision, f"{stem}-source")
        roster = load_roster(package / "data" / "roster")
        save_card(Track.example(roster), out / "WWGuide.html")
        for lesson in LESSONS:
            save_card(lesson.track(roster), out / f"WWGuide-{lesson.hero}.html")
        shutil.copyfile(package / RELEASE_REPORT, out / RELEASE_REPORT)
        checksums = [f"{sha256(path)}  {path.name}\n" for path in sorted(out.iterdir())]
        (out / "SHA256SUMS.txt").write_bytes("".join(checksums).encode("utf-8"))
        if git_source(ROOT) != (revision, "clean"):
            raise ValueError("归档期间源码发生变化。")
        require_verified(package, revision)
        out.rename(destination)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    try:
        archive_release(args.package, args.destination)
    except (OSError, ValueError, subprocess.CalledProcessError, KeyError) as exc:
        parser.error(str(exc))
    print(f"发布文件已保存到 {args.destination}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
