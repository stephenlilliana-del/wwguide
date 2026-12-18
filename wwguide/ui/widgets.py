"""Reusable workbench widgets built on plain Tk.

The project keeps Tk as its only GUI dependency.  These small widgets add
the visual structure the workbench needs (cards, navigation items, metric
tiles, switches and scrollable pages) without pulling in a second UI stack.
"""

from __future__ import annotations

import tkinter as tk
import re
import time
from tkinter import ttk
from typing import Callable

from wwguide.ui import theme
from wwguide.ui.art import Glyph


class Card(tk.Frame):
    """Quiet surface with a compact section heading."""

    def __init__(
        self,
        parent,
        *,
        title: str | None = None,
        subtitle: str | None = None,
        padding: int = 16,
        bg: str = theme.PANEL,
        border: str = theme.BORDER,
        accent: str | None = None,
    ) -> None:
        super().__init__(parent, bg=border, bd=0, highlightthickness=0)
        self.bg = bg
        self.surface = tk.Frame(self, bg=bg, bd=0)
        self.surface.pack(fill="both", expand=True, padx=1, pady=1)
        content = tk.Frame(self.surface, bg=bg, padx=padding, pady=max(6, padding - 2))
        content.pack(fill="both", expand=True)
        self.content = content
        self.body = tk.Frame(content, bg=bg)
        if title:
            head = tk.Frame(content, bg=bg)
            head.pack(fill="x", pady=(0, 12))
            if accent:
                self.marker = tk.Canvas(head, width=13, height=14, highlightthickness=0, bg=bg)
                self.marker.create_polygon(0, 7, 5, 1, 10, 7, 5, 13, fill=accent)
                self.marker.pack(side="left", padx=(0, 6))
            tk.Label(
                head,
                text=title,
                bg=bg,
                fg=theme.FG,
                font=theme.font(11, "bold"),
                anchor="w",
            ).pack(side="left")
            if subtitle:
                tk.Label(
                    head,
                    text=subtitle,
                    bg=bg,
                    fg=theme.MUTED,
                    font=theme.font(8),
                    anchor="w",
                ).pack(side="left", padx=(10, 0))
        self.body.pack(fill="both", expand=True)


class Pill(tk.Label):
    """Compact status badge."""

    def __init__(
        self,
        parent,
        text: str = "",
        *,
        textvariable: tk.StringVar | None = None,
        fg: str = theme.ACCENT,
        bg: str = theme.ACCENT_DARK,
        padx: int = 9,
        pady: int = 3,
    ) -> None:
        if textvariable is not None:
            text = textvariable.get()
        super().__init__(
            parent,
            text=text,
            textvariable=textvariable,
            bg=bg,
            fg=fg,
            font=theme.font(8, "bold"),
            padx=padx,
            pady=pady,
        )


class MetricCard(Card):
    """Small KPI tile with a label, a large value and a hint."""

    def __init__(
        self,
        parent,
        label: str,
        value_var: tk.StringVar,
        hint: str = "",
        *,
        accent: str = theme.ACCENT,
        icon: str = "◈",
    ) -> None:
        super().__init__(parent, padding=13)
        self.value_var = value_var
        self.display_var = tk.StringVar(value=value_var.get())
        self._displayed = value_var.get()
        self._metric_after_id = None
        top = tk.Frame(self.body, bg=self.bg)
        top.pack(fill="x")
        Glyph(top, icon, fg=accent, bg=self.bg, size=18).pack(side="left")
        tk.Label(
            top, text=label, bg=self.bg, fg=theme.MUTED, font=theme.font(8)
        ).pack(side="left", padx=(6, 0))
        tk.Label(
            self.body,
            textvariable=self.display_var,
            bg=self.bg,
            fg=theme.FG,
            font=theme.font(12 if icon == "team" else 17, "bold"),
            wraplength=182 if icon == "team" else 0, justify="left",
            anchor="w",
        ).pack(fill="x", pady=(7, 0))
        if hint:
            tk.Label(
                self.body,
                text=hint,
                bg=self.bg,
                fg=theme.SUBTLE,
                font=theme.font(8),
                anchor="w",
            ).pack(fill="x", pady=(2, 0))
        value_var.trace_add("write", self._on_value_changed)

    def destroy(self) -> None:
        cancel_animations(self)
        super().destroy()

    def _on_value_changed(self, *_args) -> None:
        target = self.value_var.get()
        # A text placeholder or a return to the starting value must cancel
        # any in-flight interpolation before the early returns below.
        if self._metric_after_id is not None:
            self.after_cancel(self._metric_after_id)
            self._metric_after_id = None
        if target == self._displayed:
            return
        start_match = re.match(r"^(-?\d+(?:\.\d+)?)(.*)$", self._displayed)
        end_match = re.match(r"^(-?\d+(?:\.\d+)?)(.*)$", target)
        if not start_match or not end_match or start_match.group(2) != end_match.group(2):
            self._displayed = target
            self.display_var.set(target)
            return
        start = float(start_match.group(1))
        end = float(end_match.group(1))
        suffix = end_match.group(2)
        decimals = max(
            len(start_match.group(1).partition(".")[2]),
            len(end_match.group(1).partition(".")[2]),
        )
        began = time.monotonic()

        def step() -> None:
            try:
                elapsed = time.monotonic() - began
                t = min(1.0, elapsed / (theme.MOTION_NORMAL / 1000))
                eased = 1 - (1 - t) ** 3
                value = start + (end - start) * eased
                text = f"{value:.{decimals}f}{suffix}"
                self._displayed = text
                self.display_var.set(text)
                if t < 1.0:
                    self._metric_after_id = self.after(16, step)
                else:
                    self._metric_after_id = None
                    self._displayed = target
                    self.display_var.set(target)
            except tk.TclError:
                self._metric_after_id = None

        step()


