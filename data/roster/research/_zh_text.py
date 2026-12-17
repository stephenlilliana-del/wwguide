"""把已经抓下来的 zh_<slug>.html 转成正文 zh_<slug>.wgg.txt（只读本地文件，不联网）。

用法:
    py -3.15 data/roster/research/_zh_text.py

早先那批中文页只存了 HTML 没存正文；这里用和 _fetch_wgg_page.py 相同的
去标签规则补出来，已经有正文的不覆盖。
"""

from __future__ import annotations

import glob
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from _fetch_wgg_page import to_text  # noqa: E402


def main() -> int:
    for path in sorted(glob.glob(os.path.join(HERE, "zh_*.html"))):
        out = path[: -len(".html")] + ".wgg.txt"
        if os.path.isfile(out):
            continue
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            text = to_text(handle.read())
        with open(out, "w", encoding="utf-8") as handle:
            handle.write(text)
        print(f"ok {os.path.basename(out)}: 正文 {len(text)} 字")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
