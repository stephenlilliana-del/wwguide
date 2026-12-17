"""探查 prydwen HTML 里内嵌的 skills JSON 结构（只读本地文件，不联网）。

用法: py -3.15 data/roster/research/_probe_skills.py aemeath
"""
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def unescape(text: str) -> str:
    return (text.replace('\\"', '"').replace("\\u003c", "<")
                .replace("\\u003e", ">").replace("\\u0026", "&")
                .replace("\\u0027", "'").replace("\\n", "\n").replace("\\t", " "))


def load(slug: str) -> str:
    path = os.path.join(HERE, f"{slug}.html")
    if not os.path.isfile(path):
        return ""
    with open(path, "r", encoding="utf-8", errors="replace") as handle:
        return unescape(handle.read())


def main(argv: list[str]) -> int:
    slug = argv[0] if argv else "aemeath"
    page = load(slug)
    if not page:
        print("no html")
        return 1
    index = page.find('"skills":[')
    print("skills idx", index)
    if index < 0:
        print(repr(page[:400]))
        return 1
    decoder = json.JSONDecoder()
    try:
        array, _end = decoder.raw_decode(page[index + 9:])
    except Exception as exc:  # noqa: BLE001
        print("ERR", exc)
        print(repr(page[index:index + 600]))
        return 1
    print("count", len(array))
    for item in array:
        if not isinstance(item, dict):
            print("  non-dict", type(item))
            continue
        print("-", item.get("skill_type"), "|", item.get("name"),
              "| keys:", sorted(item.keys()))
    print()
    print("=== first item full ===")
    print(json.dumps(array[0], ensure_ascii=False, indent=1)[:2500])
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
