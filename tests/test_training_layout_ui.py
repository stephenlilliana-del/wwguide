"""Offline Tk layout coverage for the training page and HUD report viewer."""

import json

import pytest

from tests.test_workbench_ui import window


def _assert_inside(widget, viewport):
    left = widget.winfo_rootx() - viewport.winfo_rootx()
    top = widget.winfo_rooty() - viewport.winfo_rooty()
    assert widget.winfo_ismapped(), widget
    assert 0 <= left and left + widget.winfo_width() <= viewport.winfo_width(), widget
    assert 0 <= top and top + widget.winfo_height() <= viewport.winfo_height(), widget


@pytest.mark.parametrize("size", ["1080x720", "1280x820"])
def test_training_actions_fit_on_the_first_screen(window, size):
    window.root.geometry(size)
    window._show_page("training")
    window.root.update()
    viewport = window._page_scroll["training"].canvas

    for widget in (
        window.rl_record_check, window.rl_demo_check, window.demo_start_button,
        window.demo_copy_button, window.data_refresh_button, window.recording_check_button,
        window.choose_model_button, window.clear_model_button, window.live_eval_button,
        *window._video_action_buttons,
    ):
        _assert_inside(widget, viewport)
    assert window.video_index_button.winfo_rooty() == window.video_eval_button.winfo_rooty()
    assert window.video_hud_button.winfo_rooty() == window.video_review_button.winfo_rooty()
    assert window.video_eval_button.winfo_rooty() < window.video_hud_button.winfo_rooty()


def _descendants(widget):
    for child in widget.winfo_children():
        yield child
        yield from _descendants(child)


@pytest.mark.parametrize("size", ["660x420", "860x540"])
def test_hud_review_keeps_path_and_frame_reference_accessible(window, tmp_path, size):
    folder = tmp_path / ("复核报告-" + "a" * 90)
    folder.mkdir()
    report = folder / "hud-world-errors.json"
    segment_ref = "segment-a.mp4#frame=147"
    frame_ref = ("录像素材/" * 20) + "frame.mp4#frame=307"
    report.write_text(json.dumps({
        "high_error_segments": [{"clip_id": "segment", "frame_ref_start": segment_ref}],
        "highest_error_frames": [
            {"clip_id": "frame-a", "frame_ref": "frame-a.mp4#frame=14"},
            {"clip_id": "frame-b", "frame_ref": frame_ref},
        ],
    }), encoding="utf-8")
    window._hud_review_path = str(report)
    window._show_hud_review()
    dialog = window._hud_review_dialog
    dialog.geometry(size)
    window.root.update()
    widgets = list(_descendants(dialog))
    notebook = next(widget for widget in widgets if widget.winfo_class() == "TNotebook")
    close = next(widget for widget in widgets
                 if widget.winfo_class() == "Button" and widget.cget("text") == "关闭")
    fields = [widget for widget in widgets if widget.winfo_class() == "Entry"]
    assert {field.get() for field in fields} == {str(report), segment_ref}
    for widget in (notebook, close, *fields):
        _assert_inside(widget, dialog)
    assert all(field.cget("state") == "readonly" for field in fields)

    notebook.select(1)
    frame_table = next(widget for widget in widgets
                       if widget.winfo_class() == "Treeview" and "index" in widget.cget("columns"))
    frame_table.selection_set(frame_table.get_children()[1])
    window.root.update()
    assert {field.get() for field in fields} == {str(report), frame_ref}
    close.invoke()
    assert window._hud_review_dialog is None
