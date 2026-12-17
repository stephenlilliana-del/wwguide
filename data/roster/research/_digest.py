"""把 research/ 里的原始素材压成每个角色一段紧凑摘要（只读本地文件，不联网）。

用法：
    py -3.15 data/roster/research/_digest.py                # 全部角色
    py -3.15 data/roster/research/_digest.py sanhua jinhsi  # 指定角色

输出 data/roster/research/_digest/<slug>.txt，每份包含：
    [基本信息] 星级 / 武器 / 元素 / 中文名（来自 zh_ 页面标题，没有则留空）
    [技能]     普攻段数、共鸣技能/解放（名字、冷却、协奏回复）、回路、变奏、延奏
    [轴]       Prydwen 页面里 Rotation 相关段落（截断）

素材来源：
    <slug>.wgg.txt  wutheringwaves.gg 角色页正文（技能数值最准）
    <slug>.html     prydwen.gg 角色页原始 HTML（轴在 Rotation 段）
    zh_<slug>.html  prydwen.gg 中文页（取中文名）
"""

from __future__ import annotations

import html
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "_digest")

ELEMENT_MAP = {"spectro": "spectro", "electro": "electric", "fusion": "fire",
               "glacio": "ice", "aero": "wind", "havoc": "havoc"}
WEAPONS = "Sword|Broadblade|Pistols|Rectifier|Gauntlets"
ELEMENTS = "Spectro|Electro|Fusion|Glacio|Aero|Havoc"
SKILL_TYPES = ("Normal Attack", "Resonance Skill", "Resonance Liberation",
               "Forte Circuit", "Intro Skill", "Outro Skill", "Tune Break")
ROTATION_KEYS = ("Rotation & Gameplay", "Rotation &amp; Gameplay", "Rotation:",
                 "Standard Rotation", "Rotation Concepts", "How to Rotate",
                 "rotation")

DESC_LIMIT = {"Normal Attack": 260, "Resonance Skill": 340,
              "Resonance Liberation": 340, "Forte Circuit": 750,
              "Intro Skill": 240, "Outro Skill": 340, "Tune Break": 120}


def unescape(text: str) -> str:
    """还原 Next.js 载荷里的转义（\\" \\u003c 之类）。"""
    return (text.replace('\\"', '"').replace("\\u003c", "<")
                .replace("\\u003e", ">").replace("\\u0026", "&")
                .replace("\\u0027", "'").replace("\\n", "\n").replace("\\t", " "))


def strip_tags(text: str) -> str:
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def read(name: str) -> str:
    path = os.path.join(HERE, name)
    if not os.path.isfile(path):
        return ""
    with open(path, "r", encoding="utf-8", errors="replace") as handle:
        return handle.read()


def header_of(wgg: str) -> str:
    match = re.match(rf"\s*(.+?)\s+(\d)★\s+(.+?)\s+({WEAPONS})\s+(.+?)\s+"
                     rf"({ELEMENTS})\s+Level", wgg)
    if not match:
        return "（没解析出表头）"
    name, rarity, title, weapon, _date, element = match.groups()
    return (f"{name} {rarity}★「{title}」 武器 {weapon} 元素 {element}"
            f" -> {ELEMENT_MAP[element.lower()]}")


