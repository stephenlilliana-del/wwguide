"""Silver-white brushed-metal visual language for the local workbench.

The surfaces are layered cool silvers: a softly shaded canvas, near-white
cards, pale steel fields and darker machined borders.  Deep steel blue is the
only primary action color, while green, amber and red are reserved for state.
Keeping every token here makes the workbench and the in-game overlay read as
one product instead of a collection of unrelated Tk defaults.
"""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk


BG = "#dce3ea"
BG_DEEP = "#c6d0db"
SIDEBAR = "#e7edf2"
NAV_ACTIVE = "#f7f9fb"
PANEL = "#f5f7fa"
PANEL_2 = "#e9eef3"
PANEL_3 = "#d1dbe6"
FIELD = "#ffffff"
BORDER = "#a8b5c4"
BORDER_LIGHT = "#78899c"
HIGHLIGHT = "#ffffff"
SHADOW = "#8796a8"
FG = "#17212d"
FG_SOFT = "#2f3d4d"
MUTED = "#526273"
SUBTLE = "#66778a"
ACCENT = "#365f86"
ACCENT_HOVER = "#294e73"
ACCENT_DARK = "#d6e2ee"
ACCENT_TEXT = "#ffffff"
CYAN = "#1f6985"
GREEN = "#1c6e52"
ORANGE = "#965026"
RED = "#ad3333"
PURPLE = "#5d4a94"
SUCCESS_BG = "#dcece5"
WARNING_BG = "#f2e3d7"
DANGER_BG = "#f3dddd"
INFO_BG = "#dcebf2"
WARN = RED

UI_FONT = "Microsoft YaHei UI"
MONO_FONT = "Cascadia Mono"
MOTION_FAST = 120
MOTION_NORMAL = 180
MOTION_SLOW = 240
FOCUS_RING = "#245f92"
FOCUS_SOFT = "#9ab8d3"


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
        background="#dde5ed",
        foreground="#314254",
        relief="raised",
        borderwidth=1,
        font=font(9, "bold"),
        padding=(8, 6),
    )
    style.map(
        "Workbench.Treeview",
        background=[("selected", "#c5d8e9")],
        foreground=[("selected", "#14202c")],
    )
    style.map(
        "Workbench.Treeview.Heading",
        background=[("active", "#cbd7e3")],
        foreground=[("active", FG)],
    )
    style.configure(
        "Workbench.Vertical.TScrollbar",
        background="#b7c3d0",
        troughcolor="#e4eaf0",
        bordercolor="#e4eaf0",
        arrowcolor="#3e5063",
        darkcolor="#9dabb9",
        lightcolor="#edf1f5",
        relief="raised",
        borderwidth=1,
    )
    style.map(
        "Workbench.Vertical.TScrollbar",
        background=[("active", "#9fb0c1"), ("pressed", ACCENT)],
    )
    root.option_add("*TCombobox*Listbox.background", FIELD)
    root.option_add("*TCombobox*Listbox.foreground", FG)
    root.option_add("*TCombobox*Listbox.selectBackground", "#c5d8e9")
    root.option_add("*TCombobox*Listbox.selectForeground", FG)
    root.option_add("*TCombobox*Listbox.font", font(9))