def cancel_animations(widget) -> None:
    """Cancel timers before Tk destroys a widget tree."""
    for child in widget.winfo_children():
        cancel_animations(child)
    for attr in ("_metric_after_id", "_motion_after_id", "_after_id",
                 "_toast_after_id", "_tooltip_after_id", "_close_after_id"):
        after_id = getattr(widget, attr, None)
        if after_id is not None:
            try:
                widget.after_cancel(after_id)
            except tk.TclError:
                pass
            setattr(widget, attr, None)


class ScrollFrame(tk.Frame):
    """Vertically scrollable page container."""

    def __init__(self, parent, *, bg: str = theme.BG) -> None:
        super().__init__(parent, bg=bg)
        self.canvas = tk.Canvas(
            self, bg=bg, highlightthickness=0, bd=0, yscrollincrement=18,
            takefocus=1,
        )
        self.scrollbar = ttk.Scrollbar(
            self,
            orient="vertical",
            command=self.canvas.yview,
            style="Workbench.Vertical.TScrollbar",
        )
        self.canvas.configure(yscrollcommand=self.scrollbar.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        self.scrollbar.pack(side="right", fill="y")
        self.inner = tk.Frame(self.canvas, bg=bg)
        # Hidden pages have no viewport until first shown. Keep their width
        # fixed so wrapping a label cannot resize the parent and wrap it again.
        self._window = self.canvas.create_window(
            (0, 0), window=self.inner, anchor="nw", width=900
        )
        self.inner.bind("<Configure>", self._on_inner_configure)
        self.canvas.bind("<Configure>", self._on_canvas_configure)
        self._layout_after_id = None
        self.canvas.bind("<Enter>", self._bind_wheel)
        self.canvas.bind("<Leave>", self._unbind_wheel)
        self.canvas.bind("<Button-4>", lambda _e: self.canvas.yview_scroll(-3, "units"))
        self.canvas.bind("<Button-5>", lambda _e: self.canvas.yview_scroll(3, "units"))
        self.canvas.bind("<Prior>", lambda _e: self._key_scroll(-1, "pages"))
        self.canvas.bind("<Next>", lambda _e: self._key_scroll(1, "pages"))
        self.canvas.bind("<Up>", lambda _e: self._key_scroll(-2, "units"))
        self.canvas.bind("<Down>", lambda _e: self._key_scroll(2, "units"))
        self.canvas.bind("<Home>", lambda _e: self._key_scroll_home())
        self.canvas.bind("<End>", lambda _e: self._key_scroll_end())

    def destroy(self) -> None:
        self._unbind_wheel()
        cancel_animations(self)
        if self._layout_after_id is not None:
            try:
                self.after_cancel(self._layout_after_id)
            except tk.TclError:
                pass
            self._layout_after_id = None
        super().destroy()

    def _on_inner_configure(self, _event=None) -> None:
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))
        if self._layout_after_id is None:
            self._layout_after_id = self.after(40, self._sync_width)

    def _on_canvas_configure(self, event) -> None:
        self.canvas.itemconfigure(self._window, width=max(1, event.width))
        if self._layout_after_id is None:
            self._layout_after_id = self.after(40, self._sync_width)

    def _sync_width(self) -> None:
        self._layout_after_id = None
        try:
            viewport = self.canvas.winfo_width()
            if viewport <= 1:
                return
            # Keep page content pinned to the visible viewport.  A scrollable
            # page may grow vertically, but horizontal overflow is never a
            # usable layout in this workbench: controls on the right would be
            # clipped with no way to reach them.
            required = viewport
            self.canvas.itemconfigure(self._window, width=required)
            self.canvas.configure(
                scrollregion=(
                    0, 0, required,
                    max(self.inner.winfo_reqheight(), 1),
                )
            )
        except tk.TclError:
            pass

    def _bind_wheel(self, _event=None) -> None:
        try:
            self.canvas.bind_all("<MouseWheel>", self._on_wheel)
        except tk.TclError:
            pass

    def _unbind_wheel(self, _event=None) -> None:
        try:
            self.canvas.unbind_all("<MouseWheel>")
        except tk.TclError:
            pass

    def _on_wheel(self, event) -> None:
        try:
            self.canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")
        except tk.TclError:
            pass

    def scroll_to_top(self) -> None:
        try:
            self.canvas.yview_moveto(0.0)
        except tk.TclError:
            pass

    def _key_scroll(self, amount: int, unit: str):
        try:
            first, last = self.canvas.yview()
        except tk.TclError:
            return None
        if first <= 0.0 and last >= 1.0:
            return None
        try:
            self.canvas.yview_scroll(amount, unit)
        except tk.TclError:
            pass
        return "break"

    def _key_scroll_home(self):
        try:
            self.canvas.yview_moveto(0.0)
        except tk.TclError:
            pass
        return "break"

    def _key_scroll_end(self):
        try:
            self.canvas.yview_moveto(1.0)
        except tk.TclError:
            pass
        return "break"


