"""手选头像位从工作台到启动、存图与重启的回归。"""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

tk = pytest.importorskip("tkinter")

from wwguide import app
from wwguide.roster.loader import load_roster
from wwguide.ui import main_window as ui
from wwguide.vision.image_io import read_image, write_image
from wwguide.vision.layout import Rect


@pytest.fixture
def isolated_data(tmp_path, monkeypatch):
    roster = load_roster(Path(__file__).resolve().parents[1] / "data" / "roster")
    monkeypatch.setattr(app, "DATA", tmp_path)
    monkeypatch.setattr(app, "load_roster", lambda _path: roster)
    # Any attempted screen capture or actual privilege change fails the test.
    capture = Mock(side_effect=AssertionError("unexpected screen capture"))
    monkeypatch.setattr(app, "ScreenCapture", capture)
    elevate = Mock(side_effect=AssertionError("unexpected elevation"))
    monkeypatch.setattr(ui, "relaunch_as_admin", elevate)
    yield roster, tmp_path
    capture.assert_not_called()
    elevate.assert_not_called()


def _window(roster, **kwargs):
    try:
        return ui.MainWindow(roster, **kwargs)
    except tk.TclError as exc:
        pytest.skip(f"Tk unavailable: {exc}")


def test_sparse_manual_slots_survive_preview_start_rescan_and_save(isolated_data, monkeypatch):
    roster, data = isolated_data
    still = np.arange(24 * 9 * 3, dtype=np.uint8).reshape(9, 24, 3)
    still_path = data / "offline.png"
    assert write_image(still_path, still)
    templates = data / "templates"
    templates.mkdir()
    (templates / "char_aalto.png").touch()

    window = _window(roster, frame_path=str(still_path))
    try:
        window._open_manual_team()
        window.root.update()
        for slot, char_id in ((0, "jinhsi"), (2, "sanhua")):
            window.combos[slot].set(ui.choice_for(roster.get(char_id)))
        window.combos[2].event_generate("<<ComboboxSelected>>")
        window.root.update_idletasks()
        assert window.team_vars[1].get() == ui.EMPTY_CHOICE
        assert [row.winfo_children()[0].cget("text") for row in window.team_info.winfo_children()] == [
            "头像位 1", "头像位 3"]
        assert {row[3] for item in window.axis_tree.get_children()
                if (row := window.axis_tree.item(item, "values"))[3] in ("1", "2", "3")} == {"1", "3"}

        window.start_button.invoke()
        session = window.session
        assert session is not None, window.message_var.get()
        assert session.plan.slots == [0, 2]
        assert session.capture is None and not session.auto_input_enabled
        session._rescan()
        assert dict(zip(session.plan.team, session.plan.slots)) == {"jinhsi": 0, "sanhua": 2}

        session._last_frame = still
        session._layout = SimpleNamespace(char_boxes=[Rect(x, 0, 8, 9) for x in (0, 8, 16)])
        monkeypatch.setattr(app, "read_frame", lambda *_: SimpleNamespace(hud_visible=True, current_index=2))
        session._save_templates()
        np.testing.assert_array_equal(read_image(templates / "char_jinhsi_off.png"), still[:, :8])
        np.testing.assert_array_equal(read_image(templates / "char_sanhua.png"), still[:, 16:])
        assert {char_id for char_id, _ in app.load_templates(templates)} == {"jinhsi", "sanhua"}
    finally:
        window.quit_app()


def test_restart_round_trip_restores_physical_slots_without_elevation(isolated_data, monkeypatch):
    roster, _ = isolated_data
    window = _window(roster)
    restart = Mock(return_value=False)
    # Capture the real restart arguments without invoking ShellExecute or creating an input session.
    with monkeypatch.context() as patch:
        patch.setattr(ui, "is_admin", lambda: False)
        patch.setattr(ui, "relaunch_as_admin", restart)
        try:
            window._open_manual_team()
            window.combos[2].set(ui.choice_for(roster.get("sanhua")))
            window.auto_var.set(True)
            window.start_button.invoke()
            restart.assert_called_once()
            assert window.session is None
        finally:
            window.quit_app()

    (args,), _ = restart.call_args
    assert args[args.index("--team-slots") + 1] == "3"
    restored = []

    def collect(window):
        restored.append([var.get() for var in window.team_vars])
        window.quit_app()

    monkeypatch.setattr(ui.MainWindow, "run", collect)
    assert app.main(args) == 0
    assert restored == [[ui.EMPTY_CHOICE, ui.EMPTY_CHOICE, ui.choice_for(roster.get("sanhua"))]]


@pytest.mark.parametrize("slots", ["1,1", "1,4", "1,x", "3"])
def test_restart_rejects_invalid_slot_mapping(isolated_data, slots, capsys):
    with pytest.raises(SystemExit) as failure:
        app.main(["--team", "jinhsi,sanhua", "--team-slots", slots])
    assert failure.value.code == 2
    assert "--team-slots" in capsys.readouterr().err