def skills_of(wgg: str) -> str:
    start = wgg.find(" Skills ")
    end = wgg.find(" Background ")
    if start < 0:
        return "（没找到技能区）"
    block = wgg[start:end if end > start else start + 14000]

    pattern = (r"([A-Z][A-Za-z0-9\s:'’\-\.&]{1,45}?) — ("
               + "|".join(SKILL_TYPES) + r")")
    heads = list(re.finditer(pattern, block))
    lines: list[str] = []
    for index, head in enumerate(heads):
        stop = heads[index + 1].start() if index + 1 < len(heads) else len(block)
        body = block[head.end():stop]
        for marker in (" Passive Skills", " Resonance Chain"):
            cut = body.find(marker)
            if cut > 0:
                body = body[:cut]
        name, kind = head.group(1).strip(), head.group(2)
        desc = body.split("Show Skill Details")[0].strip()

        facts: list[str] = []
        if kind == "Normal Attack":
            stages = re.search(r"up to (\d+) consecutive", desc)
            if stages:
                facts.append(f"{stages.group(1)} 段")
        else:
            cooldown = re.search(r"Cooldown (\d+(?:\.\d+)?)", body)
            if cooldown:
                facts.append(f"冷却 {cooldown.group(1)}s")
            cost = re.search(r"Resonance Cost (\d+)", body)
            if cost:
                facts.append(f"共鸣能耗 {cost.group(1)}")
            concerto = re.search(r"Concerto Regen (\d+)", body)
            if concerto:
                facts.append(f"协奏回复 {concerto.group(1)}")
        if kind == "Outro Skill":
            buff = re.search(r"for (\d+(?:\.\d+)?)s", desc)
            if buff:
                facts.append(f"增益 {buff.group(1)}s")

        suffix = f"（{'，'.join(facts)}）" if facts else ""
        lines.append(f"- {kind}「{name}」{suffix}\n  {desc[:DESC_LIMIT.get(kind, 120)]}")
    return "\n".join(lines) if lines else "（没解析出技能条目）"


def rotation_of(slug: str) -> str:
    """优先用已经抽好的干净文本，没有就从 prydwen HTML 里现抽。"""
    clean = read(f"{slug}.txt")
    if len(clean) > 600 and "ROTATION" in clean.upper():
        return clean[:4200]

    rot2 = read(f"{slug}.rot2.txt")
    if len(rot2) > 400:
        return rot2[:4200]

    page = unescape(read(f"{slug}.html"))
    if not page:
        return "（没有 prydwen 素材）"

    hits: list[tuple[int, str]] = []
    for key in ROTATION_KEYS:
        for match in re.finditer(re.escape(key), page):
            segment = strip_tags(page[max(0, match.start() - 200):match.start() + 6000])
            hits.append((match.start(), segment))
    hits.sort()

    picked: list[str] = []
    last_pos = -10_000
    for pos, segment in hits:
        if pos - last_pos < 3000:
            continue
        picked.append(segment)
        last_pos = pos
        if len(picked) >= 3:
            break
    return "\n\n".join(picked)[:4200] or "（没找到轴文本）"


def cn_name(slug: str) -> str:
    page = read(f"zh_{slug}.html")
    if not page:
        return ""
    match = re.search(r"<title>(.*?)</title>", page, re.S | re.I)
    if not match:
        return ""
    title = strip_tags(match.group(1))
    return re.split(r"\s+[-–|]\s+", title)[0].strip()


def digest(slug: str) -> str:
    wgg = read(f"{slug}.wgg.txt")
    parts = [
        f"===== {slug} =====",
        "[基本信息]",
        header_of(wgg) if wgg else "（没有 wgg 素材）",
        f"中文名: {cn_name(slug) or '（zh 页面缺失，待确认）'}",
        f"来源: https://wutheringwaves.gg/characters/{slug}"
        f"  |  https://www.prydwen.gg/wuthering-waves/characters/{slug}",
        "",
        "[技能]",
        skills_of(wgg) if wgg else "（没有 wgg 素材）",
        "",
        "[轴]",
        rotation_of(slug),
    ]
    return "\n".join(parts)


def all_slugs() -> list[str]:
    slugs = set()
    for name in os.listdir(HERE):
        if name.startswith("_"):
            continue
        match = re.match(r"^(?:zh_)?([a-z0-9]+?)\.(?:wgg\.txt|rot2\.txt|txt|html|json)$",
                         name)
        if match:
            slugs.add(match.group(1))
    return sorted(slugs)


def main(argv: list[str]) -> int:
    slugs = argv or all_slugs()
    os.makedirs(OUT, exist_ok=True)
    for slug in slugs:
        text = digest(slug)
        with open(os.path.join(OUT, f"{slug}.txt"), "w", encoding="utf-8") as handle:
            handle.write(text)
        print(f"{slug:12s} {len(text):6d} 字")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