class SkeletonOverlay(tk.Frame):
    """Brief loading veil used only during page transitions."""

    def __init__(self, parent, *, bg: str = theme.BG) -> None:
        super().__init__(parent, bg=bg)
        self.bg = bg
        self._after_id = None
        for column in range(3):
            self.columnconfigure(column, weight=1)
        for row in range(3):
            block = tk.Frame(
                self, bg=theme.PANEL, highlightbackground=theme.BORDER,
                highlightthickness=1)
            block.grid(
                row=row, column=0, columnspan=3, sticky="ew",
                padx=0, pady=(0 if row == 0 else 12, 0))
            tk.Frame(block, bg=theme.PANEL_2, height=16).pack(
                fill="x", padx=18, pady=(16, 8))
            tk.Frame(block, bg=theme.PANEL_3, height=9).pack(
                fill="x", padx=18, pady=(0, 16))
        self.after(80, self._pulse)

    def _pulse(self) -> None:
        try:
            current = self.cget("bg")
            self.configure(bg=theme.PANEL_2 if current == self.bg else self.bg)
            self._after_id = self.after(110, self._pulse)
        except tk.TclError:
            self._after_id = None

    def close(self) -> None:
        if self._after_id is not None:
            try:
                self.after_cancel(self._after_id)
            except tk.TclError:
                pass
            self._after_id = None
        try:
            self.destroy()
        except tk.TclError:
            pass


class Tooltip:
    """Lightweight hover hint shared by workbench controls."""

    def __init__(self, widget, text: str, *, delay: int = 420) -> None:
        self.widget = widget
        self.text = text
        self.delay = delay
        self._after_id = None
        self._window = None
        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")
        widget.bind("<Destroy>", self._on_destroy, add="+")

    def _schedule(self, _event=None) -> None:
        self._cancel()
        try:
            self._after_id = self.widget.after(self.delay, self._show)
        except tk.TclError:
            self._after_id = None

    def _cancel(self) -> None:
        if self._after_id is not None:
            try:
                self.widget.after_cancel(self._after_id)
            except tk.TclError:
                pass
            self._after_id = None

    def _show(self) -> None:
        self._after_id = None
        if self._window is not None:
            return
        try:
            x = self.widget.winfo_rootx() + 12
            y = self.widget.winfo_rooty() + self.widget.winfo_height() + 8
            tip = tk.Toplevel(self.widget)
            tip.wm_overrideredirect(True)
            tip.wm_geometry(f"+{x}+{y}")
            tip.configure(bg=theme.BORDER_LIGHT)
            frame = tk.Frame(tip, bg=theme.PANEL, padx=8, pady=4)
            frame.pack(padx=1, pady=1)
            tk.Label(
                frame, text=self.text, bg=theme.PANEL, fg=theme.FG_SOFT,
                font=theme.font(8), justify="left",
            ).pack()
            self._window = tip
        except tk.TclError:
            self._window = None

    def _hide(self, _event=None) -> None:
        self._cancel()
        if self._window is not None:
            try:
                self._window.destroy()
            except tk.TclError:
                pass
            self._window = None

    def _on_destroy(self, _event=None) -> None:
        self._hide()


