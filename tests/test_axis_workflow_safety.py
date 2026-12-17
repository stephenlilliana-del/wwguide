"""Offline checks through the workbench import, edit and export handlers."""

from types import SimpleNamespace
from pathlib import Path
from unittest.mock import Mock

from wwguide.custom_axis import load_axes_file, new_axis, save_community_axes, update_axis_settings
from wwguide.ui.main_window import MainWindow


def workbench():
    w = MainWindow.__new__(MainWindow)
    w.roster = None
    w.axis = w.axis_file = None
    w.selected_team = lambda: None
    w.root = Mock()
    w.session = None
    w._auto_start = False
    w._auto_start_after_id = None
    w.monitor_var = SimpleNamespace(get=lambda: "1")
    w.region_var = SimpleNamespace(get=lambda: "")
    w.auto_var = SimpleNamespace(get=lambda: False)
    w.frame_path = None
    w.toggle_key = "F10"
    w.axis_name_var = SimpleNamespace(set=lambda text: None)
    w._refresh_overview = w._refresh_axis_page = w.set_message = Mock()
    return w


def test_distinct_drafts_never_overwrite_prior_draft(tmp_path, monkeypatch):
    import wwguide.app as app
    monkeypatch.setattr(app, "DATA", tmp_path)
    first, second = workbench(), workbench()
    first._save_edited_axis(new_axis("first", ["jinhsi"]))
    original_path = Path(first.axis_file)
    original = original_path.read_bytes()
    second._save_edited_axis(new_axis("second", ["sanhua"]))
    assert Path(second.axis_file) != original_path
    assert original_path.read_bytes() == original
    own_path = Path(second.axis_file)
    second._save_edited_axis(update_axis_settings(second.axis, name="revised"))
    assert Path(second.axis_file) == own_path
    assert load_axes_file(own_path)[0][0].name == "revised"
    assert original_path.read_bytes() == original


def test_cancel_and_edit_preserve_selected_collection(tmp_path, monkeypatch):
    from tkinter import filedialog
    import wwguide.app as app
    monkeypatch.setattr(app, "DATA", tmp_path)
    w = workbench()
    source = tmp_path / "source.json"
    other = tmp_path / "other.json"
    exported = tmp_path / "exported.json"
    a = new_axis("duplicate", ["jinhsi"])
    b = new_axis("duplicate", ["sanhua"])
    save_community_axes([a, b], source)
    original = source.read_bytes()
    save_community_axes([new_axis("unrelated", ["changli"]), a], other)
    monkeypatch.setattr(filedialog, "askopenfilename", lambda **kwargs: str(source))
    w._choose_imported_axis = lambda axes: axes[1]
    w._import_axis()
    chosen = w.axis
    old_members = list(w._imported_axes)
    monkeypatch.setattr(filedialog, "askopenfilename", lambda **kwargs: str(other))
    w._choose_imported_axis = lambda axes: None
    w._import_axis()
    assert w.axis is chosen and w.axis_file == str(source)
    assert all(x is y for x, y in zip(w._imported_axes, old_members))
    assert len(w._imported_axes) == len(old_members)
    w._save_edited_axis(update_axis_settings(w.axis, name="updated"))
    monkeypatch.setattr(filedialog, "asksaveasfilename", lambda **kwargs: str(exported))
    w._export_axis_batch()
    axes, warnings = load_axes_file(exported)
    assert not warnings
    assert [(item.name, item.team) for item in axes] == [
        ("duplicate", ["jinhsi"]), ("updated", ["sanhua"])]
    assert source.read_bytes() == original


def test_hint_session_uses_selected_bundle_member_even_if_source_changes(tmp_path, monkeypatch):
    import wwguide.app as app
    import wwguide.ui.main_window as ui
    from tkinter import filedialog
    monkeypatch.setattr(app, "DATA", tmp_path)
    w = workbench()
    source = tmp_path / "bundle.json"
    save_community_axes([new_axis("first", ["jinhsi"]), new_axis("second", ["sanhua"])], source)
    monkeypatch.setattr(filedialog, "askopenfilename", lambda **kwargs: str(source))
    w._choose_imported_axis = lambda axes: axes[1]
    w._import_axis()
    save_community_axes([new_axis("changed on disk", ["changli"])], source)
    created = Mock(return_value=SimpleNamespace(auto_input_enabled=False))
    monkeypatch.setattr(ui, "App", created)
    w.start_session()
    created.assert_called_once()
    assert created.call_args.args[0] == ["sanhua"]
    snapshot = Path(created.call_args.kwargs["axis_file"])
    assert snapshot != source
    loaded, warnings = load_axes_file(snapshot)
    assert not warnings and [a.name for a in loaded] == ["second"]
    assert not created.call_args.kwargs["auto_input"]
    assert w.axis_file == str(source)


def test_invalid_requested_axis_cannot_fall_back_and_start(monkeypatch):
    import wwguide.ui.main_window as ui
    constructed = Mock(return_value=SimpleNamespace(auto_input_enabled=False))
    monkeypatch.setattr(ui, "App", constructed)
    w = workbench()
    w.session = None
    w._auto_start_after_id = None
    w._auto_start = True
    w.axis_file = "invalid-or-ambiguous.json"
    w.start_session()
    constructed.assert_not_called()
    assert w.session is None and w._auto_start is False
    assert w.set_message.call_args.kwargs == {"error": True}
