"""Inspect one explicitly provided local HUD screenshot without capturing or controlling."""

from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path

import cv2
import numpy as np

from wwguide.roster.loader import DEFAULT_DATA_DIR, load_roster
from wwguide.vision.identify import (MATCH_THRESHOLD, identify_team, match_slot,
                                     unidentified_slot_evidence)
from wwguide.vision.image_io import read_image
from wwguide.vision.layout import Layout
from wwguide.vision.portrait_refine import refine_portrait
from wwguide.vision.state import GameState, read_frame


FORMAT = "wwguide-party-check-v1"
COMPARISON_FORMAT = "wwguide-party-check-comparison-v1"
_PAIR_NOTE = "两张手工文件无法证明真实采集时序；本命令只作离线对照，不能启动会话。"
_EVIDENCE = {"active_ring": "在场高亮环", "numeric_plaque": "数字键牌",
             "key_and_element": "数字键与元素图标"}
_NOTE = "只检查一张截图，不能启动会话；校准候选至少需两张独立采集画面一致。"


def inspect_party(frame: np.ndarray, templates: list[tuple[str, np.ndarray]], *,
                  state: GameState | None = None,
                  rover_elements: dict[str, str] | None = None,
                  names: dict[str, str] | None = None) -> dict:
    """Return vision observations only. Never assert that an unmatched slot is empty."""
    if (frame is None or frame.ndim != 3 or frame.shape[2] != 3
            or frame.dtype != np.uint8 or not frame.size):
        raise ValueError("需要一张非空的彩色截图")
    height, width = frame.shape[:2]
    layout = Layout(width, height)
    rows = [{"slot": n + 1, "status": "not_checked", "normal": None,
             "occupancy": None, "nominal_score": None, "refined_candidate": None,
             "refine_rejection": None} for n in range(3)]
    report = {"format": FORMAT, "size": {"width": width, "height": height},
              "narrow_layout": layout.is_narrow, "hud_visible": None,
              "active_slot": None, "template_count": len(templates), "slots": rows,
              "ready_to_start": False, "note": _NOTE}
    if layout.is_narrow:
        report["status"] = "layout_unsupported"
        return report
    if state is None:
        state = read_frame(frame, layout)
    report["hud_visible"] = bool(state.hud_visible)
    report["active_slot"] = int(state.current_index + 1) if 0 <= state.current_index < 3 else None
    if not state.hud_visible:
        report["status"] = "hud_not_visible"
        return report
    found = identify_team(frame, layout, templates, rover_elements, state=state)
    valid = {} if found is None else dict(zip(found[1], found[0]))
    occupancy = unidentified_slot_evidence(frame, layout, list(valid), state)
    hits = {}
    names = names or {}
    for index, rect in enumerate(layout.char_boxes):
        row = rows[index]
        patch = frame[rect.as_slice()]
        if index in valid:
            cid = valid[index]
            row["normal"] = {"character_id": cid, "name": names.get(cid, cid)}
            row["status"] = "normal"
        elif index in occupancy:
            row["occupancy"] = occupancy[index]
            row["status"] = "occupied_unconfirmed"
        else:
            row["status"] = "no_evidence"
        if not templates or not patch.size:
            continue
        # Score is diagnostic only: hide the best nominal identity when it
        # did not actually pass the regular identification path.
        _, score = match_slot(patch, templates)
        row["nominal_score"] = round(score, 4)
        if index in occupancy and score < MATCH_THRESHOLD:
            hit = refine_portrait(frame, rect, templates, nominal_score=score)
            if hit is not None:
                hits[index] = hit
            else:
                row["refine_rejection"] = "strict_match_not_met"
        elif index in occupancy:
            row["refine_rejection"] = "nominal_identity_conflict"
    counts = Counter(hit.character_id for hit in hits.values())
    for index, hit in hits.items():
        row = rows[index]
        cid = hit.character_id
        if cid in valid.values() or counts[cid] > 1:
            row["refine_rejection"] = "duplicate_identity"
        elif cid.startswith("rover-"):
            row["refine_rejection"] = "ambiguous_rover_form"
        else:
            row["refined_candidate"] = {
                "character_id": cid, "name": names.get(cid, cid),
                "full_score": round(hit.full_score, 4), "center_score": round(hit.center_score, 4),
                "full_margin": round(hit.full_margin, 4), "center_margin": round(hit.center_margin, 4),
                "offset": {"x": hit.dx, "y": hit.dy}, "confirmed": False,
            }
    report["status"] = ("no_templates" if not templates else "needs_confirmation" if occupancy else
                        "normal_matches_only" if valid else "no_evidence")
    return report


