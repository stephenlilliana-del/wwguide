"""Offline geometry and update checks for the in-game cue HUD."""

from types import SimpleNamespace
import tkinter as tk
from tkinter import font
from unittest.mock import Mock

import pytest

from wwguide.ui import theme
from wwguide.ui.overlay import Overlay


@pytest.fixture
def root():
    try:
        window = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(f"Tk unavailable: {exc}")
    window.withdraw()
    yield window
    window.destroy()


def _visible_text_widgets(parent):
    for child in parent.winfo_children():
        if child.winfo_ismapped():
            if isinstance(child, (tk.Label, tk.Button)):
                yield child
            yield from _visible_text_widgets(child)


@pytest.mark.parametrize("screen", [(1080, 720), (1440, 900)])
def test_hud_keeps_wrapped_warnings_and_physical_slots_inside_window(root, monkeypatch, screen):
    width, height = screen
    root.geometry(f"{width}x{height}+0+0")
    monkeypatch.setattr(root, "winfo_screenwidth", lambda: width)
    monkeypatch.setattr(root, "winfo_screenheight", lambda: height)
    overlay = Overlay(root)

    slots = ("第二位入队但绑定到物理位置一的长角色名称",
             "TheVeryLongUnbrokenCharacterDisplayNameInTheSecondSlot",
             "当前等待确认的第三个物理头像位置")
    warning = ("自动打出暂停：当前无法可靠确认游戏前台窗口和队伍身份。"
               "请切回战斗画面并保持三个头像位可见，确认后再继续。")
    overlay.set_party_status("头像位 · 手动指定 · 等待队伍身份复核", slots)
    overlay.set_demo_status("录制已暂停 · 请保持队伍头像可见以确认可用画面", attention=True)
    overlay.set_step(
        " / ".join(slots), "按 3 切到当前等待确认的第三个物理头像位置 · 延奏→变奏",
        hint="按一下", next_text="下一步：切换到物理位置一 → E 共鸣技能",
        warn=warning, progress="3/16　1.2s", status="自动暂停 · 协奏 68%",
        note="战斗画面恢复后先确认角色与排轴一致。")
    root.update()

    win = overlay.win
    x, y = win.winfo_rootx(), win.winfo_rooty()
    assert 2 * x + win.winfo_width() == pytest.approx(width, abs=2)
    assert 0 < y < y + win.winfo_height() <= height
    assert win.winfo_width() <= 480
    assert overlay.hint_var.get() == warning
    assert overlay.hint_tag.winfo_ismapped()
    assert overlay.hint_label.cget("bg") == theme.DANGER_BG
    assert overlay.demo_status_label.winfo_ismapped()
    assert overlay.demo_status_label.cget("fg") == theme.WARN
    assert overlay.party_status_var.get() == "头像位 · 手动指定 · 等待队伍身份复核"

    slot_labels = sorted(overlay.party_panel.grid_slaves(row=1), key=tk.Misc.winfo_x)
    assert [label.getvar(label.cget("textvariable")) for label in slot_labels] == [
        f"{index}  {name}" for index, name in enumerate(slots, 1)]
    for label in [overlay.hint_label, *slot_labels]:
        linespace = font.Font(root=root, font=label.cget("font")).metrics("linespace")
        assert label.winfo_reqheight() >= 2 * linespace
    right = x + win.winfo_width()
    bottom = y + win.winfo_height()
    for widget in _visible_text_widgets(win):
        widget_x, widget_y = widget.winfo_rootx(), widget.winfo_rooty()
        assert widget.winfo_width() >= widget.winfo_reqwidth()
        assert widget.winfo_height() >= widget.winfo_reqheight()
        assert x <= widget_x < widget_x + widget.winfo_width() <= right
        assert y <= widget_y < widget_y + widget.winfo_height() <= bottom


def test_hud_updates_timed_progress_and_reclaims_empty_rows(root, monkeypatch):
    overlay = Overlay(root)
    root.update()
    resting_height = overlay.win.winfo_height()
    overlay.set_step("阵容", "普攻", hint="按一下", next_text="下一步：E",
                     progress="4/16　1.2s", status="提示模式", note="排轴备注")
    root.update()
    canvas = overlay.progress_canvas
    assert canvas.winfo_ismapped()
    assert canvas.itemcget(overlay.progress_fill, "fill") == theme.CYAN
    assert canvas.coords(overlay.progress_fill)[2] == round(canvas.winfo_width() / 4)

    repaint = Mock(wraps=canvas.coords)
    monkeypatch.setattr(canvas, "coords", repaint)
    overlay.set_step("阵容", "普攻", hint="按一下", next_text="下一步：E",
                     progress="4/16　1.3s", status="提示模式", note="排轴备注")
    root.update()
    assert overlay.progress_var.get() == "4/16　1.3s"
    repaint.assert_not_called()

    strategy = "留场轨 2 · 策略：等共鸣技能冷却完成后再回切。"
    overlay.set_step("阵容", "普攻", progress=strategy)
    root.update()
    assert overlay.progress_var.get() == strategy
    assert overlay.progress_label.winfo_ismapped()
    assert not canvas.winfo_ismapped()
    assert not overlay.hint_row.winfo_ismapped()
    overlay.show_message("等待战斗画面")
    root.update()
    assert not overlay.progress_label.winfo_ismapped()
    assert overlay.win.winfo_height() == resting_height


def test_hud_controls_remain_focusable_and_drag_survives_layout_changes(root):
    callbacks = [Mock() for _ in range(4)]
    overlay = Overlay(root, *callbacks)
    root.update()
    win = overlay.win
    start_x, start_y = win.winfo_x(), win.winfo_y()
    overlay._start_drag(SimpleNamespace(x_root=start_x + 10, y_root=start_y + 10))
    overlay._on_drag(SimpleNamespace(x_root=start_x + 35, y_root=start_y + 27))
    overlay.set_step("阵容", "等待", warn="已暂停，请确认战斗画面。")
    root.update()
    assert (win.winfo_x(), win.winfo_y()) == (start_x + 25, start_y + 17)

    controls = {
        button.cget("text"): button for button in _visible_text_widgets(win)
        if isinstance(button, tk.Button)
    }
    labels = ("跳过 (F8)", "上一步 (F7)", "重来 (F6)", "退出 (Esc)")
    assert controls.keys() == set(labels)
    for label, callback in zip(labels, callbacks):
        button = controls[label]
        assert str(button.cget("takefocus")) == "1"
        button.invoke()
        callback.assert_called_once_with()
