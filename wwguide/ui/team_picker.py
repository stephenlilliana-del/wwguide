"""Search, swap and save three physical slots before applying them to the workbench."""
from __future__ import annotations

import tkinter as tk
from tkinter import messagebox, ttk

from wwguide.team_library import CONFIDENCE, ELEMENTS, ROLES, Library, Team, assign, search
from wwguide.ui import theme
from wwguide.ui.practice_stage import shorten
from wwguide.ui.widgets import Card, Pill, button, entry, label


def _table(parent, columns):
    table = ttk.Treeview(parent, columns=[c[0] for c in columns], show="headings",
                         selectmode="browse", height=4, style="Workbench.Treeview")
    for name, title, width in columns:
        table.heading(name, text=title)
        table.column(name, width=width, minwidth=40, anchor="center")
    scroll = ttk.Scrollbar(parent, orient="vertical", style="Workbench.Vertical.TScrollbar",
                           command=table.yview)
    scroll.pack(side="right", fill="y")
    table.configure(yscrollcommand=scroll.set)
    table.pack(fill="both", expand=True)
    return table


class TeamPicker(tk.Toplevel):
    def __init__(self, parent, roster, seats, path, *, on_apply, on_close):
        super().__init__(parent, name="team_picker", bg=theme.BG)
        self.withdraw()
        self.transient(parent)
        self.title("阵容库 · WWGuide")
        self.roster = roster
        self.seats = tuple(seats)
        self.active = next((i for i, cid in enumerate(self.seats) if not cid), 0)
        self.on_apply = on_apply
        self.on_close = on_close
        self.query = tk.StringVar(self)
        self.name_var = tk.StringVar(self)
        self.message = tk.StringVar(self, "先选头像位，再双击角色。选择队内已有的角色可交换位置。")
        self.library = None
        try:
            self.library = Library(path)
        except (OSError, ValueError) as exc:
            self.message.set(str(exc))
        self._build()
        self._saved()
        self._select(self.active)
        self._filter()
        self.query.trace_add("write", self._filter)
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.bind("<Escape>", lambda _e: self.close())
        self.bind("<Control-f>", lambda _e: self.search_box.focus_set())
        self.update_idletasks()
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        w, h = min(1030, sw - 40), min(656, sh - 85)
        self.minsize(min(920, w), min(550, h))
        x = min(sw - w, max(0, parent.winfo_rootx() + (parent.winfo_width() - w) // 2))
        y = min(sh - h - 45, max(30, parent.winfo_rooty() + (parent.winfo_height() - h) // 2))
        self.geometry(f"{w}x{h}+{x}+{y}")
        self.deiconify()
        self.grab_set()
        self.search_box.focus_set()

    def _build(self):
        head = tk.Frame(self, bg=theme.BG)
        head.pack(fill="x", padx=22, pady=(16, 12))
        label(head, "阵容库", size=16, weight="bold").pack(side="left")
        label(head, "按游戏右侧头像从上到下编队，空位可以保留", fg=theme.MUTED,
              size=9).pack(side="left", padx=16)
        button(head, "取消   Esc", self.close, kind="ghost").pack(side="right")
        self.use = button(head, "使用阵容", self.apply_team, kind="primary")
        self.use.pack(side="right", padx=8)
        foot = tk.Frame(self, bg=theme.BG_DEEP, padx=20, pady=10)
        foot.pack(side="bottom", fill="x")
        label(foot, textvariable=self.message, bg=theme.BG_DEEP, fg=theme.CYAN,
              size=9, wraplength=850).pack(fill="x")
        slots = tk.Frame(self, bg=theme.BG)
        slots.pack(fill="x", padx=22, pady=(0, 12))
        self.choices = []
        for i in range(3):
            slots.columnconfigure(i, weight=1, uniform="seats")
            slot = tk.Frame(slots, bg=theme.PANEL_2)
            slot.grid(row=0, column=i, sticky="ew", padx=(0 if not i else 6, 0 if i == 2 else 6))
            button(slot, "清空", lambda n=i: self._assign("", n), kind="ghost",
                   font_size=8, padx=8).pack(side="right", padx=5)
            choice = button(slot, "", lambda n=i: self._select(n), font_size=11, pady=11)
            choice.pack(side="left", fill="x", expand=True)
            self.choices.append(choice)
        body = tk.Frame(self, bg=theme.BG)
        body.pack(fill="both", expand=True, padx=22, pady=(0, 14))
        body.columnconfigure(0, weight=5, uniform="columns")
        body.columnconfigure(1, weight=3, uniform="columns")
        body.rowconfigure(0, weight=1)
        primary = Card(body, padding=13)
        primary.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
        tools = tk.Frame(primary.body, bg=theme.PANEL)
        tools.pack(fill="x", pady=(0, 10))
        label(tools, "搜索", weight="bold", size=9, bg=theme.PANEL).pack(side="left", padx=(0, 8))
        self.search_box = entry(tools, self.query, width=12)
        self.search_box.pack(side="left", fill="x", expand=True, ipady=6)
        self.search_box.bind("<Return>", self._pick)
        self.search_box.bind("<Down>", lambda _e: self.results.focus_set())
        self.element = self._combo(tools, ["全部属性", *ELEMENTS.values()])
        self.role = self._combo(tools, ["全部定位", *ROLES.values()])
        actions = tk.Frame(primary.body, bg=theme.PANEL)
        actions.pack(fill="x", side="bottom", pady=(10, 0))
        self.pick = button(actions, "加入", self._pick, kind="cyan", padx=12)
        self.pick.pack(side="right")
        self.count = Pill(actions, fg=theme.CYAN, bg=theme.INFO_BG)
        self.count.pack(side="left")
        label(actions, "可搜中文名、英文名、ID、属性和定位", bg=theme.PANEL,
              fg=theme.MUTED, size=8).pack(side="left", padx=9)
        self.results = _table(primary.body, [
            ("name", "角色", 112), ("element", "属性", 57), ("role", "定位", 59),
            ("duration", "估计站场", 80), ("quality", "资料自评", 80)])
        self.results.bind("<Return>", self._pick)
        self.results.bind("<Double-Button-1>", self._pick)

        saved = Card(body, title="我的收藏", accent=theme.ACCENT, padding=13)
        saved.grid(row=0, column=1, sticky="nsew")
        line = tk.Frame(saved.body, bg=theme.PANEL)
        line.pack(fill="x", pady=(0, 10))
        self.save = button(line, "收藏", self._save, kind="cyan", padx=12)
        self.save.pack(side="right", padx=(7, 0))
        self.name_entry = entry(line, self.name_var)
        self.name_entry.pack(side="left", fill="x", expand=True, ipady=6)
        self.name_entry.bind("<Return>", self._save)
        if self.library is None:
            self.save.configure(state="disabled")
        label(saved.body, "名称留空时按角色命名。仅在本机保存阵容和头像位。", fg=theme.MUTED,
              size=8, bg=theme.PANEL, wraplength=275).pack(fill="x", pady=(0, 9))
        bar = tk.Frame(saved.body, bg=theme.PANEL)
        bar.pack(side="bottom", fill="x", pady=(10, 0))
        self.remove = button(bar, "移除收藏", self._remove, kind="ghost", padx=10)
        self.remove.pack(side="right")
        self.load = button(bar, "载入所选", self._load, padx=11)
        self.load.pack(side="left")
        self.teams = _table(saved.body, [("name", "名称", 95), ("members", "头像位顺序", 160)])
        self.teams.bind("<Double-Button-1>", self._load)
        self.teams.bind("<Return>", self._load)
        self.placeholder = label(self.teams, "选好角色后，点上方「收藏」", fg=theme.MUTED,
                                 bg=theme.FIELD, size=9)

    def _combo(self, parent, choices):
        box = ttk.Combobox(parent, values=choices, state="readonly", style="Workbench.TCombobox", width=8)
        box.current(0)
        box.pack(side="left", padx=(8, 0))
        box.bind("<<ComboboxSelected>>", self._filter)
        return box

    def _filter(self, *_):
        element = ("", *ELEMENTS)[max(0, self.element.current())]
        role = ("", *ROLES)[max(0, self.role.current())]
        matches = search(self.roster, self.query.get(), element, role)
        self.results.delete(*self.results.get_children())
        for c in matches:
            self.results.insert("", "end", iid=c.id, values=(
                c.display, ELEMENTS[c.element], ROLES[c.role], f"{c.field_time:g}s",
                CONFIDENCE[c.confidence]))
        if matches:
            self.results.selection_set(matches[0].id)
            self.results.focus(matches[0].id)
        self.count.configure(text=f"{len(matches)} 人" if matches else "无匹配")
        self.pick.configure(state="normal" if matches else "disabled")

    def _select(self, n):
        self.active = n
        for i, (choice, cid) in enumerate(zip(self.choices, self.seats)):
            name = shorten(self.roster.display_name(cid), 10) if cid else "待选"
            choice.configure(text=f"{i+1} 号位     {name}",
                             bg=theme.ACCENT_DARK if i == n else theme.PANEL_2,
                             fg=theme.ACCENT if i == n else theme.FG_SOFT)
        self.pick.configure(text=f"加入 {n+1} 号位")
        self.use.configure(state="normal" if any(self.seats) else "disabled")

    def _assign(self, cid, i):
        self.seats = assign(self.seats, i, cid)
        order = [(i+1) % 3, (i+2) % 3]
        self._select(next((n for n in order if not self.seats[n]), i) if cid else i)
        if cid:
            self.query.set("")
            self.search_box.focus_set()
        self.message.set("确认头像位后点「使用阵容」。不会自动开始实战提示。")

    def _pick(self, event=None):
        if event is not None and event.type == tk.EventType.ButtonPress:
            row = self.results.identify_row(event.y)
        else:
            row = next(iter(self.results.selection()), None)
        if row:
            self._assign(row, self.active)
        return "break"

    def _members(self, seats):
        return " / ".join(self.roster.display_name(cid) if cid else "—" for cid in seats)

    def _saved(self):
        self.teams.delete(*self.teams.get_children())
        teams = self.library.teams if self.library else []
        for i, team in enumerate(teams):
            self.teams.insert("", "end", iid=str(i), values=(team.name, self._members(team.seats)))
        if teams:
            self.teams.selection_set("0")
            self.placeholder.place_forget()
        else:
            self.placeholder.place(relx=.5, rely=.5, anchor="center")
        for item in (self.load, self.remove):
            item.configure(state="normal" if teams else "disabled")

    def _save(self, _event=None):
        if self.library is not None:
            try:
                name = self.name_var.get().strip() or self._members(self.seats)
                self.library.add(Team(name, self.seats), self.roster)
            except (OSError, ValueError) as exc:
                self.message.set(str(exc))
            else:
                self._saved()
                self.name_var.set("")
                self.message.set(f"已收藏「{name}」。下次打开阵容库可以直接载入。")
        return "break"

    def _load(self, event=None):
        if event is not None and event.type == tk.EventType.ButtonPress:
            item = self.teams.identify_row(event.y)
        else:
            item = next(iter(self.teams.selection()), None)
        if item:
            team = self.library.teams[int(item)]
            self.seats = team.seats
            self._select(next((n for n, cid in enumerate(self.seats) if not cid), 0))
            self.message.set(f"已载入「{team.name}」。可以继续调整，点「使用阵容」应用。")
        return "break"

    def _remove(self):
        if not self.teams.selection():
            return
        team = self.library.teams[int(self.teams.selection()[0])]
        if not messagebox.askyesno("移除收藏", f"确认从常用阵容移除「{team.name}」？", parent=self):
            return
        try:
            self.library.remove(team)
        except (ValueError, OSError) as exc:
            self.message.set(str(exc))
        else:
            self._saved()
            self.message.set("已移除收藏，当前编队保留。")

    def apply_team(self):
        try:
            team = Team("手选阵容", self.seats)
            team.check(self.roster)
        except ValueError as exc:
            self.message.set(str(exc))
            return
        self.close()
        self.on_apply(team.seats)

    def close(self):
        self.grab_release()
        self.destroy()
        self.on_close()
        return "break"
