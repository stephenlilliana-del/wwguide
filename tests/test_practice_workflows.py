"""Public practice features, including the one-file browser handoff."""
from __future__ import annotations

import base64
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import re

import pytest

from wwguide.custom_axis import axis_from_plan, axis_to_plan
from wwguide.lessons import LESSONS
from wwguide.offline_cli import dispatch
from wwguide.planner.planner import explain, plan_team
from wwguide.practice import Cue, Track
from wwguide.practice_card import render_card, save_card
from wwguide.roster.loader import load_roster, RosterError, parse_character
from wwguide.team_library import Library, Team, assign, search


@pytest.fixture(scope="module")
def roster():
    return load_roster()


def payload(html):
    return json.loads(html.split('id="track">', 1)[1].split("</script>", 1)[0])


def test_team_search_and_position_swap(roster):
    assert [c.id for c in search(roster, "今汐 衍射")] == ["jinhsi"]
    assert [c.id for c in search(roster, "SAnHUA", "ice", "sub_dps")] == ["sanhua"]
    assert not search(roster, "sanhua", "fire")
    seats = ("jinhsi", "", "sanhua")
    assert assign(seats, 0, "sanhua") == ("sanhua", "", "jinhsi")
    assert assign(seats, 1, "sanhua") == ("jinhsi", "sanhua", "")
    assert assign(seats, 0, "") == ("", "", "sanhua")


def test_team_library_is_local_explicit_and_detects_stale_edits(tmp_path, roster):
    path = tmp_path / "收藏" / "teams.json"
    lib = Library(path)
    stale = Library(path)
    assert not path.exists()
    team = Team("跨空位", ("jinhsi", "", "sanhua"))
    lib.add(team, roster)
    assert Library(path).teams == [team]
    with pytest.raises(ValueError, match="其他窗口"):
        stale.add(Team("别的队伍", ("jinhsi", "", "")), roster)
    with pytest.raises(ValueError, match="同名"):
        lib.add(team, roster)
    with pytest.raises(ValueError, match="角色库"):
        lib.add(Team("不存在", ("bad-id", "", "")), roster)
    assert json.loads(path.read_text(encoding="utf-8"))["teams"] == [
        {"name": "跨空位", "seats": ["jinhsi", "", "sanhua"]}]
    lib.remove(team)
    assert Library(path).teams == []


@pytest.mark.parametrize("bad", ["{", "[]", '{"schema":2}', '{"schema":1,"teams":[{"name":"A","seats":"abc"}]}'])
def test_reject_invalid_library_without_overwrite(tmp_path, bad):
    path = tmp_path / "teams.json"
    path.write_text(bad, encoding="utf-8")
    with pytest.raises(ValueError):
        Library(path)
    assert path.read_text(encoding="utf-8") == bad


def test_practice_card_is_minimal_and_encodes_user_text(tmp_path):
    cue = Cue("甲", 3, "one", "e", .8, note="never share this annotation")
    long_text = '><tag>& "第二步" </script> \n @@STYLE@@'
    track = Track(("甲",), (cue, replace(cue, label=long_text)), "local name", reference="private-path")
    card = save_card(track, tmp_path / "本机" / "hello.html", first=1)
    html = card.read_text(encoding="utf-8")
    assert all(s not in html for s in ("never share", "local name", "private-path", "<tag>"))
    assert html.count("</script>") == 2
    assert payload(html)["first"] == 2
    assert [s["label"] for s in payload(html)["steps"]] == [long_text]
    assert "innerHTML" not in html
    for name in ("style", "script"):
        body = html.split(f"<{name}>", 1)[1].split(f"</{name}>", 1)[0]
        digest = base64.b64encode(hashlib.sha256(body.encode("utf-8")).digest()).decode("ascii")
        assert f"{name}-src 'sha256-{digest}'" in html
    with pytest.raises(FileExistsError):
        save_card(track, card)
    assert card.read_text(encoding="utf-8") == html
    with pytest.raises(ValueError):
        save_card(track, card.with_suffix(".json"))
    assert list(card.parent.iterdir()) == [card]


