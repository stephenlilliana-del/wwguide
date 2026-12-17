"""离线检查源码环境，或验收受信任的本地 Windows 构建。"""
from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from tools.build_app import APP_NAME, ROOT
from tools.release_gate import (check_frozen_modules, check_public_files,
                                check_source_files, clean_windows_env)


PREVIEW_TEAM = "jinhsi,changli,sanhua"
SMOKE_CASES = (
    ("版本", ("--version",), 0),
    ("角色列表", ("--list",), 0),
    ("排轴预览", ("--plan-only", PREVIEW_TEAM), 0),
    ("拒绝无效参数", ("--wwguide-invalid-check",), 2),
)
# Each is an immutable default payload. Data populated by personal use fails this
# *release* check deliberately; it is not a command to clean an installation.
CLEAN_DATA = {"roster", "templates", "user"}


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def check_source(root: Path) -> list[str]:
    from wwguide.deps import MIN_PYTHON, tkinter_hint

    issues = []
    if sys.version_info < MIN_PYTHON:
        required = ".".join(map(str, MIN_PYTHON))
        issues.append(f"需要 Python {required}+，当前 {sys.version.split()[0]}。")
        return issues
    for module in ("numpy", "cv2", "mss", "tkinter"):
        try:
            importlib.import_module(module)
        except (ImportError, OSError) as exc:
            hint = tkinter_hint() if module == "tkinter" else (
                "请用当前解释器运行 python -m pip install -r requirements.txt。"
            )
            issues.append(f"无法加载 {module}（{exc}）。{hint}")
    try:
        importlib.import_module("PyInstaller")
    except (ImportError, OSError):
        # Starting from source does not require PyInstaller.
        print("可选打包依赖 PyInstaller 未装或无法载入；不影响源码运行。")
    try:
        from wwguide.roster.loader import load_roster
        roster = load_roster(root / "data" / "roster")
        if not list(roster.all()):
            issues.append("角色库为空：检查 data/roster。")
        issues.extend(str(error) for error in roster.errors)
    except (ImportError, OSError, ValueError) as exc:
        issues.append(f"角色库无法加载：{exc}")
    for relative in ("PROJECT_VARIANT.txt", "run.bat", "assets/wwguide.ico"):
        if not (root / relative).is_file():
            issues.append(f"缺少本地版文件：{relative}")
    issues.extend(check_source_files(root))
    return issues


