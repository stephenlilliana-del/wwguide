"""Verify that the axis workspace and modal controls fit without launching a session."""

import tkinter as tk

import pytest

from tests.test_axis_editor_workflow import click, control, descendants, fill, prepare
from tests.test_workbench_ui import window
from wwguide.custom_axis import new_axis


def assert_inside(widget, container):
    assert widget.winfo_ismapped(), str(widget)
    assert widget.winfo_width() > 1 and widget.winfo_height() > 1, str(widget)
    left = widget.winfo_rootx() - container.winfo_rootx()
    top = widget.winfo_rooty() - container.winfo_rooty()
    assert 0 <= left <= container.winfo_width() - widget.winfo_width(), str(widget)
    assert 0 <= top <= container.winfo_height() - widget.winfo_height(), str(widget)


@pytest.mark.parametrize("size", ["1080x720", "1280x820"])
def test_axis_timeline_inspector_and_actions_fit(window, size):
    window.root.geometry(size)
    window._show_page("axis")
    window.root.update()
    viewport = window._page_scroll["axis"].canvas
    page = window._pages["axis"]
    window.axis_collection_button.configure(text="切换合集 · 159/160")
    window.root.update_idletasks()

    for widget in (window.axis_filter_entry, window.axis_tree, window.axis_detail,
                   *(w for w in descendants(page) if isinstance(w, tk.Button))):
        assert_inside(widget, viewport)
    assert window.axis_tree.winfo_rootx() < window.axis_detail.winfo_rootx()
    assert window.axis_tree.bbox(window.axis_tree.get_children()[6])
    table_width = sum(window.axis_tree.column(name, "width") for name in window.axis_tree["columns"])
    assert table_width <= window.axis_tree.winfo_width()

    step = window.axis_tree.get_children()[0]
    window.axis_tree.selection_set(step)
    window._sort_axis_by("duration")
    assert window.axis_tree.selection() == (step,)
    window.axis_filter_var.set("不存在的步骤")
    assert "从时间线选择一步" in window.axis_detail.get("1.0", "end")


def test_step_editor_has_reachable_fields_and_actions_at_its_minimum(window, tmp_path, monkeypatch):
    window.root.geometry("1080x720")
    editor = prepare(window, tmp_path, monkeypatch)
    width, height = editor.minsize()
    editor.geometry(f"{width}x{height}")
    editor.update()
    steps = control(editor, "steps")
    assert steps.winfo_rootx() < control(editor, "char_id").winfo_rootx()
    assert steps.winfo_height() >= 50
    for widget in descendants(editor):
        if widget.winfo_class() in {"Button", "Entry", "TCombobox", "TScrollbar"}:
            assert_inside(widget, editor)
            if widget.winfo_class() != "TScrollbar":
                assert widget.winfo_height() >= widget.winfo_reqheight(), str(widget)
    click(editor, "关闭")


@pytest.mark.parametrize("count", [3, 16])
def test_import_picker_selection_and_number_entry(window, monkeypatch, count):
    from tkinter import messagebox

    warnings = []
    monkeypatch.setattr(messagebox, "showwarning", lambda *args, **_kwargs: warnings.append(args))
    axes = [new_axis(f"轴 {i + 1}", ["jinhsi"]) for i in range(count)]
    observed = {}

    def choose():
        dialog = control(window.root, "axis_import_dialog")
        try:
            dialog.update_idletasks()
            members = control(dialog, "members")
            observed["default"] = members.curselection()
            if count <= 12:
                members.selection_set(count - 1)
                members.event_generate("<<ListboxSelect>>")
                observed["number"] = control(dialog, "axis_number").get()
            else:
                fill(dialog, "axis_number", str(count))
                observed["number"] = str(members.curselection()[0] + 1)
                observed["scroll"] = members.yview()
            observed["details"] = next(w for w in descendants(dialog) if isinstance(w, tk.Text)).get("1.0", "end")
            click(dialog, "导入所选")
        finally:
            if dialog.winfo_exists():
                dialog.destroy()

    window.root.after(40, choose)
    assert window._choose_imported_axis(axes) is axes[-1]
    assert not warnings
    assert observed["default"] == (() if count <= 12 else (0,))
    assert observed["number"] == str(count)
    assert f"轴 {count}" in observed["details"]
    if count > 12:
        assert observed["scroll"][0] > 0.0
