"""Deterministic local-sequence rehearsal. No game, capture, or input backend."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from types import SimpleNamespace

from wwguide.combat.local_axis import LocalAxisRunner
from wwguide.combat.local_plan import LocalPlanRunner
from wwguide.combat.local_sequence import LocalSequence
from wwguide.custom_axis import (
    AxisError, AxisStep, CustomAxis, load_axes_file, validate_playable_axis,
)
from wwguide.planner.rotation import TeamPlan
from wwguide.roster.loader import Roster, load_roster
from wwguide.vision.state import GameState


MAX_TRACE_STEPS = 100
MAX_AXIS_BYTES = 4 * 1024 * 1024
REPORT_SCHEMA = "wwguide.local-rehearsal"
REPORT_VERSION = 1
FAULTS = {
    "frame": "未取得可识别前台角色的新画面",
    "switch": "切换后模拟画面未确认目标角色",
    "refused": "模拟发送器拒绝此次按压",
    "cancel": "模拟取消：当前步开始前停止",
}
FAULT_CODES = {
    "frame": "control_frame_unavailable",
    "switch": "switch_unconfirmed",
    "refused": "simulated_send_refused",
    "cancel": "simulated_cancel",
}
END_LABELS = {
    "complete": "完成",
    "blocked": "遇到首个阻断",
    "cancelled": "已取消",
    "limit": "达到预览步数上限",
}


@dataclass(frozen=True)
class Fault:
    ordinal: int
    kind: str

    @classmethod
    def parse(cls, value: str) -> Fault:
        match = re.fullmatch(r"([1-9][0-9]{0,2}):(frame|switch|refused|cancel)", value)
        if match is None or int(match[1]) > MAX_TRACE_STEPS:
            raise argparse.ArgumentTypeError("使用 1–100:frame|switch|refused|cancel，例如 2:switch")
        return cls(int(match[1]), match[2])


@dataclass(frozen=True)
class StepPosition:
    ordinal: int
    cycle: int
    step: int
    repeat: int


@dataclass(frozen=True)
class TraceStep:
    ordinal: int
    cycle: int
    step: int
    repeat: int
    op: str
    character_id: str
    slot: int | None
    action: str
    label: str
    start_s: float
    end_s: float
    expected_s: float
    elapsed_s: float
    waited_s: float
    taps: int
    holds: int
    switches: int
    outcome: str
    reason: str


@dataclass(frozen=True)
class RehearsalTrace:
    source: str
    team: tuple[str, ...]
    simulated: bool
    status: str
    reason: str
    steps: tuple[TraceStep, ...]
    stop_code: str
    first_incomplete: StepPosition | None
    first_unattempted: StepPosition | None
    member: int | None

    def report_json(self) -> str:
        """Exclude any user-entered axis labels, identifiers, and paths."""
        result = asdict(self)
        # Character names/IDs and labels are useful in the local text view only.
        result["team_size"] = len(result.pop("team"))
        for row in result["steps"]:
            row.pop("label")
            row.pop("character_id")
        return json.dumps({
            "schema": REPORT_SCHEMA, "schema_version": REPORT_VERSION, **result,
        }, ensure_ascii=False, indent=2, allow_nan=False)


class _VirtualSession:
    """Implements only the local sequence's read/wait/action contract in memory."""

    def __init__(self, roster: Roster) -> None:
        self.roster = roster
        self.clock = 0.0
        self.slot = 0
        self.revision_number = 1
        self.pending_slot: int | None = None
        self.cancelled = False
        self.pause_reason = ""
        self.waited = 0.0
        self.taps = self.holds = self.switches = 0
        self.fault = ""
        self.fault_used = False

    def monotonic(self) -> float:
        return self.clock

    def local_generation(self, _task) -> int | None:
        return None if self.cancelled else 1

    def set_status(self, *_args, **_kwargs) -> None:
        pass

    def revision(self) -> int:
        return self.revision_number

    def sleep(self, seconds: float, *, expected_generation: int) -> bool:
        if self.cancelled or expected_generation != 1:
            return False
        self.clock += seconds
        self.waited += seconds
        return True

    def wait_send_ready(
        self, *, timeout: float | None, expected_generation: int,
        after_revision: int = 0,
    ):
        if self.cancelled or expected_generation != 1:
            return None
        if self.fault == "frame" and timeout is None:
            self.fault_used = True
            self.pause_reason = FAULTS["frame"]
            return None
        if self.pending_slot is not None:
            self.slot, self.pending_slot = self.pending_slot, None
            self.revision_number += 1
        if self.revision_number <= after_revision:
            if timeout is not None:
                self.sleep(timeout, expected_generation=expected_generation)
            # No invented skill/concerto events: conditional waits reach their limit.
            return None
        return SimpleNamespace(
            revision=self.revision_number,
            state=GameState(hud_visible=True, party_visible=True, current_index=self.slot),
        )

    def _action(self, *, mode, seconds, expected_generation, expected_slot, local_input):
        if self.cancelled or expected_generation != 1:
            return False
        if expected_slot != self.slot:
            self.pause_reason = "模拟前台角色与当前步骤不匹配"
            return False
        if self.fault == "refused":
            self.fault_used = True
            self.pause_reason = FAULTS["refused"]
            return False
        local_input.revision = self.revision_number
        self.clock += seconds
        if local_input.op == "switch":
            self.switches += 1
            if self.fault == "switch":
                self.fault_used = True
            else:
                self.pending_slot = local_input.slot
        elif mode == "hold":
            self.holds += 1
        else:
            self.taps += 1
        return True

    def tap(self, _key, seconds, **kwargs) -> bool:
        return self._action(mode="tap", seconds=seconds, **kwargs)

    def hold(self, _key, seconds, *, until=None, **kwargs) -> bool:
        return self._action(mode="hold", seconds=seconds, **kwargs)