class Toast(tk.Frame):
    """Non-modal status notification that never blocks the workbench."""

    def __init__(self, parent, *, duration: int = 2800) -> None:
        super().__init__(
            parent, bg=theme.BORDER_LIGHT, highlightthickness=1,
            highlightbackground=theme.BORDER_LIGHT, bd=0,
        )
        self.duration = duration
        self._after_id = None
        self._generation = 0
        self._visible = False
        self._motion_after_id = None
        self.surface = tk.Frame(self, bg=theme.PANEL, padx=14, pady=9)
        self.surface.pack(fill="both", expand=True, padx=1, pady=1)
        self.rail = tk.Frame(self.surface, bg=theme.ACCENT, width=3)
        self.rail.pack(side="left", fill="y", padx=(0, 10))
        self.message_var = tk.StringVar(value="")
        tk.Label(
            self.surface, textvariable=self.message_var, bg=theme.PANEL,
            fg=theme.FG, font=theme.font(9), anchor="w", justify="left",
            wraplength=360,
        ).pack(side="left", fill="x", expand=True)
        close = tk.Button(
            self.surface, text="×", command=self.hide, bg=theme.PANEL,
            fg=theme.MUTED, activebackground=theme.PANEL_2,
            activeforeground=theme.FG, relief="flat", bd=0,
            highlightthickness=0, cursor="hand2", font=theme.font(10),
            padx=6, pady=0, takefocus=False,
        )
        close.pack(side="right", padx=(8, 0))

    def show(self, text: str, *, error: bool = False,
             duration: int | None = None) -> None:
        if not text:
            self.hide()
            return
        self._cancel()
        self._generation += 1
        generation = self._generation
        self.message_var.set(text)
        self.rail.configure(bg=theme.RED if error else theme.GREEN)
        self.surface.configure(bg=theme.DANGER_BG if error else theme.SUCCESS_BG)
        try:
            self.place(relx=1.0, rely=1.0, x=-24, y=-46, anchor="se")
            self.lift()
            self._visible = True
            self._animate_in()
        except tk.TclError:
            return
        wait = self.duration if duration is None else max(500, duration)

        def dismiss() -> None:
            if generation != self._generation:
                return
            self._after_id = None
            self.hide()

        try:
            self._after_id = self.after(wait, dismiss)
        except tk.TclError:
            self._after_id = None

    def hide(self) -> None:
        self._cancel()
        self._cancel_motion()
        self._generation += 1
        self._visible = False
        try:
            self.place_forget()
        except tk.TclError:
            pass

    def _cancel(self) -> None:
        if self._after_id is not None:
            try:
                self.after_cancel(self._after_id)
            except tk.TclError:
                pass
            self._after_id = None

    def _cancel_motion(self) -> None:
        if self._motion_after_id is not None:
            try:
                self.after_cancel(self._motion_after_id)
            except tk.TclError:
                pass
            self._motion_after_id = None

    def _animate_in(self) -> None:
        self._cancel_motion()
        began = time.monotonic()

        def step() -> None:
            try:
                t = min(1.0, (time.monotonic() - began) /
                        (theme.MOTION_FAST / 1000))
                eased = 1 - (1 - t) ** 3
                self.place_configure(y=int(-46 + 12 * (1 - eased)))
                if t < 1.0:
                    self._motion_after_id = self.after(16, step)
                else:
                    self._motion_after_id = None
                    self.place_configure(y=-46)
            except tk.TclError:
                self._motion_after_id = None

        step()


