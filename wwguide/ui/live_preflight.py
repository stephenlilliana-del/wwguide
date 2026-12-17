"""Privacy-preserving rendering of the shared read-only live-training plan."""
from collections import Counter

from wwguide.ui.video_training import VideoJobView


_SCOPES = {
    "held_out_recording_sessions": "按不同会话 ID 留出；不证明内容未复制，也未评估泛化。",
    "grouped_unverified_origin": "按组切分，但含来源不明的旧文件，不能证明独立。",
    "within_recording_session": "同一录制会话内切分，不是独立留出。",
    "within_legacy_input": "同一个旧文件内切分，来源不明，不是独立留出。",
    "none": "没有留出验证。",
}
_EXCLUSIONS = {
    "wait_only": "全等待",
    "no_eligible_samples": "无合格样本",
    "unverified_actions_only": "无已确认动作",
}
_NO_HOLDOUT_REASONS = {
    "too_few_samples": "可用样本太少。",
    "one_split_has_only_wait": "候选训练/验证一侧只有等待，未划出验证集。",
    "no_trainable_actions": "没有可用的非等待动作。",
    "disabled": "未开启留出。",
}


def describe_live_preflight(report: dict) -> VideoJobView:
    if report.get("dry_run") is not True or report.get("schema_version") != 1:
        raise ValueError("无法解读只读体检报告；没有执行训练。")
    retained = report["retained"]
    training = report["training"]
    validation = report["validation"]
    # Only render aggregate counts and a fixed vocabulary, never file names,
    # session IDs, key telemetry, raw rows, or model data.
    actions = retained["nonwait_samples"]
    header = f"体检完成 · {actions} 条可用非等待动作" if actions else "体检完成 · 无可用非等待动作"
    lines = [
        f"已选 {report['input_files']} 个文件 · 保留等待 {retained['wait_samples']} 条。"
        "默认排除未验证提示，不按队伍筛选。",
        f"剔除 {report['skipped_samples']} 条（损坏 {report['skipped_invalid_lines']}、"
        f"逐条筛选 {report['skipped_row_filters']}、会话筛选 {report['skipped_session_filters']}）。",
    ]
    excluded = Counter(row["reason"] for row in report["excluded_sessions"])
    if excluded:
        reasons = "、".join(f"{_EXCLUSIONS.get(reason, '其他')} {count} 个"
                           for reason, count in sorted(excluded.items()))
        lines.append(f"排除会话：{reasons}。")
    scope = validation["scope"]
    text = _SCOPES.get(scope, "验证范围未确认。")
    if scope == "none":
        text += _NO_HOLDOUT_REASONS.get(validation["reason"], "")
    lines.append(
        f"验证范围：{text} 训练候选 {training['nonwait_samples']} 条非等待，"
        f"验证候选 {validation['nonwait_samples']} 条非等待。"
    )
    if retained["legacy_file_groups"] and scope not in {"grouped_unverified_origin", "within_legacy_input"}:
        lines.append(f"保留样本中有 {retained['legacy_file_groups']} 个缺少会话 ID 的旧来源组，无法确认来源独立。")
    lines.append(
        "仅做数据体检，未训练、未创建模型，不代表样本已够用。"
        if actions else "只有等待或被剔除的数据不能训练动作；未训练、未创建模型。"
    )
    return VideoJobView(header, "\n".join(lines))
