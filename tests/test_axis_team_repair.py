"""User-facing roster correction and export of one member of an imported bundle."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from wwguide.custom_axis import (AxisError, add_axis_step, load_axis_file, new_axis,
                                 remap_axis_team, save_axis_file,
                                 save_community_axes, update_axis_settings,
                                 update_axis_step)
from wwguide.roster.loader import load_roster


def fixture_axis():
    axis = new_axis("校正练习", ["slot-1", "sanhua"], slots=[2, 0])
    axis = add_axis_step(axis, op="skill", char_id="sanhua")
    axis = update_axis_step(axis, 0, {"repeat": 3, "duration": 0.35, "note": "原备注"})
    axis = update_axis_settings(axis, loop_from=1, loop_count=4)
    axis.metadata["requires_timing_review"] = True
    axis.warnings.extend(["保留手工备注", "角色库中没有这些角色：slot-1；请先校正角色 id 后再执行"])
    return axis


def test_remap_keeps_source_and_exact_physical_timeline():
    axis = fixture_axis()
    before = axis.to_json()
    result = remap_axis_team(axis, {"slot-1": "jinhsi"}, roster=load_roster())
    assert axis.to_json() == before
    assert result.team == ["jinhsi", "sanhua"] and result.slots == [2, 0]
    assert [item.char_id for item in result.steps] == ["jinhsi", "sanhua"]
    assert (result.loop_from, result.loop_count) == (1, 4)
    assert result.metadata == axis.metadata and result.source == axis.source
    assert result.warnings == ["保留手工备注"]
    for old, new in zip(axis.steps, result.steps):
        assert {**old.to_dict(), "char_id": new.char_id} == new.to_dict()


def test_swap_is_simultaneous_not_chained():
    first = remap_axis_team(fixture_axis(), {"slot-1": "jinhsi"}, roster=load_roster())
    swapped = remap_axis_team(first, {"jinhsi": "sanhua", "sanhua": "jinhsi"},
                              roster=load_roster())
    assert [(s.char_id, s.slot) for s in swapped.steps] == [("sanhua", 2), ("jinhsi", 0)]


@pytest.mark.parametrize("bad", [{}, {"missing": "jinhsi"}, {"slot-1": "sanhua"},
                                 {"slot-1": "ghost"}, {"slot-1": "x y"}])
def test_reject_bad_mapping_without_mutation(bad):
    axis = fixture_axis()
    before = axis.to_json()
    with pytest.raises(AxisError):
        remap_axis_team(axis, bad, roster=load_roster())
    assert axis.to_json() == before


def test_partial_correction_names_remaining_placeholder():
    axis = new_axis("两个未识别", ["slot-1", "slot-2"])
    fixed = remap_axis_team(axis, {"slot-1": "jinhsi"}, roster=load_roster())
    assert fixed.team == ["jinhsi", "slot-2"]
    assert len(fixed.warnings) == 1 and "slot-2" in fixed.warnings[0]


def cli(*args):
    return subprocess.run([sys.executable, "-B", "-m", "wwguide.custom_axis", *map(str,args)],
                          cwd=Path(__file__).resolve().parents[1], capture_output=True,
                          text=True, encoding="utf-8", timeout=20,
                          env={**os.environ, "PYTHONIOENCODING": "utf-8"})


def test_cli_member_selection_and_protected_correction(tmp_path):
    axis = fixture_axis()
    first = new_axis("同名", ["jinhsi"])
    source = tmp_path / "双轴.json"
    save_community_axes([first, axis], source)
    original = source.read_bytes()
    listing = cli("list", source)
    assert listing.returncode == 0 and "2. 校正练习" in listing.stdout
    assert "slot-1@3" in listing.stdout and "待校正：slot-1" in listing.stdout
    out = tmp_path / "输出.csv"
    for bad_selector in ([], ["--index","0"], ["--index","3"]):
        assert cli("export", source, out, *bad_selector).returncode == 2
        assert not out.exists()
    checked = cli("validate", source, "--index", 2)
    assert checked.returncode == 0 and json.loads(checked.stdout)["name"] == axis.name
    assert cli("export", source, out, "--index", 2).returncode == 0
    assert load_axis_file(out).to_dict() == axis.to_dict()
    assert cli("export", source, source, "--index", 2).returncode == 2
    fixed = tmp_path / "校正.json"
    args = ("remap", source, fixed, "--index", "2", "--replace", "slot-1=今汐")
    assert cli(*args).returncode == 0
    corrected = load_axis_file(fixed, load_roster())
    assert corrected.team == ["jinhsi", "sanhua"] and corrected.slots == [2, 0]
    assert corrected.loop_from == axis.loop_from and corrected.loop_count == axis.loop_count
    previous = fixed.read_bytes()
    assert cli(*args).returncode == 2 and fixed.read_bytes() == previous
    assert source.read_bytes() == original