class CommandPalette(tk.Toplevel):
    """Quick-jump palette with keyboard navigation and clean dismissal."""

    def __init__(
        self,
        parent,
        commands: list[dict],
        *,
        on_close: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self.withdraw()
        self.overrideredirect(True)
        self.configure(bg=theme.BORDER_LIGHT)
        self.commands = list(commands)
        self.filtered = list(self.commands)
        self.on_close = on_close
        self._closing = False
        self._parent = parent
        self._focus_before = None
        try:
            self._focus_before = parent.focus_get()
        except (AttributeError, tk.TclError):
            self._focus_before = None

        shell = tk.Frame(self, bg=theme.PANEL)
        shell.pack(fill="both", expand=True, padx=1, pady=1)
        tk.Frame(shell, bg=theme.HIGHLIGHT, height=2).pack(fill="x")
        body = tk.Frame(shell, bg=theme.PANEL, padx=16, pady=14)
        body.pack(fill="both", expand=True)

        head = tk.Frame(body, bg=theme.PANEL)
        head.pack(fill="x", pady=(0, 10))
        tk.Label(
            head, text="快速跳转", bg=theme.PANEL, fg=theme.FG,
            font=theme.font(11, "bold"),
        ).pack(side="left")
        tk.Label(
            head, text="Ctrl+K", bg=theme.ACCENT_DARK, fg=theme.ACCENT,
            font=theme.mono(8, "bold"), padx=8, pady=2,
        ).pack(side="right")

        self.query_var = tk.StringVar(value="")
        self.query_var.trace_add("write", self._on_query)
        self.query_entry = entry(body, self.query_var, width=46)
        self.query_entry.pack(fill="x")
        self.query_entry.bind("<Down>", self._move_down)
        self.query_entry.bind("<Up>", self._move_up)
        self.query_entry.bind("<Return>", self._activate_selected)
        self.query_entry.bind("<Escape>", lambda _e: self.close())

        tk.Frame(body, bg=theme.BORDER, height=1).pack(fill="x", pady=(12, 8))
        self.list_frame = tk.Frame(body, bg=theme.PANEL)
        self.list_frame.pack(fill="both", expand=True)
        self._rows: list[tk.Frame] = []
        self._selected_index = 0
        self._render()
        self.bind("<Escape>", lambda _e: self.close())
        self.protocol("WM_DELETE_WINDOW", self.close)

        try:
            parent.update_idletasks()
            width = 540
            height = 420
            x = max(20, parent.winfo_rootx() +
                    (parent.winfo_width() - width) // 2)
            y = max(20, parent.winfo_rooty() +
                    (parent.winfo_height() - height) // 3)
            self.geometry(f"{width}x{height}+{x}+{y}")
            self.deiconify()
            self.lift()
            self.query_entry.focus_set()
        except tk.TclError:
            self.destroy()

    def _on_query(self, *_args) -> None:
        query = self.query_var.get().strip().lower()
        if not query:
            self.filtered = list(self.commands)
        else:
            self.filtered = [
                item for item in self.commands
                if query in item["label"].lower()
                or query in item.get("keywords", "").lower()
                or query in item.get("hint", "").lower()
            ]
        self._selected_index = 0
        self._render()

    def _render(self) -> None:
        for child in self.list_frame.winfo_children():
            child.destroy()
        self._rows = []
        if not self.filtered:
            tk.Label(
                self.list_frame, text="没有匹配的命令", bg=theme.PANEL,
                fg=theme.MUTED, font=theme.font(9), pady=16,
            ).pack(fill="x")
            return
        for index, item in enumerate(self.filtered[:8]):
            selected = index == self._selected_index
            row = tk.Frame(
                self.list_frame, bg=theme.PANEL_2 if selected
                else theme.PANEL, padx=10, pady=8, cursor="hand2",
                highlightthickness=1,
                highlightbackground=theme.ACCENT if selected else theme.PANEL,
                highlightcolor=theme.FOCUS_RING,
            )
            row.pack(fill="x", pady=2)
            row.bind("<Button-1>", lambda _e, i=index: self._activate(i))
            row.bind("<Motion>", lambda _e, i=index: self._hover(i))
            tk.Label(
                row, text=item["label"], bg=row.cget("bg"), fg=theme.FG,
                font=theme.font(9, "bold"), anchor="w",
            ).pack(side="left")
            tk.Label(
                row, text=item.get("hint", ""), bg=row.cget("bg"),
                fg=theme.MUTED, font=theme.font(8), anchor="w",
            ).pack(side="right")
            for child in row.winfo_children():
                child.bind("<Button-1>", lambda _e, i=index: self._activate(i))
                child.bind("<Motion>", lambda _e, i=index: self._hover(i))
            self._rows.append(row)

    def _hover(self, index: int) -> None:
        if index == self._selected_index:
            return
        self._selected_index = index
        self._render()

    def _move_down(self, _event=None):
        if self.filtered:
            self._selected_index = (self._selected_index + 1) % min(
                8, len(self.filtered))
            self._render()
        return "break"

    def _move_up(self, _event=None):
        if self.filtered:
            self._selected_index = (self._selected_index - 1) % min(
                8, len(self.filtered))
            self._render()
        return "break"

    def _activate_selected(self, _event=None):
        if self.filtered:
            self._activate(self._selected_index)
        return "break"

    def _activate(self, index: int) -> None:
        if not (0 <= index < min(8, len(self.filtered))):
            return
        command = self.filtered[index].get("command")
        self.close()
        if command is not None:
            try:
                command()
            except tk.TclError:
                pass

    def close(self) -> None:
        if self._closing:
            return
        self._closing = True
        try:
            self.destroy()
        except tk.TclError:
            pass
        if self.on_close is not None:
            self.on_close()
        try:
            if self._focus_before is not None and self._focus_before.winfo_exists():
                self._focus_before.focus_set()
        except (AttributeError, tk.TclError):
            pass


class NavItem(tk.Frame):
    """Sidebar navigation entry with an active indicator."""

    def __init__(
        self,
        parent,
        *,
        icon: str,
        label: str,
        hint: str = "",
        command: Callable[[], None],
        bg: str = theme.SIDEBAR,
    ) -> None:
        super().__init__(parent, bg=bg, cursor="hand2")
        self.bg = bg
        self.command = command
        self.active = False
        self.indicator = tk.Frame(self, bg=bg, width=3)
        self.indicator.pack(side="left", fill="y")
        self.icon = Glyph(self, icon, bg=bg, fg=theme.MUTED, size=22)
        self.icon.pack(side="left", padx=(14, 13), pady=15)
        text_box = tk.Frame(self, bg=bg)
        text_box.pack(side="left", fill="x", expand=True)
        self.label = tk.Label(
            text_box, text=label, bg=bg, fg=theme.FG_SOFT,
            font=theme.font(10, "bold"), anchor="w",
        )
        self.label.pack(fill="x", pady=(7, 0) if hint else 0)
        if hint:
            self.hint = tk.Label(
                text_box, text=hint, bg=bg, fg=theme.SUBTLE,
                font=theme.font(8), anchor="w",
            )
            self.hint.pack(fill="x", pady=(0, 6))
        for widget in (self, self.icon, text_box, self.label, getattr(self, "hint", None)):
            if widget is not None:
                widget.bind("<Button-1>", self._click)
                widget.bind("<Enter>", self._enter)
                widget.bind("<Leave>", self._leave)
                widget.configure(takefocus=0)
        self.configure(takefocus=1)
        self.bind("<FocusIn>", self._focus_in)
        self.bind("<FocusOut>", self._focus_out)
        self.bind("<Return>", self._keyboard_click)
        self.bind("<space>", self._keyboard_click)
        self.bind("<Up>", self._focus_previous)
        self.bind("<Down>", self._focus_next)

    def _click(self, _event=None) -> None:
        self.command()

    def _keyboard_click(self, _event=None):
        self.command()
        return "break"

    def _focus_in(self, _event=None) -> None:
        if not self.active:
            self._paint(theme.PANEL_2, theme.FG)
        self.indicator.configure(bg=theme.FOCUS_RING)

    def _focus_out(self, _event=None) -> None:
        if self.active:
            self.indicator.configure(bg=theme.ACCENT)
        else:
            self._paint(self.bg, theme.FG_SOFT)
            self.indicator.configure(bg=self.bg)

    def _focus_sibling(self, delta: int) -> None:
        siblings = [child for child in self.master.winfo_children()
                    if isinstance(child, NavItem)]
        if self not in siblings:
            return
        index = (siblings.index(self) + delta) % len(siblings)
        siblings[index].focus_set()

    def _focus_previous(self, _event=None):
        self._focus_sibling(-1)
        return "break"

    def _focus_next(self, _event=None):
        self._focus_sibling(1)
        return "break"

    def _enter(self, _event=None) -> None:
        if not self.active:
            self._paint(theme.PANEL_2, theme.FG)

    def _leave(self, _event=None) -> None:
        if not self.active:
            self._paint(self.bg, theme.FG_SOFT)

    def _paint(self, bg: str, fg: str) -> None:
        for widget in (self, self.icon, self.label):
            widget.configure(bg=bg)
        for child in self.winfo_children():
            if isinstance(child, tk.Frame):
                child.configure(bg=bg)
                for grandchild in child.winfo_children():
                    if isinstance(grandchild, tk.Label):
                        grandchild.configure(bg=bg)
        if hasattr(self, "hint"):
            self.hint.configure(bg=bg)
        self.label.configure(fg=fg)
        self.icon.tint(fg if bg != theme.PANEL_2 else theme.ACCENT)

    def set_active(self, active: bool) -> None:
        self.active = active
        if active:
            self._paint(theme.NAV_ACTIVE, theme.ACCENT)
            self.indicator.configure(bg=theme.ACCENT)
            self.icon.tint(theme.ACCENT)
        else:
            self._paint(self.bg, theme.FG_SOFT)
            self.indicator.configure(bg=self.bg)
            self.icon.tint(theme.MUTED)


class Switch(tk.Frame):
    """An accessible switch that keeps a BooleanVar compatible with tests."""

    def __init__(
        self,
        parent,
        variable: tk.BooleanVar,
        *,
        command: Callable[[], None] | None = None,
        bg: str = theme.PANEL,
    ) -> None:
        super().__init__(parent, bg=bg)
        self.variable = variable
        self.command = command
        self.bg = bg
        self._state = "normal"
        self._knob = 1.0 if bool(variable.get()) else 0.0
        self._motion_after_id = None
        self.canvas = tk.Canvas(
            self, width=46, height=24, bg=bg, highlightthickness=0, bd=0,
            cursor="hand2", takefocus=1,
        )
        self.canvas.pack()
        self.canvas.bind("<Button-1>", self._toggle)
        self.canvas.bind("<Return>", self._toggle)
        self.canvas.bind("<space>", self._toggle)
        self.canvas.bind("<FocusIn>", lambda _e: self._draw())
        self.canvas.bind("<FocusOut>", lambda _e: self._draw())
        self.variable.trace_add("write", self._trace)
        self._draw()

    def _trace(self, *_args) -> None:
        target = 1.0 if bool(self.variable.get()) else 0.0
        if abs(self._knob - target) < 0.001:
            self._draw()
            return
        if self._motion_after_id is not None:
            try:
                self.after_cancel(self._motion_after_id)
            except tk.TclError:
                pass
        start = self._knob
        began = time.monotonic()

        def step() -> None:
            try:
                t = min(1.0, (time.monotonic() - began) /
                        (theme.MOTION_FAST / 1000))
                eased = 1 - (1 - t) ** 3
                self._knob = start + (target - start) * eased
                self._draw()
                if t < 1.0:
                    self._motion_after_id = self.after(16, step)
                else:
                    self._motion_after_id = None
                    self._knob = target
                    self._draw()
            except tk.TclError:
                self._motion_after_id = None

        step()

    def _toggle(self, _event=None):
        if self._state == "disabled":
            return "break"
        self.variable.set(not bool(self.variable.get()))
        if self.command:
            self.command()
        return "break"

    def _draw(self) -> None:
        self.canvas.delete("all")
        on = bool(self.variable.get())
        focused = self.focus_get() is self.canvas
        if self._state == "disabled":
            track = theme.PANEL_3
            knob = theme.MUTED
        elif on:
            track = theme.ACCENT
            knob = theme.ACCENT_TEXT
        else:
            track = theme.BORDER_LIGHT
            knob = theme.FG_SOFT
        self.canvas.create_oval(2, 4, 22, 22, fill=theme.SHADOW, outline="")
        self.canvas.create_oval(25, 4, 45, 22, fill=theme.SHADOW, outline="")
        self.canvas.create_rectangle(12, 4, 35, 22, fill=theme.SHADOW, outline="")
        self.canvas.create_oval(2, 3, 22, 21, fill=track, outline="")
        self.canvas.create_oval(25, 3, 45, 21, fill=track, outline="")
        self.canvas.create_rectangle(12, 3, 35, 21, fill=track, outline="")
        if focused:
            self.canvas.create_rectangle(
                1, 1, 45, 23, outline=theme.FOCUS_RING, width=1)
        x = 12 + 23 * self._knob
        self.canvas.create_oval(x - 8, 6, x + 6, 20, fill=theme.SHADOW, outline="")
        self.canvas.create_oval(x - 7, 5, x + 7, 19, fill=knob, outline="")

    def configure(self, **kwargs):
        if "state" in kwargs:
            self._state = kwargs.pop("state")
            self._draw()
        if kwargs:
            return super().configure(**kwargs)
        return None

    def cget(self, key):
        if key == "state":
            return self._state
        return super().cget(key)


def button(
    parent,
    text: str,
    command: Callable[[], None],
    *,
    kind: str = "secondary",
    padx: int = 14,
    pady: int = 6,
    font_size: int = 9,
) -> tk.Button:
    """Create a consistently styled action button."""
    palette = {
        "primary": (theme.ACCENT, theme.ACCENT_TEXT,
                    theme.ACCENT_HOVER, theme.ACCENT_TEXT),
        "auto": (theme.ORANGE, theme.ACCENT_TEXT, "#ffd09d", theme.ACCENT_TEXT),
        "secondary": (theme.PANEL_3, theme.FG, theme.BORDER_LIGHT, theme.FG),
        "ghost": (theme.PANEL_2, theme.FG_SOFT, theme.PANEL_3, theme.FG),
        "danger": (theme.DANGER_BG, theme.RED, "#612e34", theme.FG),
        "cyan": (theme.INFO_BG, theme.CYAN, "#214955", theme.FG),
        "purple": ("#2b2c44", theme.PURPLE, "#41405e", theme.FG),
    }
    bg, fg, active_bg, active_fg = palette.get(kind, palette["secondary"])
    widget = tk.Button(
        parent,
        text=text,
        command=command,
        bg=bg,
        fg=fg,
        activebackground=active_bg,
        activeforeground=active_fg,
        relief="flat",
        bd=0,
        highlightthickness=1,
        highlightbackground=theme.BORDER,
        highlightcolor=theme.ACCENT,
        font=theme.font(font_size, "bold" if kind in ("primary", "auto") else "normal"),
        padx=padx,
        pady=pady,
        cursor="hand2",
        takefocus=1,
    )
    normal_bg = bg

    def on_enter(_event=None) -> None:
        nonlocal normal_bg
        try:
            normal_bg = widget.cget("bg")
            widget.configure(bg=widget.cget("activebackground"))
        except tk.TclError:
            pass

    def on_leave(_event=None) -> None:
        try:
            if widget.cget("bg") == widget.cget("activebackground"):
                widget.configure(bg=normal_bg)
        except tk.TclError:
            pass

    widget.bind("<Enter>", on_enter, add="+")
    widget.bind("<Leave>", on_leave, add="+")
    widget.bind("<FocusIn>", lambda _e: widget.configure(
        highlightbackground=theme.FOCUS_RING,
        highlightcolor=theme.FOCUS_RING), add="+")
    widget.bind("<FocusOut>", lambda _e: widget.configure(
        highlightbackground=theme.BORDER,
        highlightcolor=theme.ACCENT), add="+")
    return widget


def label(
    parent,
    text: str = "",
    *,
    size: int = 9,
    weight: str = "normal",
    fg: str = theme.FG,
    bg: str = theme.BG,
    anchor: str = "w",
    wraplength: int = 0,
    **kwargs,
) -> tk.Label:
    return tk.Label(
        parent,
        text=text,
        bg=bg,
        fg=fg,
        font=theme.font(size, weight),
        anchor=anchor,
        justify="left",
        wraplength=wraplength,
        **kwargs,
    )


def entry(parent, textvariable, *, width: int = 18) -> tk.Entry:
    widget = tk.Entry(
        parent,
        textvariable=textvariable,
        width=width,
        bg=theme.FIELD,
        fg=theme.FG,
        insertbackground=theme.FG,
        relief="flat",
        bd=1,
        highlightthickness=1,
        highlightbackground=theme.BORDER,
        highlightcolor=theme.ACCENT,
        font=theme.font(9),
    )
    widget.bind("<FocusIn>", lambda _e: widget.configure(
        highlightbackground=theme.ACCENT, highlightcolor=theme.ACCENT), add="+")
    widget.bind("<FocusOut>", lambda _e: widget.configure(
        highlightbackground=theme.BORDER, highlightcolor=theme.BORDER), add="+")
    return widget
