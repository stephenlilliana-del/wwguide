"""Collect public Bilibili video metadata for a Wuthering Waves training-data survey.

Only public HTML search cards and the public view endpoint are read.  No login,
captcha bypass, downloader or private endpoint is used.  Results are metadata
statistics, not a licence to redistribute or train on the videos.
"""

from __future__ import annotations

import argparse
import html
import json
import re
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

import requests

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0 Safari/537.36"
DEFAULT_QUERIES = (
    "鸣潮 实战", "鸣潮 深塔", "鸣潮 全息", "鸣潮 矩阵", "鸣潮 配队",
    "鸣潮 角色实战", "鸣潮 无伤", "鸣潮 手法", "鸣潮 轴", "鸣潮 攻略",
)


def _number(value: str) -> int:
    value = value.strip().replace(",", "")
    match = re.match(r"([\d.]+)\s*([万亿]?)", value)
    if not match:
        return 0
    amount = float(match.group(1))
    return int(amount * {"": 1, "万": 10000, "亿": 100000000}[match.group(2)])


def _duration(value: str) -> int:
    parts = [int(part) for part in value.strip().split(":") if part.isdigit()]
    seconds = 0
    for part in parts:
        seconds = seconds * 60 + part
    return seconds


def parse_cards(document: str, keyword: str) -> list[dict]:
    cards = document.split('class="bili-video-card"')[1:]
    result = []
    for card in cards:
        bvid_match = re.search(r"(BV[0-9A-Za-z]{10})", card)
        title_match = re.search(
            r'<h3[^>]*class="bili-video-card__info--tit"[^>]*>(.*?)</h3>',
            card, re.S)
        if not bvid_match or not title_match:
            continue
        title = html.unescape(re.sub(r"<[^>]+>", "", title_match.group(1))).strip()
        duration_match = re.search(
            r'class="bili-video-card__stats__duration"[^>]*>([^<]+)', card)
        author_match = re.search(
            r'class="bili-video-card__info--author"[^>]*>([^<]+)', card)
        date_match = re.search(
            r'class="bili-video-card__info--date"[^>]*>([^<]+)', card)
        stats = re.findall(
            r'class="bili-video-card__stats--item"[^>]*>.*?<span[^>]*>([^<]+)</span>',
            card, re.S)
        result.append({
            "bvid": bvid_match.group(1),
            "query": keyword,
            "title": title,
            "duration_seconds": _duration(duration_match.group(1)) if duration_match else 0,
            "duration": duration_match.group(1).strip() if duration_match else "",
            "author": html.unescape(author_match.group(1)).strip() if author_match else "",
            "published_hint": date_match.group(1).lstrip(" ·").strip() if date_match else "",
            "views_hint": _number(stats[0]) if stats else 0,
            "danmaku_hint": _number(stats[1]) if len(stats) > 1 else 0,
            "url": f"https://www.bilibili.com/video/{bvid_match.group(1)}",
        })
    if result:
        return result
    # Later result pages may serialize the same public result objects into
    # the page bootstrap instead of rendering server-side card markup.
    for match in re.finditer(
        r'bvid:"(BV[0-9A-Za-z]{10})",title:"((?:\\.|[^"\\])*)".*?'
        r'play:(\d+).*?pubdate:(\d+).*?duration:"([^"]*)"',
        document,
    ):
        title = re.sub(r'<[^>]+>', "", match.group(2))
        try:
            title = json.loads(f'"{title}"')
        except json.JSONDecodeError:
            pass
        result.append({
            "bvid": match.group(1),
            "query": keyword,
            "title": html.unescape(title),
            "duration_seconds": _duration(match.group(5)),
            "duration": match.group(5),
            "author": "",
            "published_hint": datetime.fromtimestamp(
                int(match.group(4)), timezone.utc).strftime("%Y-%m-%d"),
            "views_hint": int(match.group(3)),
            "danmaku_hint": 0,
            "url": f"https://www.bilibili.com/video/{match.group(1)}",
        })
    return result


def collect(queries: tuple[str, ...], pages: int, delay: float) -> dict:
    session = requests.Session()
    session.headers.update({"User-Agent": UA, "Accept-Language": "zh-CN,zh;q=0.9"})
    session.get("https://www.bilibili.com/", timeout=25)
    rows: dict[str, dict] = {}
    failures = []
    for query in queries:
        for page in range(1, pages + 1):
            url = f"https://search.bilibili.com/all?keyword={quote(query)}&page={page}"
            try:
                response = session.get(url, timeout=25)
                response.raise_for_status()
                found = parse_cards(response.text, query)
            except requests.RequestException as exc:
                failures.append({"query": query, "page": page, "error": type(exc).__name__})
                continue
            if not found:
                failures.append({"query": query, "page": page, "error": "no cards"})
            for row in found:
                rows.setdefault(row["bvid"], row)
            time.sleep(delay)
    items = list(rows.values())
    durations = sorted(row["duration_seconds"] for row in items if row["duration_seconds"] > 0)
    total = sum(durations)
    types = Counter()
    for row in items:
        title = row["title"]
        if "全息" in title:
            types["全息"] += 1
        elif "深塔" in title or "逆境" in title:
            types["深塔"] += 1
        elif "矩阵" in title:
            types["矩阵"] += 1
        elif "配队" in title:
            types["配队"] += 1
        elif "攻略" in title or "手法" in title:
            types["攻略/手法"] += 1
        else:
            types["其他实战/混剪"] += 1
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "source": "public Bilibili search HTML cards; metadata only",
        "queries": list(queries), "pages_per_query": pages,
        "unique_videos": len(items), "total_duration_seconds": total,
        "duration_median_seconds": durations[len(durations) // 2] if durations else 0,
        "duration_p90_seconds": durations[int(len(durations) * 0.9)] if durations else 0,
        "content_types": dict(types), "authors": len({row["author"] for row in items}),
        "failures": failures, "items": items,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default="data/research/video_survey.json")
    parser.add_argument("--pages", type=int, default=2)
    parser.add_argument("--delay", type=float, default=1.0)
    args = parser.parse_args()
    report = collect(DEFAULT_QUERIES, max(1, args.pages), max(0.2, args.delay))
    output = Path(args.out)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"{report['unique_videos']} unique videos, "
          f"{report['total_duration_seconds'] / 3600:.1f} hours, "
          f"{len(report['failures'])} failed pages -> {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
