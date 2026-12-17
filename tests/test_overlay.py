"""叠加层的重复刷新去重与销毁安全。"""

from types import SimpleNamespace

import pytest
import tkinter as tk

from wwguide.ui.overlay import ACCENT, WARN, Overlay


class _Value:
    def __init__(self, value=""):
        self.value = value
        self.sets = 0

    def set(self, value):
        self.sets += 1
        self.value = value

    def get(self):
        return self.value


def test_set_step_skips_unchanged_values():
    overlay = Overlay.__new__(Overlay)
    overlay._destroyed = False
    overlay._shown = {}
    overlay._hint_color = None
    overlay._note_visible = False
    variables = {name: _Value() for name in (
        "title_var", "step_var", "hint_var", "next_var",
        "progress_var", "status_var", "note_var")}
    for name, variable in variables.items():
        setattr(overlay, name, variable)
    calls = {"color": 0, "pack": 0}

    overlay.hint_label_color = lambda _color: calls.__setitem__(
        "color", calls["color"] + 1)
    overlay.note_label = SimpleNamespace(
        pack=lambda **_kwargs: calls.__setitem__("pack", calls["pack"] + 1),
        pack_forget=lambda: calls.__setitem__("pack", calls["pack"] + 1),
    )
    overlay.progress_label = object()
    overlay.progress_row = object()

    kwargs = dict(title="队", step_text="普攻", hint="提示",
                  next_text="下一步", progress="1/2", status="自动",
                  note="备注")
    overlay.set_step(**kwargs)
    first_sets = sum(variable.sets for variable in variables.values())
    first_pack = calls["pack"]

    overlay.set_step(**kwargs)
    assert sum(variable.sets for variable in variables.values()) == first_sets
    assert calls["pack"] == first_pack

    overlay.set_step(**{**kwargs, "warn": "警告"})
    assert overlay.hint_var.get() == "警告"
    assert calls["color"] == 3

    overlay.set_step(**{**kwargs, "note": ""})
    assert overlay.note_var.get() == ""
    assert calls["pack"] == first_pack + 1


def test_hint_color_only_reconfigures_on_change():
    overlay = Overlay.__new__(Overlay)
    overlay._destroyed = False
    overlay._hint_color = None
    configured = []
    overlay.hint_label = SimpleNamespace(
        configure=lambda **kwargs: configured.append(kwargs["fg"]))

    overlay.hint_label_color(ACCENT)
    overlay.hint_label_color(ACCENT)
    overlay.hint_label_color(WARN)
    assert configured == [ACCENT, WARN]


def test_destroyed_overlay_ignores_late_updates():
    overlay = Overlay.__new__(Overlay)
    overlay._destroyed = True
    overlay.set_step("a", "b")
    overlay.set_party_status("迟到的阵容", ("", "", ""))
    overlay.hint_label_color(WARN)
    overlay.destroy()


def test_party_status_only_updates_changed_slots():
    overlay = Overlay.__new__(Overlay)
    overlay._destroyed = overlay._demo_visible = False
    overlay._party_shown = ("", ("", "", ""))
    overlay.party_status_var = _Value()
    overlay.party_slot_vars = tuple(_Value() for _ in range(3))
    calls = []
    overlay.party_panel = SimpleNamespace(
        pack=lambda **_: calls.append("show"), pack_forget=lambda: calls.append("hide"))

    overlay.set_party_status("身份待确认", ("今汐", "等待确认", "散华"))
    overlay.set_party_status("身份待确认", ("今汐", "等待确认", "散华"))
    overlay.set_party_status("已识别", ("今汐", "长离", "散华"))

    assert overlay.party_status_var.sets == 2
    assert [slot.sets for slot in overlay.party_slot_vars] == [1, 2, 1]
    assert [slot.get() for slot in overlay.party_slot_vars] == ["1  今汐", "2  长离", "3  散华"]
    assert calls == ["show"]
    overlay.set_party_status("", ("", "", ""))
    assert calls == ["show", "hide"]
    assert [slot.get() for slot in overlay.party_slot_vars] == ["", "", ""]


