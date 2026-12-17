"""Validate demo UI state and isolation without a window, capture, or key polling."""
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import tkinter as tk

from wwguide.ui.demo_status import DEMO_SESSIONS_DIR, describe_demo, reserve_demo_file
from wwguide.ui.main_window import MainWindow
from wwguide.ui.overlay import Overlay


@pytest.fixture
def panel(tmp_path, monkeypatch):
    import wwguide.app as app

    monkeypatch.setattr(app, "DATA", tmp_path)
    tcl = tk.Tcl()
    assert not tcl.call("info", "commands", "wm")
    w = MainWindow.__new__(MainWindow)
    w.root = tcl
    w.roster = SimpleNamespace()
    w.demo_var = tk.BooleanVar(tcl, True)
    w.record_var = tk.BooleanVar(tcl, False)
    w.auto_var = tk.BooleanVar(tcl, False)
    for attr in ("demo_session_var", "demo_session_detail_var", "data_summary_var",
                 "recording_preview_var", "training_quality_var", "training_state_var",
                 "training_state_detail_var", "data_metric"):
        setattr(w, attr, tk.StringVar(tcl))
    w.session = w.rl_model = w._demo_recorder = w._demo_output = w._focus_after_id = None
    w._auto_start_after_id = w._demo_poll_after_id = w.frame_path = w.rl_demo = None
    w._demo_quitting = w._demo_stopping = False
    w.set_message = Mock()
    yield w
    w._cancel_demo_poll()


def sample(action, source):
    return json.dumps({"action": action, "observation": [0.0] * 21,
                       "reward": 0.0, "metadata": {"source": source}},
                      ensure_ascii=False) + "\n"


def test_each_demo_opens_a_new_file_without_touching_existing_data(panel, tmp_path):
    base = tmp_path / "rl"
    base.mkdir()
    old = base / "human-demo.jsonl"
    old.write_bytes(b"existing user data")
    first, second = (Path(panel._rl_demo_path()) for _ in range(2))
    assert first != second
    assert first.parent == second.parent == base / DEMO_SESSIONS_DIR
    assert first.read_bytes() == second.read_bytes() == b""
    assert old.read_bytes() == b"existing user data"
    panel.auto_var.set(True)
    assert panel._rl_demo_path() is None
    assert len(list(first.parent.glob("*.jsonl"))) == 2


def test_explicit_destination_is_reserved_once_and_existing_path_is_never_appended(panel, tmp_path):
    requested = tmp_path / "requested.jsonl"
    requested.write_bytes(b"keep me")
    with pytest.raises(ValueError, match="已存在"):
        reserve_demo_file(tmp_path / "rl", requested)
    assert requested.read_bytes() == b"keep me"
    fresh = tmp_path / "private-session.jsonl"
    panel.rl_demo = str(fresh)
    assert Path(panel._rl_demo_path()) == fresh
    assert Path(panel._rl_demo_path()).parent == tmp_path / "rl" / DEMO_SESSIONS_DIR
    assert fresh.read_bytes() == b""


def test_ready_wait_then_action_and_stop_use_retained_redacted_diagnostics(panel, tmp_path):
    data = {"readiness": "awaiting_foreground", "actions_written": 0, "wait_written": 0}
    recorder = SimpleNamespace(running=True, diagnostics=lambda: dict(data))
    reveal = Mock()
    panel.session = SimpleNamespace(_rl_demo=recorder, overlay=SimpleNamespace(set_demo_status=reveal), plan=object())
    panel._refresh_demo_preparation()
    assert "尚未开始" in panel.demo_session_var.get()
    panel._begin_demo_status(tmp_path / "new.jsonl")
    assert "等待游戏在前台" in panel.demo_session_var.get()
    assert "已就绪" not in panel.demo_session_var.get()
    panel._cancel_demo_poll()
    data.update(readiness="ready", wait_written=105)
    panel._poll_demo_status()
    assert "已就绪" in panel.demo_session_var.get()
    assert "尚无真人动作" in panel.demo_session_var.get()
    panel._cancel_demo_poll()
    data.update(actions_written=3, readiness="ready")
    panel._poll_demo_status()
    assert "已录到 3 条真人动作" in panel.demo_session_var.get()
    assert reveal.call_count == 3
    panel.session._rl_demo = None  # App drops its own reference before on_stop.
    recorder.running = False
    panel._on_session_stop()
    assert "已停止 · 录到 3 条真人动作" in panel.demo_session_var.get()
    assert panel._demo_recorder is None
    assert panel._last_demo_output == tmp_path / "new.jsonl"


