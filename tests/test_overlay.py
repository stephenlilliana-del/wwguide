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
    overlay.hint_label_color(WARN)
    overlay.destroy()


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
