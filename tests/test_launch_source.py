"""Launch-source copy and transitions, using Tcl only (no Tk windows)."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import tkinter as tk

from wwguide.custom_axis import new_axis
from wwguide.ui.launch_source import describe_start_source
from wwguide.ui.main_window import EMPTY_CHOICE, MainWindow


def summary(**overrides):
    choices = {"auto_input": False, "manual_team": None, **overrides}
    return describe_start_source(**choices)


@pytest.fixture
def panel():
    # Tcl has StringVars and callbacks but no Tk window manager or visible
    # window. This deliberately never starts App, captures, or sends input.
    tcl = tk.Tcl()
    assert not tcl.call("info", "commands", "wm")
    w = MainWindow.__new__(MainWindow)
    w.root = tcl
    w.roster = SimpleNamespace(
        display_name=lambda cid: {"jinhsi": "今汐", "sanhua": "散华"}[cid],
        get=lambda cid: object() if cid in ("jinhsi", "sanhua") else None)
    w.auto_var = tk.BooleanVar(tcl, False)
    w.mode_var = tk.StringVar(tcl, "auto")
    w.team_vars = [
        tk.StringVar(tcl, "今汐 · jinhsi"),
        tk.StringVar(tcl, "散华 · sanhua"),
        tk.StringVar(tcl, EMPTY_CHOICE),
    ]
    w.start_source_var = tk.StringVar(tcl)
    w.start_source_detail_var = tk.StringVar(tcl)
    w.axis_name_var = tk.StringVar(tcl)
    w.rl_model_var = tk.StringVar(tcl)
    w.start_source_label = Mock()
    w.start_button = Mock()
    w.key_row = Mock()
    w.risk_frame = Mock()
    w.top_status = Mock()
    w._capturing = False
    w.set_message = Mock()
    w.axis = w.axis_file = w.rl_model = w.frame_path = w.session = None
    w._imported_axes = []
    w._axis_draft_paths = {}
    return w


def test_tcl_mode_switch_and_auto_toggle_do_not_use_preselection(panel):
    panel._on_mode_change()
    assert panel.start_source_var.get() == "只提示 · 自动排轴（画面识别）"
    assert "今汐" not in panel.start_source_detail_var.get()
    assert "会等识别" in panel.start_source_detail_var.get()
    assert "不发送按键" in panel.start_source_detail_var.get()
    panel.mode_var.set("manual")
    panel._on_mode_change()
    assert panel.start_source_var.get() == "只提示 · 自动排轴（手选阵容）"
    assert "今汐 / 散华" in panel.start_source_detail_var.get()
    panel.team_vars[1].set("今汐 · jinhsi")
    panel._refresh_overview()
    assert "暂不能启动" in panel.start_source_var.get()
    assert "同一个角色" in panel.start_source_detail_var.get()
    panel.team_vars[1].set(EMPTY_CHOICE)
    panel.auto_var.set(True)
    panel._on_auto_toggle()
    assert panel.start_source_var.get() == "自动打出 · 自动排轴（手选阵容）"
    assert "散华" not in panel.start_source_detail_var.get()


def test_tcl_selected_collection_member_changes_source_and_never_uses_preselection(panel):
    axes = [new_axis("同名轴", ["jinhsi"]), new_axis("同名轴", ["sanhua"])]
    panel.mode_var.set("manual")
    panel._set_axis_collection(axes, "bundle.json", axes[0])
    assert "合集 1/2" in panel.start_source_var.get()
    panel._choose_collection_member = lambda members, index: 1
    panel._switch_axis_member()
    assert panel.axis is axes[1]
    assert "合集 2/2" in panel.start_source_var.get()
    assert "只提示" in panel.start_source_var.get()
    panel.auto_var.set(True)
    panel._on_auto_toggle()
    assert panel.start_source_var.get().startswith("自动打出 · 自定义轴")
    assert "使用轴内阵容" in panel.start_source_detail_var.get()


def test_tcl_choosing_model_updates_summary_and_warns_for_both_conflicts(panel, monkeypatch):
    from tkinter import filedialog, messagebox
    from wwguide.rl import numpy_policy

    panel._on_rl_confidence_change = lambda: None
    monkeypatch.setattr(filedialog, "askopenfilename", lambda **_kwargs: "chosen-policy.npz")
    monkeypatch.setattr(messagebox, "showinfo", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(numpy_policy, "load_numpy_policy", lambda _path: SimpleNamespace(
        observation_dim=21, action_count=10,
        training_diagnostics=lambda: {"available": False}))
    panel._choose_rl_model()
    assert "只提示 · 已选实时策略：chosen-policy.npz" == panel.start_source_var.get()
    assert "不能启动" in panel.start_source_detail_var.get()
    panel.auto_var.set(True)
    panel._on_auto_toggle()
    assert panel.start_source_var.get() == "自动打出 · 实时策略：chosen-policy.npz"
    assert "不按自动排轴发键" in panel.start_source_detail_var.get()
    panel._apply_axis_to_ui(new_axis("手动轴", ["jinhsi"]), "draft.json")
    assert "自定义轴与实时策略冲突" in panel.start_source_var.get()
    assert "二者不能同时启动" in panel.start_source_detail_var.get()
    assert panel.rl_model == "chosen-policy.npz" and panel.auto_var.get()


@pytest.mark.parametrize("options, fragment, blocked", [
    ({"axis_requested": True}, "指定轴未载入", True),
    ({"auto_input": True, "static_frame": True}, "静态图片只允许预览", True),
    ({"static_frame": True}, "只提示（图片预览）", False),
    ({"manual_team": ()}, "暂不能启动", True),
    ({"axis_name": "自编循环", "manual_team": ()}, "自定义轴：自编循环", False),
    ({"auto_input": True, "model_name": "rl.npz", "axis_name": "自编循环",
      "collection": (2, 3)}, "自定义轴与实时策略冲突", True),
])
def test_source_blockers_are_explicit(options, fragment, blocked):
    result = summary(**options)
    assert fragment in result.headline
    assert result.blocked == blocked
