import os, re, json, sys, time
import requests
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120 Safari/537.36")
HERE = os.path.dirname(os.path.abspath(__file__))
def un(p):
    return (p.replace('\\"', '"').replace("\\u003c", "<").replace("\\u003e", ">")
             .replace("\\u0026", "&").replace("\\u0027", "'").replace("\\n", "\n").replace("\\t", " "))
def strip(s):
    import html
    s = re.sub(r"<[^>]+>", " ", s)
    return re.sub(r"\s+", " ", html.unescape(s)).strip()
for slug in sys.argv[1:]:
    url = f"https://www.prydwen.gg/wuthering-waves/characters/{slug}"
    try:
        p = un(requests.get(url, headers={"User-Agent": UA}, timeout=60).text)
    except Exception as e:
        print(slug, "FAIL", e); continue
    out = []
    for kw in ["Rotation & Gameplay", "Rotation &amp; Gameplay", "Key Mechanics", "Rotation Concepts", "How to play", "Playstyle"]:
        i = p.find(kw)
        if i >= 0:
            seg = strip(p[i:i+9000])
            out.append(f"### {kw}\n{seg}")
    fn = os.path.join(HERE, slug + ".rot.txt")
    open(fn, "w", encoding="utf-8").write("SOURCE: " + url + "\n\n" + "\n\n".join(out))
    print(slug, "->", len("\n".join(out)))
    time.sleep(1)
