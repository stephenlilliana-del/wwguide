"""Real Tk widgets, synthetic window-local events and no live game session."""
import tkinter as tk
from unittest.mock import Mock

import pytest

from wwguide import app
from wwguide.custom_axis import new_axis
from wwguide.lessons import LESSONS
from wwguide.practice import Mode, Phase
from wwguide.roster.loader import load_roster
from wwguide.ui import main_window
from wwguide.ui.practice_room import local_key


@pytest.fixture
def window(tmp_path, monkeypatch):
    monkeypatch.setattr(app, "DATA", tmp_path)
    monkeypatch.setattr(main_window, "App", Mock(side_effect=AssertionError("unexpected live session")))
    try:
        w = main_window.MainWindow(load_roster())
    except tk.TclError as exc:
        pytest.skip(str(exc))
    errors = []
    w.root.report_callback_exception = lambda *args: errors.append(args)
    try:
        w.root.update()
        yield w
    finally:
        w.quit_app()
    assert not errors
    main_window.App.assert_not_called()


def inside(child, parent):
    x = child.winfo_rootx() - parent.winfo_rootx()
    y = child.winfo_rooty() - parent.winfo_rooty()
    assert child.winfo_ismapped() and child.winfo_width() > 1
    assert 0 <= x < x + child.winfo_width() <= parent.winfo_width(), child
    assert 0 <= y < y + child.winfo_height() <= parent.winfo_height(), child


def test_no_templates_first_run_and_dialog_layout(window, tmp_path):
    window.root.geometry("1080x720")
    window.root.update()
    assert window.mode_var.get() == "auto" and window.selected_team() is None
    for child in (window.practice_button, window.lesson_menu, window.overview_team_button, window.start_button):
        inside(child, window._page_scroll["overview"].canvas)
    window.practice_button.invoke()
    room = window._practice_room
    room.geometry("930x594")
    window.root.update()
    for item in (room.close_button, room.stage, room.tree, room.toggle_button, room.export_button):
        inside(item, room)
    assert room.track.source == "内置示例"
    assert window.session is None and not window.auto_var.get()
    assert window._shortcut_palette() == "break" and window._palette is None
    window._shortcut_page("training")
    assert window._current_page == "overview"
    window.start_session()
    room.toggle()
    assert room._timer
    room.close()
    window.root.update()
    assert window._practice_room is None and room._timer is None
    assert window.selected_team() is None and window.axis is None
    assert not list(tmp_path.iterdir())


def test_four_hit_lesson_repeats_and_review(window):
    window._open_lesson(next(l for l in LESSONS if l.hero == "jinhsi"))
    room = window._practice_room
    room.update()
    room.clock = lambda: 1.0
    room.toggle_button.invoke()
    room.stage.event_generate("<ButtonPress-1>", x=65, y=40)
    room._press("lmb")
    assert room.player.beat == 1
    room.stage.event_generate("<ButtonRelease-1>", x=65, y=40)
    for _ in range(3):
        room._press("lmb")
        room._release("lmb")
    assert room.player.index == 1
    room._press("r")
    room._release("r")
    room._press("e")
    room._release("e")
    room.update_idletasks()
    assert room.player.phase == Phase.FINISHED and not room._timer
    assert window.practice_metric.get() == "80%"
    assert "错按 1" in window.last_round.cget("text")
    assert "!" in room.tree.set("1", "step")
    room.review_button.invoke()
    assert room.player.phase == Phase.RUNNING and room.player.mode == Mode.LEARN
    assert room.player.summary.wrong == 0
    room._blur()
    assert room.player.phase == Phase.PAUSED and not room._timer
    room.close()


def test_hold_release_on_blur_and_segment_export(window, tmp_path, monkeypatch):
    from tkinter import filedialog, messagebox

    assert local_key("Shift_R") == "shift" and local_key("F") == "lmb"
    assert local_key("KP_3") == "3" and not local_key("a")
    window._open_lesson(LESSONS[0])
    room = window._practice_room
    room.update()
    room.tree.selection_set("1")
    room._set_first()
    assert (room.player.first, room.player.last) == (1, 1)
    room.toggle()
    room._press("lmb")
    assert room.player.holding
    room._blur()
    assert not room.player.holding
    room._release("lmb")
    assert room.player.summary.correct == 0
    out = tmp_path / "卡片.html"
    monkeypatch.setattr(filedialog, "asksaveasfilename", lambda **kw: str(out))
    monkeypatch.setattr(messagebox, "showinfo", Mock())
    room.export_button.invoke()
    text = out.read_text(encoding="utf-8")
    assert '"first":2' in text and '"label":"E 朔雪永冻"' not in text
    assert "冰痕" in text and "wuthering.gg" in text
    room._full_range()
    room.mode_buttons[Mode.RHYTHM].invoke()
    room.speed_buttons[.75].invoke()
    assert room.player.mode is Mode.RHYTHM and room.player.speed == .75
    room.close()


def test_search_star_reload_swap_and_cancel_preserve_slots(window, tmp_path):
    window._open_manual_team()
    window.team_library_button.invoke()
    dialog = window._team_picker
    dialog.geometry("920x550")
    dialog.update()
    for item in (dialog.search_box, dialog.use, dialog.save, dialog.results, dialog.load, *dialog.choices):
        inside(item, dialog)
    dialog.query.set("今汐")
    dialog.pick.invoke()
    dialog.choices[2].invoke()
    dialog.query.set("sanhua")
    dialog.pick.invoke()
    assert dialog.seats == ("jinhsi", "", "sanhua")
    dialog.save.invoke()
    assert (tmp_path / "user/teams.json").exists()
    dialog.close()
    assert all(v.get() == main_window.EMPTY_CHOICE for v in window.team_vars)
    window._open_picker()
    dialog = window._team_picker
    dialog.load.invoke()
    dialog._assign("sanhua", 0)
    dialog.use.invoke()
    assert window.selected_team() == ["sanhua", "jinhsi"]
    assert window._selected_team_slots() == [0, 2]
    assert window._practice_track.team == ("散华", "今汐")
    assert window._team_picker is None and window._current_page == "overview"
    assert window._planned_draft().slots == [0, 2]
    window._show_page("axis")
    window.root.update()
    assert window.plan_draft_button.winfo_ismapped()
    assert "上场顺序比较" in window.axis_detail.get("1.0", "end")
    window.axis_filter_var.set("左键")
    assert window.axis_tree.get_children()
    window.axis_filter_var.set("lmb")
    assert window.axis_tree.get_children()
    window.axis_tree.selection_set(window.axis_tree.get_children()[0])
    window._on_axis_select()
    assert "角色资料" in window.axis_detail.get("1.0", "end")


def test_custom_axis_beats_picker_and_invalid_file_never_becomes_example(window):
    axis = new_axis("测试", ["sanhua"], roster=window.roster, slots=[2])
    window._apply_axis_to_ui(axis, "existing.json")
    window._open_picker()
    dialog = window._team_picker
    dialog._assign("jinhsi", 0)
    dialog.use.invoke()
    assert window._practice_track.team == ("散华",) and window.axis is axis
    assert window.team_metric.get() == "散华"
    assert window.selected_team() == ["jinhsi"]
    window.axis = None
    window._refresh_overview()
    window._open_practice()
    assert window._practice_room is None and window._practice_track is None
    assert "未载入" in window.message_var.get()