def check_package(package: Path) -> list[str]:
    issues = []
    exe = package / f"{APP_NAME}.exe"
    actual_data = package / "data"
    if not exe.is_file() or exe.is_symlink():
        issues.append(f"缺少常规可执行文件：{exe.name}")
    if not (package / "_internal").is_dir() or (package / "_internal").is_symlink():
        issues.append("缺少 _internal 运行库；请保留整个发布文件夹。")
    if not actual_data.is_dir() or actual_data.is_symlink():
        issues.append("缺少 data 目录。")
    else:
        for entry in sorted(actual_data.iterdir()):
            if entry.name not in CLEAN_DATA or entry.is_symlink() or not entry.is_dir():
                issues.append(f"发布包包含非预期的数据项：data/{entry.name}")
        for name in sorted(CLEAN_DATA):
            target = actual_data / name
            if not target.is_dir() or target.is_symlink():
                issues.append(f"缺少常规目录：data/{name}")
                continue
            for entry in sorted(target.iterdir()):
                expected = (name == "roster" and
                            (entry.suffix == ".json" or entry.name == "SCHEMA.md")
                            or name == "templates" and entry.name == "README.md")
                if not expected or not entry.is_file() or entry.is_symlink():
                    issues.append(f"发布包包含非预期的数据项：data/{name}/{entry.name}")
            if name == "roster" and not list(target.glob("*.json")):
                issues.append("发布包没有角色 JSON。")
    try:
        info = json.loads((package / "BUILD_INFO.json").read_text(encoding="utf-8"))
        if not isinstance(info, dict) or info.get("schema") != 1:
            issues.append("BUILD_INFO.json 版本或结构无效。")
        else:
            helper = package / "Start-Check.cmd"
            if info.get("first_run_check") == 1 and (not helper.is_file() or helper.is_symlink()):
                issues.append("缺少首次使用自检启动器 Start-Check.cmd。")
            if info.get("offline_tools") == 1:
                for name in ("Offline-Rehearsal.cmd", "Axis-Tool.cmd"):
                    launcher = package / name
                    if not launcher.is_file() or launcher.is_symlink():
                        issues.append(f"缺少离线工具启动器 {name}。")
            if info.get("party_check") == 1:
                party_launcher = package / "Party-Check.cmd"
                if not party_launcher.is_file() or party_launcher.is_symlink():
                    issues.append("缺少已存截图离线体检启动器 Party-Check.cmd。")
            if info.get("sample_check") == 1:
                sample_launcher = package / "Sample-Check.cmd"
                if not sample_launcher.is_file() or sample_launcher.is_symlink():
                    issues.append("缺少训练样本只读体检启动器 Sample-Check.cmd。")
            if info.get("local_assets") is not False:
                issues.append("构建记录未声明为干净包。")
            if info.get("release_gate") == 1:
                issues.extend(check_public_files(package, exe.name))
                if not isinstance(info.get("app_version"), str) or info["app_version"] in {"", "unknown"}:
                    issues.append("构建记录没有可核对的应用版本。")
                if exe.is_file() and not exe.is_symlink():
                    issues.extend(check_frozen_modules(exe))
            expected = info.get("exe_sha256")
            if not isinstance(expected, str) or not re.fullmatch("[0-9a-f]{64}", expected):
                issues.append("构建记录中的 EXE SHA-256 无效。")
            elif exe.is_file() and not exe.is_symlink() and sha256(exe) != expected:
                issues.append("EXE SHA-256 与构建记录不一致。")
    except (OSError, ValueError) as exc:
        issues.append(f"无法读取构建记录：{exc}")
    return issues


def _smoke_offline_tools(package: Path, *, audit: list[dict] | None = None) -> list[str]:
    """Run the user's CMD launchers on synthetic inputs outside the package."""
    from wwguide.custom_axis import AxisStep, CustomAxis, save_community_axes

    cmd = _cmd()
    issues = []
    with tempfile.TemporaryDirectory(prefix="wwguide-offline-verify-") as folder:
        cwd = Path(folder)
        axis = CustomAxis("构建测试轴", ["jinhsi"],
                          [AxisStep("test", "jinhsi", 0, "attack", "lmb", 0.2)],
                          slots=[0], loop_from=None, loop_count=1)
        bundle = cwd / "测试 合集.json"
        save_community_axes([axis], bundle)
        original = bundle.read_bytes()
        cases = (
            ("阵容离线排练", "Offline-Rehearsal.cmd",
             ["--team", "jinhsi,changli,sanhua", "--max-steps", "2", "--format", "json"], 0,
             lambda v: v["simulated"] is True and len(v["steps"]) == 2),
            ("模拟换人阻断", "Offline-Rehearsal.cmd",
             ["--inject", "2:switch", "--format", "json"], 3,
             lambda v: v["simulated"] is True and v["status"] == "blocked"),
            ("角色库轴预检", "Axis-Tool.cmd", ["preflight", bundle.name, "--json"], 0,
             lambda v: v["files"][0]["status"] == "ready"),
            ("只读轴比较", "Axis-Tool.cmd",
             ["compare", bundle.name, bundle.name, "--index", "1", "--against-index", "1", "--json"], 0,
             lambda v: v["identical"] is True),
            ("只读批量角色校正", "Axis-Tool.cmd",
             ["remap-batch", bundle.name, "--replace", "1:jinhsi=changli", "--json"], 0,
             lambda v: v["written"] is False and v["members"][0]["changes"][0]["to"] == "changli"),
        )
        for label, launcher, args, expected, check in cases:
            code = None
            passed = False
            try:
                result = _probe([str(cmd), "/d", "/c", "call", str(package / launcher), *args],
                                cwd, capture=True)
                code = result.returncode
                output = result.stdout.decode("utf-8", errors="replace")
                if result.returncode != expected:
                    issues.append(f"{label}：期待退出码 {expected}，实际 {result.returncode}。{output[:500]}")
                    continue
                if not check(json.loads(output)):
                    issues.append(f"{label}返回的诊断内容不符合预期。")
                else:
                    passed = True
                    print(f"[通过] {label}；退出码 {expected}")
            except (OSError, ValueError, KeyError, IndexError, TypeError, subprocess.TimeoutExpired) as exc:
                issues.append(f"{label}无法验收：{exc}")
            finally:
                _result(audit, label, [launcher, *args], expected=expected, code=code, passed=passed)
        if bundle.read_bytes() != original or sorted(cwd.iterdir()) != [bundle]:
            issues.append("只读离线工具不应改动或另存测试合集。")
    return issues