def _print_report(report: dict) -> None:
    size = report["size"]
    hud_display = {None: "未检查", True: "可见", False: "不可见"}[report["hud_visible"]]
    print(f"{size['width']}×{size['height']}｜HUD：{hud_display}｜模板：{report['template_count']} 张")
    if report["narrow_layout"]:
        print("画面比 16:9 窄，右侧头像位置不可信，未尝试识别。")
    for row in report["slots"]:
        bits = [f"头像位 {row['slot']}"]
        if row["normal"] is not None:
            bits.append(f"常规模板：{row['normal']['name']}")
        elif row["occupancy"] is not None:
            bits.append(f"{_EVIDENCE[row['occupancy']]}｜占用但身份未确认")
        else:
            bits.append("未见足够证据（不等于空位）" if row["status"] == "no_evidence" else "未检查")
        if row["nominal_score"] is not None:
            bits.append(f"常规分 {row['nominal_score']:.4f}")
        candidate = row["refined_candidate"]
        if candidate is not None:
            bits.append(f"校准候选：{candidate['name']}（单帧，未确认）")
        elif row["occupancy"] and report["template_count"]:
            bits.append("没有可接受的校准候选")
        print("｜".join(bits))
    print(report["note"])


def _slot_identity(row: dict) -> dict | None:
    if row["normal"] is not None:
        return {**row["normal"], "source": "normal"}
    if row["refined_candidate"] is not None:
        hit = row["refined_candidate"]
        return {"character_id": hit["character_id"], "name": hit["name"],
                "source": "candidate_unconfirmed"}
    return None


def compare_party_checks(first: dict, second: dict, *, same_file: bool,
                         repeated_pixels: bool) -> dict:
    """Compare two saved observations without claiming a live confirmation."""
    geometry = (first["size"] == second["size"]
                and not (first["narrow_layout"] or second["narrow_layout"]))
    blockers = []
    if same_file:
        blockers.append("same_file")
    if repeated_pixels:
        blockers.append("repeated_pixels")
    if not geometry:
        blockers.append("different_or_unsupported_geometry")
    if not (first["hud_visible"] and second["hud_visible"]):
        blockers.append("hud_not_visible")
    if not all(any(row["normal"] is not None for row in report["slots"])
               for report in (first, second)):
        blockers.append("missing_normal_anchor")
    rows = []
    for a, b in zip(first["slots"], second["slots"]):
        left, right = _slot_identity(a), _slot_identity(b)
        if left is not None and right is not None:
            reason = ("agreement" if left["character_id"] == right["character_id"]
                      else "identity_changed")
        elif a["status"] == "not_checked" or b["status"] == "not_checked":
            reason = "slot_not_checked"
        elif left is not None:
            reason = "unconfirmed_on_second"
        elif right is not None:
            reason = "unconfirmed_on_first"
        elif a["occupancy"] is not None or b["occupancy"] is not None:
            reason = "occupied_without_identity"
        else:
            reason = "no_evidence_on_either_side"
        rows.append({"slot": a["slot"], "first_identity": left, "second_identity": right,
                     "first_evidence": a["occupancy"], "second_evidence": b["occupancy"],
                     "reason": reason})
    differences = [row["slot"] for row in rows if row["reason"] not in
                   ("agreement", "no_evidence_on_either_side")]
    if differences:
        blockers.append("slot_disagreement")
    has_candidates = all(any(row["refined_candidate"] is not None for row in item["slots"])
                         for item in (first, second))
    if blockers:
        status = "not_reproduced"
    elif has_candidates:
        status = "consistent_candidate_proposals"
    else:
        status = "consistent_identity_mapping"
    return {"format": COMPARISON_FORMAT, "status": status, "geometry_consistent": geometry,
            "same_file": same_file, "repeated_pixels": repeated_pixels,
            "ready_to_start": False, "capture_timing_verified": False,
            "blockers": blockers, "divergent_slots": differences, "slots": rows,
            "first_check": first, "second_check": second, "note": _PAIR_NOTE}


