"""Exercise per-document history through the real Tk workbench."""
from pathlib import Path
import tkinter as tk
from unittest.mock import Mock

from tests.test_axis_editor_workflow import click, control, fill, prepare, select
from tests.test_workbench_ui import window
from wwguide.custom_axis import add_axis_step, load_axis_file, new_axis, save_axis_file


def state_of(editor, caption):
    from tests.test_axis_editor_workflow import descendants

    return next(widget.cget("state") for widget in descendants(editor)
                if isinstance(widget, tk.Button) and widget.cget("text") == caption)


def test_fields_move_and_delete_are_separate_history_entries(window, tmp_path, monkeypatch):
    axis = add_axis_step(new_axis("History", ["jinhsi", "sanhua"]),
                         op="skill", char_id="sanhua")
    editor = prepare(window, tmp_path, monkeypatch, axis=axis)
    click(editor, "新增步骤")
    click(editor, "撤销")
    steps = select(editor, 1)
    assert steps.size() == 2
    fill(editor, "note", "do not lose my edits")
    click(editor, "上移")
    assert steps.curselection() == (0,)
    assert "散华" in steps.get(0)
    click(editor, "撤销")
    assert steps.curselection() == (1,)
    assert "散华" in steps.get(1)
    assert control(editor, "note").get() == "do not lose my edits"
    click(editor, "撤销")
    assert control(editor, "note").get() == ""
    assert editor.title() == "编辑自定义轴"
    click(editor, "重做")
    assert control(editor, "note").get() == "do not lose my edits"
    click(editor, "重做")
    assert "散华" in steps.get(0)
    click(editor, "删除步骤")
    assert steps.size() == 1
    click(editor, "撤销")
    assert steps.size() == 2 and "散华" in steps.get(0)
    click(editor, "重做")
    assert steps.size() == 1 and "今汐" in steps.get(0)
    assert len(window.axis.steps) == 2
    assert not (tmp_path / "user").exists()


def test_undo_past_saved_baseline_changes_dirty_not_saved_files(window, tmp_path, monkeypatch):
    import wwguide.app as app
    from tkinter import filedialog

    monkeypatch.setattr(app, "DATA", tmp_path)
    original = tmp_path / "imported.json"
    save_axis_file(new_axis("Imported original", ["jinhsi"]), original)
    original_bytes = original.read_bytes()
    monkeypatch.setattr(filedialog, "askopenfilename", lambda **_kw: str(original))
    window._import_axis()
    window._open_axis_editor()
    window.root.update()
    editor = control(window.root, "axis_editor")
    fill(editor, "note", "saved version")
    click(editor, "保存整条轴")
    draft_path = Path(window.axis_file)
    saved_bytes = draft_path.read_bytes()
    click(editor, "撤销")
    assert editor.title().endswith(" *")
    assert control(editor, "note").get() != "saved version"
    assert load_axis_file(draft_path).steps[0].note == "saved version"
    click(editor, "离线预览")
    preview = control(editor, "axis_preview")
    click(preview, "返回编辑")
    assert state_of(editor, "重做") == "normal"
    click(editor, "重做")
    assert editor.title() == "编辑自定义轴"
    assert control(editor, "note").get() == "saved version"
    assert original.read_bytes() == original_bytes
    assert draft_path != original and draft_path.read_bytes() == saved_bytes


def test_raw_invalid_text_can_be_undone_and_redone_with_shortcuts(window, tmp_path, monkeypatch):
    from tkinter import messagebox

    editor = prepare(window, tmp_path, monkeypatch)
    duration = control(editor, "duration")
    good = duration.get()
    alert = Mock()
    monkeypatch.setattr(messagebox, "showwarning", alert)
    fill(editor, "duration", "0.")
    # An actually invalid string, not just a non-canonical valid decimal.
    fill(editor, "duration", "1e-")
    duration.focus_force()
    editor.update()
    duration.event_generate("<Control-KeyPress-z>")
    assert duration.get() == good
    assert editor.title() == "编辑自定义轴"
    duration.event_generate("<Control-KeyPress-y>")
    assert duration.get() == "1e-"
    assert editor.title().endswith(" *")
    assert not alert.called
    click(editor, "撤销")
    assert state_of(editor, "重做") == "normal"
    fill(editor, "duration", "0.6")
    assert state_of(editor, "重做") == "disabled"
    click(editor, "离线预览")
    preview = control(editor, "axis_preview")
    assert control(preview, "preview_rows").item("I001", "values")[-1] == "0.00 – 0.60"
    click(preview, "返回编辑")
    assert not (tmp_path / "user").exists()


def test_roster_remap_undo_updates_step_character_choices(window, tmp_path, monkeypatch):
    editor = prepare(window, tmp_path, monkeypatch)
    char = control(editor, "char_id")
    old = tuple(char["values"])
    click(editor, "校正阵容")
    remap = control(editor, "axis_remap")
    choices = control(remap, "slot_0")
    choices.set(next(text for text in choices["values"] if text.endswith(" · changli")))
    click(remap, "应用阵容")
    current = tuple(char["values"])
    assert current != old and current[0].endswith(" · changli")
    click(editor, "撤销")
    assert tuple(char["values"]) == old and editor.title() == "编辑自定义轴"
    click(editor, "重做")
    assert tuple(char["values"]) == current
    click(editor, "保存整条轴")
    assert load_axis_file(window.axis_file).team == ["changli", "sanhua"]
