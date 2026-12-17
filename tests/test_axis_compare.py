"""Read-only semantic comparison using local, user-facing formats and commands."""
import json
from dataclasses import replace

from tests.test_axis_team_repair import cli, fixture_axis
from wwguide.custom_axis import (add_axis_step, compare_axes, new_axis, remap_axis_team,
                                 save_axis_file, save_community_axes, update_axis_step)
from wwguide.roster.loader import load_roster


def test_cross_format_semantics_equal_despite_serialization(tmp_path):
    axis = fixture_axis()
    source = tmp_path / "原轴.json"
    other = tmp_path / "同轴.csv"
    text = tmp_path / "同轴.axis"
    save_axis_file(axis, source)
    for path in (other, text):
        save_axis_file(axis, path)
        before = path.read_bytes()
        result = cli("compare", source, path, "--json")
        assert result.returncode == 0, result.stderr
        report = json.loads(result.stdout)
        assert report["identical"] and not report["axis_fields"]
        assert path.read_bytes() == before


def test_compare_corrected_members_by_explicit_index(tmp_path):
    axis = fixture_axis()
    other = new_axis("不同成员", ["jinhsi"])
    original = tmp_path / "合集.json"
    target = tmp_path / "校正合集.json"
    save_community_axes([other, axis], original)
    corrected = remap_axis_team(axis, {"slot-1": "jinhsi"}, roster=load_roster())
    save_community_axes([other, corrected], target)
    original_bytes, target_bytes = original.read_bytes(), target.read_bytes()
    missing_index = cli("compare", original, target, "--index", "2")
    assert missing_index.returncode == 2 and "--against-index" in missing_index.stderr
    result = cli("compare", original, target, "--index", "2", "--against-index", "2", "--json")
    assert result.returncode == 1, result.stderr
    report = json.loads(result.stdout)
    assert report["slots"] == [{"hud_slot": 3, "before": "slot-1", "after": "jinhsi"}]
    assert report["steps_changed"][0]["fields"] == [
        {"field": ["char_id"], "change": "changed", "before": "slot-1", "after": "jinhsi"}]
    assert not report["steps_removed"] and not report["steps_added"]
    assert not report["relative_order_changed"] and not report["identity_warnings"]
    assert original.read_bytes() == original_bytes and target.read_bytes() == target_bytes


def test_report_notices_wrong_member_and_lost_fields(tmp_path):
    original = add_axis_step(fixture_axis(), op="wait")
    original = update_axis_step(original, 0, {"timeline": {"lock_end": 0.31}})
    original.source["axis_id"] = "external-123"
    original.metadata["extra"] = {"v": None, "keep": 4}
    changed = replace(original, name="另一条轴", source={"axis_id": "external-456"},
                      metadata={"extra": {"keep": 4}}, loop_from=0, loop_count=None)
    changed.steps = [
        replace(original.steps[1], key="q", delay=0.13, timeline=None),
        replace(original.steps[0], timeline=None),
        replace(original.steps[2], id="inserted", duration=0.7),
    ]
    report = compare_axes(original, changed)
    assert not report["identical"]
    assert report["relative_order_changed"]
    assert report["steps_removed"][0]["id"] == original.steps[2].id
    assert report["steps_added"][0]["id"] == "inserted"
    assert len(report["identity_warnings"]) == 2
    by_id = {row["id"]: row for row in report["steps_changed"]}
    assert {c["field"][0] for c in by_id["s1"]["fields"]} == {"timeline"}
    assert {c["field"][0] for c in by_id["s2"]["fields"]} == {"key", "delay"}
    changes = {tuple(c["field"]): c for c in report["axis_fields"]}
    assert changes["loop_count",]["after"] is None
    assert changes["metadata", "extra", "v"] == {
        "field": ["metadata", "extra", "v"], "change": "removed", "before": None}

    p1, p2 = tmp_path / "before.json", tmp_path / "after.json"
    save_axis_file(original, p1)
    save_axis_file(changed, p2)
    display = cli("compare", p1, p2)
    assert display.returncode == 1
    for label in ("请核对", "相对顺序", "按键", "动作前等待", "时间窗", "循环轮数", "附加数据.extra.v"):
        assert label in display.stdout


def test_insertion_does_not_claim_existing_steps_reordered():
    original = fixture_axis()
    third = replace(original.steps[0], id="added-zero")
    repaired = replace(original, steps=[third, *original.steps])
    report = compare_axes(original, repaired)
    assert not report["relative_order_changed"]
    assert report["steps_added"][0]["position"] == 1


def test_main_entrypoint_and_nested_boolean_value(tmp_path, capsys):
    from wwguide.custom_axis import main

    before = new_axis("资料交接", ["jinhsi"])
    before.metadata["list"] = [{"flag": True}]
    after = replace(before, metadata={"list": [{"flag": 1}]})
    p1, p2 = tmp_path / "a.json", tmp_path / "b.json"
    save_axis_file(before, p1)
    save_axis_file(after, p2)
    assert main(["compare", str(p1), str(p2), "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["axis_fields"][0]["field"] == ["metadata", "list"]
    assert main(["compare", str(p1), str(p2), "--index", "6"]) == 2
    assert "必须介于" in capsys.readouterr().err
