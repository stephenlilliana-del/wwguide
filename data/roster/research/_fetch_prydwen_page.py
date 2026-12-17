"""抓 prydwen 角色页：原始 HTML + 内嵌 skills JSON + 轴文本（研究用，不进角色库）。

用法:
    py -3.15 data/roster/research/_fetch_prydwen_page.py <slug> [<slug> ...]

每个角色写三个文件：
    <slug>.prydwen.html   原始页面（已还原 \\uXXXX 转义，便于离线解析）
    <slug>.skills.json    页面内嵌 skills 数组的精简版（类型 / 名字 / 描述）
    <slug>.rot2.txt       页面里 Rotation 相关段落（轴的原始依据）
"""

from __future__ import annotations

import html as html_mod
import json
import os
import re
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
BASE = "https://www.prydwen.gg/wuthering-waves/characters/"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120 Safari/537.36")

ROTATION_KEYS = ("Rotation & Gameplay", "Rotation &amp; Gameplay", "Rotation:",
                 "Standard Rotation", "Rotation Concepts", "How to Rotate",
                 "rotation")
SEGMENT_BEFORE = 200
SEGMENT_AFTER = 7000
SEGMENT_GAP = 3000
MAX_SEGMENTS = 4


def unescape(text: str) -> str:
    return (text.replace('\\"', '"').replace("\\u003c", "<")
                .replace("\\u003e", ">").replace("\\u0026", "&")
                .replace("\\u0027", "'").replace("\\n", "\n").replace("\\t", " "))


def strip_tags(text: str) -> str:
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", html_mod.unescape(text)).strip()


def fetch(slug: str) -> str:
    request = urllib.request.Request(BASE + slug, headers={"User-Agent": UA})
    with urllib.request.urlopen(request, timeout=90) as response:
        return response.read().decode("utf-8", errors="replace")


def extract_skills(page: str) -> list[dict]:
    index = page.find('"skills":[')
    if index < 0:
        return []
    decoder = json.JSONDecoder()
    try:
        array, _end = decoder.raw_decode(page[index + 9:])
    except ValueError:
        return []
    out: list[dict] = []
    for item in array:
        if not isinstance(item, dict):
            continue
        slim = {key: value for key, value in item.items()
                if isinstance(value, (str, int, float, bool))}
        for key, value in list(slim.items()):
            if isinstance(value, str) and len(value) > 1200:
                slim[key] = value[:1200]
        out.append(slim)
    return out


def extract_rotation(page: str) -> str:
    hits: list[tuple[int, str, str]] = []
    for key in ROTATION_KEYS:
        for match in re.finditer(re.escape(key), page):
            start = max(0, match.start() - SEGMENT_BEFORE)
            segment = strip_tags(page[start:match.start() + SEGMENT_AFTER])
            hits.append((match.start(), key, segment))
    hits.sort()

    chunks: list[str] = []
    last_pos = -SEGMENT_GAP * 2
    for pos, key, segment in hits:
        if pos - last_pos < SEGMENT_GAP:
            continue
        chunks.append(f"\n\n##### {key} @ {pos}\n{segment}")
        last_pos = pos
        if len(chunks) >= MAX_SEGMENTS:
            break
    return "".join(chunks)


def main(argv: list[str]) -> int:
    if not argv:
        print("要抓的 slug 呢？")
        return 1
    for slug in argv:
        try:
            page = unescape(fetch(slug))
        except Exception as exc:  # noqa: BLE001
            print(f"FAIL {slug}: {exc}")
            continue
        with open(os.path.join(HERE, f"{slug}.prydwen.html"), "w",
                  encoding="utf-8") as handle:
            handle.write(page)

        skills = extract_skills(page)
        with open(os.path.join(HERE, f"{slug}.skills.json"), "w",
                  encoding="utf-8") as handle:
            json.dump(skills, handle, ensure_ascii=False, indent=1)

        rotation = extract_rotation(page)
        with open(os.path.join(HERE, f"{slug}.rot2.txt"), "w",
                  encoding="utf-8") as handle:
            handle.write(f"SOURCE: {BASE}{slug}\n{rotation}")

        print(f"ok {slug}: html {len(page)} 字, skills {len(skills)} 条, "
              f"轴 {len(rotation)} 字")
        time.sleep(1.0)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