def _smoke_party_check(package: Path, *, audit: list[dict] | None = None) -> list[str]:
    """Exercise the packaged local-only entry using a generated PNG, never user files."""
    import struct
    import zlib

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))

    width, height = 320, 180
    png = (b"\x89PNG\r\n\x1a\n"
           + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(bytes((width * 3 + 1) * height)))
           + chunk(b"IEND", b""))
    launcher = package / "Party-Check.cmd"
    issues = []
    with tempfile.TemporaryDirectory(prefix="wwguide-party-verify-") as folder:
        cwd = Path(folder)
        first, second = cwd / "合成 空白 & A!.png", cwd / "合成 空白 & B!.png"
        first.write_bytes(png)
        second.write_bytes(png)
        cases = (
            ("已存截图体检帮助", ["--help"], 0,
             lambda text: "不采集" in text and "--against" in text),
            ("合成单图不触发确认", [first.name, "--json"], 0,
             lambda text: (lambda v: v["ready_to_start"] is False and v["template_count"] == 0
                           and v["status"] == "hud_not_visible" and len(v["slots"]) == 3)(json.loads(text))),
            ("重复合成图不当作双帧", [first.name, "--against", second.name, "--json"], 0,
             lambda text: (lambda v: v["ready_to_start"] is False
                           and v["capture_timing_verified"] is False and v["repeated_pixels"] is True
                           and v["same_file"] is False)(json.loads(text))),
            ("不存在的截图提示错误", ["not-provided.png", "--json"], 2,
             lambda text: (lambda v: v["ready_to_start"] is False and bool(v["error"]))(json.loads(text))),
        )
        for label, args, expected, check in cases:
            code, passed = None, False
            try:
                result = _probe([str(_cmd()), "/d", "/v:off", "/c", "call", str(launcher), *args],
                                cwd, capture=True)
                code = result.returncode
                output = result.stdout.decode("utf-8", errors="replace")
                passed = code == expected and check(output)
                if passed:
                    print(f"[通过] {label}；退出码 {expected}")
                else:
                    issues.append(f"{label}未通过（退出码 {code}）。{output[:350]}")
            except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as exc:
                issues.append(f"{label}无法验收：{exc}")
            finally:
                _result(audit, label, [launcher.name, *args], expected=expected, code=code, passed=passed)
        if (sorted(cwd.iterdir()) != sorted((first, second))
                or first.read_bytes() != png or second.read_bytes() != png
                or list((package / "data" / "templates").glob("*.png"))):
            issues.append("已存截图体检修改了测试图、生成了额外文件或保存了头像模板。")
    return issues


