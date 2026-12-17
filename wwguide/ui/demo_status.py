"""Presentation and safe per-run files for the opt-in demo workflow."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Mapping
from uuid import uuid4


DEMO_SESSIONS_DIR = "human-demo-sessions"


@dataclass(frozen=True)
class DemoView:
    headline: str
    detail: str
    attention: bool = False


def reserve_demo_file(rl_dir: Path, configured: Path | None = None) -> Path:
    """Create a new empty destination exclusively; never append to old demos."""
    if configured is not None:
        target = configured
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            with target.open("x", encoding="utf-8"):
                pass
        except FileExistsError as exc:
            raise ValueError("指定的真人示范文件已存在。请使用新文件名，旧录制不会追加。") from exc
        return target
    directory = rl_dir / DEMO_SESSIONS_DIR
    directory.mkdir(parents=True, exist_ok=True)
    for _ in range(3):
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        target = directory / f"demo-{stamp}-{uuid4().hex[:12]}.jsonl"
        try:
            with target.open("x", encoding="utf-8"):
                pass
            return target
        except FileExistsError:
            pass
    raise OSError("无法为这次真人示范分配新文件。")


def _count(data: Mapping[str, object], key: str) -> int:
    value = data.get(key)
    return max(0, value) if type(value) is int else 0


def describe_demo(diagnostics: Mapping[str, object] | None, *,
                  running: bool, stopping: bool) -> DemoView:
    """Use counts only; a visible overlay or recorder thread is not readiness."""
    if stopping and running:
        return DemoView("真人示范 · 正在停止", "等待最后一批样本写完，尚未确认最终结果。")
    if diagnostics is None:
        return DemoView(
            "已停止 · 录制结果无法确认" if stopping else "真人示范 · 尚未确认录制器",
            "看见提示条不代表可开始录制；请检查录制器或依赖后重试。", True)
    actions = _count(diagnostics, "actions_written")
    waits = _count(diagnostics, "wait_written")
    issues = _count(diagnostics, "writer_errors") + _count(diagnostics, "backend_errors")
    counts = f"真人动作 {actions} 条 · 等待 {waits} 条"
    if stopping:
        if actions:
            extra = "有读写错误；训练前先核对这次文件的完整性。" if issues else (
                "先检查动作覆盖和独立留出，再决定是否用于训练。")
            return DemoView(f"已停止 · 录到 {actions} 条真人动作", f"{counts}。{extra}", bool(issues))
        if waits:
            return DemoView("已停止 · 只有等待，未录到真人动作",
                            f"{counts}。不要把这次当作有效示范，请在就绪后重录。", True)
        return DemoView("已停止 · 没有录到样本",
                        "先确认提示条显示真人示范已就绪，再录一段新的操作。", True)
    if not running:
        return DemoView("真人示范 · 录制未运行", f"{counts}。停止并检查录制器后可重试。", True)
    readiness = diagnostics.get("readiness")
    if _count(diagnostics, "writer_errors"):
        return DemoView("真人示范 · 写入曾失败", f"{counts}。请先确认目录可写再重录。", True)
    if readiness != "ready":
        reason = {
            "awaiting_foreground": "等待游戏在前台",
            "awaiting_hud": "等待可读的战斗 HUD",
            "awaiting_team": "等待确认阵容与头像位",
            "backend_error": "采集后端暂不可用",
        }.get(str(readiness), "等待确认录制条件")
        if issues and not actions:
            reason += " · 曾出现采集或写入错误"
        return DemoView(f"真人示范 · {reason}", f"{counts}。未确认就绪或当前条件已丢失。", bool(issues))
    if actions:
        return DemoView(f"正在录制 · 已录到 {actions} 条真人动作", f"{counts}。只记录本人操作。")
    return DemoView("真人示范已就绪 · 正在记录，尚无真人动作",
                    f"{counts}。等待样本不算有效动作。")



_READINESS_LABELS = {
    "awaiting_checks": "等待确认",
    "awaiting_foreground": "前台条件未满足",
    "awaiting_hud": "HUD 条件未满足",
    "awaiting_team": "阵容待确认",
    "backend_error": "采样后端出现错误",
    "ready": "已就绪",
    "stopped": "已停止",
}
_PHASE_LABELS = {
    "idle": "未录制",
    "prepared": "已准备，未开始录制",
    "prompt_only": "本次只提示，未录制",
    "running": "录制会话进行中",
    "not_running": "未确认录制器正在运行",
    "stopping": "正在停止，尚非最终报告",
    "stopped": "已停止",
}


def known_demo_readiness(value: object) -> str | None:
    """Drop backend text outside the stable, non-identifying vocabulary."""
    return value if type(value) is str and value in _READINESS_LABELS else None


def _diagnostic_count(data: Mapping[str, object], key: str) -> int | None:
    # Do not string-format arbitrary values supplied by a recorder.
    value = data.get(key)
    return value if type(value) is int and 0 <= value <= 10**12 else None


def _display_count(value: int | None) -> str:
    return "未提供" if value is None else str(value)


def demo_diagnostic_counters(data: Mapping[str, object]) -> str:
    numbers = ((caption, _diagnostic_count(data, key)) for caption, key in (
        ("前台拦截", "foreground_blocked"), ("HUD 拦截", "hud_blocked"),
        ("采样错误", "backend_errors"), ("写入错误", "writer_errors"),
    ))
    return " · ".join(f"{caption} {_display_count(value)}" for caption, value in numbers)


def format_demo_diagnostics(diagnostics: Mapping[str, object] | None = None, *,
                            phase: str = "idle", seen_ready: bool = False,
                            last_readiness: str | None = None) -> str:
    """Clipboard-safe summary: no paths, key identities, timestamps or media."""
    lines = ["真人示范诊断（脱敏）", "状态：" + _PHASE_LABELS.get(phase, "未确认")]
    if phase in {"idle", "prepared", "prompt_only"}:
        lines.append("本次没有录制数据。")
        return "\n".join(lines)
    if diagnostics is None:
        lines.append("未取得计数；不能判断是否录到动作。")
        return "\n".join(lines)
    actions = _diagnostic_count(diagnostics, "actions_written")
    waits = _diagnostic_count(diagnostics, "wait_written")
    if actions:
        outcome = "已录到真人动作；需再检查动作覆盖。"
    elif actions == 0 and waits:
        outcome = "只有等待，未录到真人动作；不能当作有效示范。"
    elif actions == 0 and waits == 0:
        outcome = "未录到样本。"
    else:
        outcome = "样本结果未确认。"
    current = known_demo_readiness(diagnostics.get("readiness"))
    previous = known_demo_readiness(last_readiness)
    observed = (previous or current) if phase in {"stopped", "stopping"} else current
    lines.extend((
        "结果：" + outcome,
        "本次界面确认过就绪：" + ("是" if seen_ready else "未观察到"),
        "最近观测状态：" + _READINESS_LABELS.get(observed, "未确认"),
        f"真人动作：{_display_count(actions)} 条；等待：{_display_count(waits)} 条",
        demo_diagnostic_counters(diagnostics),
        f"轮询 {_display_count(_diagnostic_count(diagnostics, 'polls'))} · "
        f"成功状态采样 {_display_count(_diagnostic_count(diagnostics, 'key_snapshots'))}",
    ))
    return "\n".join(lines)
