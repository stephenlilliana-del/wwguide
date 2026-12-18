"""Home page for first-run practice and the separate live coaching workflow."""
from __future__ import annotations

import tkinter as tk
from typing import TYPE_CHECKING

from wwguide.lessons import LESSONS
from wwguide.practice import Practice, Track
from wwguide.ui import theme
from wwguide.ui.art import Panorama
from wwguide.ui.practice_stage import shorten
from wwguide.ui.widgets import Card, MetricCard, Pill, ScrollFrame, button, label

if TYPE_CHECKING:
    from wwguide.ui.main_window import MainWindow


def build_overview(w: MainWindow, page):
    scroll = ScrollFrame(page)
    scroll.pack(fill="both", expand=True)
    w._page_scroll["overview"] = scroll
    body = scroll.inner
    body.columnconfigure(0, weight=3, uniform="columns")
    body.columnconfigure(1, weight=2, uniform="columns")

    hero = Panorama(body, height=206)
    hero.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 12))
    ink = hero.INK
    controls = tk.Frame(hero, bg=ink)
    controls.columnconfigure(0, weight=1)
    hero.create_window(26, 0, anchor="w", window=controls, tags="controls")
    w.practice_source = label(controls, size=9, weight="bold", fg=theme.CYAN, bg=ink)
    w.practice_source.grid(row=0, column=0, sticky="w")
    w.practice_headline = label(controls, size=19, weight="bold", fg=theme.FG, bg=ink, wraplength=410)
    w.practice_headline.grid(row=1, column=0, sticky="w", pady=(6, 5))
    w.practice_detail = label(controls, size=10, fg=theme.FG_SOFT, bg=ink, wraplength=410)
    w.practice_detail.grid(row=2, column=0, sticky="w")
    actions = tk.Frame(controls, bg=ink)
    actions.grid(row=3, column=0, sticky="w", pady=(18, 0))
    w.practice_button = button(actions, "离线跟练", w._open_practice, kind="primary",
                               padx=22, pady=8, font_size=11)
    w.practice_button.pack(side="left", padx=(0, 10))
    w.lesson_menu = tk.Menubutton(
        actions, text="分解练习 ▾", bg=theme.INFO_BG, fg=theme.CYAN, relief="flat",
        activebackground=theme.PANEL_3, activeforeground=theme.FG, font=theme.font(10),
        padx=12, pady=9, bd=1, takefocus=True, cursor="hand2")
    menu = tk.Menu(w.lesson_menu, tearoff=False, bg=theme.PANEL_2, fg=theme.FG,
                   activebackground=theme.ACCENT_DARK, activeforeground=theme.ACCENT,
                   font=theme.font(10))
    for lesson in LESSONS:
        menu.add_command(label=f"{w.roster.display_name(lesson.hero)}   ·   {lesson.title}",
                         command=lambda item=lesson: w._open_lesson(item))
    w.lesson_menu.configure(menu=menu)
    w.lesson_menu.pack(side="left", padx=(0, 10))
    w.overview_team_button = button(actions, "编辑阵容", lambda: w._show_page("team"),
                                    kind="secondary", padx=12, pady=9, font_size=10)
    w.overview_team_button.pack(side="left")
    w._page_focus["overview"] = scroll.canvas

    def fit_controls(event):
        if event.widget is hero:
            width = max(320, min(540, int(event.width * .48) - 30))
            for widget in (w.practice_headline, w.practice_detail):
                widget.configure(wraplength=width)
            hero.coords("controls", 26, event.height // 2)
        elif event.widget is controls:
            hero.configure(height=max(206, event.height + 36))

    hero.bind("<Configure>", fit_controls, add="+")
    controls.bind("<Configure>", fit_controls)
    metrics = tk.Frame(body, bg=theme.BG)
    metrics.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(0, 12))
    for index in range(4):
        metrics.columnconfigure(index, weight=1, uniform="stat")
    w.team_metric = tk.StringVar(value="—")
    w.steps_metric = tk.StringVar(value="—")
    w.duration_metric = tk.StringVar(value="—")
    w.data_metric = tk.StringVar(value="—")
    w.practice_metric = tk.StringVar(value="—")
    w._metric_cards = [
        MetricCard(metrics, "练习阵容", w.team_metric, "按头像位从上到下", accent=theme.CYAN, icon="team"),
        MetricCard(metrics, "练习步骤", w.steps_metric, "含换人和等待", accent=theme.ACCENT, icon="axis"),
        MetricCard(metrics, "预计时长", w.duration_metric, "首轮 · 原速演示", accent=theme.GREEN, icon="clock"),
        MetricCard(metrics, "上轮首次正确率", w.practice_metric, "仅在本次打开期间", accent=theme.PURPLE, icon="training"),
    ]
    for index, card in enumerate(w._metric_cards):
        card.grid(row=0, column=index, sticky="nsew",
                  padx=((0, 8) if index == 0 else (8, 0) if index == 3 else 4))

    plan_card = Card(body, title="起手顺序", accent=theme.ACCENT, padding=14)
    plan_card.grid(row=2, column=0, sticky="nsew", padx=(0, 10), pady=(0, 12))
    w.overview_axis_list = tk.Frame(plan_card.body, bg=theme.PANEL)
    w.overview_axis_list.pack(fill="x")
    w.overview_empty_hint = label(plan_card.body, "示例仅供离线练习。实战提示会使用右侧显示的阵容来源。",
                                  size=8, fg=theme.MUTED, bg=theme.PANEL, wraplength=380)
    lower = tk.Frame(plan_card.body, bg=theme.PANEL)
    lower.pack(side="bottom", fill="x", pady=(9, 0))
    button(lower, "打开轴编排", lambda: w._show_page("axis"), kind="ghost",
           padx=10, pady=4).pack(side="left")
    w.overview_more = label(lower, size=8, fg=theme.MUTED, bg=theme.PANEL)
    w.overview_more.pack(side="right")

    live = Card(body, padding=14)
    live.grid(row=2, column=1, sticky="nsew", pady=(0, 12))
    live_head = tk.Frame(live.body, bg=theme.PANEL)
    live_head.pack(fill="x", pady=(0, 10))
    w.start_button = button(live_head, "开始提示", w.start_session, kind="cyan",
                            padx=13, pady=6, font_size=10)
    w.start_button.pack(side="right")
    label(live_head, "实战提示", size=11, weight="bold", bg=theme.PANEL,
          fg=theme.FG).pack(side="left")
    tk.Frame(live.body, height=1, bg=theme.BORDER).pack(fill="x", pady=(0, 10))
    w.start_source_var = tk.StringVar(w.root)
    w.start_source_detail_var = tk.StringVar(w.root)
    w.start_source_label = label(live.body, name="start_source", textvariable=w.start_source_var,
                                 size=11, weight="bold", fg=theme.ACCENT, bg=theme.PANEL, wraplength=285)
    w.start_source_label.pack(fill="x")
    detail = label(live.body, name="start_source_detail", textvariable=w.start_source_detail_var,
                   size=9, fg=theme.FG_SOFT, bg=theme.PANEL, wraplength=285)
    detail.pack(fill="x", pady=(6, 8))
    w.overview_template_label = label(live.body, textvariable=w.template_status_var, size=8,
                                      fg=theme.MUTED, bg=theme.PANEL, wraplength=285)
    w.overview_template_label.pack(fill="x")

    def fit_live(event):
        for widget in (w.start_source_label, detail, w.overview_template_label):
            widget.configure(wraplength=max(180, event.width-4))

    live.body.bind("<Configure>", fit_live)
    report = Card(body, title="练习记录", subtitle="本次打开期间", accent=theme.CYAN)
    report.grid(row=3, column=0, sticky="nsew", padx=(0, 10))
    w.last_round = label(report.body, "练完一轮后，在这里回看错按、漏按和连对次数。", size=9,
                         fg=theme.FG_SOFT, bg=theme.PANEL, wraplength=370)
    w.last_round.pack(fill="x")
    w.plan_notes = label(report.body, textvariable=w.plan_detail_var, size=9,
                         fg=theme.MUTED, bg=theme.PANEL, wraplength=380)
    w.plan_notes.pack(fill="x", pady=(8, 0))

    data = Card(body, title="训练数据", subtitle="按需采集", accent=theme.PURPLE)
    data.grid(row=3, column=1, sticky="nsew")
    label(data.body, textvariable=w.data_summary_var, size=9, fg=theme.FG_SOFT, bg=theme.PANEL,
          wraplength=266).pack(fill="x")
    button(data.body, "打开训练数据", lambda: w._show_page("training"), kind="ghost",
           padx=10, pady=5).pack(anchor="w", pady=(10, 0))
    w.data_empty_hint = label(data.body, "尚未录制真人示范。", size=8, fg=theme.SUBTLE,
                              bg=theme.PANEL, wraplength=250)