def _smoke_sample_check(package: Path, *, audit: list[dict] | None = None) -> list[str]:
    """Exercise the portable preview on synthetic 21-D rows outside the package."""
    launcher = package / "Sample-Check.cmd"
    issues = []
    with tempfile.TemporaryDirectory(prefix="wwguide-sample-verify-") as folder:
        cwd = Path(folder)
        active = cwd / "合成 样本 & A!.jsonl"
        idle = cwd / "合成 等待.jsonl"
        before = cwd / "旧 来源 A.jsonl"
        copy = cwd / "旧 来源 B.jsonl"
        unselected = cwd / "未选邻居.jsonl"

        def fixture(path: Path, actions: list[str], session: str | None) -> None:
            metadata = {"source": "human"}
            if session is not None:
                metadata["session_id"] = session
            rows = ({"observation": [i / 20.0] * 21, "action": action, "reward": 0.0,
                     "done": False, "step": i, "timestamp": 1000.0 + i, "metadata": metadata}
                    for i, action in enumerate(actions, 1))
            path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")

        fixture(active, ["attack", "skill", "wait"] * 3, "synthetic-id-retain")
        fixture(idle, ["wait"] * 5, "synthetic-id-wait")
        fixture(before, ["attack", "wait", "skill"] * 3, None)
        copy.write_bytes(before.read_bytes())
        fixture(unselected, ["dodge"] * 18, "unselected-source")
        inputs = {file: file.read_bytes() for file in (active, idle, before, copy, unselected)}
        cases = (
            ("训练样本只读帮助", ["--help"], 0, False, lambda t: "不训练或保存模型" in t),
            ("只读筛选有效真人样本", [active.name, "--validation-fraction", "0"], 0, True,
             lambda v: v["dry_run"] and v["status"] == "eligible" and v["input_files"] == 1
             and v["retained"]["nonwait_samples"] == 6 and v["retained"]["samples"] == 9),
            ("拒绝将全等待会话当作有效动作", [idle.name], 0, True,
             lambda v: v["dry_run"] and v["status"] == "no_trainable_actions"
             and v["excluded_sessions"][0]["reason"] == "wait_only"),
            ("旧文件重复不算独立留出", [before.name, copy.name], 0, True,
             lambda v: v["dry_run"] and not v["validation"]["independent_by_session_id"]
             and v["retained"]["legacy_file_groups"] == 2),
            ("禁止模型输出", [active.name, "--output", "not-written.pt"], 2, False,
             lambda t: "不接受 --output" in t),
        )
        for label, args, expected, as_json, check in cases:
            code, passed = None, False
            try:
                result = _probe([str(_cmd()), "/d", "/v:off", "/c", "call", str(launcher), *args],
                                cwd, capture=True)
                code = result.returncode
                output = result.stdout.decode("utf-8", errors="replace")
                passed = (code == expected and check(json.loads(output) if as_json else output)
                          and "synthetic-id" not in output and str(cwd) not in output)
                if passed:
                    print(f"[通过] {label}；退出码 {expected}")
                else:
                    issues.append(f"{label}未通过（退出码 {code}）。{output[:420]}")
            except (OSError, ValueError, TypeError, KeyError, IndexError, subprocess.TimeoutExpired) as exc:
                issues.append(f"{label}无法验收：{exc}")
            finally:
                _result(audit, label, [launcher.name, *args], expected=expected, code=code, passed=passed)
        if set(cwd.iterdir()) != set(inputs) or any(path.read_bytes() != raw for path, raw in inputs.items()):
            issues.append("训练样本体检改动了输入或创建了额外文件。")
    return issues