def _demo() -> CustomAxis:
    """A tiny complete example that does not load even the bundled roster."""
    return CustomAxis("内置排练示例", ["jinhsi", "changli"], [
        AxisStep("s1", "jinhsi", 0, "wait", "none", 0.20, label="入场等待"),
        AxisStep("s2", "changli", 1, "switch", "none", 0.30, label="切到第二格角色"),
        AxisStep("s3", "changli", 1, "attack", "lmb", 0.23, label="普攻"),
    ], slots=[0, 1], loop_from=None, loop_count=1)


def _position(runner: LocalSequence, ordinal: int) -> StepPosition:
    return StepPosition(ordinal, runner.cycle, runner.index + 1, runner.repeat + 1)


def _following(runner: LocalSequence, ordinal: int) -> StepPosition | None:
    current = runner.steps[runner.index]
    if runner.repeat + 1 < current.repeat:
        return StepPosition(ordinal, runner.cycle, runner.index + 1, runner.repeat + 2)
    next_index = runner._next_index(current)
    if next_index is None:
        return None
    return StepPosition(ordinal, runner.cycle + (next_index <= runner.index),
                        next_index + 1, 1)


def rehearse(
    source: CustomAxis | TeamPlan, *, roster: Roster | None = None,
    max_steps: int = 30, fault: Fault | None = None, member: int | None = None,
) -> RehearsalTrace:
    """Execute only a bounded selection with explicit synthetic observations."""
    if type(max_steps) is not int or not 1 <= max_steps <= MAX_TRACE_STEPS:
        raise ValueError(f"预览步数必须是 1 至 {MAX_TRACE_STEPS}")
    if fault is not None and (fault.kind not in FAULTS or type(fault.ordinal) is not int
                              or not 1 <= fault.ordinal <= max_steps):
        raise ValueError("模拟故障步必须在预览范围内，且故障类型受支持")
    session = _VirtualSession(roster or Roster())
    if isinstance(source, CustomAxis):
        checked = validate_playable_axis(source, roster)
        runner = LocalAxisRunner(session, checked, monotonic=session.monotonic)
    elif isinstance(source, TeamPlan):
        runner = LocalPlanRunner(session, source, monotonic=session.monotonic)
    else:
        raise TypeError("source must be an axis or a team plan")
    session.slot = runner.slots[0]
    rows: list[TraceStep] = []
    status, reason, stop_code = (
        "limit", f"已预演 {max_steps} 步；不是完整战斗执行结果", "preview_limit")
    first_incomplete = first_unattempted = None
    for ordinal in range(1, max_steps + 1):
        step = runner.steps[runner.index]
        attempted = _position(runner, ordinal)
        following = _following(runner, ordinal + 1)
        expected = step.delay + runner._duration(step, runner._next_index(step))
        start = session.clock
        session.waited = 0.0
        session.taps = session.holds = session.switches = 0
        session.fault = fault.kind if fault is not None and ordinal == fault.ordinal else ""
        session.pause_reason = ""
        if session.fault == "cancel":
            session.cancelled = True
            session.fault_used = True
        runner.tick()
        category = ("switch" if step.op == "switch" else "wait" if not step.sends_input
                    else "hold" if step.hold else "tap")
        event_status = "ok"
        event_reason = (f"条件 {step.condition} 未模拟，按时间窗预览"
                        if step.condition else "")
        if session.cancelled:
            status, reason = event_status, event_reason = "cancelled", FAULTS["cancel"]
            stop_code = FAULT_CODES["cancel"]
            first_incomplete = first_unattempted = attempted
        elif runner.error:
            status, reason = event_status, event_reason = "blocked", runner.error
            stop_code = FAULT_CODES.get(session.fault, "sequence_blocked")
            first_incomplete, first_unattempted = attempted, following
        elif runner.done:
            status, reason, stop_code = "complete", runner.completion_label, "sequence_complete"
        rows.append(TraceStep(
            ordinal, attempted.cycle, attempted.step, attempted.repeat, step.op, step.char_id,
            step.slot + 1 if step.slot >= 0 else None, category, step.label, round(start, 3),
            round(session.clock, 3), round(expected, 3), round(session.clock - start, 3),
            round(session.waited, 3), session.taps, session.holds, session.switches,
            event_status, event_reason))
        if status != "limit":
            break
    if fault is not None and not session.fault_used:
        reason += "；指定的模拟故障未触发"
    if status == "limit":
        first_unattempted = _position(runner, len(rows) + 1)
    return RehearsalTrace(
        runner.source, tuple(runner.team), True, status, reason, tuple(rows), stop_code,
        first_incomplete, first_unattempted, member)


