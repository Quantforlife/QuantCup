"""Hidden fair values (A mean-reverting, B trending, C volatile + news, D basket) and the news schedule."""
from .rng import stream


def rhe(x):                       # round half to even -> integer units from a VC float
    return round(x * 100)


class FairValue:
    def __init__(self, cfg, master, rid):
        rc, f = cfg["rounds"][rid], cfg["fv"]
        self.f, self.rc = f, rc
        self.fv = {a: f[a]["start"] for a in "ABC"}
        self.rng = {a: stream(master, rid, a, "fv") for a in "ABC"}
        self.rng_reg = stream(master, rid, "B", "regime")
        self.regime = 0                              # -1, 0, +1 (B starts flat)
        self.kappa_a, self.kappa_until = f["A"]["kappa"], 0
        self.pending = {a: 0.0 for a in "ABC"}       # jumps the market-maker has not "seen" yet (VC)
        self.absorb = cfg["mm"]["absorb"]
        self.flash = None
        self.vol = rc.get("vol")
        self.floor = {a: f[a]["start"] * f["floor_frac"] for a in "ABC"}
        # resolve news timeline from the seed (fixed order => deterministic)
        nr = stream(master, rid, "*", "news")
        self.news = []
        for it in rc["news"]:
            rel = nr.randint(*it["window"])
            lead = nr.randint(*it["informed"]["lead"]) if it.get("informed") else 0
            u = nr.random()
            e = {"item": it, "tick": rel, "inf_start": None, "inf_dir": 0, "denial_tick": None}
            if it.get("informed"):
                inf = it["informed"]
                truth = it["effects"].get(inf["asset"], 0)
                d = 1 if truth > 0 else -1
                e["inf_dir"] = d if u < inf["p"] else -d
                e["inf_start"] = max(1, rel - lead)
                e["inf_asset"] = inf["asset"]
            if it.get("denial"):
                e["denial_tick"] = rel + it["denial_after"]
            self.news.append(e)
        self.specials = {}
        for s in rc["specials"]:
            self.specials.setdefault(s["tick"], []).append(s)

    def vol_mult(self, t):
        v = self.vol
        if not v or t <= v["from"]:
            return 1.0
        return 1.0 + (v["end_mult"] - 1.0) * min(1.0, (t - v["from"]) / (v["to"] - v["from"]))

    def _jump(self, a, delta):
        self.fv[a] += delta
        self.pending[a] += delta

    def advance(self, t):
        """Move every fair value one tick. Returns headlines due this tick (text only, never effects)."""
        f, vm = self.f, self.vol_mult(t)
        for s in self.specials.get(t, []):
            if s["kind"] == "gap":
                for a in s["assets"]:
                    self._jump(a, self.fv[a] * s["pct"] / 100)
            elif s["kind"] == "force_regime":
                self.regime = -self.regime if self.regime else (1 if self.rng_reg.random() < 0.5 else -1)
            elif s["kind"] == "flash":
                self.flash = {"a": s["asset"], "left": s["secs"], "step": s["delta"] / s["secs"]}
                self.kappa_a, self.kappa_until = s["kappa"], t + s["secs"] + s["kappa_secs"]
        if self.kappa_until and t > self.kappa_until:
            self.kappa_a, self.kappa_until = f["A"]["kappa"], 0
        # A: mean reverting
        a = self.fv["A"]
        self.fv["A"] = a + self.kappa_a * (f["A"]["mu"] - a) + f["A"]["sigma"] * vm * self.rng["A"].gauss(0, 1)
        if self.flash and self.flash["left"] > 0:
            self._jump(self.flash["a"], self.flash["step"])
            self.flash["left"] -= 1
        # B: regime-switching drift
        u = self.rng_reg.random()
        if u < f["B"]["p_switch"]:
            w = self.rng_reg.random()
            self.regime = (0 if w < 0.6 else -1) if self.regime == 1 else (0 if w < 0.6 else 1) if self.regime == -1 else (1 if w < 0.5 else -1)
        self.fv["B"] += self.regime * f["B"]["drift"] + f["B"]["sigma"] * vm * self.rng["B"].gauss(0, 1)
        # C: random walk (+ news jumps below)
        self.fv["C"] += f["C"]["sigma"] * vm * self.rng["C"].gauss(0, 1)
        heads = []
        for e in self.news:
            it = e["item"]
            if e["tick"] == t:
                for asset, pct in it["effects"].items():
                    self._jump(asset, self.fv[asset] * pct / 100)
                heads.append({"id": it["id"], "headline": it["headline"]})
            if e["denial_tick"] == t:
                heads.append({"id": it["id"] + "-D", "headline": it["denial"]})
        for k in "ABC":                                   # reflect at 10% floor
            if self.fv[k] < self.floor[k]:
                self.fv[k] = 2 * self.floor[k] - self.fv[k]
            self.pending[k] *= self.absorb
        return heads

    def d(self):
        return (self.fv["A"] + self.fv["B"] + self.fv["C"]) / 3

    def seen(self, asset):
        """What the market-maker believes before its own noise (jumps are absorbed with a lag)."""
        return (self.d() - sum(self.pending.values()) / 3) if asset == "D" else self.fv[asset] - self.pending[asset]

    def units(self, asset):
        return rhe(self.d() if asset == "D" else self.fv[asset])