def _print_comparison(report: dict) -> None:
    status = {
        "not_reproduced": "未能离线复现双帧一致",
        "consistent_candidate_proposals": "两图的校准提案一致（仅离线）",
        "consistent_identity_mapping": "两图身份映射一致（未复现两次校准提案）",
    }
    labels = {
        "same_file": "两次指定的是同一文件",
        "repeated_pixels": "两张图解码像素相同，不能当作两次不同观测",
        "different_or_unsupported_geometry": "画面尺寸不同或头像坐标不可靠",
        "hud_not_visible": "至少一张未检测到标准 HUD",
        "missing_normal_anchor": "至少一张没有通过常规模板识别的角色",
        "slot_disagreement": "有头像位身份不同或缺少确认",
        "agreement": "角色一致",
        "identity_changed": "角色不同",
        "slot_not_checked": "至少一侧未检查",
        "unconfirmed_on_first": "第一张未确认",
        "unconfirmed_on_second": "第二张未确认",
        "occupied_without_identity": "看到占用，仍无可接受身份",
        "no_evidence_on_either_side": "两图均无充分线索，不等于空位",
    }
    one, two = report["first_check"]["size"], report["second_check"]["size"]
    print(f"第一张 {one['width']}×{one['height']}｜第二张 {two['width']}×{two['height']}")
    print(status[report["status"]])
    for blocker in report["blockers"]:
        print(f"  {labels[blocker]}")
    for item in report["slots"]:
        descriptions = []
        for side in ("first", "second"):
            identity = item[f"{side}_identity"]
            evidence = item[f"{side}_evidence"]
            if identity is None:
                descriptions.append(_EVIDENCE.get(evidence, "未认出"))
            else:
                suffix = "（未确认候选）" if identity["source"] == "candidate_unconfirmed" else ""
                descriptions.append(identity["name"] + suffix)
        print(f"头像位 {item['slot']}｜{descriptions[0]} → {descriptions[1]}｜{labels[item['reason']]}")
    print(report["note"])


def _local_path(value: str) -> Path:
    if "://" in value or value.startswith(("\\\\", "//")) or "\0" in value:
        raise ValueError("只接受本机截图或模板目录，不接收网络地址")
    path = Path(value).resolve()
    if str(path).startswith(("\\\\", "//")):
        raise ValueError("只接受本机截图或模板目录，不接收网络地址")
    return path


def _safe_image(path: Path) -> np.ndarray | None:
    try:
        return read_image(path) if path.is_file() else None
    except (cv2.error, ValueError, OSError):
        return None


def _read_templates(directory: Path) -> list[tuple[str, np.ndarray]]:
    templates = []
    if directory.is_dir():
        for path in sorted(directory.glob("char_*.png")):
            resolved = path.resolve()
            try:
                resolved.relative_to(directory)
            except ValueError:
                continue  # never follow a template link outside this directory
            frame = _safe_image(resolved)
            if frame is not None:
                cid = path.stem.removeprefix("char_").removesuffix("_off")
                templates.append((cid, frame))
    return templates


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="只读体检一张本地 HUD 截图；不采集、不操作游戏")
    parser.add_argument("screenshot", nargs="?", metavar="本机截图")
    parser.add_argument("--against", metavar="第二张截图", help="只读离线对照，不确认真实采集时序")
    parser.add_argument("--templates", metavar="目录", help="模板目录，默认项目 data/templates")
    parser.add_argument("--json", action="store_true", help="输出版本化 JSON，不含本机路径")
    args = parser.parse_args(argv)
    if not args.screenshot:
        parser.print_help()
        return 2

    output_format = COMPARISON_FORMAT if args.against is not None else FORMAT

    def error(message: str) -> int:
        if args.json:
            print(json.dumps({"format": output_format, "ready_to_start": False, "error": message},
                             ensure_ascii=False))
        else:
            print(f"截图体检失败：{message}")
        return 2

    try:
        source = _local_path(args.screenshot)
        against = _local_path(args.against) if args.against is not None else None
        frame = _safe_image(source)
        other = _safe_image(against) if against is not None and source != against else frame
        same_file = against is not None and source == against
        if against is not None and not same_file and frame is not None and other is not None:
            try:
                same_file = source.samefile(against)
            except OSError:
                same_file = False
        directory = _local_path(str(args.templates or DEFAULT_DATA_DIR / "templates"))
    except ValueError as exc:
        return error(str(exc))
    except OSError:
        return error("无法访问指定的本机文件")
    if frame is None:
        return error("无法读取截图；请指定有效的本机图片文件")
    if against is not None and other is None:
        return error("无法读取第二张截图；请指定有效的本机图片文件")
    try:
        templates = _read_templates(directory)
        roster = load_roster()
        rover_elements = {c.element: c.id for c in roster.all() if c.id.startswith("rover-")}
        names = {c.id: c.display for c in roster.all()}
        report = inspect_party(frame, templates, rover_elements=rover_elements, names=names)
        if against is not None:
            repeated_pixels = bool(np.array_equal(frame, other))
            other_report = report if repeated_pixels else inspect_party(
                other, templates, rover_elements=rover_elements, names=names)
            report = compare_party_checks(report, other_report, same_file=same_file,
                                          repeated_pixels=repeated_pixels)
    except (OSError, cv2.error, ValueError):
        return error("截图或模板无法处理；请检查图片格式、尺寸与模板文件")
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    elif against is not None:
        _print_comparison(report)
    else:
        _print_report(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