def _plain(trace: RehearsalTrace) -> str:
    lines = ["离线排练 · 模拟画面与时钟，不发送真实输入"]
    for row in trace.steps:
        status = END_LABELS.get(row.outcome, "已走步")
        slot = f"第{row.slot}格" if row.slot is not None else "无角色格"
        # Axis labels are supplied by the selected file; don't emit terminal controls.
        label = re.sub(r"[\x00-\x1f\x7f-\x9f]", " ", row.label)
        lines.append(
            f"{row.ordinal:03d}  轮{row.cycle}/步{row.step}/重复{row.repeat}  "
            f"{row.start_s:.3f}–{row.end_s:.3f}s  [{row.action}/{row.op}] "
            f"{label}（{slot}） · {status}；"
            f"等待 {row.waited_s:.3f}s / 点按 {row.taps} / 长按 {row.holds} / 切人 {row.switches}"
            + (f" · {row.reason}" if row.reason else ""))
    lines.append(f"结果：{END_LABELS[trace.status]} · {trace.reason}")
    if trace.first_unattempted is not None:
        next_step = trace.first_unattempted
        lines.append(f"首个未尝试：第 {next_step.ordinal} 项（轮{next_step.cycle}/"
                     f"步{next_step.step}/重复{next_step.repeat}）")
    return "\n".join(lines)


