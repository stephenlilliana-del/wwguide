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
from tools.release_gate import (BUILD_INFO, BUILD_SCHEMA, RELEASE_REPORT, PackageContents,
                                check_build_info, check_data, check_frozen_modules, check_public_files,
                                check_source_files, clean_windows_env, read_build_info, scan_package, sha256)


PREVIEW_TEAM = "jinhsi,changli,sanhua"
SMOKE_CASES = (
    ("版本命令", ("--version",), 0),
    ("角色列表", ("--list",), 0),
    ("排轴预览", ("--plan-only", PREVIEW_TEAM), 0),
    ("拒绝无效参数", ("--wwguide-invalid-check",), 2),
)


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


def _check_legacy(info: dict, contents: PackageContents, exe_name: str) -> list[str]:
    issues = []
    for flag, launchers in {
        "first_run_check": ("Start-Check.cmd",), "offline_tools": ("Offline-Rehearsal.cmd", "Axis-Tool.cmd"),
        "party_check": ("Party-Check.cmd",), "sample_check": ("Sample-Check.cmd",),
    }.items():
        if info.get(flag) == 1:
            for name in launchers:
                if name not in contents.files:
                    issues.append(f"缺少旧包启动器：{name}")
    if info.get("release_gate") == 1:
        issues.extend(check_public_files(contents, exe_name, legacy=True))
        if not isinstance(info.get("app_version"), str) or info["app_version"] in {"", "unknown"}:
            issues.append("构建记录没有可核对的应用版本。")
    expected = info.get("exe_sha256")
    if not isinstance(expected, str) or not re.fullmatch("[0-9a-f]{64}", expected):
        issues.append("构建记录中的 EXE SHA-256 无效。")
    elif exe_name in contents.files and sha256(contents.files[exe_name]) != expected:
        issues.append("EXE SHA-256 与构建记录不一致。")
    return issues


def _inspect_package(package: Path, *, allow_legacy: bool) -> tuple[list[str], dict, str | None]:
    contents = scan_package(package)
    issues = contents.issues + check_data(contents)
    exe_name = f"{APP_NAME}.exe"
    exe = contents.files.get(exe_name)
    if exe is None:
        issues.append(f"缺少常规可执行文件：{exe_name}")
    if "_internal" not in contents.directories:
        issues.append("缺少 _internal 运行库；请保留整个发布文件夹。")
    manifest = contents.files.get(BUILD_INFO)
    if manifest is None:
        return [*issues, f"缺少常规文件：{BUILD_INFO}"], {}, None
    try:
        raw = manifest.read_bytes()
        info = read_build_info(raw)
    except (OSError, ValueError) as exc:
        return [*issues, f"无法读取构建记录：{exc}"], {}, None
    manifest_hash = hashlib.sha256(raw).hexdigest()
    if info.get("local_assets") is not False:
        issues.append("构建记录未声明为干净包。")
    if info["schema"] == BUILD_SCHEMA:
        issues.extend(check_public_files(contents, exe_name))
        if not issues:
            issues.extend(check_build_info(info, contents, exe_name))
        if not issues and exe is not None:
            issues.extend(check_frozen_modules(exe, expected_version=info["app_version"]))
    elif not allow_legacy:
        issues.append("旧格式构建记录不能通过新版候选验收；复查旧包请明确指定 --allow-legacy。")
    else:
        issues.extend(_check_legacy(info, contents, exe_name))
        if not issues and exe is not None and info.get("release_gate") == 1:
            issues.extend(check_frozen_modules(exe))
    return issues, info, manifest_hash


def check_package(package: Path, *, allow_legacy: bool = False) -> list[str]:
    issues, _, _ = _inspect_package(package, allow_legacy=allow_legacy)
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


def _smoke_practice_card(package: Path, *, audit: list[dict] | None = None) -> list[str]:
    """Exercise packaged data, roster lookup, HTML rendering and no-overwrite."""
    issues = []
    label = "分解练习卡导出"
    launcher = "Axis-Tool.cmd"
    args = ["card", "--lesson", "jinhsi", "--output", "离线 练习卡.html"]
    with tempfile.TemporaryDirectory(prefix="wwguide-card-") as folder:
        cwd = Path(folder)
        target = cwd / args[-1]
        original = None
        for expected in (0, 2):
            code, passed = None, False
            try:
                cmd = [str(_cmd()), "/d", "/c", "call", str(package / launcher), *args]
                code = _probe(cmd, cwd, capture=True).returncode
                content = target.read_text(encoding="utf-8")
                if expected == 0:
                    original = content
                    data = json.loads(content.split('id="track">', 1)[1].split("</script>", 1)[0])
                    passed = (code == 0 and [c["count"] for c in data["steps"]] == [4, 1]
                              and data["team"] == ["今汐"] and "@@SCRIPT@@" not in content
                              and "Content-Security-Policy" in content and data["lesson"]["reference"].endswith("/jinhsi"))
                else:
                    passed = code == expected and content == original and list(cwd.iterdir()) == [target]
            except (OSError, ValueError, IndexError, KeyError, TypeError, subprocess.TimeoutExpired):
                passed = False
            _result(audit, label, [launcher, *args], expected=expected, code=code, passed=passed)
            if not passed:
                issues.append(f"{label}未通过，期望退出码 {expected}，实际 {code}。")
                break
            label = "保留同名练习卡"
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


