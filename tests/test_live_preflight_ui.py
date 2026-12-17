"""UI dry-run checks with synthetic JSONL and a Tcl interpreter, no Tk window."""
import ast
import inspect
from pathlib import Path
import textwrap
import threading
import time
from unittest.mock import Mock

import pytest
import tkinter as tk
from tkinter import filedialog

from tests.test_demo_ui import panel
from tests.test_live_dry_run import _record
from wwguide.rl import live_data
from wwguide.rl.features import TransitionRecorder
from wwguide.ui.main_window import MainWindow


@pytest.fixture
def review(panel):
    assert not panel.root.call("info", "commands", "wm")
    for name in ("recording_check_var", "recording_check_detail_var",
                 "video_status_var", "video_detail_var"):
        setattr(panel, name, tk.StringVar(panel.root, f"previous:{name}"))
    panel._video_job_running = False
    panel._video_job_generation = 0
    panel._video_job_after_id = None
    panel._video_action_buttons = []
    panel.live_eval_button = Mock()
    panel.live_eval_button.cget.return_value = "normal"
    panel.recording_check_button = Mock()
    panel.recording_check_button.cget.return_value = "normal"
    return panel


def finish(review):
    deadline = time.monotonic() + 7
    while review._video_job_running and time.monotonic() < deadline:
        review.root.update()
        time.sleep(.008)
    assert not review._video_job_running, review.recording_check_var.get()


def test_startup_and_navigation_never_scan_recordings():
    src = ast.parse(textwrap.dedent(inspect.getsource(MainWindow)))
    calls = [
        (func.name, node.func.attr)
        for func in src.body[0].body if isinstance(func, ast.FunctionDef)
        for node in ast.walk(func) if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute) and node.func.attr == "_refresh_data_page"
    ]
    assert not calls
    assert '"刷新概览", self._refresh_data_page' in inspect.getsource(MainWindow._build_training_page)


def test_no_pick_no_job_or_source_probe(review, monkeypatch):
    monkeypatch.setattr(filedialog, "askopenfilenames", lambda **_kwargs: ())
    preview = Mock(side_effect=AssertionError("read without file selection"))
    monkeypatch.setattr(live_data, "preview_live_training", preview)
    review._choose_live_preflight()
    preview.assert_not_called()
    assert not review._video_job_running
    assert review.recording_check_var.get() == "previous:recording_check_var"


def test_preflight_reads_selected_files_in_worker_and_reports_real_split(review, tmp_path, monkeypatch):
    paths = [tmp_path / f"private-file-{i}.jsonl" for i in range(4)]
    a, b, idle, untouched = paths
    _record(a, "hidden-session-a", ["attack", "skill", "wait"] * 3)
    _record(b, "hidden-session-b", ["dodge", "attack", "wait"] * 3)
    _record(idle, "hidden-idle", ["wait"] * 5)
    _record(untouched, "hidden-unselected", ["attack"] * 12)
    selected = [a, b, idle]
    before = {p: p.read_bytes() for p in paths}
    monkeypatch.setattr(filedialog, "askopenfilenames", lambda **_kwargs: tuple(map(str, selected)))
    main_tid = threading.get_ident()
    real_open = Path.open
    real_preview = live_data.preview_live_training
    seen = []

    def read_only_open(self, *args, **kwargs):
        mode = kwargs.get("mode", args[0] if args else "r")
        assert self in selected, "preflight touched an unselected file"
        assert not any(char in mode for char in "wax+"), "preflight opened a writer"
        return real_open(self, *args, **kwargs)

    def preview(inputs):
        seen.append((threading.get_ident(), list(inputs)))
        return real_preview(inputs)

    with monkeypatch.context() as guard:
        guard.setattr(live_data, "preview_live_training", preview)
        guard.setattr(Path, "open", read_only_open)
        guard.setattr(TransitionRecorder, "__init__", Mock(side_effect=AssertionError("constructed writer")))
        review._choose_live_preflight()
        assert review._video_job_running
        finish(review)

    assert len(seen) == 1 and seen[0][0] != main_tid and seen[0][1] == selected
    text = review.recording_check_var.get() + "\n" + review.recording_check_detail_var.get()
    assert "12 条可用非等待动作" in text and "全等待 1 个" in text and "会话筛选 5" in text
    assert "按不同会话 ID 留出" in text and "验证候选 6 条非等待" in text
    assert "未训练、未创建模型" in text
    assert "hidden-" not in text and "private-file-" not in text
    assert review.video_status_var.get() == "previous:video_status_var"
    assert review.video_detail_var.get() == "previous:video_detail_var"
    assert {p: p.read_bytes() for p in tmp_path.iterdir()} == before
    assert review.recording_check_button.configure.call_args.kwargs == {"state": "normal"}


def test_old_sources_are_not_independent_and_all_wait_is_not_usable(review, tmp_path, monkeypatch):
    chosen = []
    monkeypatch.setattr(filedialog, "askopenfilenames", lambda **_kwargs: tuple(map(str, chosen)))
    a, b, idle = (tmp_path / name for name in ("older-a.jsonl", "older-b.jsonl", "idle.jsonl"))
    _record(a, "", ["attack", "wait", "dodge"] * 3)
    b.write_bytes(a.read_bytes())  # copy is deliberately not an independent source.
    _record(idle, "idle", ["wait"] * 105)
    chosen[:] = [a, b]
    review._choose_live_preflight()
    finish(review)
    assert "按组切分" in review.recording_check_detail_var.get()
    assert "旧文件，不能证明独立" in review.recording_check_detail_var.get()
    assert "12 条可用非等待动作" in review.recording_check_var.get()
    chosen[:] = [idle]
    review._choose_live_preflight()
    finish(review)
    assert "无可用非等待动作" in review.recording_check_var.get()
    assert "剔除 105 条" in review.recording_check_detail_var.get()
    assert "全等待 1 个" in review.recording_check_detail_var.get()
    assert "没有留出验证" in review.recording_check_detail_var.get()


def test_unreadable_input_reports_in_recording_area_and_allows_retry(review, tmp_path, monkeypatch):
    monkeypatch.setattr(filedialog, "askopenfilenames",
                        lambda **_kwargs: (str(tmp_path / "no-such.jsonl"),))
    review._choose_live_preflight()
    finish(review)
    assert "只读样本体检失败" in review.recording_check_var.get()
    assert "第 1 个录制输入" in review.recording_check_var.get()
    assert "no-such" not in review.recording_check_var.get()
    assert "确认选定的 JSONL" in review.recording_check_detail_var.get()
    assert "录制概览" in review.set_message.call_args.args[0]
    assert review.recording_check_button.configure.call_args.kwargs == {"state": "normal"}
