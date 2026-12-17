"""Switch bundle members through Tk and verify the actual launch snapshot offline."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import tkinter as tk
from tkinter import filedialog, messagebox

from tests.test_axis_editor_workflow import descendants
from tests.test_axis_workflow_safety import workbench
from tests.test_workbench_ui import window
from wwguide.custom_axis import load_axes_file, new_axis, save_community_axes, update_axis_settings


def import_three(w, tmp_path, monkeypatch):
    import wwguide.app as app

    monkeypatch.setattr(app, "DATA", tmp_path)
    source = tmp_path / "bundle.json"
    save_community_axes([new_axis("同名成员", ["jinhsi"]), new_axis("同名成员", ["sanhua"]),
                         new_axis("第三条", ["changli"])], source)
    monkeypatch.setattr(filedialog, "askopenfilename", lambda **_kwargs: str(source))
    monkeypatch.setattr(w, "_choose_imported_axis", lambda axes: axes[0])
    w._import_axis()
    return source


def choose_in_dialog(window, requested):
    observed = []

    def choose():
        dialog = None
        try:
            dialog = window.root.nametowidget(".axis_member_dialog")
            members = next(w for w in descendants(dialog) if w.winfo_name() == "members")
            observed.append((members.curselection(), tuple(members.get(0, "end"))))
            if requested is None:
                action = "取消"
            else:
                members.selection_clear(0, "end")
                members.selection_set(requested)
                action = "切换到所选"
            next(w for w in descendants(dialog)
                 if isinstance(w, tk.Button) and w.cget("text") == action).invoke()
        finally:
            if dialog is not None and dialog.winfo_exists():
                dialog.destroy()

    window.root.after(40, choose)
    window.axis_collection_button.invoke()
    assert observed, "The real picker never exposed its rows"
    return observed[0]


def test_tk_switch_twice_cancel_and_clear_with_position(window, tmp_path, monkeypatch):
    source = import_three(window, tmp_path, monkeypatch)
    original = source.read_bytes()
    button = window.axis_collection_button
    assert button.cget("text") == "切换合集 · 1/3"
    row, members = choose_in_dialog(window, 1)
    assert row == (0,) and "今汐" in members[0] and "散华" in members[1]
    assert window.axis.team == ["sanhua"] and button.cget("text") == "切换合集 · 2/3"
    row, _ = choose_in_dialog(window, 2)
    assert row == (1,)
    assert window.axis.team == ["changli"] and button.cget("text") == "切换合集 · 3/3"
    before = (window.axis, window.axis_file, window._imported_axes, window.message_var.get())
    row, _ = choose_in_dialog(window, None)
    assert row == (2,)
    assert window.axis is before[0] and window._imported_axes is before[2]
    assert window.axis_file == before[1] and window.message_var.get() == before[3]
    assert source.read_bytes() == original and not (tmp_path / "user").exists()
    monkeypatch.setattr(messagebox, "askyesno", lambda *_args, **_kwargs: True)
    window._clear_axis()
    assert button.cget("state") == "disabled" and button.cget("text") == "切换合集"


def test_two_members_keep_separate_drafts_through_round_trips(tmp_path, monkeypatch):
    w = workbench()
    source = import_three(w, tmp_path, monkeypatch)
    original = source.read_bytes()
    w._save_edited_axis(update_axis_settings(w.axis, name="编辑后的 A"))
    a_path = Path(w.axis_file)
    w._choose_collection_member = lambda axes, current: 1
    w._switch_axis_member()
    assert w.axis.team == ["sanhua"] and w.axis_file == str(source)
    w._save_edited_axis(update_axis_settings(w.axis, name="编辑后的 B"))
    b_path = Path(w.axis_file)
    b_bytes = b_path.read_bytes()
    w._choose_collection_member = lambda axes, current: 0
    w._switch_axis_member()
    assert w.axis.name == "编辑后的 A" and Path(w.axis_file) == a_path
    w._save_edited_axis(update_axis_settings(w.axis, name="再改 A"))
    assert Path(w.axis_file) == a_path and b_path.read_bytes() == b_bytes
    w._choose_collection_member = lambda axes, current: 1
    w._switch_axis_member()
    assert w.axis.name == "编辑后的 B" and Path(w.axis_file) == b_path
    assert sorted((tmp_path / "user").glob("edited-axis*.json")) == sorted([a_path, b_path])
    assert source.read_bytes() == original


def test_member_switch_and_hint_start_never_reload_overwritten_bundle(tmp_path, monkeypatch):
    import wwguide.ui.main_window as ui

    w = workbench()
    source = import_three(w, tmp_path, monkeypatch)
    w._save_edited_axis(update_axis_settings(w.axis, name="保留编辑的 A"))
    save_community_axes([new_axis("外部已覆盖的源", ["changli"])], source)
    modified = source.read_bytes()
    w._choose_collection_member = lambda axes, current: 1
    w._switch_axis_member()
    assert w.axis.team == ["sanhua"] and w.axis_file == str(source)
    w._choose_collection_member = lambda axes, current: 0
    w._switch_axis_member()
    created = Mock(return_value=SimpleNamespace(auto_input_enabled=False))
    monkeypatch.setattr(ui, "App", created)
    w.start_session()
    created.assert_called_once()
    snap = Path(created.call_args.kwargs["axis_file"])
    assert snap not in (source, Path(w.axis_file))
    assert not created.call_args.kwargs["auto_input"]
    axes, warnings = load_axes_file(snap)
    assert not warnings and [(a.name, a.team) for a in axes] == [("保留编辑的 A", ["jinhsi"])]
    assert source.read_bytes() == modified
