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
from wwguide.ui.widgets import button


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


def open_axis_editor(workbench) -> None:
    roster, root = workbench.roster, workbench.root
    existing = getattr(workbench, "axis", None)
    if existing is None:
        team = list(getattr(workbench, "team_ids", []) or [])
        if not team:
            messagebox.showwarning("没有可编辑的阵容", "请先选择至少一个角色。", parent=root)
            return
        try:
            draft = new_axis("我的轴", team, roster=roster)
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
    editor.minsize(710, 630)
    editor.geometry("820x710")
    editor.grab_set()
    surface = tk.Frame(editor, bg=theme.BG, padx=14, pady=12)
    surface.pack(fill="both", expand=True)
    tk.Label(surface, text="步骤编辑器", bg=theme.BG, fg=theme.FG,
             font=theme.font(14, "bold")).pack(anchor="w")
    tk.Label(surface, text="切换步骤时保留编辑。更换动作会填入默认按键；离线预览不会启动游戏。",
             bg=theme.BG, fg=theme.MUTED, wraplength=675, justify="left",
             font=theme.font(9)).pack(anchor="w", pady=(4, 8))
    settings = tk.Frame(surface, bg=theme.BG)
    settings.pack(fill="x")
    settings_vars = [tk.StringVar(editor) for _ in range(3)]
    for (caption, name, width), var in zip(
        (("轴名称", "axis_name", 19), ("循环首步(空=不循环)", "loop_from", 6),
         ("总轮数(空=无限)", "loop_count", 7)), settings_vars,
    ):
        tk.Label(settings, text=caption, bg=theme.BG, fg=theme.MUTED,
                 font=theme.font(9)).pack(side="left")
        tk.Entry(settings, name=name, textvariable=var, width=width, bg=theme.FIELD,
                 fg=theme.FG, font=theme.font(9)).pack(side="left", padx=(4, 11))

    list_panel = tk.Frame(surface, bg=theme.PANEL)
    list_panel.pack(fill="both", expand=True, pady=(10, 4))
    steps = tk.Listbox(
        list_panel, name="steps", height=7, bg=theme.FIELD, fg=theme.FG_SOFT,
        selectbackground=theme.ACCENT, selectforeground=theme.ACCENT_TEXT,
        font=theme.mono(9), exportselection=False, activestyle="dotbox",
    )
    scroll = ttk.Scrollbar(list_panel, orient="vertical", command=steps.yview,
                           style="Workbench.Vertical.TScrollbar")
    scroll.pack(side="right", fill="y")
    steps.pack(side="left", fill="both", expand=True)
    steps.configure(yscrollcommand=scroll.set)

    step_ops = tk.Frame(surface, bg=theme.BG)
    step_ops.pack(fill="x", pady=(1, 6))
    form = tk.Frame(surface, bg=theme.BG)
    form.pack(fill="x")
    fields: dict[str, tk.StringVar] = {}
    entries: dict[str, tk.Widget] = {}
    by_name = {f"{roster.display_name(cid)} · {cid}": cid for cid in draft.team}
    display = {cid: label for label, cid in by_name.items()}
    axis_fields = (
        ("char_id", "角色", tuple(by_name)), ("op", "动作", tuple(_OP_BY_LABEL)),
        ("key", "按键", KEYS),
        ("condition", "条件", ("", *sorted(UNTIL))),
        ("duration", "时长(s)", ()), ("delay", "延迟(s)", ()),
        ("repeat", "重复", ()), ("confidence", "可信度", ("high", "medium", "low")),
        ("hit_start", "命中开始", ()), ("hit_end", "命中结束", ()),
        ("cancel_start", "可取消", ()), ("lock_end", "锁定结束", ()),
        ("recovery_end", "后摇结束", ()), ("label", "显示名", ()), ("note", "备注", ()),
    )
    for i, (name, caption, choices) in enumerate(axis_fields):
        row = tk.Frame(form, bg=theme.BG)
        row.grid(row=i // 2, column=i % 2, sticky="ew", padx=(0, 9), pady=2)
        tk.Label(row, text=caption, bg=theme.BG, fg=theme.MUTED, width=9,
                 anchor="w", font=theme.font(9)).pack(side="left")
        var = fields[name] = tk.StringVar(editor)
        if choices:
            entry = ttk.Combobox(row, name=name, values=choices, state="readonly",
                                 textvariable=var, width=14, style="Workbench.TCombobox")
        else:
            entry = tk.Entry(row, name=name, textvariable=var, width=14,
                             bg=theme.FIELD, fg=theme.FG, font=theme.font(9))
        entries[name] = entry
        entry.pack(side="left", fill="x", expand=True)
    form.columnconfigure(0, weight=1)
    form.columnconfigure(1, weight=1)

    status = tk.StringVar(editor)
    tk.Label(surface, textvariable=status, bg=theme.BG, fg=theme.MUTED,
             anchor="w", font=theme.font(9)).pack(fill="x", pady=(8, 3))
    actions = tk.Frame(surface, bg=theme.BG)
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
            title = "编辑自定义轴" + (" *" if currently_dirty() else "")
            editor.title(title)
            status.set(
                f"第 {active + 1}/{len(draft.steps)} 步  ·  "
                + ("有未保存的更改" if currently_dirty() else "就绪")
                + "  ·  Ctrl+S 保存  ·  Ctrl+Z / Ctrl+Y 撤销 / 重做")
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
            steps.delete(0, "end")
            for i, step in enumerate(draft.steps):
                loop = "↻" if i == draft.loop_from else " "
                steps.insert("end", f"{loop} {i + 1:02d}  {roster.display_name(step.char_id)}  "
                             f"{step.label or ACTION_NAMES[step.op]}  ·  "
                             f"{step.key}  ·  {step.duration:g}s ×{step.repeat}")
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

    buttons = (
        (step_ops, "新增步骤", lambda: edit_steps(
            lambda a, _i: (add_axis_step(a, roster=roster), len(a.steps))), "secondary"),
        (step_ops, "上移", lambda: edit_steps(
            lambda a, i: (move_axis_step(a, i, -1, roster=roster), i - 1)), "secondary"),
        (step_ops, "下移", lambda: edit_steps(
            lambda a, i: (move_axis_step(a, i, 1, roster=roster), i + 1)), "secondary"),
        (step_ops, "删除步骤", lambda: edit_steps(
            lambda a, i: (remove_axis_step(a, i, roster=roster), i)), "danger"),
        (step_ops, "校正阵容", remap_team, "secondary"),
        (actions, "保存整条轴", save, "primary"),
        (actions, "离线预览", preview, "secondary"),
        (actions, "撤销", undo, "ghost"),
        (actions, "重做", redo, "ghost"),
        (actions, "关闭", close, "ghost"),
    )
    for parent, caption, command, kind in buttons:
        widget = button(parent, caption, command, kind=kind, padx=9, pady=4)
        widget.pack(side="right" if caption == "关闭" else "left", padx=(0, 6))
        if caption in ("撤销", "重做"):
            history_buttons[caption] = widget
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


def _show_preview(editor: tk.Toplevel, axis: CustomAxis, roster) -> None:
    """Show configured (not measured) timings and readiness without input."""
    pop = tk.Toplevel(editor, name="axis_preview")
    pop.title("战斗轴离线预览")
    pop.transient(editor)
    pop.geometry("690x450")
    pop.minsize(540, 335)
    panel = tk.Frame(pop, bg=theme.BG, padx=14, pady=12)
    panel.pack(fill="both", expand=True)
    loop = ("不循环" if axis.loop_from is None else
            f"从第 {axis.loop_from + 1} 步循环 · "
            + ("无限轮" if axis.loop_count is None else f"共 {axis.loop_count} 轮"))
    tk.Label(panel, text=f"{axis.name} · {len(axis.steps)} 步 · {loop}",
             bg=theme.BG, fg=theme.FG, font=theme.font(11, "bold")).pack(anchor="w")
    readiness = ""
    try:
        validate_playable_axis(axis, roster)
    except AxisError as exc:
        readiness = f"可保存为草稿，但还不能启动：{exc}"
    source_warning = " · ".join(axis.warnings[:2])
    info = "\n".join(filter(None, (
        f"首轮名义时长 {axis.total_duration:.2f}s；不包含条件等待、临时切人及取消窗口的实际变化。",
        readiness, source_warning,
    )))
    tk.Label(panel, text=info, bg=theme.BG, fg=theme.MUTED,
             justify="left", wraplength=510, font=theme.font(9)).pack(anchor="w", pady=(5, 8))
    box = tk.Frame(panel, bg=theme.BG)
    box.pack(fill="both", expand=True)
    columns = ("number", "actor", "action", "key", "time")
    rows = ttk.Treeview(box, name="preview_rows", columns=columns, show="headings", selectmode="none")
    scroll = ttk.Scrollbar(box, orient="vertical", command=rows.yview)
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
            (f"↻ {i + 1}" if i == axis.loop_from else str(i + 1)), roster.display_name(step.char_id),
            (step.label or ACTION_NAMES[step.op]) + (f" ×{step.repeat}" if step.repeat > 1 else ""),
            "长按左键" if step.hold and step.key == "lmb" else step.key,
            f"{elapsed:.2f} – {end:.2f}",
        ))
        elapsed = end

    def close() -> None:
        pop.destroy()
        editor.grab_set()

    button(panel, "返回编辑", close, kind="primary").pack(anchor="e", pady=(8, 0))
    pop.protocol("WM_DELETE_WINDOW", close)
    pop.bind("<Escape>", lambda _event: (close(), "break")[1])
    pop.grab_set()


