"""Real Tk editors; interact with widgets without running the game."""
import tkinter as tk
from pathlib import Path
from unittest.mock import Mock

from wwguide.custom_axis import add_axis_step, load_axis_file, new_axis, save_axis_file
from tests.test_workbench_ui import window


def descendants(root):
    for child in root.winfo_children():
        yield child
        yield from descendants(child)


def control(root, name):
    return next(w for w in descendants(root) if w.winfo_name() == name)


def click(root, name):
    widget = next(w for w in descendants(root)
                  if isinstance(w, tk.Button) and w.cget("text") == name)
    widget.invoke()
    root.update_idletasks()


def fill(root, field, value):
    entry = control(root, field)
    entry.delete(0, "end")
    entry.insert(0, value)


def select(editor, number):
    steps = control(editor, "steps")
    steps.selection_clear(0, "end")
    steps.selection_set(number)
    steps.event_generate("<<ListboxSelect>>")
    editor.update_idletasks()
    return steps


def prepare(window, tmp_path, monkeypatch, axis=None):
    import wwguide.app as app

    monkeypatch.setattr(app, "DATA", tmp_path)
    window.axis = axis or new_axis("Workflow", ["jinhsi", "sanhua"])
    window.axis_file = None
    window._open_axis_editor()
    window.root.update()
    return control(window.root, "axis_editor")


def test_edits_survive_add_and_switch_then_save_as_one_document(window, tmp_path, monkeypatch):
    editor = prepare(window, tmp_path, monkeypatch)
    assert control(editor, "loop_from").get() == "1"
    fill(editor, "note", "keep from first step")
    click(editor, "新增步骤")
    assert control(editor, "steps").curselection() == (1,)
    op = control(editor, "op")
    op.set("共鸣技能")
    op.event_generate("<<ComboboxSelected>>")
    assert control(editor, "key").get() == "e"
    fill(editor, "repeat", "2")
    fill(editor, "loop_from", "2")
    select(editor, 0)
    assert control(editor, "note").get() == "keep from first step"
    assert window.axis.steps[0].note != "keep from first step"
    click(editor, "保存整条轴")
    axis = load_axis_file(Path(window.axis_file))
    assert [s.key for s in axis.steps] == ["lmb", "e"]
    assert axis.steps[0].note == "keep from first step"
    assert axis.steps[1].repeat == 2 and axis.loop_from == 1
    assert editor.title() == "编辑自定义轴"


def test_preview_reads_in_memory_edits_without_persisting(window, tmp_path, monkeypatch):
    editor = prepare(window, tmp_path, monkeypatch)
    fill(editor, "axis_name", "Preview only")
    fill(editor, "duration", "1.25")
    click(editor, "离线预览")
    preview = control(editor, "axis_preview")
    assert control(preview, "preview_rows").item("I001", "values")[-1] == "0.00 – 1.25"
    assert not (tmp_path / "user").exists() and window.axis.name == "Workflow"
    click(preview, "返回编辑")
    assert control(editor, "duration").get() == "1.25"
    assert editor.grab_current() == editor


def test_invalid_pending_fields_block_switch_and_close_confirms(window, tmp_path, monkeypatch):
    from tkinter import messagebox

    warn = Mock()
    close = Mock(side_effect=[None, False])
    monkeypatch.setattr(messagebox, "showwarning", warn)
    monkeypatch.setattr(messagebox, "askyesnocancel", close)
    axis = add_axis_step(new_axis("Workflow", ["jinhsi"]))
    editor = prepare(window, tmp_path, monkeypatch, axis=axis)
    fill(editor, "duration", "bad interval")
    steps = select(editor, 1)
    assert steps.curselection() == (0,) and control(editor, "duration").get() == "bad interval"
    warn.assert_called_once()
    click(editor, "关闭")
    assert editor.winfo_exists()
    click(editor, "关闭")
    assert not editor.winfo_exists() and close.call_count == 2
    assert not (tmp_path / "user").exists()


def test_unknown_slot_can_be_imported_remapped_and_saved_as_draft(window, tmp_path, monkeypatch):
    import wwguide.app as app
    from tkinter import filedialog

    monkeypatch.setattr(app, "DATA", tmp_path)
    source = tmp_path / "unresolved.json"
    save_axis_file(new_axis("Unknown source", ["slot-3"], slots=[2]), source)
    original = source.read_bytes()
    monkeypatch.setattr(filedialog, "askopenfilename", lambda **kw: str(source))
    window._import_axis()
    assert window.axis.team == ["slot-3"]
    window._open_axis_editor()
    window.root.update()
    editor = control(window.root, "axis_editor")
    fill(editor, "note", "do not lose the pending remark")
    click(editor, "校正阵容")
    remap = control(editor, "axis_remap")
    choices = control(remap, "slot_2")
    choices.set(next(text for text in choices["values"] if text.endswith(" · jinhsi")))
    click(remap, "应用阵容")
    click(editor, "保存整条轴")
    assert source.read_bytes() == original
    assert window.axis_file != str(source)
    assert window.axis.team == ["jinhsi"] and window.axis.slots == [2]
    assert window.axis.steps[0].char_id == "jinhsi"
    assert window.axis.steps[0].note == "do not lose the pending remark"