@pytest.mark.parametrize("lesson", LESSONS, ids=lambda lesson: lesson.hero)
def test_lessons_match_roster_and_document_the_prerequisite(lesson, roster):
    track = lesson.track(roster)
    data = payload(render_card(track))
    assert data["lesson"]["reference"] == "https://wuthering.gg/zh-Hans/characters/" + lesson.hero
    assert lesson.prerequisite in data["lesson"]["guidance"]
    assert [step["count"] for step in data["steps"]] == [spec[2] for spec in lesson.actions]
    assert [c.label for c in track.cues] == [spec[0] for spec in lesson.actions]
    drift = replace(roster, chars={lesson.hero: replace(roster.get(lesson.hero), rotation=[])})
    with pytest.raises(ValueError, match="已变化"):
        lesson.track(drift)


def test_cli_card_uses_unicode_and_never_overwrites(tmp_path):
    target = tmp_path / "小段练习.html"
    args = ["card", "--team", "今汐，散华", "--first", "2", "--last", "4", "--output", str(target)]
    assert dispatch("--axis-tool", args) == 0
    original = target.read_text(encoding="utf-8")
    data = payload(original)
    assert data["team"] == ["今汐", "散华"] and data["first"] == 2
    assert len(data["steps"]) == 3 and "lesson" not in data
    assert dispatch("--axis-tool", args) == 2
    assert target.read_text(encoding="utf-8") == original


@pytest.mark.parametrize("args", [
    ["--team", "unknown"], ["--team", "今汐,jinhsi"], ["--team", "今汐,,散华"],
    ["--first", "0"], ["--index", "1"], ["--last", "999"], ["--lesson", "missing"],
    ["--lesson", "jinhsi", "--team", "散华"],
])
def test_bad_card_requests_leave_no_file(tmp_path, args):
    target = tmp_path / "bad.html"
    assert dispatch("--axis-tool", ["card", *args, "--output", str(target)]) == 2
    assert not target.exists()


def test_planner_rationale_and_draft_keep_the_same_team(roster):
    plan = plan_team(["jinhsi", "sanhua"], roster, [0, 2])
    assert len(plan.estimates) == 2
    assert plan.estimates[0].score == plan.score >= plan.estimates[-1].score
    assert plan.estimates[0].reasons and "同队顺序比较" in explain(plan, roster)
    draft = axis_from_plan(plan)
    assert draft.slots == [0, 2]
    assert any(s.repeat == 4 and s.confidence == "low" for s in draft.steps)
    assert any("均分" in s for s in draft.warnings)
    after = axis_to_plan(draft, roster)
    assert {s.switch_key for s in after.steps if s.switch_key} == {"1", "3"}
    assert sum(s.duration for s in after.steps) == pytest.approx(plan.cycle_time)
    assert sum(s.action.count for s in after.steps if s.action and s.action.key == "lmb") == 6


@pytest.mark.parametrize("field,value", [
    ("duration", float("nan")), ("duration", "Infinity"), ("damage", True),
    ("count", False), ("count", 1.5), ("count", float("inf")),
])
def test_roster_rejects_non_numeric_practice_inputs(field, value):
    raw = json.loads((Path(__file__).resolve().parents[1] / "data/roster/jinhsi.json").read_text(encoding="utf-8"))
    raw["rotation"][0][field] = value
    with pytest.raises(RosterError, match=field):
        parse_character(raw)


def test_versioned_example_is_the_actual_generated_card(roster):
    sample = Path(__file__).resolve().parents[1] / "examples/WWGuide.html"
    assert sample.read_text(encoding="utf-8") == render_card(Track.example(roster))
    assert not re.search(r"(?:fetch|XMLHttpRequest|sendBeacon)\(", sample.read_text(encoding="utf-8"))
