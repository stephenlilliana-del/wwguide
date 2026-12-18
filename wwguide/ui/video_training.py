"""Describe local visual training without confusing it with gameplay validation."""
from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path


MANIFEST_HINT = (
    "选择本机 manifest JSON。clips 不能空；每项要有不同的 id、"
    "一个本地 video 或 frames、以及真实授权 authorized: true。"
    "相对路径以清单目录为准，不能填写网址。"
)
INDEPENDENT_HINT = (
    "准备至少 3 个来自不同原始录像的已授权片段，每段保留至少两帧连续采样，重建索引。"
    "同一原录像切成多段时请填写相同 source_id，不算独立来源。"
)
VISUAL_LIMIT = "只衡量视觉检索或相位，不是实战操作、按键识别或胜率验证。"


@dataclass(frozen=True)
class VideoJobView:
    status: str
    detail: str
    error: bool = False


@dataclass(frozen=True)
class LocalVisualIndex:
    path: Path
    frames: int
    pairs: int
    source_groups: dict[str, str]


def read_visual_index(path: str | Path) -> LocalVisualIndex:
    """Check the exact selected bundle before training/evaluation; read no media."""
    from wwguide.rl.video_dataset import INDEX_FORMAT

    index = Path(path)
    if index.name.lower() != "index.json":
        raise ValueError("请选择“建立视觉索引”输出目录内的 index.json，而不是原录像清单。")
    try:
        payload = json.loads(index.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, ValueError) as exc:
        raise ValueError(f"无法读取 index.json：{exc}") from exc
    if not isinstance(payload, dict) or payload.get("format") != INDEX_FORMAT:
        raise ValueError("这不是工作台生成的视觉索引；请先建立视觉索引。")
    totals = payload.get("totals")
    frames = totals.get("frames") if isinstance(totals, dict) else None
    pairs = payload.get("contrastive_pairs")
    if type(frames) is not int or frames < 1 or type(pairs) is not int or pairs < 0:
        raise ValueError("索引缺少有效帧数或对比样本数；请重建索引。")
    missing = [name for name in ("features.npz", "contrastive_pairs.npz")
               if not index.with_name(name).is_file()]
    if missing:
        raise ValueError(f"index.json 同目录缺少 {'、'.join(missing)}；请保留整个索引目录或重建。")
    groups = payload.get("source_groups")
    return LocalVisualIndex(index, frames, pairs, {
        key: value for key, value in groups.items()
        if isinstance(key, str) and isinstance(value, str) and value.strip()
    } if isinstance(groups, dict) else {})


