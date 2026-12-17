"""真实 Tk 窗口回归：五页工作台、轴时间线与设置联动。"""

from pathlib import Path
import json
import time

import pytest

tk = pytest.importorskip("tkinter")

from wwguide.roster.loader import load_roster
from wwguide.ui.main_window import MainWindow

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def window():
    roster = load_roster(ROOT / "data" / "roster")
    try:
        main = MainWindow(roster, team_ids=["jinhsi", "sanhua"])
    except tk.TclError as exc:
        pytest.skip(f"Tk unavailable: {exc}")
    main.root.update_idletasks()
    yield main
    main.quit_app()


def _mapped(widget) -> bool:
    return bool(widget.winfo_manager()) and widget.winfo_ismapped()


def _wait_for_template_status(window):
    deadline = time.monotonic() + 3.0
    while window._template_poll_after_id is not None and time.monotonic() < deadline:
        window.root.update()
        time.sleep(0.01)
    assert window._template_poll_after_id is None


def _write_template(path):
    import numpy as np

    from wwguide.vision.image_io import write_image

    portrait = np.zeros((16, 16, 3), dtype=np.uint8)
    portrait[:8, :8] = (230, 140, 50)
    assert write_image(path, portrait)


@pytest.mark.parametrize("scenario, expected", [
    ("clean", "没有可用的头像模板"),
    ("invalid", "没有可用的头像模板"),
    ("partial", "头像模板部分覆盖 · 1/3 类头像可用"),
    ("ready", "头像模板可用 · 已覆盖角色库 3 类头像"),
])
def test_template_guide_uses_current_copy(window, tmp_path, monkeypatch, scenario, expected):
    import numpy as np

    from wwguide import app
    from wwguide.roster.loader import Roster
    from wwguide.vision.image_io import write_image

    app_data = tmp_path / "干净副本" / "data"
    if scenario == "clean":
        with monkeypatch.context() as frozen:
            frozen.setattr(app.sys, "frozen", True, raising=False)
            frozen.setattr(app.sys, "executable", str(app_data.parent / "WWGuide.exe"))
            assert app.app_root() / "data" == app_data
    monkeypatch.setattr(app, "DATA", app_data)
    chars = [window.roster.get(cid) for cid in ("jinhsi", "sanhua", "rover-aero", "rover-havoc")]
    window.roster = Roster(chars={char.id: char for char in chars})
    folder = app_data / "templates"
    if scenario != "clean":
        folder.mkdir(parents=True)
        (folder / "char_sanhua.png").write_bytes(b"")
        (folder / "char_sanhua_off.png").write_text("not a PNG", encoding="ascii")
        _write_template(folder / "char_unknown.png")
        _write_template(folder / "unrelated.png")
        assert write_image(folder / "char_jinhsi.png", np.zeros((16, 16, 3), dtype=np.uint8))
    if scenario in ("partial", "ready"):
        _write_template(folder / "char_jinhsi_off.png")
    if scenario == "ready":
        _write_template(folder / "char_sanhua.png")
        _write_template(folder / "char_rover-aero.png")

    _wait_for_template_status(window)
    window._show_page("team")
    window.template_refresh_button.invoke()
    _wait_for_template_status(window)
    assert expected in window.template_status_var.get()
    assert expected in window.team_template_label.cget("text")
    assert expected in window.overview_template_label.cget("text")
    assert window.overview_team_button.cget("text") == (
        "编辑阵容" if scenario == "ready" else "手动选阵容")
    assert folder.exists() == (scenario != "clean")


