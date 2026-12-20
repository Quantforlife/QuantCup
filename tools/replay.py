"""Rebuild a whole event from the log and print the official scores (R-15 / R-19 verification).
   python -m tools.replay data [--teams config/teams.csv] [--audit] [--seed SEED]"""
import argparse, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from engine.config import load_config
from engine.engine import Engine
from server.app import load_teams
from server.persistence import Journal, replay

ap = argparse.ArgumentParser()
ap.add_argument("data")
ap.add_argument("--teams", help="teams.csv (default: data/teams.json written by the server)")
ap.add_argument("--config")
ap.add_argument("--seed", help="revealed master seed (default: data/master_seed.txt)")
ap.add_argument("--audit", action="store_true", help="pairwise value-transfer (collusion) report")
a = ap.parse_args()
seed = a.seed or Path(a.data, "master_seed.txt").read_text().strip()
entries, _ = Journal.read(str(Path(a.data, "events.jsonl")))
if not entries:
    sys.exit("empty log")
import json
teams = load_teams(a.teams) if a.teams else json.loads(Path(a.data, "teams.json").read_text())
eng = Engine(load_config(a.config), teams, seed)
bad = replay(eng, entries)
print(f"replayed {len(entries)} log lines; hash mismatches at ticks: {bad or 'none'}; final hash {eng.state_hash()}")
for rid, r in eng.results.items():
    print(f"\n{rid}")
    for t, x in sorted(r["teams"].items(), key=lambda kv: -kv[1]["score"]):
        print(f"  {t:<8}{x['track']} pnl {x['pnl'] / 100:>10,.2f}  mdd {x['mdd'] / 100:>9,.2f}  score {x['score'] / 100:>10,.2f}  pts {x['pts']:.2f}")
if a.audit and eng.rt:
    flows = {}
    for m in eng.rt.markets.values():
        for tick, asset, p, q, buyer, seller, rp in m.fill_log:
            if buyer in m.accts and seller in m.accts and not m.accts[buyer].bot and not m.accts[seller].bot:
                edge = (p - rp) * q                         # buyer overpaid vs reference => value moved buyer -> seller
                flows[(buyer, seller)] = flows.get((buyer, seller), 0) + edge
    pairs = {}
    for (b, s), v in flows.items():
        k = tuple(sorted((b, s)))
        pairs[k] = pairs.get(k, 0) + (v if (b, s) == k else -v)
    print("\nLast prepared round, team-to-team value transfer vs Reference Price (VC); large one-sided numbers merit a look:")
    for (x, y), v in sorted(pairs.items(), key=lambda kv: -abs(kv[1]))[:10]:
        print(f"  {x} -> {y}: {v / 100:,.2f}" if v > 0 else f"  {y} -> {x}: {-v / 100:,.2f}")