def _smoke_startup(package: Path, cwd: Path, info: dict, *, audit: list[dict] | None) -> list[str]:
    helper = package / "Start-Check.cmd"
    exe = package / f"{APP_NAME}.exe"
    report = cwd / "startup-report.txt"
    expected_version = None
    if info.get("schema") == BUILD_SCHEMA:
        expected_version = f"版本 {info['app_version']} · 独立 EXE · Python {info['build_python']}"
    launcher_code = None
    try:
        launcher_code = _probe([str(_cmd()), "/d", "/c", "call", str(helper), "--check-files"],
                               cwd, timeout=10).returncode
    except (OSError, subprocess.TimeoutExpired) as exc:
        return [f"首次使用启动器无法预检：{exc}"]
    finally:
        _result(audit, "启动文件预检", [helper.name, "--check-files"], expected=0,
                code=launcher_code, passed=launcher_code == 0)
    if launcher_code != 0:
        return [f"首次使用启动器未通过发布文件预检（退出码 {launcher_code}）。"]

    args = ["--doctor"]
    if expected_version is not None:
        args.append("--check-gui")
    code, passed = None, False
    try:
        # The windowed EXE writes its own UTF-8 report, including the running version.
        code = _probe([str(exe), *args, "--report", str(report)], cwd).returncode
        if code != 0 or not report.is_file():
            details = report.read_text(encoding="utf-8").strip() if report.is_file() else ""
            return [f"独立包首次自检失败或未生成报告（退出码 {code}）。{details}"]
        if expected_version is not None:
            lines = report.read_text(encoding="utf-8").splitlines()
            if expected_version not in lines:
                return ["独立包自检报告中的应用版本或 Python 版本与构建记录不一致。"]
            if not any(line.startswith("[正常] Tcl/Tk 窗口运行库 ") for line in lines):
                return ["独立包自检报告缺少 Tcl/Tk 隐藏窗口初始化结果。"]
        passed = True
        print("[通过] 独立包首次自检" + ("、隐藏 Tk 窗口和运行版本核对" if expected_version is not None else ""))
        return []
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        return [f"独立包首次自检无法完成：{exc}"]
    finally:
        label = "首次使用自检" if expected_version is None else "首次使用自检、隐藏 Tk 窗口和运行版本"
        _result(audit, label, [exe.name, *args, "--report", "<临时报告>"], expected=0, code=code, passed=passed)


def smoke_package(package: Path, *, info: dict, audit: list[dict] | None = None) -> list[str]:
    if sys.platform != "win32":
        return ["需在 Windows 上执行 EXE 离线验证；可用 --static-only 仅检查文件。"]
    issues = []
    exe = package / f"{APP_NAME}.exe"
    current = info.get("schema") == BUILD_SCHEMA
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
        if not issues and (current or helper.is_file()):
            issues.extend(_smoke_startup(package, cwd, info, audit=audit))

        if not issues and (current or info.get("video_doctor") == 1):
            report = cwd / "video-report.txt"
            output = cwd / "video-output"
            args = ["--video", "--video-output", str(output), "--report", str(report)]
            code, passed = None, False
            try:
                code = _probe([str(_cmd()), "/d", "/c", "call", str(helper), *args], cwd).returncode
                details = report.read_text(encoding="utf-8") if report.is_file() else ""
                expected_text = ("[正常] NumPy", "[正常] OpenCV", "不包含 Torch/PPO",
                                 "纯环境检查不需要任何素材")
                passed = code == 0 and not output.exists() and all(t in details for t in expected_text)
                if passed:
                    print("[通过] 便携包视频环境、视觉入口和输出上级；未打开录像")
                else:
                    issues.append(f"视频环境自检失败（退出码 {code}）。{details[:2000]}")
            except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
                issues.append(f"视频环境离线验收无法完成：{exc}")
            finally:
                _result(audit, "便携包视频环境", [helper.name, "--video", "--video-output", "<临时输出>",
                        "--report", "<临时报告>"], expected=0, code=code, passed=passed)
        if not issues and (current or info.get("demo_doctor") == 1):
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
    if not issues and (current or all((package / name).is_file() for name in ("Offline-Rehearsal.cmd", "Axis-Tool.cmd"))):
        try:
            issues.extend(_smoke_offline_tools(package, audit=audit))
            if current and not issues:
                issues.extend(_smoke_practice_card(package, audit=audit))
        except (OSError, ValueError) as exc:
            issues.append(f"离线诊断验收无法创建测试夹：{exc}")
    if not issues and (current or (package / "Party-Check.cmd").is_file()):
        try:
            issues.extend(_smoke_party_check(package, audit=audit))
        except OSError as exc:
            issues.append(f"已存截图体检验收无法创建合成输入：{exc}")
    if not issues and (current or (package / "Sample-Check.cmd").is_file()):
        try:
            issues.extend(_smoke_sample_check(package, audit=audit))
        except OSError as exc:
            issues.append(f"训练样本体检验收无法创建合成输入：{exc}")
    return issues