def _one_line(value: object, limit: int = 165) -> str:
    text = " ".join(str(value).split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def describe_built_index(result) -> VideoJobView:
    index = read_visual_index(Path(result.output_dir) / "index.json")
    failed = [row for row in result.clips if row.error]
    accepted = len(result.clips) - len(failed)
    findings = [f"索引：{index.path}"]
    if failed:
        findings.extend(f"失败片段 {_one_line(row.clip_id, 44)}：{_one_line(row.error)}"
                        for row in failed[:3])
        if len(failed) > 3:
            findings.append("其余片段的失败原因见 index.json。")
        findings.append("确认失败片段的本地路径、格式和授权后可重新建立索引。")
    unreadable = sum(row.unreadable_frames for row in result.clips)
    if unreadable:
        findings.append(f"采样时另有 {unreadable} 帧不可读。")
    groups = len(set(index.source_groups.values()))
    findings.append(f"来源组：{groups if groups else '未记录'}。")
    if not index.pairs and groups == 1:
        findings.append("没有跨录像对比对。单录像若有四帧以上连续画面，可试训并复现训练内自测，"
                        "但没有独立验证。下一步：" + INDEPENDENT_HINT)
    elif not index.pairs:
        findings.append("尚无可用的跨录像时间对比对；确认连续采样和来源标记后重建。"
                        + INDEPENDENT_HINT)
    elif groups < 3:
        findings.append("可试训，但当前来源组不足以支撑独立录像验证。下一步：" + INDEPENDENT_HINT)
    else:
        findings.append("下一步：点「训练视觉编码器」，核对训练结果报告的留出范围。")
    return VideoJobView(
        f"索引完成：{accepted}/{len(result.clips)} 段可读 · {len(failed)} 段失败 · "
        f"{index.frames} 帧 · {index.pairs} 对时间样本",
        "\n".join(findings),
    )


def describe_visual_training(result, index: LocalVisualIndex, model: dict, output: Path) -> VideoJobView:
    warnings = list(result.warnings or [])
    if result.evaluation_scope != "held_out_clips" or not result.validation_pairs:
        scope = "仅训练片段指标（没有留出验证）"
        guidance = INDEPENDENT_HINT
    else:
        train = set(model.get("train_clip_ids") or [])
        validation = set(model.get("validation_clip_ids") or [])
        groups = index.source_groups
        if (getattr(result, "split_basis", None) != "recording_source"
                or not train or not validation or not (train | validation).issubset(groups)):
            scope = "留出片段（原录像来源未确认）"
            guidance = INDEPENDENT_HINT
        elif {groups[c] for c in train} & {groups[c] for c in validation}:
            scope = "留出片段（原录像来源组有重叠）"
            guidance = INDEPENDENT_HINT
        else:
            scope = "录像来源组留出（按索引记录）"
            guidance = (
                f"训练 {result.train_sources} 个来源组，留出 {result.validation_sources} 个来源组。"
                "下一步：点「评估检索」，使用训练时的原索引复核。"
            )
    probe = (f" · 相位探针 {result.phase_accuracy:.0%}"
             if result.validation_pairs and not any("弱相位标签" in note for note in warnings)
             else " · 相位探针不显示")
    details = [f"模型：{output}"]
    details.extend(_one_line(note) for note in warnings[:2])
    details.extend((guidance, VISUAL_LIMIT))
    return VideoJobView(
        f"编码器已保存 · {scope} · 检索 {result.retrieval_accuracy:.0%}{probe}",
        "\n".join(details),
    )


def describe_visual_evaluation(result: dict) -> VideoJobView:
    scope = result.get("evaluation_scope")
    accuracy, margin = result.get("retrieval_accuracy"), result.get("retrieval_margin")
    if scope == "unavailable" or accuracy is None or margin is None:
        note = _one_line(result.get("note") or "本索引没有可评估的留出对比对。")
        return VideoJobView(
            "视觉检索未验证：所选索引没有可验证的结果。",
            f"{note}\n使用训练该模型时的完整索引；或按独立来源补充素材后重建与训练。"
            f"\n{INDEPENDENT_HINT}",
        )
    if scope == "held_out_clips" and result.get("split_basis") == "recording_source":
        label = "录像来源组留出（原索引匹配）"
        guidance = "按索引中记录的原录像来源留出；不同索引不能直接当作同一次复验。"
    elif scope == "held_out_clips":
        label = "留出片段 ID（未核对原录像独立）"
        guidance = "相同片段编号不证明原始录像独立，请以训练报告及来源记录为准。"
    elif scope == "training_clips":
        label = "仅训练内自测（无独立验证）"
        guidance = INDEPENDENT_HINT
    else:
        label = "完整索引（非独立验证）"
        guidance = INDEPENDENT_HINT
    return VideoJobView(
        f"视觉检索 · {label} · {accuracy:.0%} · 相似度间隔 {margin:+.3f} · "
        f"{result.get('evaluated_pairs', result.get('pairs', 0))} 对样本",
        f"{guidance}\n{VISUAL_LIMIT}",
    )


def describe_video_smoke(report: dict) -> VideoJobView:
    """Translate the smoke report; never label sample results as user evidence."""
    if report.get("synthetic") is not True:
        raise ValueError("没有可确认的合成样例报告，未显示成绩。")
    rows = report.get("stages") or []
    completed = [_one_line(row.get("label") or row.get("stage"), 32)
                 for row in rows if row.get("ok") is True]
    summary = "已完成：" + (" → ".join(completed) if completed else "还没有完成阶段")
    boundary = "仅合成画面，不读取用户录像、不写正式训练输出；不是实战验证。"
    if report.get("cancelled") is True:
        return VideoJobView("合成样例已取消", f"{summary}\n{boundary}\n可以再次运行。")
    if report.get("ok") is not True:
        phase = next((str(row.get("label")) for row in rows
                      if row.get("stage") == report.get("failed_stage") and row.get("label")),
                     None)
        failure = _one_line(report.get("error") or "未收到失败详情。")
        status = f"合成样例未通过 · {phase}" if phase else "合成样例未通过"
        return VideoJobView(
            status, f"{summary}\n原因：{failure}\n{boundary}\n按提示修复后可重试。",
            error=True,
        )
    scope = ("合成来源组留出通过" if report.get("independent_holdout") is True
             else "没有独立来源验证")
    return VideoJobView(
        f"合成样例完成 · {scope}",
        f"{summary}\n{boundary}\n有真实授权素材后：选择本机清单，建立视觉索引。",
    )


def wrap_label(parent, text="", **kwargs):
    """Keep long status and path text inside its allocated training column."""
    from wwguide.ui.widgets import label

    widget = label(parent, text, wraplength=240, **kwargs)

    def fit(event):
        width = max(1, event.width - 2 * int(widget.cget("padx")) - 2)
        if int(widget.cget("wraplength")) != width:
            widget.configure(wraplength=width)

    widget.bind("<Configure>", fit, add="+")
    return widget


def build_hud_review(dialog, report_path, segments, frames, close) -> None:
    """Present the saved review rows and keep their full references selectable."""
    import tkinter as tk
    from tkinter import font, ttk

    from wwguide.ui import theme
    from wwguide.ui.art import Glyph
    from wwguide.ui.widgets import Card, button, label

    outer = tk.Frame(dialog, bg=theme.BG, padx=12, pady=10)
    outer.pack(fill="both", expand=True)
    outer.columnconfigure(0, weight=1)
    outer.rowconfigure(1, weight=1)

    header = Card(outer, padding=9, bg=theme.PANEL_2, border=theme.BORDER_LIGHT)
    header.grid(row=0, column=0, sticky="ew", pady=(0, 8))
    Glyph(header.body, "training", bg=header.bg, fg=theme.CYAN, size=24).pack(
        side="left", anchor="n", padx=(1, 10))
    heading = tk.Frame(header.body, bg=header.bg)
    heading.pack(side="left", fill="x", expand=True)
    label(heading, "HUD 预测复核", size=13, weight="bold", bg=header.bg).pack(anchor="w")
    wrap_label(
        heading,
        "按无标签状态预测误差排序，用于定位阶段转换、菜单遮挡或识别异常。"
        "连续段合并相邻高误差帧，时间来自原视频。",
        size=8, fg=theme.FG_SOFT, bg=header.bg).pack(fill="x", pady=(2, 0))
    label(heading, "复核结果不是动作或奖励标签。",
          size=8, fg=theme.ORANGE, bg=header.bg).pack(anchor="w", pady=(2, 0))

    style = ttk.Style(dialog)
    style.configure("Review.TNotebook", background=theme.BG, bordercolor=theme.BORDER)
    style.configure(
        "Review.TNotebook.Tab", background=theme.PANEL_2, foreground=theme.FG_SOFT,
        padding=(11, 5), font=theme.font(9))
    style.map("Review.TNotebook.Tab",
              background=[("selected", theme.ACCENT_DARK), ("active", theme.PANEL_3)],
              foreground=[("selected", theme.ACCENT)])
    style.configure(
        "Review.Horizontal.TScrollbar", background=theme.BORDER_LIGHT, troughcolor=theme.BG,
        bordercolor=theme.BG, arrowcolor=theme.MUTED, relief="flat")
    notebook = ttk.Notebook(outer, style="Review.TNotebook")
    notebook.grid(row=1, column=0, sticky="nsew")
    notebook.enable_traversal()

    footer = Card(outer, padding=9)
    footer.grid(row=2, column=0, sticky="ew", pady=(8, 0))
    footer.body.columnconfigure(1, weight=1)
    reference = tk.StringVar(dialog)
    for row, title in enumerate(("帧引用", "复核报告")):
        label(footer.body, title, size=8, fg=theme.MUTED, bg=footer.bg).grid(
            row=row, column=0, sticky="w", padx=(0, 8), pady=2)
        entry = tk.Entry(
            footer.body, width=1,
            readonlybackground=theme.FIELD, fg=theme.FG, font=theme.font(8),
            relief="flat", highlightthickness=1, highlightbackground=theme.BORDER,
            highlightcolor=theme.FOCUS_RING, takefocus=True)
        if row == 0:
            entry.configure(textvariable=reference)
        else:
            entry.insert(0, str(report_path))
        entry.configure(state="readonly")
        entry.grid(row=row, column=1, sticky="ew", ipady=2, pady=2)
    button(footer.body, "关闭", close, kind="primary", padx=14, pady=5).grid(
        row=0, column=2, rowspan=2, padx=(10, 0))

    tables = {}
    heading_font = font.Font(dialog, font=theme.font(9, "bold"))

    def show_reference(_event=None):
        tree = tables.get(notebook.select())
        selected = tree.selection() if tree is not None else ()
        reference.set(tree.set(selected[0], "ref") if selected else "—")

    def add_table(title, columns, headings, widths, values, empty_text):
        tab = tk.Frame(notebook, bg=theme.PANEL, padx=6, pady=5)
        notebook.add(tab, text=f"{title}（{len(values)}）")
        tab.columnconfigure(0, weight=1)
        tab.rowconfigure(1, weight=1)
        if not values:
            label(tab, empty_text, size=9, fg=theme.MUTED, bg=theme.PANEL).grid(
                row=0, column=0, sticky="w", pady=(0, 4))
        tree = ttk.Treeview(
            tab, columns=columns, show="headings", height=6,
            style="Workbench.Treeview", selectmode="browse")
        widths = tuple(max(width, heading_font.measure(heading) + 20)
                       for heading, width in zip(headings, widths))
        for name, heading, width in zip(columns, headings, widths):
            tree.heading(name, text=heading)
            tree.column(name, width=width, minwidth=width, stretch=False, anchor="w")

        def fit_columns(event):
            # Keep short time and error fields readable; give long identifiers
            # and references the remaining space.
            extra = max(0, event.width - sum(widths) - 4)
            clip_extra = extra // 3
            tree.column("clip", width=widths[0] + clip_extra)
            tree.column("ref", width=widths[-1] + extra - clip_extra)

        vertical = ttk.Scrollbar(
            tab, orient="vertical", command=tree.yview,
            style="Workbench.Vertical.TScrollbar", takefocus=False)
        horizontal = ttk.Scrollbar(tab, orient="horizontal", command=tree.xview,
                                   style="Review.Horizontal.TScrollbar", takefocus=False)
        tree.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        tree.grid(row=1, column=0, sticky="nsew")
        vertical.grid(row=1, column=1, sticky="ns")
        horizontal.grid(row=2, column=0, sticky="ew")
        tree.bind("<Configure>", fit_columns, add="+")
        tree.bind("<<TreeviewSelect>>", show_reference, add="+")
        tables[str(tab)] = tree
        for row in values:
            tree.insert("", "end", values=row)
        if values:
            first = tree.get_children()[0]
            tree.focus(first)
            tree.selection_set(first)

    add_table(
        "连续段", ("clip", "start", "end", "frames", "mse", "ref"),
        ("片段", "起始秒", "结束秒", "帧数", "峰值 MSE", "起始帧引用"),
        (106, 72, 72, 54, 90, 164), segments, "本报告没有需要复核的连续段。")
    add_table(
        "单帧", ("clip", "time", "index", "mse", "ref"),
        ("片段", "秒", "全局帧索引", "预测 MSE", "帧引用"),
        (106, 75, 100, 90, 164), frames, "本报告没有需要复核的单帧。")
    notebook.bind("<<NotebookTabChanged>>", show_reference, add="+")
    show_reference()
    notebook.focus_set()
