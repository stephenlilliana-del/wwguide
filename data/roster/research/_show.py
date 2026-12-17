"""Print a compact digest of a research json. Usage: python _show.py <slug> [maxchars]"""
import json, os, sys
HERE = os.path.dirname(os.path.abspath(__file__))
slug = sys.argv[1]
maxc = int(sys.argv[2]) if len(sys.argv) > 2 else 2200
d = json.load(open(os.path.join(HERE, slug + ".json"), encoding="utf-8"))
print("URL:", d["url"], "| META:", d["meta"])
for i, s in enumerate(d["sections"]):
    print(f"--- [{i}] h{s['lvl']} {s['title']} ({len(s['text'])}) ---")
    print(s["text"][:maxc])
