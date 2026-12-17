"""Offline rehearsal exercises the real sequence with no operational adapters."""

import json

import pytest

import wwguide.combat.rehearsal as rehearsal
import wwguide.combat.session as real_session
from wwguide.custom_axis import AxisStep


def test_default_demo_never_initializes_operational_adapters(monkeypatch, capsys):
    def forbidden(*_args, **_kwargs):
        pytest.fail("default rehearsal tried to initialize a real dependency")

    monkeypatch.setattr(real_session, "GameFocusGuard", forbidden)
    monkeypatch.setattr(real_session, "InputSender", forbidden)
    monkeypatch.setattr(rehearsal, "load_roster", forbidden)
    assert rehearsal.main(["--format", "json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["simulated"] is True
    assert result["status"] == "complete"
    assert [row["action"] for row in result["steps"]] == ["wait", "switch", "tap"]
    assert [row["end_s"] for row in result["steps"]] == [0.2, 0.5, 0.73]
    assert result["steps"][2]["taps"] == 3


def test_trace_is_deterministic_and_does_not_change_axis():
    axis = rehearsal._demo()
    before = axis.to_json()
    assert rehearsal.rehearse(axis) == rehearsal.rehearse(axis)
    assert axis.to_json() == before


@pytest.mark.parametrize("kind,outcome,reason,sim_switches", [
    ("frame", "blocked", "未取得", 0),
    ("switch", "blocked", "未确认切换到第 2 位", 1),
    ("refused", "blocked", "拒绝", 0),
    ("cancel", "cancelled", "取消", 0),
])
def test_first_bad_step_is_reported_and_following_steps_do_not_run(
        kind, outcome, reason, sim_switches):
    trace = rehearsal.rehearse(rehearsal._demo(), fault=rehearsal.Fault(2, kind))
    assert trace.status == outcome and reason in trace.reason
    assert [row.step for row in trace.steps] == [1, 2]
    assert trace.steps[-1].outcome == outcome
    assert reason in trace.steps[-1].reason
    assert trace.steps[-1].switches == sim_switches
    assert trace.steps[-1].taps == trace.steps[-1].holds == 0


def test_infinite_loop_is_bounded_and_reports_repeat_position():
    axis = rehearsal._demo()
    axis.loop_from = 2
    axis.loop_count = None
    axis.steps[2] = AxisStep("s3", "changli", 1, "attack", "lmb", 0.10, repeat=2)
    trace = rehearsal.rehearse(axis, max_steps=5)
    assert trace.status == "limit"
    assert [(row.cycle, row.step, row.repeat) for row in trace.steps] == [
        (1, 1, 1), (1, 2, 1), (1, 3, 1), (1, 3, 2), (2, 3, 1)]


def test_condition_is_not_fabricated_and_waits_until_time_limit():
    axis = rehearsal._demo()
    axis.steps[2] = AxisStep("s3", "changli", 1, "heavy", "lmb", 0.30, hold=True,
                             condition="con_full")
    row = rehearsal.rehearse(axis).steps[-1]
    assert row.action == "hold" and row.holds == 1
    assert row.end_s - row.start_s == pytest.approx(0.3)
    assert "条件 con_full 未模拟" in row.reason


def test_explicit_team_and_axis_file_are_read_only(tmp_path, capsys):
    p = tmp_path / "demo.json"
    original = rehearsal._demo().to_json()
    p.write_text(original, encoding="utf-8")
    assert rehearsal.main(["--axis", str(p), "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["source"] == "local_axis"
    assert p.read_text(encoding="utf-8") == original
    assert rehearsal.main(["--team", "今汐,长离,散华", "--max-steps", "2",
                           "--format", "json"]) == 0
    trace = json.loads(capsys.readouterr().out)
    assert trace["source"] == "local_plan" and len(trace["steps"]) == 2


def test_invalid_fault_outside_budget_is_rejected(capsys):
    with pytest.raises(SystemExit) as error:
        rehearsal.main(["--max-steps", "2", "--inject", "3:cancel"])
    assert error.value.code == 2
    assert "故障步必须在预览范围内" in capsys.readouterr().err


def test_report_version_timings_and_first_unexecuted_are_reusable(capsys):
    assert rehearsal.main(["--inject", "2:switch", "--format", "json"]) == 3
    data = json.loads(capsys.readouterr().out)
    assert data["schema"] == "wwguide.local-rehearsal"
    assert data["schema_version"] == 1 and data["stop_code"] == "switch_unconfirmed"
    assert data["first_incomplete"] == {"ordinal": 2, "cycle": 1, "step": 2, "repeat": 1}
    assert data["first_unattempted"] == {"ordinal": 3, "cycle": 1, "step": 3, "repeat": 1}
    assert (data["steps"][-1]["expected_s"], data["steps"][-1]["elapsed_s"]) == (0.3, 1.53)


def test_cancel_and_limit_point_to_first_unattempted():
    axis = rehearsal._demo()
    cancelled = rehearsal.rehearse(axis, fault=rehearsal.Fault(2, "cancel"))
    assert cancelled.first_incomplete == cancelled.first_unattempted
    assert cancelled.first_unattempted.step == 2
    assert cancelled.stop_code == "simulated_cancel"

    limited = rehearsal.rehearse(axis, max_steps=1)
    assert limited.first_incomplete is None and limited.first_unattempted.step == 2
    assert limited.stop_code == "preview_limit"


def test_shareable_report_omits_private_labels_paths_and_metadata(tmp_path, capsys):
    from dataclasses import replace

    asset = tmp_path / "owner-private-axis.json"
    report = tmp_path / "my-private-export.json"
    axis = rehearsal._demo()
    axis.name = "Private Alice Example"
    axis.steps[0] = replace(axis.steps[0], label="not-for-export@example.test")
    axis.source = {"local_path": str(tmp_path), "owner": "Client Contact"}
    axis.metadata = {"notes": "Private meeting"}
    raw = axis.to_json()
    asset.write_text(raw, encoding="utf-8")
    args = ["--axis", str(asset), "--output", str(report), "--format", "json",
            "--inject", "2:switch"]
    assert rehearsal.main(args) == 3
    console = capsys.readouterr()
    data = report.read_text(encoding="utf-8")
    assert data == console.out
    for forbidden in ("Private Alice", "example.test", "Client Contact", "Private meeting",
                      "owner-private-axis", "my-private-export", tmp_path.name, "jinhsi"):
        assert forbidden not in data
    assert asset.read_text(encoding="utf-8") == raw
    parsed = json.loads(data)
    assert parsed["status"] == "blocked" and parsed["team_size"] == 2


def test_report_never_overwrites_input_or_old_report(tmp_path, capsys):
    axis = tmp_path / "axis.json"
    axis.write_text(rehearsal._demo().to_json(), encoding="utf-8")
    original = axis.read_bytes()
    assert rehearsal.main(["--axis", str(axis), "--output", str(axis)]) == 2
    assert "未覆盖" in capsys.readouterr().err
    assert axis.read_bytes() == original

    report = tmp_path / "old.json"
    report.write_bytes(b"old report content")
    assert rehearsal.main(["--output", str(report), "--format", "json",
                           "--inject", "2:cancel"]) == 130
    captured = capsys.readouterr()
    assert "未覆盖" in captured.err
    assert json.loads(captured.out)["status"] == "cancelled"
    assert report.read_bytes() == b"old report content"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["axis.json", "old.json"]


def test_explicit_bundle_member_selects_only_requested_plan(tmp_path, capsys):
    path = tmp_path / "sample-bundle.json"
    first = rehearsal._demo()
    second = rehearsal._demo()
    second.steps = [second.steps[0], second.steps[2]]
    payload = {
        "format": "wwguide-local-axis-bundle",
        "schema_version": second.schema_version,
        "axes": [first.to_dict(), second.to_dict()],
    }
    raw = json.dumps(payload, ensure_ascii=False)
    path.write_text(raw, encoding="utf-8")
    with pytest.raises(SystemExit) as missing:
        rehearsal.main(["--axis", str(path)])
    assert missing.value.code == 2 and "有 2 条轴" in capsys.readouterr().err
    with pytest.raises(SystemExit) as unknown:
        rehearsal.main(["--axis", str(path), "--member", "3"])
    assert unknown.value.code == 2 and "共 2 条" in capsys.readouterr().err

    assert rehearsal.main(["--axis", str(path), "--member", "2", "--format", "json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["member"] == 2 and [row["op"] for row in report["steps"]] == ["wait", "attack"]
    assert path.read_text(encoding="utf-8") == raw
