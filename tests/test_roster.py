import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from wwguide.roster.loader import (Character, RosterError, load_roster,
                                   parse_character)

VALID = {
    "id": "demo",
    "name_cn": "测试",
    "name_en": "Demo",
    "element": "spectro",
    "role": "main_dps",
    "confidence": "high",
    "sources": ["https://example.com"],
    "skills": {
        "resonance": {"name": "E", "cd": 12},
        "liberation": {"name": "R", "cd": 25, "animation": 2.0},
        "outro": {"name": "延奏", "buff_time": 20},
    },
    "rotation": [
        {"op": "skill", "label": "E 技能", "key": "e", "duration": 0.6},
        {"op": "attack", "label": "普攻", "key": "lmb", "duration": 1.2},
    ],
    "field_time": 1.8,
    "concerto_per_rotation": 1.0,
}


def test_parse_valid():
    char = parse_character(VALID)
    assert char.id == "demo"
    assert char.outro_buff_time == 20
    assert char.liberation_animation == 2.0
    assert len(char.rotation) == 2
    assert char.rotation[0].key == "e"


@pytest.mark.parametrize("missing", ["id", "element", "role", "rotation",
                                     "skills", "sources", "field_time",
                                     "concerto_per_rotation"])
def test_missing_field(missing):
    raw = dict(VALID)
    raw.pop(missing)
    with pytest.raises(RosterError):
        parse_character(raw)


def test_bad_enum():
    raw = dict(VALID, element="water")
    with pytest.raises(RosterError):
        parse_character(raw)
    raw = dict(VALID, role="tank")
    with pytest.raises(RosterError):
        parse_character(raw)


def test_bad_op():
    raw = json.loads(json.dumps(VALID))
    raw["rotation"][0]["op"] = "teleport"
    with pytest.raises(RosterError):
        parse_character(raw)


def test_bad_until():
    raw = json.loads(json.dumps(VALID))
    raw["rotation"][0]["until"] = "whenever"
    with pytest.raises(RosterError):
        parse_character(raw)


def test_concerto_range():
    with pytest.raises(RosterError):
        parse_character(dict(VALID, concerto_per_rotation=1.5))


def test_load_roster_dir(tmp_path):
    (tmp_path / "demo.json").write_text(
        json.dumps(VALID, ensure_ascii=False), encoding="utf-8")
    (tmp_path / "broken.json").write_text("{not json", encoding="utf-8")
    roster = load_roster(tmp_path)
    assert roster.get("demo") is not None
    assert len(roster.errors) == 1
    assert roster.by_name("测试").id == "demo"
    assert roster.by_name("DEMO").id == "demo"
    assert roster.display_name("nope") == "nope"


def test_id_mismatch(tmp_path):
    (tmp_path / "other.json").write_text(
        json.dumps(VALID, ensure_ascii=False), encoding="utf-8")
    roster = load_roster(tmp_path)
    assert roster.chars == {}
    assert "不一致" in roster.errors[0]


def test_real_roster_loads():
    """仓库里的真实角色数据必须全部合规。"""
    data_dir = Path(__file__).resolve().parents[1] / "data" / "roster"
    if not data_dir.is_dir():
        pytest.skip("no roster dir")
    roster = load_roster(data_dir)
    assert roster.errors == [], f"角色数据有错误: {roster.errors}"


def test_support_role_allowed():
    char = parse_character(dict(VALID, role="support"))
    assert char.role == "support"
    assert not char.is_main_dps()


def test_outro_scope():
    raw = json.loads(json.dumps(VALID))
    raw["skills"]["outro"]["scope"] = "team"
    char = parse_character(raw)
    assert char.outro_scope == "team"
    # 不写时默认"切人即掉"
    assert parse_character(VALID).outro_scope == "next_only"


def test_bad_outro_scope():
    raw = json.loads(json.dumps(VALID))
    raw["skills"]["outro"]["scope"] = "forever"
    with pytest.raises(RosterError):
        parse_character(raw)