def test_stop_waits_for_final_counts_then_marks_wait_only(panel, tmp_path):
    data = {"readiness": "ready", "actions_written": 0, "wait_written": 105}
    recorder = SimpleNamespace(running=True, diagnostics=lambda: dict(data))
    panel.session = SimpleNamespace(_rl_demo=recorder, overlay=None, plan=None)
    panel._begin_demo_status(tmp_path / "test.jsonl")
    assert "等待确认阵容" in panel.demo_session_var.get()
    assert "已就绪" not in panel.demo_session_var.get()
    panel._on_session_stop()
    assert "正在停止" in panel.demo_session_var.get()
    assert "尚未确认最终结果" in panel.demo_session_detail_var.get()
    panel._cancel_demo_poll()
    recorder.running = False
    panel._poll_demo_status()
    assert "只有等待，未录到真人动作" in panel.demo_session_var.get()
    assert "105" in panel.demo_session_detail_var.get()
    assert not panel._demo_poll_after_id


def test_training_overview_does_not_treat_waits_or_smoke_as_usable_actions(panel, tmp_path):
    base = tmp_path / "rl"
    folder = base / DEMO_SESSIONS_DIR
    folder.mkdir(parents=True)
    recent = folder / "demo-20260101-000000-a.jsonl"
    recent.write_text(sample("等待", "human") * 105, encoding="utf-8")
    (base / "human-demo-smoke.jsonl").write_text(sample("attack", "human") * 70, encoding="utf-8")
    (base / "live-recording.jsonl").write_text(sample("skill", "hint") * 60, encoding="utf-8")
    panel._refresh_data_page()
    assert "只有等待 · 未录到真人动作" == panel.training_state_var.get()
    assert "105 条真人等待记录" in panel.training_state_detail_var.get()
    assert "235 条记录" in panel.data_summary_var.get()
    recent.write_text(sample("attack", "human") * 30 + sample("wait", "human"), encoding="utf-8")
    panel._refresh_data_page()
    assert "可继续" in panel.training_state_var.get()
    assert "30 条真人动作" in panel.training_state_detail_var.get()


def test_old_or_stale_readiness_not_promoted_and_overlay_is_separate(panel):
    assert "无法确认" in describe_demo(None, stopping=True, running=False).headline
    stale = describe_demo({"actions_written": 0, "wait_written": 15}, running=True, stopping=False)
    assert "等待确认" in stale.headline and "已就绪" not in stale.headline
    overlay = Overlay.__new__(Overlay)
    overlay._destroyed = overlay._demo_visible = False
    overlay.demo_status_var = tk.StringVar(panel.root)
    overlay.status_var = tk.StringVar(panel.root, "coach-status")
    overlay.demo_status_label = Mock()
    overlay.set_demo_status("录制准备中")
    assert overlay.demo_status_var.get() == "录制准备中"
    assert overlay.status_var.get() == "coach-status"
    overlay.set_demo_status("")
    overlay.demo_status_label.pack_forget.assert_called_once()



def test_start_uses_only_prompt_mode_and_fresh_demo_target(panel, tmp_path, monkeypatch):
    import wwguide.ui.main_window as ui

    panel.monitor_var = tk.StringVar(panel.root, "1")
    panel.region_var = tk.StringVar(panel.root, "")
    panel.toggle_key = "F10"
    panel._auto_start = False
    panel.selected_team = lambda: ["jinhsi", "sanhua"]
    panel.root.withdraw = Mock()  # Tcl only, no mapped window to hide.
    provider = SimpleNamespace(running=False, diagnostics=lambda: {"readiness": "stopped"})
    created = Mock(return_value=SimpleNamespace(auto_input_enabled=False,
                                               _rl_demo=provider, overlay=None))
    monkeypatch.setattr(ui, "App", created)
    monkeypatch.setattr(ui, "plan_team", lambda *_args: SimpleNamespace(steps=[object()], warnings=[]))
    panel.start_session()
    assert created.call_args.kwargs["rl_demo"] is None
    assert not (tmp_path / "rl" / DEMO_SESSIONS_DIR).exists()
    assert "未录制真人示范" in panel.demo_session_var.get()
    panel._on_session_stop()
    panel._start_human_demo()
    _, request = created.call_args
    assert request["auto_input"] is False and not request["rl_record"]
    target = Path(request["rl_demo"])
    assert target.parent == tmp_path / "rl" / DEMO_SESSIONS_DIR
    assert target.read_bytes() == b""
    assert "录制未运行" in panel.demo_session_var.get()  # Fake App did not start a recorder.


