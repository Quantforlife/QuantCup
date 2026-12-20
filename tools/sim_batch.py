"""Bot-only calibration harness: reference strategies S0..S8 play whole rounds on many seeds (plan 14.2-14.5).
   python -m tools.sim_batch --rounds R1 R2 --seeds 40 --workers 4 [--freeze 0.2]"""
import argparse, math, random, sys, time
from multiprocessing import Pool
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from engine.config import load_config
from engine.engine import Engine

NAMES = {"S0": "do nothing", "S1": "random", "S3": "mean-rev A", "S4": "trend B", "S5": "news C", "S7": "basket arb", "S8": "reckless C"}
POS_WORDS = ("wins", "record", "raises", "secures", "beats")


class Player:
    def __init__(self, eng, tid, seed):
        self.e, self.tid, self.rng, self.n = eng, tid, random.Random(seed), 0
        self.hold_until, self.dir = 0, 0

    def send(self, t, **m):
        self.n += 1
        self.e.apply({"kind": "cmd", "team": self.tid, "client": "bot", "now": float(t) + self.n * 0.001,
                      "msg": {"op": "place", "cid": f"{self.tid}-{self.n}", **m}})

    def trade(self, t, asset, qty, typ="market"):
        if qty:
            self.send(t, asset=asset, side="buy" if qty > 0 else "sell", type=typ, qty=min(abs(qty), 50))

    def act(self, t, m, heads):
        ac, rp, h = m.accts[self.tid], m.rp, m.rp_hist
        pos = ac.pos
        s = self.tid
        if s == "S1" and t % 5 == 0:
            self.trade(t, "A", self.rng.choice([-1, 1]) * self.rng.randint(1, 10))
        elif s == "S3":
            dev = (rp["A"] - 10000) / 100
            if dev > 3.2 and pos["A"] > -150: self.trade(t, "A", -10)
            elif dev < -3.2 and pos["A"] < 150: self.trade(t, "A", 10)
            elif abs(dev) < 0.8 and pos["A"]: self.trade(t, "A", -max(-10, min(10, pos["A"])))
        elif s == "S4" and len(h["B"]) > 120:
            mom = (rp["B"] - h["B"][-120]) / 100
            tgt = 60 if mom > 2 else -60 if mom < -2 else 0
            self.trade(t, "B", max(-10, min(10, tgt - pos["B"])))
        elif s == "S5":
            for x in heads:
                if x["id"].endswith("-D"): continue
                self.dir = 1 if any(w in x["headline"].lower() for w in POS_WORDS) else -1
                if "C" in x["headline"]: self.hold_until = t + 60; self.trade(t, "C", self.dir * 40)
            if self.hold_until and t >= self.hold_until and pos["C"]:
                self.trade(t, "C", -max(-25, min(25, pos["C"])))
        elif s == "S7":
            gap = (rp["D"] - (rp["A"] + rp["B"] + rp["C"]) / 3) / 100
            if gap > 0.5 and pos["D"] > -150: self.trade(t, "D", -10)
            elif gap < -0.5 and pos["D"] < 150: self.trade(t, "D", 10)
            elif abs(gap) < 0.15 and pos["D"]: self.trade(t, "D", -max(-10, min(10, pos["D"])))
        elif s == "S8" and pos["C"] < 450:
            self.trade(t, "C", 25)


def one(args):
    rid, seed, freeze, cfgpath = args
    cfg = load_config(cfgpath)
    cfg["freeze_dd_pct"] = freeze
    teams = [{"id": s, "name": n, "track": "A"} for s, n in NAMES.items()]
    e = Engine(cfg, teams, f"sim-{seed}")
    e.apply({"kind": "admin", "op": "prepare", "args": {"round": rid}})
    e.apply({"kind": "admin", "op": "start"})
    pl = [Player(e, s, seed * 100 + i) for i, s in enumerate(NAMES) if s != "S0"]
    m = e.rt.markets["A"]
    t0 = time.perf_counter()
    mm_pnl = 0
    while e.state == "running":
        e.step_tick()
        heads = [x for _, x in e.drain() if x["type"] == "news"]
        for p in pl:
            p.act(e.rt.tick, m, heads)
        e.drain()
    r = e.results[rid]["teams"]
    fv = e.results[rid]["fv_final"]
    mm = m.accts["MM"]
    return {s: (r[s]["pnl"] / 100, r[s]["mdd"] / 100, r[s]["frozen"]) for s in NAMES}, time.perf_counter() - t0, (mm.cash + sum(q * fv[a] for a, q in mm.pos.items())) / 100


def spearman(a, b):
    def rk(d):
        o = sorted(d, key=lambda k: d[k]); return {k: i for i, k in enumerate(o)}
    ra, rb, n = rk(a), rk(b), len(a)
    return 1 - 6 * sum((ra[k] - rb[k]) ** 2 for k in a) / (n * (n * n - 1))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--rounds", nargs="+", default=["R1", "R2", "R3", "R4"])
    ap.add_argument("--seeds", type=int, default=20)
    ap.add_argument("--workers", type=int, default=1)
    ap.add_argument("--freeze", type=float, default=0.40)
    ap.add_argument("--config")
    a = ap.parse_args()
    pool = Pool(a.workers) if a.workers > 1 else None
    for rid in a.rounds:
        jobs = [(rid, s, a.freeze, a.config) for s in range(a.seeds)]
        res = pool.map(one, jobs) if pool else [one(j) for j in jobs]
        scores = [{s: v[0] - v[1] / 2 for s, v in r[0].items()} for r in res]
        print(f"\n=== {rid}: {a.seeds} seeds, freeze at {a.freeze:.0%}, {sum(r[1] for r in res) / len(res):.2f}s per round ===")
        print(f"{'strategy':<14}{'mean PnL':>10}{'mean MDD':>10}{'beats S1':>10}{'wins':>7}{'frozen':>8}")
        for s, n in NAMES.items():
            pn = [r[0][s][0] for r in res]; md = [r[0][s][1] for r in res]
            print(f"{s + ' ' + n:<14}{sum(pn) / len(pn):>10.0f}{sum(md) / len(md):>10.0f}"
                  f"{sum(sc[s] > sc['S1'] for sc in scores) / len(scores):>10.0%}"
                  f"{sum(max(sc, key=sc.get) == s for sc in scores) / len(scores):>7.0%}{sum(r[0][s][2] for r in res) / len(res):>8.0%}")
        pairs = [spearman(scores[i], scores[i + 1]) for i in range(0, len(scores) - 1, 2)]
        print(f"rank correlation between independent seeds: {sum(pairs) / len(pairs):.2f}   market-maker PnL per round (mean): {sum(r[2] for r in res) / len(res):,.0f} VC")