def _probe(command: list[str], cwd: Path, *, timeout: int = 30, capture: bool = False):
    return subprocess.run(command, cwd=cwd, env=clean_windows_env(),
                          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
                          stderr=subprocess.STDOUT if capture else subprocess.DEVNULL, timeout=timeout,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def _cmd() -> Path:
    return Path(clean_windows_env()["SYSTEMROOT"]) / "System32" / "cmd.exe"


def _result(audit: list[dict] | None, label: str, command: list[str], *,
            expected: int, code: int | None, passed: bool) -> None:
    if audit is not None:
        audit.append({"check": label, "command": command, "expected_exit": expected,
                      "actual_exit": code, "ok": passed})


def smoke_package(package: Path, *, audit: list[dict] | None = None) -> list[str]:
    if sys.platform != "win32":
        return ["需在 Windows 上执行 EXE 离线验证；可用 --static-only 仅检查文件。"]
    issues = []
    exe = package / f"{APP_NAME}.exe"
    with tempfile.TemporaryDirectory(prefix="wwguide-package-runtime-") as folder:
        cwd = Path(folder)
        for label, args, expected in SMOKE_CASES:
            code = None
            try:
                code = _probe([str(exe), *args], cwd).returncode
            except subprocess.TimeoutExpired:
                issues.append(f"{label}超时（30 秒）。")
            except OSError as exc:
                issues.append(f"{label}无法启动：{exc}")
            else:
                if code == expected:
                    print(f"[通过] {label}；退出码 {expected}")
                else:
                    issues.append(f"{label}：期待退出码 {expected}，实际 {code}。")
            _result(audit, label, [exe.name, *args], expected=expected, code=code, passed=code == expected)

        helper = package / "Start-Check.cmd"
        if not issues and helper.is_file():
            report = cwd / "startup-report.txt"
            code = None
            passed = False
            try:
                launcher = _probe([str(_cmd()), "/d", "/c", "call", str(helper), "--check-files"], cwd, timeout=10)
                _result(audit, "启动文件预检", [helper.name, "--check-files"], expected=0,
                        code=launcher.returncode, passed=launcher.returncode == 0)
                if launcher.returncode:
                    return [f"首次使用启动器误判发布文件（退出码 {launcher.returncode}）。"]
                # The stock CMD adds --check-gui; here run the report-only EXE command.
                code = _probe([str(exe), "--doctor", "--report", str(report)], cwd).returncode
                passed = code == 0 and report.is_file()
                if passed:
                    print("[通过] 独立包首次自检；无需启动主程序")
                else:
                    details = report.read_text(encoding="utf-8").strip() if report.is_file() else ""
                    issues.append(f"独立包首次自检失败（退出码 {code}）。{details}")
            except (OSError, subprocess.TimeoutExpired) as exc:
                issues.append(f"独立包首次自检无法完成：{exc}")
            _result(audit, "首次使用自检", [exe.name, "--doctor", "--report", "<临时报告>"],
                    expected=0, code=code, passed=passed)

        info = {}
        if not issues:
            try:
                info = json.loads((package / "BUILD_INFO.json").read_text(encoding="utf-8"))
                if info.get("video_doctor") == 1:
                    report = cwd / "video-report.txt"
                    output = cwd / "video-output"
                    args = ["--video", "--video-output", str(output), "--report", str(report)]
                    code = _probe([str(_cmd()), "/d", "/c", "call", str(helper), *args], cwd).returncode
                    details = report.read_text(encoding="utf-8") if report.is_file() else ""
                    expected_text = ("[正常] NumPy", "[正常] OpenCV", "不包含 Torch/PPO",
                                     "纯环境检查不需要任何素材")
                    passed = code == 0 and not output.exists() and all(t in details for t in expected_text)
                    _result(audit, "便携包视频环境", [helper.name, "--video", "--video-output", "<临时输出>",
                            "--report", "<临时报告>"], expected=0, code=code, passed=passed)
                    if passed:
                        print("[通过] 便携包视频环境、视觉入口和输出上级；未打开录像")
                    else:
                        issues.append(f"视频环境自检失败（退出码 {code}）。{details[:2000]}")
            except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
                issues.append(f"视频环境离线验收无法完成：{exc}")
        if not issues and info.get("demo_doctor") == 1:
            demo_report = cwd / "demo-report.txt"
            demo_output = cwd / "new-demo-output" / "sessions"
            demo_args = ["--demo", "--demo-output", str(demo_output), "--report", str(demo_report)]
            code, passed = None, False
            try:
                code = _probe([str(_cmd()), "/d", "/c", "call", str(helper), *demo_args], cwd).returncode
                details = demo_report.read_text(encoding="utf-8") if demo_report.is_file() else ""
                expected = ("Windows 采集后端可导入", "未创建目标目录",
                            "尚未开始录制", "实际动作验证")
                passed = code == 0 and not demo_output.parent.exists() and all(t in details for t in expected)
                if passed:
                    print("[通过] 便携包真人示范预检；未采集或写入录制")
                else:
                    issues.append(f"真人示范预检失败（退出码 {code}）。{details[:1400]}")
            except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
                issues.append(f"真人示范预检无法完成：{exc}")
            finally:
                _result(audit, "便携包真人示范预检", [helper.name, "--demo", "--demo-output", "<临时输出>",
                        "--report", "<临时报告>"], expected=0, code=code, passed=passed)
    if not issues and all((package / name).is_file() for name in ("Offline-Rehearsal.cmd", "Axis-Tool.cmd")):
        try:
            issues.extend(_smoke_offline_tools(package, audit=audit))
        except (OSError, ValueError) as exc:
            issues.append(f"离线诊断验收无法创建测试夹：{exc}")
    if not issues and (package / "Party-Check.cmd").is_file():
        try:
            issues.extend(_smoke_party_check(package, audit=audit))
        except OSError as exc:
            issues.append(f"已存截图体检验收无法创建合成输入：{exc}")
    if not issues and (package / "Sample-Check.cmd").is_file():
        try:
            issues.extend(_smoke_sample_check(package, audit=audit))
        except OSError as exc:
            issues.append(f"训练样本体检验收无法创建合成输入：{exc}")
    return issues


def write_report(path: Path, *, mode: str, info: dict, issues: list[str], audit: list[dict]) -> None:
    # Persist portable command names and expected/observed results, not host
    # absolute paths, personal diagnostics, or user media.
    keys = ("app_version", "build_python", "pyinstaller", "build_architecture", "exe_sha256")
    report = {
        "schema": 1, "ok": not issues, "mode": mode, "failure_count": len(issues),
        "build": {key: info.get(key) for key in keys},
        "checks": audit,
        "scope": ("仅冻结内容和离线命令；使用包外临时目录、Windows 系统 PATH，"
                  "不开主界面、游戏或录制。冻结代码可读取不等于实机验证。"
                  if mode == "runtime" else "只检查发布文件；未执行任何 EXE。"),
    }
    with path.open("x", encoding="utf-8", newline="\n") as handle:
        json.dump(report, handle, ensure_ascii=False, indent=2)
        handle.write("\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package", type=Path, help="新构建的干净发布目录，不是 EXE")
    parser.add_argument("--static-only", action="store_true", help="只检查发布文件，不执行 EXE")
    parser.add_argument("--report", type=Path, help="将校验范围、版本、哈希与退出码记录到新 JSON")
    args = parser.parse_args(argv)
    if args.report is not None and args.package is None:
        parser.error("--report 需要同时指定 --package。")
    if args.static_only and args.package is None:
        parser.error("--static-only 必须和 --package 一起使用。")
    if args.package is None:
        issues = check_source(ROOT)
        success = "源码环境自检通过：未截图、未打开游戏、未发送输入。"
    else:
        package = args.package.resolve()
        audit = []
        info = {}
        try:
            issues = check_package(package)
            value = json.loads((package / "BUILD_INFO.json").read_text(encoding="utf-8"))
            info = value if isinstance(value, dict) else {}
        except (OSError, ValueError) as exc:
            issues = [f"无法检查发布目录：{exc}"]
        audit.append({"check": "干净包结构、哈希及适用的冻结模块静态检查",
                      "ok": not issues, "frozen_modules_checked": info.get("release_gate") == 1})
        if not issues:
            print("[通过] 干净包结构、EXE 校验和及适用的冻结模块检查")
            if not args.static_only:
                issues = smoke_package(package, audit=audit)
        if args.report is not None:
            try:
                write_report(args.report, mode="static_only" if args.static_only else "runtime",
                             info=info, issues=issues, audit=audit)
            except OSError as exc:
                issues.append(f"不能写入新的验收报告：{exc}")
        success = "干净包静态检查通过。" if args.static_only else "干净包离线验收通过。"
    if issues:
        for issue in issues:
            print(f"[失败] {issue}", file=sys.stderr)
        return 1
    print(success)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