def _show_remap(editor, axis: CustomAxis, roster, on_apply) -> None:
    """Replace characters together so two slots can swap without a duplicate."""
    from wwguide.custom_axis import remap_axis_team

    pop = tk.Toplevel(editor, name="axis_remap")
    pop.title("校正战斗轴阵容")
    pop.transient(editor)
    panel = tk.Frame(pop, bg=theme.BG, padx=14, pady=12)
    panel.pack(fill="both", expand=True)
    tk.Label(panel, text="按原头像位替换角色，所有对应步骤一起更新。",
             bg=theme.BG, fg=theme.FG, font=theme.font(10, "bold")).pack(anchor="w", pady=(0, 8))
    by_label = {f"{char.display} · {char.id}": char.id for char in roster.all()}
    to_label = {cid: name for name, cid in by_label.items()}
    chosen = {}
    for slot, cid in zip(axis.slots, axis.team):
        row = tk.Frame(panel, bg=theme.BG)
        row.pack(fill="x", pady=3)
        tk.Label(row, text=f"{slot + 1} 号位", bg=theme.BG, fg=theme.FG,
                 width=7, font=theme.font(9)).pack(side="left")
        var = chosen[cid] = tk.StringVar(pop, value=to_label.get(cid, f"待校正 · {cid}"))
        ttk.Combobox(row, name=f"slot_{slot}", textvariable=var, values=tuple(by_label),
                     width=28, state="readonly").pack(side="left", padx=(5, 0))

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
    button(controls, "应用阵容", apply, kind="primary").pack(side="left")
    button(controls, "取消", close, kind="ghost").pack(side="right")
    pop.protocol("WM_DELETE_WINDOW", close)
    pop.bind("<Escape>", lambda _event: (close(), "break")[1])
    pop.grab_set()