def write_report(path: Path, *, mode: str, info: dict, issues: list[str], audit: list[dict],
                 manifest_hash: str | None = None) -> None:
    # Persist portable command names and expected/observed results, not host
    # absolute paths, personal diagnostics, or user media.
    keys = ("app_version", "build_python", "pyinstaller", "build_architecture", "exe_sha256",
            "source_commit", "source_status")
    report = {
        "schema": 2, "ok": not issues, "mode": mode, "failure_count": len(issues),
        "build_info_schema": info.get("schema"), "build_info_sha256": manifest_hash,
        "build": {key: value for key in keys if isinstance(value := info.get(key), str)
                  and re.fullmatch(r"[A-Za-z0-9_.+!-]+", value)},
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
    parser.add_argument("--allow-legacy", action="store_true", help="复查旧格式包，仅按旧记录的范围验收")
    parser.add_argument("--report", type=Path, help="将校验范围、版本、哈希与退出码记录到新 JSON")
    args = parser.parse_args(argv)
    if args.report is not None and args.package is None:
        parser.error("--report 需要同时指定 --package。")
    if args.static_only and args.package is None:
        parser.error("--static-only 必须和 --package 一起使用。")
    if args.allow_legacy and args.package is None:
        parser.error("--allow-legacy 必须和 --package 一起使用。")
    if args.package is None:
        issues = check_source(ROOT)
        success = "源码环境自检通过：未截图、未打开游戏、未发送输入。"
    else:
        package = args.package.absolute()
        audit = []
        info = {}
        manifest_hash = None
        if args.report is not None:
            report = args.report.resolve()
            root = package.resolve()
            if report.is_relative_to(root) and (report.parent != root or report.name != RELEASE_REPORT):
                parser.error(f"包内验收报告必须为根目录下的 {RELEASE_REPORT}；也可以在包外保存报告。")
        try:
            issues, info, manifest_hash = _inspect_package(package, allow_legacy=args.allow_legacy)
        except (OSError, ValueError) as exc:
            issues = [f"无法检查发布目录：{exc}"]
        legacy = info.get("schema") == 1
        audit.append({"check": "旧包结构、EXE SHA-256 及适用的冻结模块" if legacy else
                      "干净包结构、来源、分发文件 SHA-256、冻结模块及版本", "ok": not issues})
        if not issues:
            print("[通过] 旧格式包复查，校验范围以旧记录为准。" if legacy else
                  "[通过] 干净包来源记录、分发文件 SHA-256、冻结模块及版本。")
            if not args.static_only:
                issues = smoke_package(package, info=info, audit=audit)
                if not issues and not legacy:
                    try:
                        issues, _, final_hash = _inspect_package(package, allow_legacy=False)
                        if final_hash != manifest_hash:
                            issues.append("构建记录在离线验收期间发生变化。")
                    except (OSError, ValueError) as exc:
                        issues = [f"无法复核离线验收后的发布文件：{exc}"]
                    audit.append({"check": "离线验收后的分发文件及构建记录复核", "ok": not issues})
        if args.report is not None:
            try:
                write_report(args.report, mode="static_only" if args.static_only else "runtime",
                             info=info, issues=issues, audit=audit, manifest_hash=manifest_hash)
            except OSError as exc:
                issues.append(f"不能写入新的验收报告：{exc}")
        subject = "旧格式包" if legacy else "干净包"
        success = f"{subject}{'静态检查' if args.static_only else '离线验收'}通过。"
    if issues:
        for issue in issues:
            print(f"[失败] {issue}", file=sys.stderr)
        return 1
    print(success)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
