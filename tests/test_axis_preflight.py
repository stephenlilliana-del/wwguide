"""Exercises preflight through the actual command line, without entering play."""
import json

from tests.test_axis_exchange import community_backup
from tests.test_axis_team_repair import cli
from wwguide.custom_axis import (add_axis_step, new_axis, save_axis_file,
                                 update_axis_settings, update_axis_step)


def make_ready():
    return update_axis_step(new_axis("测试", ["jinhsi"]), 0, {"confidence": "high"})


def run_report(*inputs):
    result = cli("preflight", *inputs, "--json")
    return result, json.loads(result.stdout)["files"]


def test_bundle_reports_original_member_positions_without_mutation(tmp_path):
    good = make_ready()
    broken = good.to_dict()
    broken["steps"][0]["duration"] = -2
    waiting = update_axis_step(good, 0, {"op": "wait"})
    future = new_axis("新角色", ["slot-3"], slots=[2])
    source = tmp_path / "多轴.json"
    source.write_text(json.dumps({
        "format": "wwguide-local-axis-bundle",
        "schema_version": 2,
        "axes": [broken, good.to_dict(), waiting.to_dict(), future.to_dict()],
    }, ensure_ascii=False), encoding="utf-8")
    before = source.read_bytes()

    result, [file] = run_report(source)
    assert result.returncode == 2
    assert [row["member"] for row in file["members"]] == [1, 2, 3, 4]
    assert file["status"] == "invalid" and "正常导入" in file["error"]
    bad_row, ready, blocked, unknown = file["members"]
    assert bad_row["status"] == "invalid" and "duration" in bad_row["error"]
    assert ready["status"] == "ready" and ready["input_steps"] == 1
    assert blocked["status"] == "blocked" and "只有等待" in blocked["blockers"][0]
    assert unknown["status"] == "blocked" and "slot-3" in unknown["blockers"][0]
    assert unknown["team"] == [{"id": "slot-3", "hud_slot": 3}]
    assert source.read_bytes() == before
    assert list(tmp_path.iterdir()) == [source]


def test_community_report_distinguishes_skipped_and_review_steps(tmp_path):
    payload = community_backup()
    teams = json.loads(payload["data"]["wuwa-rotation-saved-teams"])
    teams[0]["axes"].insert(0, False)
    teams[0]["axes"].append({"name": "空轴", "entries": []})
    payload["data"]["wuwa-rotation-saved-teams"] = json.dumps(teams)
    source = tmp_path / "community.backup"
    source.write_text(json.dumps(payload), encoding="utf-8")
    before = source.read_bytes()

    result, [file] = run_report(source)
    assert result.returncode == 2
    assert file["format"] == "community-backup" and file["status"] == "invalid"
    assert len(file["warnings"]) == 2
    assert "第 1 条轴" in file["warnings"][0] and "不是对象" in file["warnings"][0]
    assert "第 3 条轴" in file["warnings"][1] and "动作块列表" in file["warnings"][1]
    [row] = file["members"]
    assert row["source_position"] == {"team": 1, "axis": 2} and row["member"] == 1
    assert row["status"] == "review" and row["input_steps"] == 2
    assert row["no_input_review_steps"] == [2] and row["estimated_steps"] == [1, 2, 3]
    assert source.read_bytes() == before


def test_brief_console_includes_review_steps_and_review_exit_code(tmp_path):
    file = tmp_path / "正常待校对.backup"
    file.write_text(json.dumps(community_backup()), encoding="utf-8")
    result = cli("preflight", file)
    assert result.returncode == 1
    assert "建议校正" in result.stdout and "无按键/占位：第 2 步" in result.stdout


def test_scans_following_files_after_decode_error_and_detects_infinite_wait(tmp_path):
    ready = tmp_path / "轴.csv"
    save_axis_file(make_ready(), ready)
    damaged = tmp_path / "损坏.json"
    damaged.write_bytes(b"{invalid utf8: \xff")
    waiting = add_axis_step(make_ready(), op="wait")
    stalled = tmp_path / "循环.axis"
    save_axis_file(update_axis_settings(waiting, loop_from=1), stalled)
    result, [bad, good, bad_loop] = run_report(damaged, ready, stalled)
    assert result.returncode == 2
    assert bad["status"] == "invalid" and "UTF-8" in bad["error"]
    assert good["status"] == "ready" and good["format"] == "csv"
    assert bad_loop["format"] == "text" and bad_loop["status"] == "blocked"
    assert "循环部分只有等待" in bad_loop["members"][0]["blockers"][0]
    clean, [file] = run_report(ready)
    assert clean.returncode == 0 and file["status"] == "ready"

def test_unreadable_nested_community_payload_does_not_abort_batch(tmp_path):
    source = tmp_path / "深层备份.json"
    payload = community_backup()
    payload["data"]["wuwa-rotation-saved-teams"] = "[" * 2000
    source.write_text(json.dumps(payload), encoding="utf-8")
    ready = tmp_path / "可读.json"
    save_axis_file(make_ready(), ready)
    result, [broken, following] = run_report(source, ready)
    assert result.returncode == 2
    assert broken["status"] == "invalid" and "保存队伍不是有效 JSON" in broken["error"]
    assert following["status"] == "ready"
