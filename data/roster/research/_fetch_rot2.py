import os, re, sys, time, html
import requests
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120 Safari/537.36")
HERE = os.path.dirname(os.path.abspath(__file__))
def un(p):
    return (p.replace('\\"', '"').replace("\\u003c", "<").replace("\\u003e", ">")
             .replace("\\u0026", "&").replace("\\u0027", "'").replace("\\n", "\n").replace("\\t", " "))
def strip(s):
    s = re.sub(r"<[^>]+>", " ", s)
    return re.sub(r"\s+", " ", html.unescape(s)).strip()
for slug in sys.argv[1:]:
    url = f"https://www.prydwen.gg/wuthering-waves/characters/{slug}"
    try:
        p = un(requests.get(url, headers={"User-Agent": UA}, timeout=60).text)
    except Exception as e:
        print(slug, "FAIL", e); continue
    hits = []
    for kw in ["Rotation & Gameplay", "Rotation &amp; Gameplay", "Rotation:", "Standard Rotation", "Rotation Concepts", "How to Rotate", "rotation"]:
        for m in re.finditer(re.escape(kw), p):
            seg = strip(p[max(0, m.start()-200):m.start()+7000])
            hits.append((kw, m.start(), seg))
    fn = os.path.join(HERE, slug + ".rot2.txt")
    with open(fn, "w", encoding="utf-8") as f:
        f.write("SOURCE: " + url + "\n")
        for kw, pos, seg in hits[:4]:
            f.write(f"\n\n##### {kw} @ {pos}\n{seg}")
    print(slug, "hits", len(hits), "->", os.path.getsize(fn))
    time.sleep(1)
