"""Fetch Prydwen WW character pages -> per-heading text segments (research only).

Usage: python _fetch_prydwen.py <slug> [<slug> ...]
Writes data/roster/research/<slug>.json  {meta, sections:[{lvl,title,text}]}
"""
import html
import json
import os
import re
import sys
import time

import requests

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120 Safari/537.36")
HERE = os.path.dirname(os.path.abspath(__file__))
BASE = "https://www.prydwen.gg/wuthering-waves/characters/"

BLOCK = re.compile(r"</(p|div|h[1-6]|li|tr|br|section|table|ul|ol)[^>]*>", re.I)
TAG = re.compile(r"<[^>]+>")
HEAD = re.compile(r"<h([1-6])([^>]*)>(.*?)</h\1>", re.S | re.I)

SKIP_TITLES = ("best weapon", "best echo", "stats", "calculation", "tier list",
               "background", "evaluation basis", "profile", "ascension",
               "skill upgrades", "video guide", "show less", "characters",
               "code", "privacy", "game guide", "map")


def to_text(seg):
    seg = re.sub(r"<(script|style|svg)[^>]*>.*?</\1>", " ", seg, flags=re.S | re.I)
    seg = re.sub(r"<br\s*/?>", "\n", seg, flags=re.I)
    seg = BLOCK.sub("\n", seg)
    seg = TAG.sub(" ", seg)
    seg = html.unescape(seg)
    seg = re.sub(r"[ \t\u00a0]+", " ", seg)
    seg = re.sub(r"\n\s*\n+", "\n", seg)
    return "\n".join(line.strip() for line in seg.split("\n") if line.strip())


def parse(page):
    heads = [(m.start(), m.end(), int(m.group(1)),
              re.sub(r"\s+", " ", html.unescape(TAG.sub(" ", m.group(3)))).strip())
             for m in HEAD.finditer(page)]
    sections = []
    for idx, (s, e, lvl, title) in enumerate(heads):
        nxt = heads[idx + 1][0] if idx + 1 < len(heads) else min(len(page), e + 20000)
        if not title or any(k in title.lower() for k in SKIP_TITLES):
            continue
        text = to_text(page[e:nxt])
        if text:
            sections.append({"lvl": lvl, "title": title, "text": text[:9000]})
    return sections


def meta_of(page):
    head = to_text(page[:130000])
    m = re.search(r"is a\s+(.{0,30}?)\s+character from the\s+(.{0,30}?)\s+element who uses the\s+(.{0,30}?)\s+(?:type\s+)?weapon", head, re.I)
    return list(m.groups()) if m else None


def main():
    for slug in sys.argv[1:]:
        url = BASE + slug
        try:
            r = requests.get(url, headers={"User-Agent": UA}, timeout=90)
            r.raise_for_status()
            page = r.text
            data = {"url": url, "meta": meta_of(page), "sections": parse(page)}
            with open(os.path.join(HERE, f"{slug}.json"), "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False, indent=1)
            print(f"ok {slug} sections={len(data['sections'])} meta={data['meta']}")
        except Exception as exc:  # noqa: BLE001
            print(f"FAIL {slug}: {exc}")
        time.sleep(0.6)


if __name__ == "__main__":
    main()
