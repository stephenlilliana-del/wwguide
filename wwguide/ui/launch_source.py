"""Read-only presentation of the workbench's existing launch choices."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class StartSource:
    headline: str
    detail: str
    blocked: bool = False


def _short(text: str, limit: int = 50) -> str:
    single = " ".join(str(text).split())
    return single if len(single) <= limit else single[:limit - 1] + "…"


def describe_start_source(*, auto_input: bool, manual_team: tuple[str, ...] | None,
                          manual_error: str = "", axis_name: str | None = None,
                          axis_requested: bool = False,
                          collection: tuple[int, int] | None = None,
                          model_name: str | None = None, static_frame: bool = False) -> StartSource:
    """Explain the input source, without predicting or changing runtime recognition.

    A None manual team is the live recognition choice; an empty tuple is a
    manual selection that has not passed the workbench's normal team check.
    """
    mode = "自动打出" if auto_input else "只提示"
    if axis_requested and axis_name is None:
        return StartSource(
            f"{mode} · 指定轴未载入，暂不能启动",
            "请重新导入并选择一条有效的轴，或在「轴编排」清除自定义轴。", True)
    if static_frame and (auto_input or model_name):
        return StartSource(
            f"{mode} · 静态图片只允许预览",
            "当前为图片预览，不会发键。请关掉自动打出，并在不加载实时策略的情况下使用图片预览。",
            True)
    if axis_name is not None:
        collection_label = f" · 合集 {collection[0]}/{collection[1]}" if collection else ""
        axis_label = f"自定义轴：{_short(axis_name)}{collection_label}"
        if model_name:
            return StartSource(
                f"{mode} · 自定义轴与实时策略冲突",
                f"{axis_label}；模型：{_short(model_name)}。二者不能同时启动。"
                "要用模型，可在「轴编排」清除轴；要用自定义轴，可在「训练数据」的实时策略区点「清除选择」。",
                True)
        behavior = "按选中轴执行，使用轴内阵容。" if auto_input else "只显示选中轴的提示，不发送按键。"
        return StartSource(f"{mode} · {axis_label}", behavior)
    if model_name and not auto_input:
        return StartSource(
            f"只提示 · 已选实时策略：{_short(model_name)}",
            "当前组合不能启动；模型需要开启自动打出。要只看提示，请在「训练数据」的实时策略区点「清除选择」。",
            True)
    if manual_team == ():
        target = f"实时策略：{_short(model_name)}" if model_name else "自动排轴（手选阵容）"
        return StartSource(
            f"{mode} · {target} · 暂不能启动",
            manual_error or "请在「阵容」选择至少一位角色，且不要重复。", True)

    if manual_team is None:
        team_mode = "画面识别"
        team_detail = "启动后识别实际阵容；检测到有角色的头像位还没认出是谁时，会等识别。"
    else:
        team_mode = "手选阵容"
        team_detail = f"使用你选的阵容：{' / '.join(_short(name, 22) for name in manual_team)}。"
    if model_name:
        return StartSource(
            f"自动打出 · 实时策略：{_short(model_name)}",
            f"自动动作由模型决定，不按自动排轴发键。{team_detail}")
    if static_frame:
        mode = "只提示（图片预览）"
    behavior = "" if auto_input else "只显示提示，不发送按键。"
    return StartSource(f"{mode} · 自动排轴（{team_mode}）", team_detail + behavior)
