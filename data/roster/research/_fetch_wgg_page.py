"""抓 wuthering.gg 角色页（英文 / 简体中文），存原始 HTML 和去标签正文（研究用）。

用法:
    py -3.15 data/roster/research/_fetch_wgg_page.py en changli jinhsi
    py -3.15 data/roster/research/_fetch_wgg_page.py zh aemeath chisa

英文写 <slug>.html + <slug>.wgg.txt，中文写 zh_<slug>.html + zh_<slug>.wgg.txt。
"""

from __future__ import annotations

import html as html_mod
import os
import re
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
BASE_EN = "https://wuthering.gg/characters/"
BASE_ZH = "https://wuthering.gg/zh-Hans/characters/"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120 Safari/537.36")


def fetch(url: str) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(request, timeout=90) as response:
        return response.read().decode("utf-8", errors="replace")


def to_text(page: str) -> str:
    page = re.sub(r"<(script|style|svg|noscript)[^>]*>.*?</\1>", " ", page,
                  flags=re.S | re.I)
    page = re.sub(r"<[^>]+>", " ", page)
    return re.sub(r"\s+", " ", html_mod.unescape(page)).strip()


def main(argv: list[str]) -> int:
    if len(argv) < 2 or argv[0] not in ("en", "zh"):
        print("用法: _fetch_wgg_page.py en|zh <slug> [<slug> ...]")
        return 1
    lang, slugs = argv[0], argv[1:]
    base = BASE_EN if lang == "en" else BASE_ZH
    prefix = "" if lang == "en" else "zh_"

    for slug in slugs:
        try:
            page = fetch(base + slug)
        except Exception as exc:  # noqa: BLE001
            print(f"FAIL {lang} {slug}: {exc}")
            continue
        with open(os.path.join(HERE, f"{prefix}{slug}.html"), "w",
                  encoding="utf-8") as handle:
            handle.write(page)
        text = to_text(page)
        with open(os.path.join(HERE, f"{prefix}{slug}.wgg.txt"), "w",
                  encoding="utf-8") as handle:
            handle.write(text)
        print(f"ok {lang} {slug}: html {len(page)} 字, 正文 {len(text)} 字")
        time.sleep(1.0)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
