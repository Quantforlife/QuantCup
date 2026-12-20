"""Create team tokens + printable cards.  python -m tools.make_tokens config/teams.csv [--url https://host]
Stores only hashes in data/tokens.json; plain tokens go to data/cards.html (print it, then delete it)."""
import argparse, csv, json, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from server.app import new_token, H

p = argparse.ArgumentParser()
p.add_argument("teams")
p.add_argument("--url", default="http://192.168.50.10:8000")
p.add_argument("--data", default="data")
a = p.parse_args()
Path(a.data).mkdir(exist_ok=True)
rows = list(csv.DictReader(open(a.teams, newline="", encoding="utf-8")))
toks = {r["team_id"]: new_token() for r in rows}
Path(a.data, "tokens.json").write_text(json.dumps({t: H(v) for t, v in toks.items()}, indent=1))
try:
    import segno
    qr = lambda u: segno.make(u).svg_inline(scale=3)
except ImportError:
    qr = lambda u: ""
cards = []
for r in rows:
    t = toks[r["team_id"]]
    link = f"{a.url}/?t={t}"
    cards.append(f"<div class=c><h3>{r['team_name']}</h3><p>{'Advanced' if r['track'].upper() == 'A' else 'Beginner'} track</p>"
                 f"<p>Address: <b>{a.url}</b><br>Team code: <b style='font-size:22px;letter-spacing:3px'>{t}</b></p>{qr(link)}</div>")
Path(a.data, "cards.html").write_text("<meta charset=utf-8><style>.c{display:inline-block;width:300px;border:1px solid #444;padding:10px;margin:6px;font:14px sans-serif;"
                                      "page-break-inside:avoid}</style>" + "".join(cards))
print(f"{len(rows)} tokens created. Print {a.data}/cards.html, then delete it. Server keeps only hashes.")