def test_live_evaluation_refuses_wait_only_without_scoring(panel, monkeypatch):
    from tkinter import filedialog
    from wwguide.rl import features, evaluation, numpy_policy

    panel.rl_model = "unused-policy.npz"
    panel.rl_min_confidence = 0.65
    panel.live_eval_var, panel.live_eval_detail_var = Mock(), Mock()
    panel.choose_model_button, panel.clear_model_button = Mock(), Mock()
    monkeypatch.setattr(filedialog, "askopenfilename", lambda **_kw: "fake-waits.jsonl")
    monkeypatch.setattr(numpy_policy, "load_numpy_policy", lambda _path: None)
    row = SimpleNamespace(action="wait", metadata={"source": "human"})
    monkeypatch.setattr(features, "read_transitions",
                        lambda _path, **_kwargs: ([row] * 105, 0))
    score = Mock()
    monkeypatch.setattr(evaluation, "evaluate_live_policy", score)
    def run_without_window(_label, job, _done, **kwargs):
        with pytest.raises(ValueError, match="只有等待"):
            job()
    panel._run_video_job = run_without_window
    panel._evaluate_rl_model()
    score.assert_not_called()


def test_cli_requested_path_is_prepared_not_reserved_until_explicit_demo_button(panel, tmp_path, monkeypatch):
    import wwguide.ui.main_window as ui

    explicit = tmp_path / "requested-by-cli.jsonl"
    panel.rl_demo = str(explicit)
    panel.monitor_var = tk.StringVar(panel.root, "1")
    panel.region_var = tk.StringVar(panel.root, "")
    panel.toggle_key = "F10"
    panel._auto_start = False
    panel.selected_team = lambda: ["jinhsi", "sanhua"]
    panel.root.withdraw = Mock()
    overlay = SimpleNamespace(set_demo_status=Mock())
    created = Mock(return_value=SimpleNamespace(
        auto_input_enabled=False, _rl_demo=None, overlay=overlay))
    monkeypatch.setattr(ui, "App", created)
    monkeypatch.setattr(ui, "plan_team", lambda *_args: SimpleNamespace(steps=[object()], warnings=[]))
    panel._refresh_demo_preparation()
    assert "尚未开始录制" in panel.demo_session_var.get()
    assert not explicit.exists()
    panel.start_session()
    assert created.call_args.kwargs["rl_demo"] is None
    assert not explicit.exists()
    assert "状态：本次只提示，未录制" in panel._demo_diagnostics_text
    overlay.set_demo_status.assert_called_once_with("本次只提示 · 未录制真人示范")
    panel._on_session_stop()
    panel._start_human_demo()
    assert created.call_args.kwargs["rl_demo"] == str(explicit)
    assert created.call_args.kwargs["auto_input"] is False and explicit.read_bytes() == b""


@pytest.mark.parametrize("enabled, automatic", [(False, False), (True, True)])
def test_explicit_demo_button_never_runs_with_unprepared_or_automatic_mode(
        panel, tmp_path, monkeypatch, enabled, automatic):
    import wwguide.ui.main_window as ui

    created = Mock()
    monkeypatch.setattr(ui, "App", created)
    panel.auto_var.set(automatic)
    panel.demo_var.set(enabled)
    panel._start_human_demo()
    created.assert_not_called()
    assert panel.auto_var.get() == automatic
    assert panel.demo_var.get() == enabled
    assert "未开始录制" in panel.set_message.call_args.args[0]
    assert not (tmp_path / "rl").exists()
