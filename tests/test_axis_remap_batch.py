import json
from dataclasses import replace

import pytest

from tests.test_axis_exchange import community_backup
from tests.test_axis_team_repair import cli, fixture_axis
from wwguide.custom_axis import (AxisError, _resolve_target_id, load_axes_file,
                                 new_axis, preflight_axis_file, save_community_axes)
from wwguide.roster.loader import Roster, load_roster


def test_remap_batch_preview_save_and_reopen(tmp_path):
    original = [fixture_axis(), new_axis("未选择的轴", ["slot-2"]),
                new_axis("另一个待修轴", ["slot-3"])]
    source = tmp_path / "原始合集.json"
    output = tmp_path / "校正合集.json"
    save_community_axes(original, source)
    before = source.read_bytes()
    options = ("remap-batch", source, "--replace", "3:slot-3=散华",
               "--replace", "1:slot-1=今汐", "--json")

    preview = cli(*options)
    assert preview.returncode == 0, preview.stderr
    result = json.loads(preview.stdout)
    assert result["written"] is False
    assert [row["selected"] for row in result["members"]] == [True, False, True]
    assert result["members"][0]["changes"] == [
        {"hud_slot": 3, "from": "slot-1", "to": "jinhsi"}]
    assert result["members"][1]["status"] == "blocked"
    assert "slot-2" in result["members"][1]["blockers"][0]
    assert list(tmp_path.iterdir()) == [source]

    saved = cli(*options, "--output", output)
    assert saved.returncode == 0, saved.stderr
    assert json.loads(saved.stdout)["written"] is True
    axes, warnings = load_axes_file(output)
    assert not warnings and [axis.name for axis in axes] == [axis.name for axis in original]
    assert axes[1].to_dict() == original[1].to_dict()
    assert axes[0].loop_from == 1 and axes[0].loop_count == 4
    assert axes[0].slots == original[0].slots
    assert axes[0].source == original[0].source and axes[0].metadata == original[0].metadata
    assert [step.to_dict() for step in axes[0].steps] == [
        {**step.to_dict(), "char_id": actor}
        for step, actor in zip(original[0].steps, ["jinhsi", "sanhua"])]
    assert axes[2].team == ["sanhua"]
    repro = preflight_axis_file(output, load_roster())
    assert [row["status"] for row in repro["members"]] == ["review", "blocked", "review"]
    assert source.read_bytes() == before
    snapshot = output.read_bytes()
    later = cli(*options, "--output", output)
    assert later.returncode == 2 and "输出文件已存在" in later.stderr
    assert output.read_bytes() == snapshot
    assert cli(*options, "--output", source).returncode == 2
    assert source.read_bytes() == before


@pytest.mark.parametrize(("specs", "error"), [
    (["slot-1=jinhsi"], "格式"),
    (["6:slot-1=jinhsi"], "超出范围"),
    (["1:no-such-old=jinhsi"], "原角色不在队伍"),
    (["1:slot-1=unknown"], "没有目标角色"),
    (["1:slot-1=sanhua"], "重复角色"),
    (["1:slot-1=jinhsi", "1:slot-1=sanhua"], "多次"),
    (["1:slot-1=jinhsi", "2:slot-2=sanhua"], "映射不完整"),
])
def test_failed_mapping_never_commits_partial_output(tmp_path, specs, error):
    first = fixture_axis()
    second = new_axis("有两个角色未匹配", ["slot-2", "slot-3"])
    source = tmp_path / "b.json"
    destination = tmp_path / "new" / "out.json"
    save_community_axes([first, second], source)
    original = source.read_bytes()
    args = ["remap-batch", source, "--output", destination]
    for spec in specs:
        args.extend(("--replace", spec))
    result = cli(*args)
    assert result.returncode == 2 and error in result.stderr
    assert source.read_bytes() == original and not destination.parent.exists()


def test_community_backup_must_convert_all_members(tmp_path):
    payload = community_backup()
    teams = json.loads(payload["data"]["wuwa-rotation-saved-teams"])
    teams[0]["slots"][0]["character"]["id"] = "unknown-import"
    payload["data"]["wuwa-rotation-saved-teams"] = json.dumps(teams)
    source = tmp_path / "社区备份.json"
    source.write_text(json.dumps(payload), encoding="utf-8")
    output = tmp_path / "本地合集.json"
    args = ["remap-batch", source, "--replace", "1:unknown-import=今汐", "--output", output]
    result = cli(*args)
    assert result.returncode == 0, result.stderr
    axes, _ = load_axes_file(output, load_roster())
    assert axes[0].team == ["jinhsi", "sanhua"]
    assert axes[0].source["team_number"] == axes[0].source["axis_number"] == 1

    teams[0]["axes"].append({"name": "空条目", "entries": []})
    payload["data"]["wuwa-rotation-saved-teams"] = json.dumps(teams)
    source.write_text(json.dumps(payload), encoding="utf-8")
    malformed_out = tmp_path / "不该写入.json"
    rejected = cli(*args[:-1], malformed_out)
    assert rejected.returncode == 2
    assert "不能完整转换" in rejected.stderr and "第 2 条轴" in rejected.stderr
    assert not malformed_out.exists()


def test_alias_collision_requires_exact_id():
    roster = load_roster()
    one, two = roster.chars["jinhsi"], roster.chars["sanhua"]
    roster = Roster(chars={one.id: replace(one, name_cn="同名"),
                           two.id: replace(two, name_cn="同名")})
    with pytest.raises(AxisError, match="不唯一"):
        _resolve_target_id(roster, "同名")
    assert _resolve_target_id(roster, "jinhsi") == "jinhsi"