def test_step_concerto_and_estimate():
    from wwguide.roster.loader import estimate_concerto, step_concerto

    raw = json.loads(json.dumps(VALID))
    raw["rotation"] = [
        {"op": "skill", "label": "E", "key": "e", "duration": 0.6, "concerto": 15},
        {"op": "liberation", "label": "R", "key": "r", "duration": 2.0},
        {"op": "attack", "label": "普攻", "key": "lmb", "count": 4, "duration": 1.4},
        {"op": "echo", "label": "Q", "key": "q", "duration": 1.0},
        {"op": "intro", "label": "变奏", "key": "none", "duration": 0.8},
        {"op": "jump", "label": "跳", "key": "space", "duration": 0.4},
    ]
    char = parse_character(raw)
    assert char.rotation[0].concerto == 15
    assert step_concerto(char.rotation[0]) == 15
    assert step_concerto(char.rotation[1]) == 20      # 解放
    assert step_concerto(char.rotation[2]) == 18      # 普攻 4 段 × 4.5
    assert step_concerto(char.rotation[3]) == 0       # 声骸技能不回协奏
    assert step_concerto(char.rotation[4]) == 10      # 变奏
    assert step_concerto(char.rotation[5]) == 1       # 空中
    assert estimate_concerto(char.rotation) == 64
    assert abs(char.estimated_concerto - 0.64) < 1e-6


def test_negative_concerto_rejected():
    raw = json.loads(json.dumps(VALID))
    raw["rotation"][0]["concerto"] = -5
    with pytest.raises(RosterError):
        parse_character(raw)


def test_double_intro():
    raw = json.loads(json.dumps(VALID))
    raw["double_intro"] = True
    raw["rotation_first"] = [
        {"op": "attack", "label": "垫一刀", "key": "lmb", "duration": 0.5},
    ]
    char = parse_character(raw)
    assert char.double_intro
    assert len(char.rotation_first) == 1


def test_double_intro_requires_rotation_first():
    raw = json.loads(json.dumps(VALID))
    raw["double_intro"] = True
    with pytest.raises(RosterError):
        parse_character(raw)


def test_free_outro_cd():
    char = parse_character(dict(VALID, free_outro=True, free_outro_cd=25))
    assert char.free_outro and char.free_outro_cd == 25
    assert parse_character(VALID).free_outro_cd == 0.0


def test_free_outro_cd_needs_free_outro():
    with pytest.raises(RosterError):
        parse_character(dict(VALID, free_outro_cd=25))
    with pytest.raises(RosterError):
        parse_character(dict(VALID, free_outro=True, free_outro_cd=-1))


@pytest.mark.parametrize("mutate", [
    lambda raw: raw.update(field_time="abc"),
    lambda raw: raw.update(field_time=-3),
    lambda raw: raw.update(concerto_per_rotation="x"),
    lambda raw: raw.update(chain_notes="不是数组"),
    lambda raw: raw.update(rotation_alt={"op": "skill"}),
    lambda raw: raw.update(rotation_first=123),
    lambda raw: raw.update(free_outro_cd=""),
    lambda raw: raw["rotation"][0].update(duration="soon"),
    lambda raw: raw["rotation"][0].update(count=None),
    lambda raw: raw["rotation"][0].update(count=0),
    lambda raw: raw["rotation"][0].update(damage=None),
    lambda raw: raw["rotation"][0].update(damage=-5),
    lambda raw: raw["rotation"][0].update(concerto="many"),
    lambda raw: raw["skills"]["resonance"].update(cd="x"),
    lambda raw: raw["skills"]["resonance"].update(cd=""),
    lambda raw: raw["skills"]["liberation"].update(animation="soon"),
])
def test_wrong_types_are_roster_errors(mutate):
    """类型写错要报 RosterError（带字段名），不能漏出 ValueError/TypeError。"""
    raw = json.loads(json.dumps(VALID))
    mutate(raw)
    with pytest.raises(RosterError):
        parse_character(raw)


def test_top_level_must_be_object():
    with pytest.raises(RosterError):
        parse_character([1, 2, 3])


def test_load_roster_survives_wrong_types(tmp_path):
    """一份类型写错的 JSON 只记进 errors，不能让整个角色库加载崩掉。"""
    bad = json.loads(json.dumps(VALID))
    bad["field_time"] = "abc"
    (tmp_path / "demo.json").write_text(json.dumps(bad, ensure_ascii=False),
                                        encoding="utf-8")
    (tmp_path / "good.json").write_text(
        json.dumps(dict(VALID, id="good"), ensure_ascii=False), encoding="utf-8")
    roster = load_roster(tmp_path)
    assert roster.get("good") is not None
    assert len(roster.errors) == 1
    assert "field_time" in roster.errors[0]
