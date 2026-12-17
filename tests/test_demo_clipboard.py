"""Privacy and lifecycle checks for the explicit copy action; no real clipboard."""
from types import SimpleNamespace
from unittest.mock import Mock

import tkinter as tk

from tests.test_demo_ui import panel
from wwguide.ui.demo_status import format_demo_diagnostics


def test_untrusted_fields_never_enter_clipboard_summary():
    packet = {
        "actions_written": 2, "wait_written": 1, "foreground_blocked": 5,
        "hud_blocked": 8, "backend_errors": 3, "writer_errors": 1,
        "polls": 50, "key_snapshots": 32, "readiness": "stopped",
        "message": "secret MESSAGE", "path": r"C:\Users\Private\demo.jsonl",
        "window_title": "secret TITLE", "key": "secret KEY", "frames": ["secret FRAME"],
        "status": "secret STATUS",
    }
    text = format_demo_diagnostics(packet, phase="stopped", seen_ready=True,
                                   last_readiness="ready")
    for phrase in ("已停止", "已录到真人动作", "确认过就绪：是", "真人动作：2 条；等待：1 条",
                   "前台拦截 5", "HUD 拦截 8", "采样错误 3", "写入错误 1", "成功状态采样 32"):
        assert phrase in text
    for private in ("Private", ".jsonl", "secret", "TITLE", "KEY", "FRAME", "STATUS"):
        assert private not in text


def test_unknown_readiness_and_untyped_counters_do_not_leak_or_claim_zero():
    text = format_demo_diagnostics({
        "readiness": "title-content", "actions_written": True,
        "wait_written": "path-content", "foreground_blocked": -1,
    }, phase="stopped", last_readiness="secret-previous")
    assert "样本结果未确认" in text and "最近观测状态：未确认" in text
    assert "前台拦截 未提供" in text and "真人动作：未提供" in text
    assert not any(word in text for word in ("title-content", "path-content", "secret-previous", "True"))


def test_copy_idle_prepared_and_wait_only_final_with_fake_clipboard(panel, tmp_path):
    clear, append = Mock(), Mock()
    panel.root.clipboard_clear = clear
    panel.root.clipboard_append = append
    panel.demo_var.set(False)
    panel._refresh_demo_preparation()
    panel._copy_demo_diagnostics()
    assert "状态：未录制" in append.call_args.args[0]
    panel.demo_var.set(True)
    panel._refresh_demo_preparation()
    panel._copy_demo_diagnostics()
    assert "已准备，未开始录制" in append.call_args.args[0]
    assert "真人动作：" not in append.call_args.args[0]

    raw = {"actions_written": 0, "wait_written": 105, "readiness": "ready",
           "foreground_blocked": 3, "hud_blocked": 2, "backend_errors": 1, "writer_errors": 0}
    recorder = SimpleNamespace(running=True, diagnostics=lambda: dict(raw))
    panel.session = SimpleNamespace(_rl_demo=recorder, overlay=None, plan=object())
    target = tmp_path / "private-user-demo.jsonl"
    panel._begin_demo_status(target)
    recorder.running = False
    raw["readiness"] = "stopped"
    panel.session._rl_demo = None
    panel._on_session_stop()
    panel._copy_demo_diagnostics()
    copied = append.call_args.args[0]
    assert "只有等待，未录到真人动作" in copied and "等待：105 条" in copied
    assert "最近观测状态：已就绪" in copied and "确认过就绪：是" in copied
    assert "前台拦截 3" in panel.demo_session_detail_var.get()
    assert "private-user-demo" not in copied and str(tmp_path) not in copied
    assert "未发送" in panel.set_message.call_args.args[0]
    clear.assert_called()
    assert clear.call_count == append.call_count == 3


def test_clipboard_failure_never_claims_copy(panel):
    panel.root.clipboard_clear = Mock(side_effect=tk.TclError("busy"))
    panel.root.clipboard_append = Mock()
    panel._copy_demo_diagnostics()
    panel.root.clipboard_append.assert_not_called()
    assert "诊断未复制" in panel.set_message.call_args.args[0]
    assert panel.set_message.call_args.kwargs["error"] is True