def show_track(w: MainWindow, track: Track | None, *, is_example=False):
    for child in w.overview_axis_list.winfo_children():
        child.destroy()
    w.overview_empty_hint.pack_forget()
    if track is None:
        w.team_metric.set("待确认")
        w.steps_metric.set("—")
        w.duration_metric.set("—")
        w.practice_headline.configure(text="先确认练习阵容")
        w.practice_detail.configure(text=shorten(w._practice_error, 92))
        w.practice_source.configure(text="离线练习   /   等待配置")
        w.practice_button.configure(text="选择阵容", command=w._open_manual_team)
        w.overview_empty_hint.configure(text="请检查阵容，或到轴编排页更正自定义轴。")
        w.overview_empty_hint.pack(anchor="w")
        w.overview_more.configure(text="")
        w.axis_practice_button.configure(state="disabled")
        return
    names = " / ".join(track.team)
    w.team_metric.set(names)
    w.steps_metric.set(str(len(track.cues)))
    w.duration_metric.set(f"{track.duration:.1f}s")
    w.practice_source.configure(text=f"离线练习   /   {track.source}", fg=theme.CYAN)
    w.practice_headline.configure(text="先练一轮换人节奏" if is_example else shorten(names, 25))
    detail = (f"用{names.replace(' / ', '和')}熟悉按键。顺序由排轴器生成，时长为估算。"
              if is_example else "先逐步熟悉按键，再跟着节奏练。可单练一段，或导出离线练习卡。")
    w.practice_detail.configure(text=detail)
    w.practice_button.configure(text="练习示例" if is_example else "离线跟练", command=w._open_practice)
    w.axis_practice_button.configure(state="normal", text="练习示例" if is_example else "离线跟练")
    for index, cue in enumerate(track.cues[:5], 1):
        row = tk.Frame(w.overview_axis_list, bg=theme.PANEL)
        row.pack(fill="x", pady=1)
        label(row, f"{index:02}", size=9, weight="bold", fg=theme.SUBTLE, bg=theme.PANEL,
              width=3).pack(side="left")
        label(row, shorten(cue.actor, 6), size=9, fg=theme.FG_SOFT, bg=theme.PANEL,
              width=8).pack(side="left")
        label(row, f"{cue.duration:.2f}s", size=8, fg=theme.MUTED, bg=theme.PANEL,
              anchor="e", width=7).pack(side="right")
        Pill(row, cue.prompt, fg=theme.ACCENT if cue.key else theme.CYAN,
             bg=theme.ACCENT_DARK if cue.key else theme.INFO_BG, pady=2, padx=6).pack(
                 side="right", padx=(5, 4))
        label(row, shorten(cue.label, 21), size=9, fg=theme.FG, bg=theme.PANEL).pack(side="left")
    if is_example:
        w.overview_empty_hint.configure(text="示例仅用于离线练习。实战提示的阵容来源见右侧。")
        w.overview_empty_hint.pack(anchor="w", pady=(5, 0))
    w.overview_more.configure(text=f"共 {len(track.cues)} 步")


def show_result(w: MainWindow, p: Practice):
    if not p.total:
        return
    outcome = p.summary
    w.practice_metric.set(f"{round(outcome.first_try / p.total * 100)}%")
    w.last_round.configure(
        text=f"{' / '.join(p.track.team)}   ·   {p.mode.value}   ·   第 {p.first+1}–{p.last+1} 步\n"
             f"首次正确 {outcome.first_try}/{p.total}    错按 {outcome.wrong}    漏按 {outcome.missed}    "
             f"最长连对 {p.best_streak}")
