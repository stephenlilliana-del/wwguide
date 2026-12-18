"""Three physical HUD positions, searchable characters and local practice teams."""
from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path

from wwguide.file_io import publish_bytes
from wwguide.roster.loader import Character, Roster

ELEMENTS = {"spectro": "衍射", "electric": "导电", "fire": "热熔", "ice": "冷凝",
            "wind": "气动", "havoc": "湮灭"}
ROLES = {"main_dps": "主输出", "sub_dps": "副输出", "support": "辅助", "healer": "治疗"}
CONFIDENCE = {"high": "高", "medium": "中", "low": "低"}
SEATS = tuple[str, str, str]


def search(roster: Roster, query: str, element: str = "", role: str = "") -> list[Character]:
    words = query.casefold().split()
    results = []
    for hero in roster.all():
        if (element and hero.element != element) or (role and hero.role != role):
            continue
        terms = (hero.name_cn, hero.name_en, hero.id, ELEMENTS[hero.element], ROLES[hero.role])
        index = " ".join(terms).casefold().replace("-", " ")
        if all(word.replace("-", " ") in index for word in words):
            results.append(hero)
    return sorted(results, key=lambda c: c.display)


def assign(seats: SEATS, slot: int, hero: str) -> SEATS:
    """Selecting a teammate already on the board swaps the two positions."""
    if not 0 <= slot < 3:
        raise ValueError("请选择 1 至 3 号位。")
    current = list(seats)
    if hero and hero in current:
        current[current.index(hero)] = seats[slot]
    current[slot] = hero
    return tuple(current)


@dataclass(frozen=True)
class Team:
    name: str
    seats: SEATS

    def __post_init__(self):
        if (not isinstance(self.name, str) or not self.name.strip() or not self.name.isprintable()
                or len(self.name) > 40):
            raise ValueError("阵容名需为 1 至 40 个可显示字符。")
        if len(self.seats) != 3 or any(not isinstance(cid, str) for cid in self.seats):
            raise ValueError("请保留三个头像位，空位留空。")
        ids = [cid for cid in self.seats if cid]
        if not ids or len(ids) != len(set(ids)):
            raise ValueError("请至少选择一个角色，且不能重复。")

    def check(self, roster: Roster):
        for cid in self.seats:
            if cid and not roster.get(cid):
                raise ValueError(f"当前角色库中没有 {cid}，请先替换该位置。")


class Library:
    """Read on demand. No startup writes, last-team replay or input settings."""

    def __init__(self, path: Path):
        self.path = path
        self._original = self._read()
        self.teams: list[Team] = []
        if self._original is not None:
            try:
                data = json.loads(self._original)
                if not isinstance(data, dict) or data.get("schema") != 1 or not isinstance(data["teams"], list):
                    raise ValueError
                for row in data["teams"]:
                    if not isinstance(row["seats"], list):
                        raise ValueError
                    self.teams.append(Team(row["name"], tuple(row["seats"])))
                if len({t.name.casefold() for t in self.teams}) != len(self.teams):
                    raise ValueError
            except (TypeError, KeyError, ValueError, RecursionError) as exc:
                raise ValueError("收藏文件格式异常。原文件已保留，请检查 data/user/teams.json。") from exc

    def _read(self):
        try:
            return self.path.read_bytes()
        except FileNotFoundError:
            return None

    def _commit(self, teams: list[Team]):
        if self._read() != self._original:
            raise ValueError("收藏文件已被其他窗口修改，请重新打开阵容库。")
        data = {"schema": 1, "teams": [{"name": t.name, "seats": t.seats} for t in teams]}
        payload = (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        publish_bytes(self.path, payload, overwrite=self._original is not None)
        self.teams = teams
        self._original = payload

    def add(self, team: Team, roster: Roster):
        team.check(roster)
        if any(t.name.casefold() == team.name.casefold() for t in self.teams):
            raise ValueError("同名收藏已存在。请换一个名字保存。")
        self._commit([team, *self.teams])

    def remove(self, team: Team):
        self._commit([t for t in self.teams if t != team])