def _team(text: str, roster: Roster) -> TeamPlan:
    from wwguide.planner.planner import plan_team

    ids = []
    for name in re.split(r"[,，]+", text):
        name = name.strip()
        if not name:
            continue
        char = roster.get(name) or roster.by_name(name)
        if char is None:
            raise ValueError(f"角色库里没有：{name}")
        ids.append(char.id)
    if not 1 <= len(ids) <= 3 or len(set(ids)) != len(ids):
        raise ValueError("请给出 1 至 3 个互不重复的角色")
    return plan_team(ids, roster)


def _select_axis(path: Path, member: int | None, roster: Roster) -> tuple[CustomAxis, int | None]:
    if not path.is_file() or path.stat().st_size > MAX_AXIS_BYTES:
        raise ValueError("请指定不超过 4 MiB 的轴文件")
    axes, _warnings = load_axes_file(path, roster, for_editing=True)
    if len(axes) != 1 and member is None:
        raise ValueError(f"该文件有 {len(axes)} 条轴，请用 --member 指定从 1 开始的序号")
    index = 1 if member is None else member
    if not 1 <= index <= len(axes):
        raise ValueError(f"合集成员序号 {index} 超出范围（共 {len(axes)} 条）")
    return axes[index - 1], member


def _save_report(output: Path, report: str) -> None:
    # Stage next to the destination and atomically publish without replacing.
    pending: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(dir=output.parent, delete=False) as stream:
            pending = Path(stream.name)
            stream.write((report + "\n").encode("utf-8"))
            stream.flush()
            os.fsync(stream.fileno())
        if os.name == "nt":
            os.rename(pending, output)  # Windows rename refuses an existing destination.
        else:
            os.link(pending, output)  # POSIX rename would replace, while link refuses.
    finally:
        if pending is not None:
            pending.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="无屏幕、无输入的本地战斗轴离线排练")
    choice = parser.add_mutually_exclusive_group()
    choice.add_argument("--team", metavar="ROLE,ROLE", help="按角色 ID 或中文名生成计划")
    choice.add_argument("--axis", type=Path, help="只读取显式指定的单轴或合集文件")
    parser.add_argument("--member", type=int, help="指定合集中的一条轴（序号从 1 开始）")
    parser.add_argument("--output", type=Path, help="另存版本化 JSON 报告，不覆盖同名文件")
    parser.add_argument("--max-steps", type=int, default=30, help="最多预览 1–100 步，默认 30")
    parser.add_argument("--inject", type=Fault.parse, help="步骤序号:frame|switch|refused|cancel")
    parser.add_argument("--format", choices=("text", "json"), default="text")
    args = parser.parse_args(argv)
    if args.member is not None and args.axis is None:
        parser.error("--member 必须与 --axis 一起使用")
    try:
        roster = None
        member = None
        if args.team is not None:
            roster = load_roster()
            source = _team(args.team, roster)
        elif args.axis is not None:
            roster = load_roster()
            source, member = _select_axis(args.axis, args.member, roster)
        else:
            source = _demo()
        trace = rehearse(source, roster=roster, max_steps=args.max_steps,
                         fault=args.inject, member=member)
    except (AxisError, OSError, ValueError) as exc:
        parser.error(str(exc))
    rc = {"complete": 0, "limit": 0, "blocked": 3, "cancelled": 130}[trace.status]
    report = trace.report_json() if args.format == "json" or args.output is not None else None
    print(report if args.format == "json" else _plain(trace))
    if args.output is not None:
        try:
            _save_report(args.output, report)
        except FileExistsError:
            print("未保存报告：目标文件已存在，未覆盖。请选择一个新文件名。", file=sys.stderr)
            return rc or 2
        except OSError as exc:
            print(f"未保存报告：{exc.strerror or type(exc).__name__}", file=sys.stderr)
            return rc or 2
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