@pytest.fixture
def tk_root():
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(f"Tk unavailable: {exc}")
    root.withdraw()
    yield root
    try:
        root.destroy()
    except tk.TclError:
        pass


def test_overlay_real_tk_refresh_and_destroy(tk_root):
    overlay = Overlay(tk_root)
    overlay.set_step("标题", "普攻", hint="按一下", note="备注")
    tk_root.update_idletasks()
    assert overlay.title_var.get() == "标题"
    assert overlay.hint_label.cget("fg") == ACCENT
    overlay.set_step("标题", "普攻", warn="警告", note="")
    assert overlay.hint_var.get() == "警告"
    assert overlay.hint_label.cget("fg") == WARN
    overlay.destroy()
    overlay.set_step("迟到", "不应报错")


def test_overlay_real_tk_keeps_note_and_buttons_visible(tk_root):
    overlay = Overlay(tk_root)
    overlay.set_step(
        "今汐 / 散华", "E 朔雪永冻", hint="按一下 E", next_text="下一步：Q 声骸",
        progress="1/16", status="提示模式", note="两轮按键排轴")
    tk_root.update()
    assert overlay.note_label.winfo_manager()
    assert overlay.note_label.winfo_ismapped()
    assert overlay.note_label.cget("bg") != overlay.win.cget("bg")
    assert overlay.progress_label.winfo_ismapped()
    assert overlay.hint_label.winfo_ismapped()
    assert overlay.win.winfo_height() >= 200
    overlay.destroy()


def test_overlay_real_tk_fits_long_party_names_with_messages_demo_and_exit(tk_root):
    closed = []
    overlay = Overlay(tk_root, on_close=lambda: closed.append(True))
    names = ("漂泊者角色名称很长需要在头像位内完整换行",
             "TheVeryLongUnbrokenCharacterDisplayName", "另一位角色的显示名称也很长")
    overlay.set_demo_status("正在录制真人示范 · 等待可用画面")
    overlay.set_party_status("头像位 · 自定义轴 · 已载入", names)
    overlay.set_step(" / ".join(names), "按 E 共鸣技能", hint="按一下 E",
                     next_text="下一步 Q 声骸", note="两轮排轴备注", status="提示模式")
    tk_root.update()

    assert overlay.step_var.get() == "按 E 共鸣技能"
    assert overlay.hint_var.get() == "按一下 E"
    assert overlay.note_label.winfo_ismapped()
    assert overlay.mode_pill.winfo_ismapped()
    assert 300 < overlay.win.winfo_width() <= 520
    slots = overlay.party_panel.grid_slaves(row=1)
    for slot in slots:
        assert slot.winfo_ismapped()
        assert slot.winfo_width() >= slot.winfo_reqwidth()
        assert slot.winfo_height() >= slot.winfo_reqheight()
    assert slots[0].winfo_height() > overlay.party_panel.grid_slaves(row=0)[0].winfo_height()

    overlay.show_message("正在复核阵容", "请保持队伍头像可见")
    tk_root.update()
    assert overlay.step_var.get() == "正在复核阵容"
    assert overlay.hint_var.get() == "请保持队伍头像可见"
    assert overlay.demo_status_var.get() == "正在录制真人示范 · 等待可用画面"
    assert overlay.demo_status_label.winfo_ismapped()
    assert overlay.party_status_var.get() == "头像位 · 自定义轴 · 已载入"
    assert [var.get() for var in overlay.party_slot_vars] == [
        f"{index}  {name}" for index, name in enumerate(names, 1)]
    body = overlay.party_panel.master
    buttons = [button for row in body.winfo_children() for button in row.winfo_children()
               if isinstance(button, tk.Button)]
    assert len(buttons) == 4
    assert all(button.winfo_ismapped() and button.winfo_width() >= button.winfo_reqwidth()
               for button in buttons)
    next(button for button in buttons if button.cget("text") == "退出 (Esc)").invoke()
    assert closed == [True]
    overlay.destroy()