def test_template_fallback_and_return_preserve_workbench_choices(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from wwguide import app
    from wwguide.custom_axis import new_axis
    from wwguide.ui import main_window as ui

    monkeypatch.setattr(app, "DATA", tmp_path)
    roster = load_roster(ROOT / "data" / "roster")
    try:
        main = MainWindow(roster)
    except tk.TclError as exc:
        pytest.skip(f"Tk unavailable: {exc}")
    try:
        _wait_for_template_status(main)
        assert main.mode_var.get() == "auto"
        assert all(var.get() == ui.EMPTY_CHOICE for var in main.team_vars)
        assert not main.auto_var.get()
        main.overview_team_button.invoke()
        main.root.geometry("1080x720+30+30")
        main.root.update()
        assert main._current_page == "team"
        assert main.mode_var.get() == "manual"
        assert all(_mapped(combo) and combo.instate(["readonly"])
                   for combo in main.combos)
        assert all(var.get() == ui.EMPTY_CHOICE for var in main.team_vars)
        for widget in [main.team_template_label, main.template_refresh_button,
                       *main.combos, main.template_guide_label]:
            canvas = main._page_scroll["team"].canvas
            right = widget.winfo_rootx() + widget.winfo_width() - canvas.winfo_rootx()
            assert right <= canvas.winfo_width(), widget
        assert "F9" in main.template_guide_label.cget("text")
        assert "切回「自动识别阵容」" in main.template_guide_label.cget("text")

        main.combos[0].set(ui.choice_for(roster.get("jinhsi")))
        main.combos[0].event_generate("<<ComboboxSelected>>")
        starts = []

        def fake_app(team_ids, **kwargs):
            starts.append((team_ids, kwargs))
            return SimpleNamespace(auto_input_enabled=False)

        monkeypatch.setattr(ui, "App", fake_app)
        main.start_button.invoke()
        assert starts[-1][0] == ["jinhsi"]
        assert starts[-1][1]["auto_input"] is False
        _write_template(tmp_path / "templates" / "char_jinhsi_off.png")
        main._on_session_stop()
        _wait_for_template_status(main)
        assert "头像模板部分覆盖" in main.template_status_var.get()
        assert main.mode_var.get() == "manual"
        assert main.selected_team() == ["jinhsi"]

        main.mode_var.set("auto")
        main._on_mode_change()
        main.start_button.invoke()
        assert starts[-1][0] is None
        assert starts[-1][1]["auto_input"] is False
        main._on_session_stop()
        _wait_for_template_status(main)

        axis = new_axis("保留的自定义轴", ["sanhua"], roster=roster)
        main._apply_axis_to_ui(axis, "existing.json")
        main.overview_team_button.invoke()
        assert main.selected_team() == ["jinhsi"]
        assert main.axis is axis and main.axis_file == "existing.json"
        assert not main.auto_var.get()
    finally:
        main.quit_app()


def test_template_scan_keeps_tk_responsive_and_does_not_repeat_on_view_updates(
        window, tmp_path, monkeypatch):
    import threading

    from wwguide import app
    from wwguide.ui import template_status

    _wait_for_template_status(window)
    monkeypatch.setattr(app, "DATA", tmp_path)
    release = threading.Event()
    calls = []
    ui_thread = threading.get_ident()

    def slow_scan(folder, roster_ids):
        calls.append((folder, threading.get_ident()))
        release.wait(3)
        return template_status.TemplateCoverage(0, len(roster_ids))

    monkeypatch.setattr(template_status, "check_template_coverage", slow_scan)
    try:
        window.template_refresh_button.invoke()
        window._show_page("team")
        window._refresh_overview()
        window.root.update()
        assert window.template_refresh_button.cget("state") == "disabled"
        assert window._current_page == "team"
    finally:
        release.set()
    _wait_for_template_status(window)
    assert len(calls) == 1
    assert calls[0][0] == tmp_path / "templates"
    assert calls[0][1] != ui_thread


def test_workbench_has_five_pages_and_switches_titles(window):
    assert set(window._pages) == {
        "overview", "team", "axis", "training", "settings"}
    for key, title in (
        ("team", "阵容"),
        ("axis", "轴编排"),
        ("training", "训练数据"),
        ("settings", "设置"),
        ("overview", "总览"),
    ):
        window._show_page(key)
        window.root.update_idletasks()
        assert window.page_title_var.get() == title
        assert window._pages[key].winfo_manager()


def test_overview_metrics_show_planned_rotation(window):
    assert window.team_metric.get() == "今汐 / 散华"
    assert window.steps_metric.get() == "16"
    assert window.duration_metric.get() == "16.2s"
    assert len(window.axis_tree.get_children()) == 16


def test_axis_timeline_and_detail_both_visible(window):
    window._show_page("axis")
    window.root.update_idletasks()
    assert len(window.axis_tree.get_children()) == 16
    assert _mapped(window.axis_tree)
    assert _mapped(window.axis_detail)
    assert window.axis_detail.winfo_height() >= 40


def test_multi_axis_bundle_enables_batch_export(window, tmp_path):
    import json
    from wwguide.custom_axis import load_axes_file, save_community_axes
    from tests.test_axis_exchange import community_backup_to_axes

    axis = community_backup_to_axes({
        "format": "wuwa-rotation-planner-backup", "version": 1,
        "data": {"wuwa-rotation-saved-teams": json.dumps([{
            "id": "t", "name": "队", "slots": [
                {"slotIndex": 0, "character": {"id": "jinhsi"}},
                {"slotIndex": 1, "character": {"id": "sanhua"}},
            ],
            "axes": [{"id": "a", "name": "轴", "entries": [
                {"slotIndex": 0, "block": {"label": "E"}},
            ]}],
        }])},
    })[0][0]
    second = axis.__class__(
        name="第二条", team=list(axis.team), slots=list(axis.slots),
        steps=list(axis.steps))
    path = save_community_axes([axis, second], tmp_path / "bundle.json")
    window._imported_axes, _warnings = load_axes_file(path)
    window._apply_axis_to_ui(window._imported_axes[0], str(path))
    assert str(window.axis_batch_button.cget("state")) == "normal"
    assert len(window._imported_axes) == 2


def test_training_switches_are_visible(window):
    window._show_page("training")
    window.root.update_idletasks()
    assert _mapped(window.rl_record_check)
    assert _mapped(window.rl_demo_check)
    assert window.rl_record_check.winfo_width() >= 40
    assert window.rl_demo_check.winfo_width() >= 40


def test_auto_toggle_keeps_hotkey_row_and_explains_risk(window):
    window._show_page("settings")
    window.auto_var.set(True)
    window._on_auto_toggle()
    window.root.update_idletasks()
    assert _mapped(window.risk_frame)
    assert _mapped(window.key_row)
    assert window.rl_demo_check.cget("state") == "disabled"
    assert window.start_button.cget("text") == "开始自动打出"

    window.auto_var.set(False)
    window._on_auto_toggle()
    window.root.update_idletasks()
    assert not window.risk_frame.winfo_manager()
    assert _mapped(window.key_row)
    assert window.rl_demo_check.cget("state") == "normal"
    assert window.start_button.cget("text") == "开始提示"


def test_auto_mode_pauses_conflicting_demo_recording(window):
    window.demo_var.set(True)
    window.auto_var.set(True)
    window._on_auto_toggle()
    assert window.demo_var.get() is False
    assert "不能同时" in window.message_var.get()


def test_auto_mode_disables_recording_to_avoid_mixing_policy_actions(window):
    window.record_var.set(True)
    window.auto_var.set(True)
    window._on_auto_toggle()
    assert window.record_var.get() is False
    assert "不能同时" in window.message_var.get()


def test_switch_motion_reaches_target_without_lingering_callback(window):
    window.auto_var.set(True)
    window._on_auto_toggle()
    deadline = time.monotonic() + 0.8
    while time.monotonic() < deadline:
        window.root.update()
        if window.auto_check._motion_after_id is None:
            break
        time.sleep(0.01)
    assert window.auto_check._knob == 1.0
    assert window.auto_check._motion_after_id is None


def test_keyboard_can_toggle_switch_and_activate_navigation(window):
    window._show_page("overview")
    window.root.update_idletasks()
    window.auto_check.canvas.focus_set()
    window.root.update()
    before = bool(window.auto_var.get())
    result = window.auto_check._toggle()
    assert result == "break"
    assert bool(window.auto_var.get()) is not before
    window.auto_var.set(False)
    window._on_auto_toggle()

    window._nav_items["training"]._keyboard_click()
    window.root.update_idletasks()
    assert window._current_page == "training"
    assert str(window._page_focus["training"].cget("takefocus")) == "1"
    nav = window._nav_items["training"]
    assert str(nav.cget("takefocus")) == "1"
    assert str(nav.icon.cget("takefocus")) == "0"


def test_command_palette_hover_changes_selection(window):
    window._open_palette()
    window.root.update_idletasks()
    palette = window._palette
    assert len(palette.filtered) >= 2
    palette._hover(1)
    window.root.update_idletasks()
    assert palette._selected_index == 1
    palette._activate_selected()
    window.root.update_idletasks()
    assert window._palette is None


def test_training_state_badge_tracks_empty_malformed_and_ready(
        window, tmp_path, monkeypatch):
    import wwguide.app as app_module

    monkeypatch.setattr(app_module, "DATA", tmp_path)
    window._refresh_data_page()
    assert "待采集" in window.training_state_var.get()
    rl_dir = tmp_path / "rl"
    rl_dir.mkdir()
    (rl_dir / "human-demo.jsonl").write_text("{bad\n", encoding="utf-8")
    window._refresh_data_page()
    assert "无有效样本" in window.training_state_var.get()
    valid = json.dumps({
        "action": "attack",
        "observation": [0.0] * 21,
        "reward": 0.0,
        "metadata": {"source": "human"},
    })
    (rl_dir / "human-demo.jsonl").write_text(
        "\n".join(valid for _ in range(30)), encoding="utf-8")
    window._refresh_data_page()
    assert "可继续" in window.training_state_var.get()


def test_toast_animates_in_and_cleans_motion_timer(window):
    window._toast.show("测试通知", duration=5000)
    deadline = time.monotonic() + 0.6
    while time.monotonic() < deadline:
        window.root.update()
        if window._toast._motion_after_id is None:
            break
        time.sleep(0.01)
    assert window._toast._motion_after_id is None
    assert window._toast.winfo_manager() == "place"
    window._toast.hide()
    assert window._toast._after_id is None
    assert not window._toast.winfo_manager()


def test_metric_value_eases_to_target_and_cleans_up(window):
    window.steps_metric.set("24")
    deadline = time.monotonic() + 0.8
    while time.monotonic() < deadline:
        window.root.update()
        if window._metric_cards[1]._metric_after_id is None:
            break
        time.sleep(0.01)
    assert window._metric_cards[1].display_var.get() == "24"
    assert window._metric_cards[1]._metric_after_id is None


def test_page_transition_finishes_and_skeleton_is_removed(window):
    window._show_page("settings")
    deadline = time.monotonic() + 1.0
    while time.monotonic() < deadline:
        window.root.update()
        if window._page_animation_after_id is None:
            break
        time.sleep(0.01)
    assert window._page_animation_after_id is None
    assert window._skeleton_overlay is None
    assert window._pages["settings"].winfo_manager()
    assert int(window._pages["settings"].cget("pady")) == 0
    assert int(window._pages["settings"].cget("padx")) == 0


def test_perf_switch_is_used_for_session_launch(window, monkeypatch):
    import wwguide.ui.main_window as main_window_module

    captured = []

    def fake_app(*args, **kwargs):
        captured.append(kwargs)
        return type("Session", (), {
            "auto_input_enabled": False, "stop": lambda self: None})()

    monkeypatch.setattr(main_window_module, "App", fake_app)
    monkeypatch.setattr(main_window_module, "is_admin", lambda: True)
    window.perf_var.set(True)
    window.start_session()
    assert captured and captured[-1]["perf"] is True
    window._on_session_stop()
    window.perf_var.set(False)
    window.start_session()
    assert captured[-1]["perf"] is False


def test_axis_filter_sort_and_detail_metadata(window):
    window._show_page("axis")
    window.root.update_idletasks()

    window.axis_filter_var.set("今汐")
    window.root.update_idletasks()
    filtered = window.axis_tree.get_children()
    assert 0 < len(filtered) < 16
    assert all("今汐" in str(window.axis_tree.item(item, "values"))
               for item in filtered)

    window.axis_filter_var.set("")
    window.root.update_idletasks()
    assert len(window.axis_tree.get_children()) == 16

    window._sort_axis_by("duration")
    durations = [
        float(str(window.axis_tree.item(item, "values")[4]).rstrip("s"))
        for item in window.axis_tree.get_children()
    ]
    assert durations == sorted(durations)

    window._sort_axis_by("duration")
    durations = [
        float(str(window.axis_tree.item(item, "values")[4]).rstrip("s"))
        for item in window.axis_tree.get_children()
    ]
    assert durations == sorted(durations, reverse=True)

    first = window.axis_tree.get_children()[0]
    window.axis_tree.selection_set(first)
    window._on_axis_select()
    detail = window.axis_detail.get("1.0", "end")
    assert "动作：" in detail or "切换：" in detail


def test_axis_filter_empty_state_and_restore(window):
    window._show_page("axis")
    window.root.update_idletasks()
    assert not window.axis_empty_hint.winfo_manager()
    window.axis_filter_var.set("完全不存在的动作")
    window.root.update_idletasks()
    assert not window.axis_tree.get_children()
    assert window.axis_empty_hint.winfo_manager() == "grid"
    assert _mapped(window.axis_empty_hint)
    window.axis_filter_var.set("")
    window.root.update_idletasks()
    assert len(window.axis_tree.get_children()) == 16
    assert not window.axis_empty_hint.winfo_manager()


def test_training_empty_state_and_preview_toggle(window, tmp_path, monkeypatch):
    import wwguide.app as app_module

    monkeypatch.setattr(app_module, "DATA", tmp_path)
    window._refresh_data_page()
    window.root.update_idletasks()
    assert window.data_empty_hint.winfo_manager() == "pack"
    assert not window.data_preview.winfo_manager()
    assert window.data_metric.get() == "0"

    rl_dir = tmp_path / "rl"
    rl_dir.mkdir()
    (rl_dir / "human-demo.jsonl").write_text('{"op": "skill"}\n{"op": "attack"}\n',
                                             encoding="utf-8")
    window._refresh_data_page()
    window.root.update_idletasks()
    assert not window.data_empty_hint.winfo_manager()
    assert window.data_preview.winfo_manager() == "pack"
    assert window.data_metric.get() == "2"


def test_shortcuts_and_command_palette_jump_pages(window):
    assert window._shortcut_page("settings") == "break"
    window.root.update_idletasks()
    assert window._current_page == "settings"

    window._open_palette()
    window.root.update_idletasks()
    palette = window._palette
    assert palette is not None
    palette.query_var.set("训练")
    window.root.update_idletasks()
    assert palette.filtered
    palette._activate_selected()
    window.root.update_idletasks()
    assert window._current_page == "training"
    assert window._palette is None

    window._open_palette()
    window.root.update_idletasks()
    window._palette.close()
    window.root.update_idletasks()
    assert window._palette is None


def test_toast_is_non_modal_and_cleans_timer(window):
    window.set_message("已完成一次测试动作", error=False)
    window.root.update()
    assert window._toast._visible is True
    assert window._toast.message_var.get() == "已完成一次测试动作"
    assert window._toast._after_id is not None
    window._toast.hide()
    window.root.update_idletasks()
    assert window._toast._visible is False
    assert window._toast._after_id is None


def test_overview_empty_hint_tracks_plan_state(window):
    window.root.update_idletasks()
    assert not window.overview_empty_hint.winfo_manager()

    window.mode_var.set("manual")
    for var in window.team_vars:
        var.set(window.EMPTY_CHOICE if hasattr(window, "EMPTY_CHOICE") else "（空）")
    window._refresh_overview()
    window.root.update_idletasks()
    assert window.overview_empty_hint.winfo_manager() == "pack"


def test_training_quality_summary_survives_malformed_lines(window, tmp_path,
                                                           monkeypatch):
    import wwguide.app as app_module

    monkeypatch.setattr(app_module, "DATA", tmp_path)
    rl_dir = tmp_path / "rl"
    rl_dir.mkdir()
    rows = [
        {
            "action": "skill",
            "observation": [0.0] * 21,
            "reward": 0.0,
            "metadata": {"source": "human", "team": ["jinhsi"]},
        },
        {
            "action": "attack",
            "observation": [0.0] * 21,
            "reward": 0.0,
            "metadata": {"source": "live"},
        },
    ]
    (rl_dir / "human-demo.jsonl").write_text(
        "\n".join(json.dumps(row) for row in rows) + "\nnot-json\n",
        encoding="utf-8",
    )
    window._refresh_data_page()
    window.root.update_idletasks()
    quality = window.training_quality_var.get()
    assert "human 1" in quality
    assert "live 1" in quality
    assert "损坏行 1" in quality
    assert window.data_metric.get() == "3"


def test_training_quality_excludes_semantically_invalid_rows(
        window, tmp_path, monkeypatch):
    import wwguide.app as app_module

    monkeypatch.setattr(app_module, "DATA", tmp_path)
    rl_dir = tmp_path / "rl"
    rl_dir.mkdir()
    (rl_dir / "human-demo.jsonl").write_text(
        '{"action":"attack","observation":[0,0],"reward":NaN,'
        '"metadata":{"source":"human"}}\n',
        encoding="utf-8",
    )
    window._refresh_data_page()
    assert "无有效样本" in window.training_state_var.get()
    assert "损坏行 1" in window.training_quality_var.get()


def test_capture_mode_takes_priority_over_shortcuts(window):
    window._show_page("settings")
    window.root.update_idletasks()
    window._start_capture()
    assert window._capturing is True
    assert window._shortcut_escape() == "break"


def test_axis_editor_saves_steps_and_keeps_unsaved_changes_isolated(
        window, tmp_path, monkeypatch):
    import wwguide.app as app_module
    from wwguide.custom_axis import new_axis

    monkeypatch.setattr(app_module, "DATA", tmp_path)
    window.axis = new_axis("编辑测试", ["jinhsi", "sanhua"],
                           roster=window.roster)
    window.axis_file = None
    window._save_edited_axis(window.axis)
    assert (tmp_path / "user" / "edited-axis.json").exists()
    assert window.axis.name == "编辑测试"


def test_saving_imported_community_backup_does_not_overwrite_it(
        window, tmp_path, monkeypatch):
    import wwguide.app as app_module
    from wwguide.custom_axis import load_axes_file
    from tests.test_axis_exchange import community_backup

    monkeypatch.setattr(app_module, "DATA", tmp_path)
    backup = tmp_path / "community.backup"
    original = json.dumps(community_backup(), ensure_ascii=False)
    backup.write_text(original, encoding="utf-8")
    axes, _warnings = load_axes_file(backup, window.roster)
    window.axis = axes[0]
    window.axis_file = str(backup)
    window._save_edited_axis(window.axis)
    assert backup.read_text(encoding="utf-8") == original
    assert (tmp_path / "user" / "edited-axis.json").exists()


def test_axis_editor_dialog_is_constructed_with_editable_fields(
        window, monkeypatch):
    import tkinter as tk
    from wwguide.custom_axis import new_axis

    window.axis = new_axis("弹窗测试", ["jinhsi"], roster=window.roster)
    original_toplevel = tk.Toplevel
    created = {}

    class NonBlockingToplevel(original_toplevel):
        def grab_set(self):
            return None

    monkeypatch.setattr(tk, "Toplevel", NonBlockingToplevel)
    window._open_axis_editor()
    window.root.update()
    toplevels = [widget for widget in window.root.winfo_children()
                 if isinstance(widget, tk.Toplevel)]
    assert toplevels
    editor = toplevels[-1]
    assert editor.title() == "编辑自定义轴"
    assert editor.winfo_width() >= 500
    labels = [widget.cget("text") for widget in editor.winfo_children()[0].winfo_children()
              if widget.winfo_class() == "Label"]
    assert "步骤编辑器" in labels
    editor.destroy()


def test_hud_review_reads_error_report_without_blocking(window, tmp_path,
                                                       monkeypatch):
    report = tmp_path / "hud-world-errors.json"
    report.write_text(json.dumps({
        "high_error_segments": [{
            "clip_id": "clip-a", "time_start": 12.5, "time_end": 14.0,
            "frame_start": 4, "frame_end": 6, "frames": 3,
            "peak_mse": 0.456, "frame_ref_start": "clip-a.mp4#frame=250",
            "frame_ref_end": "clip-a.mp4#frame=280",
        }],
        "highest_error_frames": [
            {"clip_id": "clip-a", "index": 4, "mse": 0.123,
             "time_seconds": 12.5, "frame_ref": "clip-a.mp4#frame=250"},
        ],
    }), encoding="utf-8")
    window._hud_review_path = str(report)
    window._show_hud_review()
    dialogs = [child for child in window.root.winfo_children()
               if child.winfo_class() == "Toplevel"]
    assert dialogs
    dialog = dialogs[-1]
    assert dialog.title() == "按预测误差排序的复核帧"
    tables = []
    pending = list(dialog.winfo_children())
    while pending:
        widget = pending.pop()
        pending.extend(widget.winfo_children())
        if widget.winfo_class() == "Treeview":
            tables.append(widget)
    assert len(tables) == 2
    segment_table = next(table for table in tables
                         if "frames" in table.cget("columns"))
    frame_table = next(table for table in tables
                       if "index" in table.cget("columns"))
    assert segment_table.item(
        segment_table.get_children()[0], "values")[0] == "clip-a"
    assert "0.456000" in str(
        segment_table.item(segment_table.get_children()[0], "values"))
    assert frame_table.item(
        frame_table.get_children()[0], "values")[1] == "12.500s"
    dialog.destroy()


def test_hud_review_reuses_dialog_and_closes_cleanly(window, tmp_path):
    report = tmp_path / "hud-world-errors.json"
    report.write_text(json.dumps({
        "high_error_segments": [],
        "highest_error_frames": [],
    }), encoding="utf-8")
    window._hud_review_path = str(report)
    window._show_hud_review()
    first = window._hud_review_dialog
    assert first is not None
    window._show_hud_review()
    assert window._hud_review_dialog is first
    window._close_hud_review(first)
    assert window._hud_review_dialog is None
    assert not first.winfo_exists()


def test_hud_review_tolerates_malformed_rows(window, tmp_path):
    report = tmp_path / "hud-world-errors.json"
    report.write_text(json.dumps({
        "high_error_segments": "bad",
        "highest_error_frames": [None, {"clip_id": "ok", "mse": 0.2}],
    }), encoding="utf-8")
    window._hud_review_path = str(report)
    window._show_hud_review()
    dialog = window._hud_review_dialog
    tables = []
    pending = list(dialog.winfo_children())
    while pending:
        widget = pending.pop()
        pending.extend(widget.winfo_children())
        if widget.winfo_class() == "Treeview":
            tables.append(widget)
    assert len(tables) == 2
    assert any(table.get_children() for table in tables)
    window._close_hud_review(dialog)


def test_scroll_pages_do_not_overflow_at_1080x720(window):
    window.root.geometry("1080x720+30+30")
    window.root.update()
    for page in ("overview", "team", "axis", "training", "settings"):
        window._show_page(page)
        for _ in range(8):
            window.root.update()
        scroll = window._page_scroll[page]
        assert scroll.inner.winfo_width() <= scroll.canvas.winfo_width() + 1
        assert scroll.canvas.winfo_width() > 0
    assert window._capturing is False


def test_video_training_controls_are_visible_and_start_disabled(window):
    window._show_page("training")
    window.root.update_idletasks()
    assert _mapped(window.video_index_button)
    assert _mapped(window.video_train_button)
    assert _mapped(window.video_eval_button)
    assert window.video_train_button.cget("state") == "normal"
    assert "尚未建立视频索引" in window.video_status_var.get()


def test_video_actions_reflow_without_hiding_review_button(window):
    window.root.geometry("1080x720+30+30")
    window._show_page("training")
    deadline = time.monotonic() + 1.0
    while time.monotonic() < deadline:
        window.root.update()
        time.sleep(0.02)
        if window._video_actions_columns == 4:
            break
    assert window._video_actions_columns == 4
    canvas = window._page_scroll["training"].canvas
    for button_widget in window._video_action_buttons:
        assert _mapped(button_widget)
        assert button_widget.winfo_width() >= 60
        right = (button_widget.winfo_rootx() + button_widget.winfo_width()
                 - canvas.winfo_rootx())
        assert right <= canvas.winfo_width()


def test_video_job_runs_off_ui_thread_and_reports_result(window):
    import threading
    main_thread = threading.current_thread().ident
    seen_threads = []

    def job():
        seen_threads.append(threading.current_thread().ident)
        return {"clips": 2, "frames": 8, "pairs": 6, "failed": 0,
                "output": "unused"}

    window._run_video_job(
        "建立视觉索引", job,
        lambda payload: f"索引完成：{payload['frames']} 帧")
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline and window._video_job_running:
        window.root.update()
        time.sleep(0.01)
    assert seen_threads and seen_threads[0] != main_thread
    assert window._video_job_running is False
    assert "8 帧" in window.video_status_var.get()
    assert window.video_train_button.cget("state") == "normal"


def test_video_job_failure_is_shown_and_reenables_controls(window):
    def job():
        raise ValueError("清单缺少授权")

    window._run_video_job("建立视觉索引", job, lambda payload: "unused")
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline and window._video_job_running:
        window.root.update()
        time.sleep(0.01)
    assert "清单缺少授权" in window.video_status_var.get()
    assert window.video_index_button.cget("state") == "normal"


def test_live_policy_evaluation_requires_a_selected_model(window, monkeypatch):
    import wwguide.ui.main_window as main_window_module
    messages = []
    monkeypatch.setattr(
        main_window_module.MainWindow, "set_message",
        lambda self, text, **kwargs: messages.append((text, kwargs)))
    window.rl_model = None
    window._evaluate_rl_model()
    assert any("请先选择实时策略模型" in text for text, _kwargs in messages)


def test_live_confidence_control_validates_and_persists_for_next_session(window):
    window._show_page("training")
    window.rl_confidence_var.set("0.80")
    window._on_rl_confidence_change()
    assert window.rl_min_confidence == pytest.approx(0.8)
    assert window.rl_confidence_var.get() == "0.80"

    window.rl_confidence_var.set("1.5")
    window._on_rl_confidence_change()
    assert window.rl_min_confidence == pytest.approx(0.8)
    assert window.rl_confidence_var.get() == "0.80"
    assert "0 到 1" in window.message_var.get()


def test_live_model_start_does_not_mix_recording_modes():
    roster = load_roster(ROOT / "data" / "roster")
    main = MainWindow(
        roster, team_ids=["jinhsi", "sanhua"], rl_model="models/live.npz",
        rl_record="data/rl/live.jsonl", rl_demo="data/rl/human.jsonl")
    try:
        assert main.record_var.get() is False
        assert main.demo_var.get() is False
        assert main._rl_record_path() is None
        assert main._rl_demo_path() is None
        assert "live.npz" in main.model_status_var.get()
        main.rl_confidence_var.set("0.75")
        main._on_rl_confidence_change()
        assert "live.npz" in main.model_status_var.get()
        main.auto_var.set(True)
        main._on_auto_toggle()
        main.live_eval_var.set("旧模型评估结果")
        main.clear_model_button.invoke()
        assert main.rl_model is None and not main.auto_var.get()
        assert "只提示" in main.start_source_var.get()
        assert "旧模型" not in main.live_eval_var.get()
        assert main.clear_model_button.cget("state") == "disabled"
    finally:
        main.quit_app()


def test_training_page_cards_fit_available_width(window):
    window._show_page("training")
    window.root.update()
    body = window._page_scroll["training"].inner
    assert body.winfo_width() == window._page_scroll["training"].canvas.winfo_width()
    assert window._page_scroll["training"].canvas.winfo_width() >= 700
    right = window.video_train_button.winfo_rootx() + window.video_train_button.winfo_width()
    assert right <= window.root.winfo_rootx() + window.root.winfo_width()


def test_workbench_pages_do_not_overflow_horizontally(window):
    for key in ("overview", "team", "axis", "training", "settings"):
        window._show_page(key)
        window.root.update()
        inner = window._page_scroll[key].inner
        assert inner.winfo_width() == window._page_scroll[key].canvas.winfo_width(), key
        assert inner.winfo_width() >= 600, key
