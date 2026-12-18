"""Offline Tk checks for the roster and settings layouts."""

from pathlib import Path

import pytest

tk = pytest.importorskip("tkinter")

from wwguide import app
from wwguide.roster.loader import load_roster
from wwguide.ui import main_window as ui


@pytest.fixture
def window(tmp_path, monkeypatch):
    monkeypatch.setattr(app, "DATA", tmp_path)
    roster = load_roster(Path(__file__).resolve().parents[1] / "data" / "roster")
    try:
        main = ui.MainWindow(roster, team_ids=["jinhsi", "sanhua"], team_slots=[0, 2])
    except tk.TclError as exc:
        pytest.skip(f"Tk unavailable: {exc}")
    try:
        yield main
    finally:
        main.quit_app()


def _descendants(parent):
    for child in parent.winfo_children():
        yield child
        yield from _descendants(child)


def _assert_in_view(widget, canvas):
    assert widget.winfo_ismapped()
    x = widget.winfo_rootx() - canvas.winfo_rootx()
    y = widget.winfo_rooty() - canvas.winfo_rooty()
    assert 0 <= x < x + widget.winfo_width() <= canvas.winfo_width()
    assert 0 <= y < y + widget.winfo_height() <= canvas.winfo_height()
    assert widget.winfo_height() >= widget.winfo_reqheight()


@pytest.mark.parametrize("size", ["1080x720", "1280x820"])
def test_team_board_keeps_physical_seats_and_template_flow_visible(window, size):
    window.root.geometry(size)
    window._show_page("team")
    window.root.update()
    canvas = window._page_scroll["team"].canvas
    slots = [combo.master for combo in window.combos]
    assert [seat.winfo_children()[0].cget("text") for seat in slots] == ["1", "2", "3"]
    assert slots[0].winfo_y() < slots[1].winfo_y() < slots[2].winfo_y()
    assert len({combo.winfo_rootx() for combo in window.combos}) == 1
    assert [status.cget("text") for status in window._team_seat_status] == [
        "已指定", "空位", "已指定"]
    assert window.team_seat_count.cget("text") == "已选 2 / 3"
    for widget in (*window.combos, *window._team_seat_status,
                   window.team_template_label, window.template_refresh_button,
                   window.template_guide_label):
        _assert_in_view(widget, canvas)
    guide = window.template_guide_label.cget("text")
    assert guide.index("关闭「自动打出」") < guide.index("按 F9") < guide.index("切回")

    radios = {radio.cget("value"): radio for radio in _descendants(window._pages["team"])
              if isinstance(radio, tk.Radiobutton)}
    radios["auto"].invoke()
    assert all(combo.instate(["disabled"]) for combo in window.combos)
    assert window.team_seat_count.cget("text") == "等待识别"
    assert [status.cget("text") for status in window._team_seat_status] == [
        "手选已保留", "待识别", "手选已保留"]
    radios["manual"].invoke()
    assert window._selected_team_slots() == [0, 2]
    assert window.selected_team() == ["jinhsi", "sanhua"]
    assert all(combo.instate(["readonly"]) for combo in window.combos)

    window.combos[2].set(window.combos[0].get())
    window.combos[2].event_generate("<<ComboboxSelected>>")
    assert "同一个角色" in window.team_seat_hint.cget("text")


@pytest.mark.parametrize("size", ["1080x720", "1280x820"])
def test_settings_keep_risk_and_operating_controls_in_view(window, size):
    window.root.geometry(size)
    window._show_page("settings")
    window.root.update()
    canvas = window._page_scroll["settings"].canvas
    widgets = list(_descendants(window._pages["settings"]))
    monitor = next(widget for widget in widgets if isinstance(widget, tk.Spinbox))
    region = next(widget for widget in widgets if isinstance(widget, tk.Entry))
    assert monitor.cget("textvariable") == str(window.monitor_var)
    assert region.cget("textvariable") == str(window.region_var)
    assert (monitor.get(), region.get()) == ("1", "")
    assert not window.auto_var.get() and not window.perf_var.get()
    assert not window.risk_frame.winfo_manager()
    assert window.auto_check._toggle() == "break"
    window.root.update()

    risk = "\n".join(label.cget("text") for label in window.risk_frame.winfo_children())
    assert all(text in risk for text in ("用户协议", "封禁", "前台", "切窗", "UAC"))
    for widget in (monitor, region, window.risk_frame, window.capture_button,
                   window.auto_check.canvas, *window.risk_frame.winfo_children()):
        _assert_in_view(widget, canvas)
    for text in ("F5", "F6", "F7", "F8", "F9", "Esc", "运行环境自检", "打开数据目录"):
        widget = next(widget for widget in widgets
                      if isinstance(widget, (tk.Button, tk.Label)) and widget.cget("text") == text)
        _assert_in_view(widget, canvas)

    window.capture_button.invoke()
    assert window.capture_button.cget("text") == "请按新键…"
    assert window.auto_check._toggle() == "break"
    assert window.capture_button.cget("text") == "录制按键"
    assert not window.risk_frame.winfo_manager()
    assert window.session is None


def test_page_columns_stack_and_restore_with_the_available_width(window):
    window.root.minsize(960, 720)
    window.root.geometry("960x720")
    for page, control in (("team", window.template_refresh_button),
                          ("settings", window.capture_button)):
        window._show_page(page)
        window.root.update()
        body = window._page_scroll[page].inner
        assert body.winfo_width() < 760
        main, aside = body.winfo_children()
        assert aside.winfo_rootx() == main.winfo_rootx()
        assert aside.winfo_rooty() >= main.winfo_rooty() + main.winfo_height()
        assert control.winfo_rootx() + control.winfo_width() <= (
            body.winfo_rootx() + body.winfo_width())

    window.root.geometry("1280x820")
    window.root.update()
    main, aside = window._page_scroll["settings"].inner.winfo_children()
    assert aside.winfo_rootx() >= main.winfo_rootx() + main.winfo_width()
    assert aside.winfo_rooty() == main.winfo_rooty()
