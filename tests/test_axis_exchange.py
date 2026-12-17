import json

import pytest

from wwguide.custom_axis import (AxisError, community_backup_to_axes,
                                 load_axes_file, save_community_axes)
from wwguide.roster.loader import load_roster


def test_axis_editor_add_update_move_remove_and_validate():
    from wwguide.custom_axis import (add_axis_step, move_axis_step, new_axis,
                                     remove_axis_step, update_axis_step)

    axis = new_axis("训练场测试", ["jinhsi", "sanhua"])
    assert len(axis.steps) == 1 and axis.steps[0].op == "attack"
    axis = add_axis_step(axis, op="技能", char_id="sanhua")
    assert [step.op for step in axis.steps] == ["attack", "skill"]
    assert axis.steps[1].slot == 1 and axis.steps[1].key == "e"
    axis = update_axis_step(axis, 1, {
        "duration": 1.25, "delay": 0.2, "repeat": 2,
        "condition": "skill_ready", "confidence": "low", "note": "待校正",
    })
    assert axis.steps[1].duration == 1.25 and axis.steps[1].repeat == 2
    assert axis.steps[1].condition == "skill_ready"
    axis = move_axis_step(axis, 1, -1)
    assert [step.char_id for step in axis.steps] == ["sanhua", "jinhsi"]
    axis = remove_axis_step(axis, 0)
    assert len(axis.steps) == 1
    with pytest.raises(AxisError):
        remove_axis_step(axis, 0)
    with pytest.raises(AxisError):
        update_axis_step(axis, 0, {"duration": float("nan")})
    with pytest.raises(AxisError):
        update_axis_step(axis, 0, {"op": "teleport"})
    with pytest.raises(AxisError):
        add_axis_step(axis, char_id="unknown")
    from wwguide.custom_axis import update_axis_settings
    axis = add_axis_step(axis, op="skill")
    axis = update_axis_settings(axis, name="循环测试", loop_from=1,
                                loop_count=3)
    assert axis.name == "循环测试"
    assert axis.loop_from == 1 and axis.loop_count == 3
    axis = update_axis_settings(axis, loop_from=None, loop_count=None)
    assert axis.loop_from is None and axis.loop_count is None
    with pytest.raises(AxisError):
        update_axis_settings(axis, loop_from=99)
    with pytest.raises(AxisError):
        update_axis_settings(axis, loop_count=0)
    axis = update_axis_step(axis, 0, {
        "timeline": {"hit_start": 0.1, "cancel_start": 0.4,
                     "lock_end": 0.3, "recovery_end": 0.6},
    })
    assert axis.steps[0].timeline is not None
    assert axis.steps[0].timeline.cancel_start == 0.4
    assert axis.steps[0].timeline.recovery_end == 0.6
    with pytest.raises(AxisError):
        update_axis_step(axis, 0, {"timeline": {"hit_start": -1.0}})


def community_backup():
    saved = [{
        "id": "team-1",
        "name": "测试队",
        "slots": [
            {"slotIndex": 0, "character": {"id": "jinhsi", "nameZhCn": "今汐"}},
            {"slotIndex": 1, "character": {"id": "sanhua", "nameZhCn": "散华"}},
            {"slotIndex": 2, "character": None},
        ],
        "axes": [{
            "id": "axis-1",
            "name": "输出轴",
            "entries": [
                {"id": "a", "slotIndex": 1, "block": {"label": "E"}},
                {"id": "b", "slotIndex": 0, "block": {"label": "R 惊龙破空"}},
                {"id": "c", "slotIndex": 0, "block": {"label": "普攻"}},
            ],
        }],
        "activeAxisId": "axis-1",
        "laneOrder": [0, 1, 2],
    }]
    return {
        "format": "wuwa-rotation-planner-backup",
        "version": 1,
        "exportedAt": "2026-12-17T00:00:00.000Z",
        "data": {
            "wuwa-rotation-saved-teams": json.dumps(saved, ensure_ascii=False),
        },
    }


def test_community_backup_imports_lanes_as_low_confidence_axis():
    axes, warnings = community_backup_to_axes(community_backup())
    assert len(axes) == 1
    assert axes[0].name == "测试队 · 输出轴"
    assert axes[0].team == ["jinhsi", "sanhua"]
    assert axes[0].slots == [0, 1]
    assert [step.label for step in axes[0].steps] == ["E", "R 惊龙破空", "普攻"]
    assert axes[0].steps[0].op == "skill"
    assert axes[0].steps[0].confidence == "medium"
    assert axes[0].steps[1].op == "wait"
    assert axes[0].steps[1].key == "none"
    assert axes[0].steps[1].confidence == "low"
    assert axes[0].steps[1].label == "R 惊龙破空"
    assert axes[0].metadata["requires_timing_review"] is True
    assert axes[0].warnings
    assert warnings == []


def test_community_backup_uses_lane_order_and_preserves_unknown_characters(tmp_path):
    payload = community_backup()
    saved = json.loads(payload["data"]["wuwa-rotation-saved-teams"])
    saved[0]["laneOrder"] = [1, 0, 2]
    saved[0]["slots"][0]["character"] = {"id": "future-character"}
    payload["data"]["wuwa-rotation-saved-teams"] = json.dumps(saved)
    path = tmp_path / "wuwa-rotation-backup.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    roster = load_roster("data/roster")

    axes, _warnings = load_axes_file(path, roster)
    axis = axes[0]
    assert axis.slots == [0, 1]
    assert axis.steps[1].char_id == "future-character"
    assert axis.steps[1].slot == 0
    assert any("future-character" in warning for warning in axis.warnings)


def test_community_backup_rejects_wrong_format_and_bad_saved_teams():
    with pytest.raises(AxisError):
        community_backup_to_axes({"format": "something-else", "version": 1})
    payload = community_backup()
    payload["data"]["wuwa-rotation-saved-teams"] = "{broken"
    with pytest.raises(AxisError, match="有效 JSON"):
        community_backup_to_axes(payload)


def test_bundle_round_trip_is_portable_and_can_hold_multiple_axes(tmp_path):
    first = community_backup_to_axes(community_backup())[0][0]
    second = first.__class__(
        name="第二条", team=list(first.team), slots=list(first.slots),
        steps=list(first.steps), loop_from=0)
    bundle = save_community_axes([first, second], tmp_path / "axes.json")

    loaded, warnings = load_axes_file(bundle)
    assert warnings == []
    assert [axis.name for axis in loaded] == ["测试队 · 输出轴", "第二条"]
    assert loaded[0].to_dict() == first.to_dict()
    assert loaded[1].to_dict() == second.to_dict()
