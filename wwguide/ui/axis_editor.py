"""An isolated Tk draft editor. Only Save commits a draft to the workbench."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import tkinter as tk
from tkinter import messagebox, ttk

from wwguide.custom_axis import (
    ACTION_NAMES, DEFAULT_DURATION, DEFAULT_KEY, AxisError, CustomAxis,
    add_axis_step, move_axis_step, new_axis, remove_axis_step,
    update_axis_settings, update_axis_step, validate_playable_axis,
)
from wwguide.roster.loader import KEYS, UNTIL
from wwguide.ui import theme
from wwguide.ui.art import Glyph
from wwguide.ui.widgets import Card, Pill, button, label


_TIMING = ("hit_start", "hit_end", "cancel_start", "lock_end", "recovery_end")
_OP_BY_LABEL = {label: op for op, label in ACTION_NAMES.items()}
_HISTORY_LIMIT = 50


@dataclass(frozen=True)
class _EditState:
    # The editor replaces rather than mutates an axis; snapshots only retain a
    # reference. Redo can also restore raw, possibly invalid, in-progress text.
    axis: CustomAxis
    selected: int
    raw_settings: tuple[str, ...] | None = None
    raw_fields: tuple[tuple[str, str], ...] = ()

    @property
    def has_raw_edits(self) -> bool:
        return self.raw_settings is not None or bool(self.raw_fields)


def _push(stack: list[_EditState], snapshot: _EditState) -> None:
    stack.append(snapshot)
    del stack[:-_HISTORY_LIMIT]


def _compact_styles(parent) -> None:
    style = ttk.Style(parent)
    style.configure("Axis.Workbench.TCombobox", padding=(5, 3))
    style.configure(
        "Axis.Horizontal.TScrollbar", background=theme.BORDER_LIGHT, troughcolor=theme.BG,
        bordercolor=theme.BG, arrowcolor=theme.MUTED, darkcolor=theme.BORDER_LIGHT,
        lightcolor=theme.BORDER_LIGHT, relief="flat", borderwidth=1,
    )
    style.map("Axis.Horizontal.TScrollbar", background=[("pressed", theme.ACCENT), ("active", theme.MUTED)])


def _field(parent, name, variable, *, width):
    return tk.Entry(
        parent, name=name, textvariable=variable, width=width, font=theme.font(9),
        bg=theme.FIELD, fg=theme.FG, insertbackground=theme.FG, relief="flat", bd=2,
        highlightthickness=1, highlightbackground=theme.BORDER, highlightcolor=theme.CYAN,
    )


def _axis_list(parent, *, name, height, width=20):
    parent.columnconfigure(0, weight=1)
    parent.rowconfigure(0, weight=1)
    rows = tk.Listbox(
        parent, name=name, height=height, width=width, font=theme.font(9),
        bg=theme.FIELD, fg=theme.FG_SOFT, selectbackground=theme.ACCENT_DARK,
        selectforeground=theme.ACCENT, exportselection=False, activestyle="dotbox",
        relief="flat", bd=0, highlightthickness=1,
        highlightbackground=theme.BORDER, highlightcolor=theme.CYAN,
    )
    vertical = ttk.Scrollbar(parent, orient="vertical", command=rows.yview,
                             style="Workbench.Vertical.TScrollbar")
    horizontal = ttk.Scrollbar(parent, orient="horizontal", command=rows.xview,
                               style="Axis.Horizontal.TScrollbar")
    rows.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
    rows.grid(row=0, column=0, sticky="nsew")
    vertical.grid(row=0, column=1, sticky="ns")
    horizontal.grid(row=1, column=0, sticky="ew")
    return rows


def choose_axis_member(root, axes, roster, *, current=None, draft_paths=None) -> int | None:
    switching = current is not None
    dialog = tk.Toplevel(root, name="axis_member_dialog" if switching else "axis_import_dialog")
    dialog.title("切换合集成员" if switching else "选择要导入的轴")
    dialog.transient(root)
    dialog.minsize(560, 350)
    dialog.geometry("660x410")
    _compact_styles(dialog)
    surface = tk.Frame(dialog, bg=theme.BG, padx=14, pady=12)
    surface.pack(fill="both", expand=True)
    head = tk.Frame(surface, bg=theme.BG)
    head.pack(fill="x", pady=(0, 10))
    Glyph(head, "axis", fg=theme.ACCENT, bg=theme.BG, size=22).pack(side="left", padx=(0, 7))
    label(head, "合集成员", size=13, weight="bold").pack(side="left")
    summary = f"当前 {current + 1} / {len(axes)}" if switching else f"文件包含 {len(axes)} 条轴"
    Pill(head, summary, fg=theme.CYAN, bg=theme.INFO_BG).pack(side="right")

    workspace = tk.Frame(surface, bg=theme.BG)
    workspace.pack(fill="both", expand=True)
    workspace.columnconfigure(0, weight=1)
    workspace.columnconfigure(1, minsize=213)
    workspace.rowconfigure(0, weight=1)
    collection = Card(workspace, padding=9)
    collection.grid(row=0, column=0, sticky="nsew", padx=(0, 9))
    members = _axis_list(collection.body, name="members", height=9)
    for index, axis in enumerate(axes, 1):
        team = " / ".join(roster.display_name(cid) for cid in axis.team)
        edited = " · 已编辑" if draft_paths and id(axis) in draft_paths else ""
        members.insert("end", f" {index:02d}  {axis.name} · {team} · {len(axis.steps)} 步{edited}")

    preview = Card(workspace, padding=9)
    preview.grid(row=0, column=1, sticky="nsew")
    label(preview.body, "所选轴", size=10, weight="bold", bg=theme.PANEL).pack(anchor="w")
    detail_frame = tk.Frame(preview.body, bg=theme.PANEL)
    detail_frame.pack(fill="both", expand=True, pady=(6, 0))
    details = tk.Text(
        detail_frame, width=20, height=6, state="disabled", wrap="word", takefocus=1,
        relief="flat", bd=0, bg=theme.FIELD, fg=theme.FG_SOFT, font=theme.font(9),
        padx=8, pady=7, highlightthickness=1, highlightbackground=theme.BORDER,
        highlightcolor=theme.CYAN, spacing3=5,
    )
    details.tag_configure("name", font=theme.font(10, "bold"), foreground=theme.ACCENT)
    detail_scroll = ttk.Scrollbar(detail_frame, orient="vertical", command=details.yview,
                                  style="Workbench.Vertical.TScrollbar")
    detail_scroll.pack(side="right", fill="y")
    details.pack(side="left", fill="both", expand=True)
    details.configure(yscrollcommand=detail_scroll.set)

    actions = tk.Frame(surface, bg=theme.BG)
    actions.pack(fill="x", pady=(9, 0))
    number = tk.StringVar(dialog)
    number_field = None
    if not switching:
        label(actions, "编号", size=8, fg=theme.MUTED).pack(side="left", padx=(0, 6))
        number_field = _field(actions, "axis_number", number, width=6)
        number_field.pack(side="left", ipady=2)

    def render(index) -> None:
        details.configure(state="normal")
        details.delete("1.0", "end")
        if index is None:
            details.insert("end", "请选择一条轴。")
        else:
            axis = axes[index]
            team = " / ".join(roster.display_name(cid) for cid in axis.team)
            details.insert("end", axis.name + "\n", "name")
            details.insert("end", f"{len(axis.steps)} 步 · 首轮预计 {axis.total_duration:.1f}s\n{team}")
        details.configure(state="disabled")
        details.yview_moveto(0)

    def chosen_number() -> int | None:
        try:
            index = int(number.get().strip()) - 1
        except ValueError:
            return None
        return index if 0 <= index < len(axes) else None

    def update_number(*_args) -> None:
        index = chosen_number()
        members.selection_clear(0, "end")
        if index is not None:
            members.selection_set(index)
            members.activate(index)
            members.see(index)
        render(index)

    def select(_event) -> None:
        row = members.curselection()
        if switching:
            render(row[0] if row else None)
        else:
            number.set(str(row[0] + 1) if row else "")

    result = None

    def accept() -> None:
        nonlocal result
        row = members.curselection()
        if not row:
            if not switching:
                messagebox.showwarning("编号无效", "请选择列表中的轴，或输入有效的编号。", parent=dialog)
            return
        result = row[0]
        dialog.destroy()

    def accept_row(event):
        index = members.nearest(event.y)
        bounds = members.bbox(index)
        if bounds and bounds[1] <= event.y < bounds[1] + bounds[3]:
            members.selection_clear(0, "end")
            members.selection_set(index)
            select(event)
            accept()
        return "break"

    button(actions, "切换到所选" if switching else "导入所选", accept, kind="primary",
           padx=12, pady=5).pack(side="right")
    cancel = button(actions, "取消", dialog.destroy, kind="ghost", padx=10, pady=5)
    cancel.pack(side="right", padx=(0, 7))
    cancel.bind("<Return>", lambda _e: (dialog.destroy(), "break")[1])
    dialog.bind("<Return>", lambda _e: (accept(), "break")[1])
    dialog.bind("<Escape>", lambda _e: (dialog.destroy(), "break")[1])
    members.bind("<<ListboxSelect>>", select)
    members.bind("<Double-Button-1>", accept_row)
    if switching:
        members.selection_set(current)
        members.activate(current)
        members.see(current)
        render(current)
    else:
        number.trace_add("write", update_number)
        number.set("1" if len(axes) > 12 else "")
    dialog.grab_set()
    focus_target = number_field if not switching and len(axes) <= 12 else members
    focus_target.focus_set()
    dialog.wait_window()
    return result


def open_axis_editor(workbench, *, initial_draft=None) -> None:
    roster, root = workbench.roster, workbench.root
    existing = getattr(workbench, "axis", None)
    if initial_draft is not None:
        draft = deepcopy(initial_draft)
    elif existing is None:
        try:
            team = workbench.selected_team()
        except ValueError as exc:
            messagebox.showwarning("请检查手选阵容", str(exc), parent=root)
            return
        if not team:
            messagebox.showwarning("没有可编辑的阵容", "请先在「阵容」页手动指定至少一个角色。", parent=root)
            return
        try:
            draft = new_axis("我的轴", team, roster=roster, slots=workbench._selected_team_slots())
        except AxisError as exc:
            messagebox.showerror("无法新建轴", str(exc), parent=root)
            return
    else:
        draft = deepcopy(existing)

    saved = draft.to_dict()
    undo_stack: list[_EditState] = []
    redo_stack: list[_EditState] = []
    history_buttons: dict[str, tk.Button] = {}
    changed = False
    active = 0
    filled: dict[str, str] = {}
    filled_settings: tuple[str, ...] = ()
    refreshing = False
    editor = tk.Toplevel(root, name="axis_editor")
    editor.title("编辑自定义轴")
    editor.transient(root)
    editor.minsize(760, 545)
    editor.geometry("900x610")
    _compact_styles(editor)
    surface = tk.Frame(editor, bg=theme.BG, padx=14, pady=12)
    surface.pack(fill="both", expand=True)
    label(surface, "步骤编辑器", size=15, weight="bold").pack(anchor="w")
    label(surface, "切换步骤时保留编辑。更换动作会填入默认按键。",
          size=9, fg=theme.MUTED).pack(anchor="w", pady=(2, 9))
    settings = Card(surface, padding=9)
    settings.pack(fill="x", pady=(0, 9))
    settings_vars = [tk.StringVar(editor) for _ in range(3)]
    settings_caption = (("轴名称", "axis_name", 22), ("循环首步（留空不循环）", "loop_from", 15),
                        ("总轮数（留空无限）", "loop_count", 15))
    for column, ((caption, name, width), var) in enumerate(zip(settings_caption, settings_vars)):
        label(settings.body, caption, bg=theme.PANEL, fg=theme.MUTED, size=8).grid(
            row=0, column=column, sticky="w", padx=5)
        _field(settings.body, name, var, width=width).grid(
            row=1, column=column, sticky="ew", padx=5, pady=(2, 0), ipady=2)
    settings.body.columnconfigure(0, weight=1)

    footer = tk.Frame(surface, bg=theme.BG)
    footer.pack(side="bottom", fill="x", pady=(9, 0))
    workspace = tk.Frame(surface, bg=theme.BG)
    workspace.pack(fill="both", expand=True)
    workspace.columnconfigure(0, minsize=244)
    workspace.columnconfigure(1, weight=1)
    workspace.rowconfigure(0, weight=1)
    list_panel = Card(workspace, padding=9)
    list_panel.grid(row=0, column=0, sticky="nsew", padx=(0, 9))
    list_head = tk.Frame(list_panel.body, bg=theme.PANEL)
    list_head.pack(fill="x", pady=(0, 7))
    Glyph(list_head, "axis", size=17, bg=theme.PANEL, fg=theme.CYAN).pack(side="left")
    label(list_head, "步骤顺序", size=11, bg=theme.PANEL, weight="bold").pack(side="left", padx=6)
    count = Pill(list_head, fg=theme.CYAN, bg=theme.INFO_BG, padx=6, pady=2)
    count.pack(side="right")
    step_ops = tk.Frame(list_panel.body, bg=theme.PANEL)
    step_ops.pack(side="bottom", fill="x", pady=(7, 0))
    step_ops.columnconfigure((0, 1), weight=1, uniform="steps")
    list_body = tk.Frame(list_panel.body, bg=theme.PANEL)
    list_body.pack(fill="both", expand=True)
    steps = _axis_list(list_body, name="steps", height=8)

    form = Card(workspace, padding=10)
    form.grid(row=0, column=1, sticky="nsew")
    form_head = tk.Frame(form.body, bg=theme.PANEL)
    form_head.pack(fill="x", pady=(0, 6))
    label(form_head, "当前步骤", size=11, bg=theme.PANEL, weight="bold").pack(side="left")
    selection = Pill(form_head, fg=theme.ACCENT, bg=theme.ACCENT_DARK, padx=6, pady=2)
    selection.pack(side="right")
    fields: dict[str, tk.StringVar] = {}
    entries: dict[str, tk.Widget] = {}
    by_name = {f"{roster.display_name(cid)} · {cid}": cid for cid in draft.team}
    display = {cid: label for label, cid in by_name.items()}

    def add_fields(specs, columns) -> None:
        group = tk.Frame(form.body, bg=theme.PANEL)
        group.pack(fill="x")
        for column in range(columns):
            group.columnconfigure(column, weight=1, uniform="fields")
        for i, (name, caption, choices) in enumerate(specs):
            row, column = divmod(i, columns)
            cell = tk.Frame(group, bg=theme.PANEL)
            cell.grid(row=row, column=column, sticky="ew", padx=3, pady=(0, 5))
            label(cell, caption, bg=theme.PANEL, fg=theme.MUTED, size=8).pack(anchor="w")
            var = fields[name] = tk.StringVar(editor)
            if choices:
                field = ttk.Combobox(cell, name=name, values=choices, state="readonly",
                                     textvariable=var, width=8, style="Axis.Workbench.TCombobox")
            else:
                field = _field(cell, name, var, width=8)
            entries[name] = field
            field.pack(fill="x", pady=(2, 0), ipady=0 if choices else 2)

    add_fields((
        ("char_id", "角色", tuple(by_name)), ("op", "动作", tuple(_OP_BY_LABEL)),
        ("key", "按键", KEYS), ("condition", "条件", ("", *sorted(UNTIL))),
        ("duration", "时长（秒）", ()), ("delay", "延迟（秒）", ()),
        ("repeat", "重复", ()), ("confidence", "可信度", ("high", "medium", "low")),
    ), 4)
    tk.Frame(form.body, bg=theme.BORDER, height=1).pack(fill="x", pady=(6, 7))
    label(form.body, "动作时间窗（秒）", size=9, bg=theme.PANEL, weight="bold").pack(
        anchor="w", pady=(0, 4))
    add_fields((
        ("hit_start", "命中开始", ()), ("hit_end", "命中结束", ()),
        ("cancel_start", "可取消", ()), ("lock_end", "锁定结束", ()),
        ("recovery_end", "后摇结束", ()),
    ), 5)
    add_fields((("label", "显示名", ()), ("note", "备注", ())), 2)

    status = tk.StringVar(editor)
    status_strip = tk.Frame(footer, bg=theme.BG_DEEP, padx=8, pady=5)
    status_strip.pack(fill="x", pady=(0, 7))
    status_text = label(status_strip, textvariable=status, size=9, fg=theme.GREEN, bg=theme.BG_DEEP)
    status_text.pack(side="left")
    label(status_strip, "Ctrl+S 保存    Ctrl+Z / Ctrl+Y 撤销 / 重做", size=8,
          fg=theme.MUTED, bg=theme.BG_DEEP).pack(side="right")
    actions = tk.Frame(footer, bg=theme.BG)
    actions.pack(fill="x")

    def has_pending_fields() -> bool:
        return (tuple(v.get() for v in settings_vars) != filled_settings
                or any(v.get() != filled.get(name) for name, v in fields.items()))

    def currently_dirty() -> bool:
        return changed or has_pending_fields()

    def on_form_change(*_args) -> None:
        if refreshing:
            return
        # Typing a new change after Undo starts a new branch.
        if has_pending_fields():
            redo_stack.clear()
        display_status()

    def display_status() -> None:
        if not refreshing:
            dirty = currently_dirty()
            title = "编辑自定义轴" + (" *" if dirty else "")
            editor.title(title)
            status.set("有未保存的更改" if dirty else "就绪")
            status_text.configure(fg=theme.ACCENT if dirty else theme.GREEN)
            pending = has_pending_fields()
            if history_buttons:
                history_buttons["撤销"].configure(
                    state="normal" if pending or undo_stack else "disabled")
                history_buttons["重做"].configure(
                    state="normal" if redo_stack and not pending else "disabled")

    def loop_settings() -> tuple[str, str, str]:
        return (draft.name, "" if draft.loop_from is None else str(draft.loop_from + 1),
                "" if draft.loop_count is None else str(draft.loop_count))

    def fmt(value: float) -> str:
        return str(value)

    def refresh(target: int) -> None:
        nonlocal active, filled, filled_settings, refreshing, changed, by_name, display
        refreshing = True
        try:
            changed = draft.to_dict() != saved
            by_name = {f"{roster.display_name(cid)} · {cid}": cid for cid in draft.team}
            display = {cid: name for name, cid in by_name.items()}
            entries["char_id"].configure(values=tuple(by_name))
            active = min(max(0, target), len(draft.steps) - 1)
            count.configure(text=f"{len(draft.steps)} 步")
            selection.configure(text=f"第 {active + 1:02d} 步")
            steps.delete(0, "end")
            for i, step in enumerate(draft.steps):
                loop = " · 循环首步" if i == draft.loop_from else ""
                steps.insert("end", f" {i + 1:02d}  {roster.display_name(step.char_id)}  "
                             f"{step.label or ACTION_NAMES[step.op]}  ·  {step.key}  ·  "
                             f"{step.duration:g}s ×{step.repeat}{loop}")
            steps.selection_set(active)
            steps.activate(active)
            steps.see(active)
            step = draft.steps[active]
            timeline = step.timeline
            filled = {
                "char_id": display[step.char_id], "op": ACTION_NAMES[step.op],
                "key": "lmb_hold" if step.hold and step.key == "lmb" else step.key,
                "condition": step.condition or "", "duration": fmt(step.duration),
                "delay": fmt(step.delay), "repeat": str(step.repeat), "confidence": step.confidence,
                "label": step.label, "note": step.note,
            }
            filled.update({key: "" if timeline is None or getattr(timeline, key) is None
                           else fmt(getattr(timeline, key)) for key in _TIMING})
            for key, value in filled.items():
                fields[key].set(value)
            previous_op.set(step.op)
            filled_settings = loop_settings()
            for var, value in zip(settings_vars, filled_settings):
                var.set(value)
        finally:
            refreshing = False
        display_status()

    def record(before: CustomAxis, after: CustomAxis, selected: int) -> None:
        if before is not after and before.to_dict() != after.to_dict():
            _push(undo_stack, _EditState(before, selected))
            redo_stack.clear()

    def restore(state: _EditState) -> None:
        nonlocal draft, refreshing
        draft = state.axis
        refresh(state.selected)
        if state.has_raw_edits:
            refreshing = True
            try:
                if state.raw_settings is not None:
                    for var, value in zip(settings_vars, state.raw_settings):
                        var.set(value)
                for field, value in state.raw_fields:
                    fields[field].set(value)
                previous_op.set(_OP_BY_LABEL[fields["op"].get()])
            finally:
                refreshing = False
            display_status()

    def undo() -> None:
        if has_pending_fields():
            # Withdraw this form edit without validation, so even a partly
            # typed number can be undone safely. Redo restores the exact text.
            current = tuple(v.get() for v in settings_vars)
            _push(redo_stack, _EditState(
                draft, active, current if current != filled_settings else None,
                tuple((field, var.get()) for field, var in fields.items()
                      if var.get() != filled[field]),
            ))
            refresh(active)
        elif undo_stack:
            _push(redo_stack, _EditState(draft, active))
            restore(undo_stack.pop())

    def redo() -> None:
        if not redo_stack or has_pending_fields():
            return
        state = redo_stack.pop()
        if not state.has_raw_edits:
            _push(undo_stack, _EditState(draft, active))
        restore(state)

    def apply_form(*, for_remap: bool = False) -> CustomAxis:
        if not has_pending_fields():
            return draft
        values = {name: var.get() for name, var in fields.items() if var.get() != filled[name]}
        name, loop, count = (var.get().strip() for var in settings_vars)
        if not name:
            raise AxisError("轴名称不能为空。")
        try:
            loop_index = int(loop) - 1 if loop else None
        except ValueError as exc:
            raise AxisError("循环首步请输入列表中的步编号（从 1 开始）。") from exc
        if loop_index is not None and not 0 <= loop_index < len(draft.steps):
            raise AxisError(f"循环首步需要在 1–{len(draft.steps)} 之间。")
        validation_roster = None if for_remap else roster
        updated = update_axis_settings(
            draft, name=name, loop_from=loop_index,
            loop_count=(count or None) if loop_index is not None else None, roster=validation_roster,
        )
        if not values:
            return updated
        if "char_id" in values:
            values["char_id"] = by_name[values["char_id"]]
        if "op" in values:
            values["op"] = _OP_BY_LABEL[values["op"]]
        if "key" in values:
            values["hold"] = values["key"] == "lmb_hold"
        try:
            for key in ("duration", "delay", "repeat"):
                if key in values:
                    values[key] = (int if key == "repeat" else float)(values[key])
            timeline = {key: (float(values[key]) if values[key].strip() else None)
                        for key in _TIMING if key in values}
        except ValueError as exc:
            raise AxisError("时长、延迟和时间窗需为数字；重复次数需为整数。") from exc
        for key in timeline:
            del values[key]
        if timeline:
            values["timeline"] = timeline
        return update_axis_step(updated, active, values, roster=validation_roster)

    def select_step(_event) -> None:
        nonlocal draft
        selection = steps.curselection()
        if not selection or int(selection[0]) == active:
            return
        try:
            candidate = apply_form()
        except (AxisError, KeyError) as exc:
            steps.selection_clear(0, "end")
            steps.selection_set(active)
            steps.see(active)
            messagebox.showwarning("请先完成当前步骤", str(exc), parent=editor)
            return
        record(draft, candidate, active)
        draft = candidate
        refresh(int(selection[0]))

    previous_op = tk.StringVar(editor)

    def choose_action(_event) -> None:
        action = _OP_BY_LABEL[fields["op"].get()]
        original = _OP_BY_LABEL[filled["op"]]
        previous = previous_op.get()
        if action == previous:
            return
        previous_op.set(action)
        fields["key"].set(filled["key"] if action == original else DEFAULT_KEY[action])
        # Preserve custom timing and labels; only replace untouched defaults.
        if fields["duration"].get() == fmt(DEFAULT_DURATION[previous]):
            fields["duration"].set(fmt(DEFAULT_DURATION[action]))
        if fields["label"].get() in ("", ACTION_NAMES[previous]):
            fields["label"].set(ACTION_NAMES[action])

    def edit_steps(command) -> None:
        nonlocal draft
        try:
            candidate = apply_form()
            next_axis, target = command(candidate, active)
        except (AxisError, KeyError) as exc:
            messagebox.showwarning("步骤未修改", str(exc), parent=editor)
            return
        record(draft, candidate, active)
        record(candidate, next_axis, active)
        draft = next_axis
        refresh(target)

    def save() -> bool:
        nonlocal draft, saved
        try:
            candidate = apply_form()
            workbench._save_edited_axis(candidate)
        except (AxisError, OSError, KeyError) as exc:
            messagebox.showerror("未能保存草稿", str(exc), parent=editor)
            return False
        committed = deepcopy(workbench.axis)
        record(draft, committed, active)
        draft = committed
        saved = draft.to_dict()
        refresh(active)
        status.set(f"已保存整条轴 · {len(draft.steps)} 步")
        return True

    def preview() -> None:
        try:
            candidate = apply_form()
        except (AxisError, KeyError) as exc:
            messagebox.showwarning("无法预览", str(exc), parent=editor)
            return
        _show_preview(editor, candidate, roster)

    def close() -> None:
        if currently_dirty():
            decision = messagebox.askyesnocancel(
                "草稿尚未保存", "保存整条轴后关闭？\n点“否”放弃未保存的更改。",
                parent=editor,
            )
            if decision is None or (decision and not save()):
                return
        editor.destroy()

    def remap_team() -> None:
        try:
            candidate = apply_form(for_remap=True)
        except (AxisError, KeyError) as exc:
            messagebox.showwarning("请先完成当前步骤", str(exc), parent=editor)
            return

        def apply_remap(updated: CustomAxis) -> None:
            nonlocal draft
            record(draft, candidate, active)
            record(candidate, updated, active)
            draft = updated
            refresh(active)
            status.set("阵容已校正；保存整条轴后生效。")

        _show_remap(editor, candidate, roster, apply_remap)

    step_buttons = (
        ("新增步骤", lambda: edit_steps(
            lambda a, _i: (add_axis_step(a, roster=roster), len(a.steps))), "secondary"),
        ("删除步骤", lambda: edit_steps(
            lambda a, i: (remove_axis_step(a, i, roster=roster), i)), "danger"),
        ("上移", lambda: edit_steps(
            lambda a, i: (move_axis_step(a, i, -1, roster=roster), i - 1)), "secondary"),
        ("下移", lambda: edit_steps(
            lambda a, i: (move_axis_step(a, i, 1, roster=roster), i + 1)), "secondary"),
    )
    for index, (caption, command, kind) in enumerate(step_buttons):
        row, column = divmod(index, 2)
        button(step_ops, caption, command, kind=kind, padx=7, pady=3).grid(
            row=row, column=column, sticky="ew", padx=2, pady=2)
    button(settings.body, "校正阵容", remap_team, kind="ghost", padx=8, pady=3).grid(
        row=0, column=3, rowspan=2, sticky="se", padx=(10, 3))
    for caption, command in (("撤销", undo), ("重做", redo)):
        widget = button(actions, caption, command, kind="ghost", padx=9, pady=4)
        history_buttons[caption] = widget
        widget.pack(side="left", padx=(0, 5))
    button(actions, "离线预览", preview, kind="cyan", padx=9, pady=4).pack(side="left", padx=(4, 6))
    label(actions, "离线预览不会启动游戏", size=8, fg=theme.CYAN).pack(side="left")
    button(actions, "保存整条轴", save, kind="primary", padx=10, pady=4).pack(side="right")
    button(actions, "关闭", close, kind="ghost", padx=9, pady=4).pack(side="right", padx=(0, 6))
    steps.bind("<<ListboxSelect>>", select_step)
    entries["op"].bind("<<ComboboxSelected>>", choose_action)
    editor.protocol("WM_DELETE_WINDOW", close)
    editor.bind("<Escape>", lambda _event: (close(), "break")[1])
    editor.bind("<Control-s>", lambda _event: (save(), "break")[1])
    editor.bind("<Control-z>", lambda _event: (undo(), "break")[1])
    editor.bind("<Control-y>", lambda _event: (redo(), "break")[1])
    editor.bind("<Control-Shift-Z>", lambda _event: (redo(), "break")[1])
    for var in (*settings_vars, *fields.values()):
        var.trace_add("write", on_form_change)
    refresh(0)
    # Windows display scaling changes the height Tk needs for the last row.
    editor.update_idletasks()
    editor.minsize(760, max(545, editor.winfo_reqheight()))
    editor.grab_set()
    steps.focus_set()


def _show_preview(editor: tk.Toplevel, axis: CustomAxis, roster) -> None:
    """Show configured (not measured) timings and readiness without input."""
    pop = tk.Toplevel(editor, name="axis_preview")
    pop.title("战斗轴离线预览")
    pop.transient(editor)
    pop.geometry("700x470")
    pop.minsize(560, 375)
    panel = tk.Frame(pop, bg=theme.BG, padx=14, pady=12)
    panel.pack(fill="both", expand=True)
    header = tk.Frame(panel, bg=theme.BG)
    header.pack(fill="x", pady=(0, 7))
    Glyph(header, "clock", bg=theme.BG, fg=theme.CYAN, size=21).pack(side="left", padx=(0, 7))
    label(header, "战斗轴离线预览", size=13, weight="bold").pack(side="left")
    Pill(header, "不会启动游戏或发送输入", fg=theme.CYAN, bg=theme.INFO_BG).pack(side="right")
    loop = ("不循环" if axis.loop_from is None else
            f"从第 {axis.loop_from + 1} 步循环 · "
            + ("无限轮" if axis.loop_count is None else f"共 {axis.loop_count} 轮"))
    actions = tk.Frame(panel, bg=theme.BG)
    actions.pack(side="bottom", fill="x", pady=(8, 0))
    card = Card(panel, padding=9)
    card.pack(fill="both", expand=True)
    label(card.body, axis.name, size=11, weight="bold", bg=theme.PANEL, wraplength=490).pack(fill="x")
    label(card.body, f"{len(axis.steps)} 步 · {loop} · 首轮名义时长 {axis.total_duration:.2f}s",
          fg=theme.CYAN, bg=theme.PANEL).pack(fill="x", pady=(2, 0))
    label(card.body, "不包含条件等待、临时切人及取消窗口的实际变化。", size=8,
          fg=theme.MUTED, bg=theme.PANEL).pack(fill="x", pady=(2, 6))
    warnings = list(axis.warnings[:2])
    try:
        validate_playable_axis(axis, roster)
    except AxisError as exc:
        warnings.insert(0, f"可保存为草稿，但还不能启动：{exc}")
    if warnings:
        warning_box = tk.Frame(card.body, bg=theme.WARNING_BG)
        warning_box.pack(fill="x", pady=(0, 7))
        warning_text = tk.Text(
            warning_box, height=min(len(warnings) + 1, 4), width=20, wrap="word", takefocus=1,
            bg=theme.WARNING_BG, fg=theme.ORANGE, font=theme.font(8), relief="flat", bd=0,
            highlightbackground=theme.BORDER, highlightcolor=theme.CYAN, padx=7, pady=4,
        )
        warning_scroll = ttk.Scrollbar(warning_box, orient="vertical", command=warning_text.yview,
                                       style="Workbench.Vertical.TScrollbar")
        warning_scroll.pack(side="right", fill="y")
        warning_text.configure(yscrollcommand=warning_scroll.set)
        warning_text.insert("1.0", "\n".join(warnings))
        warning_text.configure(state="disabled")
        warning_text.pack(side="left", fill="both", expand=True)
    box = tk.Frame(card.body, bg=theme.PANEL)
    box.pack(fill="both", expand=True)
    columns = ("number", "actor", "action", "key", "time")
    rows = ttk.Treeview(box, name="preview_rows", columns=columns, show="headings", selectmode="none",
                        style="Workbench.Treeview", height=5)
    rows.tag_configure("loop", foreground=theme.CYAN)
    scroll = ttk.Scrollbar(box, orient="vertical", command=rows.yview,
                           style="Workbench.Vertical.TScrollbar")
    scroll.pack(side="right", fill="y")
    rows.configure(yscrollcommand=scroll.set)
    rows.pack(side="left", fill="both", expand=True)
    for key, heading, width in zip(columns, ("步", "角色", "动作", "按键", "首轮时间 (s)"),
                                   (42, 90, 150, 75, 145)):
        rows.heading(key, text=heading)
        rows.column(key, width=width, minwidth=34, stretch=key in ("action", "time"))
    elapsed = 0.0
    for i, step in enumerate(axis.steps):
        end = elapsed + (step.delay + step.duration) * step.repeat
        rows.insert("", "end", values=(
            f"{i + 1} 循环" if i == axis.loop_from else str(i + 1), roster.display_name(step.char_id),
            (step.label or ACTION_NAMES[step.op]) + (f" ×{step.repeat}" if step.repeat > 1 else ""),
            "长按左键" if step.hold and step.key == "lmb" else step.key,
            f"{elapsed:.2f} – {end:.2f}",
        ), tags=("loop",) if i == axis.loop_from else ())
        elapsed = end

    def close() -> None:
        pop.destroy()
        editor.grab_set()

    button(actions, "返回编辑", close, kind="primary", padx=10, pady=4).pack(side="right")
    pop.protocol("WM_DELETE_WINDOW", close)
    pop.bind("<Escape>", lambda _event: (close(), "break")[1])
    pop.grab_set()


def _show_remap(editor, axis: CustomAxis, roster, on_apply) -> None:
    """Replace characters together so two slots can swap without a duplicate."""
    from wwguide.custom_axis import remap_axis_team

    pop = tk.Toplevel(editor, name="axis_remap")
    pop.title("校正战斗轴阵容")
    pop.transient(editor)
    pop.minsize(430, 230)
    panel = tk.Frame(pop, bg=theme.BG, padx=14, pady=12)
    panel.pack(fill="both", expand=True)
    label(panel, "校正战斗轴阵容", size=13, weight="bold").pack(anchor="w")
    label(panel, "按原头像位替换角色，所有对应步骤一起更新。", fg=theme.MUTED).pack(
        anchor="w", pady=(3, 9))
    card = Card(panel, padding=9)
    card.pack(fill="x")
    by_label = {f"{char.display} · {char.id}": char.id for char in roster.all()}
    to_label = {cid: name for name, cid in by_label.items()}
    chosen = {}
    for slot, cid in zip(axis.slots, axis.team):
        row = tk.Frame(card.body, bg=theme.PANEL)
        row.pack(fill="x", pady=3)
        label(row, f"{slot + 1} 号位", bg=theme.PANEL, fg=theme.CYAN, width=7).pack(side="left")
        var = chosen[cid] = tk.StringVar(pop, value=to_label.get(cid, f"待校正 · {cid}"))
        ttk.Combobox(row, name=f"slot_{slot}", textvariable=var, values=tuple(by_label),
                     width=28, state="readonly", style="Axis.Workbench.TCombobox").pack(
            side="left", fill="x", expand=True, padx=(5, 0))

    def close() -> None:
        pop.destroy()
        editor.grab_set()

    def apply() -> None:
        try:
            replacements = {}
            for cid, variable in chosen.items():
                found = by_label.get(variable.get())
                if found is None:
                    raise AxisError(f"请为未知角色 {cid} 选择角色库中的角色。")
                if found != cid:
                    replacements[cid] = found
            updated = remap_axis_team(axis, replacements, roster=roster) if replacements else axis
        except AxisError as exc:
            messagebox.showwarning("暂不能应用", str(exc), parent=pop)
            return
        close()
        on_apply(updated)

    controls = tk.Frame(panel, bg=theme.BG)
    controls.pack(fill="x", pady=(8, 0))
    button(controls, "应用阵容", apply, kind="primary", padx=10, pady=4).pack(side="right")
    button(controls, "取消", close, kind="ghost", padx=10, pady=4).pack(side="right", padx=(0, 6))
    pop.protocol("WM_DELETE_WINDOW", close)
    pop.bind("<Escape>", lambda _event: (close(), "break")[1])
    pop.grab_set()
