"""Offline preservation checks using the workbench's real import/save handlers."""
import json
from pathlib import Path
from unittest.mock import Mock

from wwguide.custom_axis import load_axis_file, new_axis, save_axis_file, update_axis_settings
from tests.test_axis_workflow_safety import workbench
from tests.test_axis_exchange import community_backup


def test_native_import_creates_draft_and_keeps_original(tmp_path, monkeypatch):
    import wwguide.app as app
    from tkinter import filedialog

    monkeypatch.setattr(app, "DATA", tmp_path)
    source = tmp_path / "shared.json"
    save_axis_file(new_axis("Shared source", ["jinhsi"]), source)
    original = source.read_bytes()
    w = workbench()
    monkeypatch.setattr(filedialog, "askopenfilename", lambda **kw: str(source))
    w._import_axis()
    w._save_edited_axis(update_axis_settings(w.axis, name="My changes"))

    assert source.read_bytes() == original
    first_draft = Path(w.axis_file)
    assert first_draft != source and load_axis_file(first_draft).name == "My changes"
    w._save_edited_axis(update_axis_settings(w.axis, name="Second edit"))
    assert Path(w.axis_file) == first_draft
    assert load_axis_file(first_draft).name == "Second edit"


def test_edited_draft_on_disk_is_preserved_and_new_draft_used(tmp_path, monkeypatch):
    import wwguide.app as app

    monkeypatch.setattr(app, "DATA", tmp_path)
    w = workbench()
    w._save_edited_axis(new_axis("Initial", ["jinhsi"]))
    previous = Path(w.axis_file)
    external = new_axis("Updated by teammate", ["sanhua"])
    save_axis_file(external, previous)
    other_bytes = previous.read_bytes()
    w._save_edited_axis(update_axis_settings(w.axis, name="My local edit"))

    assert previous.read_bytes() == other_bytes
    assert Path(w.axis_file) != previous
    assert load_axis_file(w.axis_file).name == "My local edit"


def test_existing_draft_names_do_not_cause_redundant_writes(tmp_path, monkeypatch):
    import wwguide.app as app
    import wwguide.custom_axis as exchange

    monkeypatch.setattr(app, "DATA", tmp_path)
    user = tmp_path / "user"
    user.mkdir()
    for i in range(1, 5):
        (user / ("edited-axis.json" if i == 1 else f"edited-axis-{i}.json")).write_bytes(b"preserve")
    save = Mock(wraps=exchange.save_axis_file)
    monkeypatch.setattr(exchange, "save_axis_file", save)
    w = workbench()
    w._save_edited_axis(new_axis("Unique", ["jinhsi"]))
    assert Path(w.axis_file).name == "edited-axis-5.json"
    assert save.call_count == 1 and save.call_args.kwargs["overwrite"] is False
    assert (user / "edited-axis.json").read_bytes() == b"preserve"


def test_partial_community_import_reports_skipped_teams_without_rejecting_valid_axis(tmp_path, monkeypatch):
    from tkinter import filedialog, messagebox

    payload = community_backup()
    key = "wuwa-rotation-saved-teams"
    teams = json.loads(payload["data"][key])
    teams.append({"name": "Broken team", "slots": None})
    payload["data"][key] = json.dumps(teams, ensure_ascii=False)
    source = tmp_path / "mixed.backup"
    source.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    w = workbench()
    notice = Mock()
    monkeypatch.setattr(filedialog, "askopenfilename", lambda **kw: str(source))
    monkeypatch.setattr(messagebox, "showwarning", notice)
    w._import_axis()
    assert w.axis is not None and w.axis.team == ["jinhsi", "sanhua"]
    notice.assert_called_once()
    assert "Broken team" in notice.call_args.args[1]
    assert "跳过" in w.set_message.call_args.args[0]
