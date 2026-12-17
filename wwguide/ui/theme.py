"""Night sea surfaces, champagne highlights and jade status lights."""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk


BG = "#0b131c"
BG_DEEP = "#080f17"
SIDEBAR = "#0e1923"
NAV_ACTIVE = "#263439"
PANEL = "#121f2a"
PANEL_2 = "#192b38"
PANEL_3 = "#213745"
FIELD = "#0b1620"
BORDER = "#263a47"
BORDER_LIGHT = "#3c5460"
HIGHLIGHT = "#334b59"
SHADOW = "#070e15"
FG = "#f2f5f4"
FG_SOFT = "#cfdae0"
MUTED = "#9eb4bf"
SUBTLE = "#869faa"
ACCENT = "#efd09b"
ACCENT_HOVER = "#ffe3b3"
ACCENT_DARK = "#38342d"
ACCENT_TEXT = "#151d24"
CYAN = "#75ded9"
GREEN = "#7adab3"
ORANGE = "#ffbd79"
RED = "#ff9293"
PURPLE = "#b9b3ed"
SUCCESS_BG = "#163834"
WARNING_BG = "#423225"
DANGER_BG = "#43262e"
INFO_BG = "#16353e"
WARN = RED

UI_FONT = "Microsoft YaHei UI"
MONO_FONT = "Cascadia Mono"
MOTION_FAST = 120
MOTION_NORMAL = 180
MOTION_SLOW = 240
FOCUS_RING = CYAN
FOCUS_SOFT = BORDER_LIGHT


def font(size: int = 10, weight: str = "normal") -> tuple[str, int, str]:
    return (UI_FONT, size, weight)


def mono(size: int = 9, weight: str = "normal") -> tuple[str, int, str]:
    return (MONO_FONT, size, weight)


def apply_theme(root: tk.Misc) -> None:
    """Configure ttk widgets used by the workbench."""
    style = ttk.Style(root)
    try:
        style.theme_use("clam")
    except tk.TclError:
        pass
    style.configure(
        "Workbench.TCombobox",
        fieldbackground=FIELD,
        background=PANEL_2,
        foreground=FG,
        arrowcolor=ACCENT,
        bordercolor=BORDER,
        lightcolor=HIGHLIGHT,
        darkcolor=BORDER,
        selectbackground=FIELD,
        selectforeground=FG,
        padding=8,
        font=font(9),
    )
    style.map(
        "Workbench.TCombobox",
        fieldbackground=[("disabled", PANEL_2), ("readonly", FIELD)],
        foreground=[("disabled", SUBTLE), ("readonly", FG)],
        arrowcolor=[("disabled", SUBTLE), ("readonly", ACCENT)],
        bordercolor=[("focus", ACCENT), ("hover", BORDER_LIGHT)],
        selectbackground=[("readonly", FIELD)],
        selectforeground=[("readonly", FG)],
    )
    style.configure(
        "Workbench.Treeview",
        background=FIELD,
        fieldbackground=FIELD,
        foreground=FG_SOFT,
        bordercolor=BORDER,
        lightcolor=HIGHLIGHT,
        darkcolor=BORDER,
        rowheight=30,
        font=font(9),
    )
    style.configure(
        "Workbench.Treeview.Heading",
        background=PANEL_2,
        foreground=MUTED,
        relief="flat",
        borderwidth=1,
        font=font(9, "bold"),
        padding=(8, 6),
    )
    style.map(
        "Workbench.Treeview",
        background=[("selected", ACCENT_DARK)],
        foreground=[("selected", ACCENT)],
    )
    style.map(
        "Workbench.Treeview.Heading",
        background=[("active", PANEL_3)],
        foreground=[("active", FG)],
    )
    style.configure(
        "Workbench.Vertical.TScrollbar",
        background=BORDER_LIGHT,
        troughcolor=BG,
        bordercolor=BG,
        arrowcolor=MUTED,
        darkcolor=BORDER_LIGHT,
        lightcolor=BORDER_LIGHT,
        relief="flat",
        borderwidth=1,
    )
    style.map(
        "Workbench.Vertical.TScrollbar",
        background=[("active", MUTED), ("pressed", ACCENT)],
    )
    root.option_add("*TCombobox*Listbox.background", FIELD)
    root.option_add("*TCombobox*Listbox.foreground", FG)
    root.option_add("*TCombobox*Listbox.selectBackground", ACCENT_DARK)
    root.option_add("*TCombobox*Listbox.selectForeground", ACCENT)
    root.option_add("*insertBackground", FG)
    root.option_add("*selectBackground", ACCENT_DARK)
    root.option_add("*selectForeground", ACCENT)
    root.option_add("*disabledForeground", SUBTLE)
    root.option_add("*selectColor", FIELD)
    root.option_add("*activeBackground", PANEL_3)
    root.option_add("*activeForeground", FG)
    root.option_add("*background", PANEL)
    root.option_add("*foreground", FG)
    root.option_add("*TCombobox*Listbox.font", font(9))
