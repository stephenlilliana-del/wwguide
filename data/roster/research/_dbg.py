import json
import re
import sys

import requests

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120 Safari/537.36")
slug = sys.argv[1]
p = requests.get(f"https://www.prydwen.gg/wuthering-waves/characters/{slug}",
                 headers={"User-Agent": UA}, timeout=90).text
p = p.replace('\\"', '"')
p = p.replace("\\u003c", "<").replace("\\u003e", ">")
p = p.replace("\\u0026", "&").replace("\\u0027", "'")
i = p.find('"skills":[')
print("idx", i)
dec = json.JSONDecoder()
try:
    arr, end = dec.raw_decode(p[i + 9:])
    print("parsed", len(arr))
    for s in arr:
        print(s.get("skill_type"), "|", s.get("name"), "|", sorted(s.keys()))
except Exception as exc:
    print("ERR", exc)
    print(repr(p[i:i + 800]))
