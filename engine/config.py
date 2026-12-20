"""Default event configuration. Every number here is a [PROPOSED] starting value from the build plan.
Override any part with a JSON file (see load_config)."""
import copy, json


def N(id, win, kind, headline, effects, inf=None, **kw):
    d = {"id": id, "window": win, "kind": kind, "headline": headline, "effects": effects, "informed": inf}
    d.update(kw)
    return d


def INF(asset, lead=(20, 40), p=0.75):
    return {"asset": asset, "lead": list(lead), "p": p}


C_NAME, B_NAME = "Corvane Industries (C)", "Borealis Metals (B)"
SQ3 = [{"t": [300, 540], "depth": 0.2, "spread": 5.0, "noise": 2.0},
       {"t": [900, 1080], "depth": 0.2, "spread": 5.0, "noise": 2.0}]
SQ4 = [{"t": [1380, 1500], "depth": 0.2, "spread": 5.0, "noise": 1.5}]
MACRO = "Central bank surprises markets with sharp rates shock"

DEFAULT = {
    "start_cash": 10_000_000,          # units; 1 VC = 100 units
    "fee": 1,                          # units per share per side (humans only)
    "freeze_dd_pct": 0.40,             # D7 [PENDING]: 0.40 as in plan, or ~0.20 after calibration
    "band_pct": 10, "band_every": 10,
    "rate": {"per_s": 5.0, "burst": 10.0}, "max_open": 20,
    "tracks": {"B": ["A", "B"], "A": ["A", "B", "C", "D"]},
    "track_names": {"B": "Beginner", "A": "Advanced"},
    "assets": {
        "A": {"pos": 300, "maxq": 50, "noise": 0.30, "hs": 0.10, "sizes": [30, 40, 60], "cap": 400, "lam": 0.40},
        "B": {"pos": 120, "maxq": 25, "noise": 0.50, "hs": 0.20, "sizes": [15, 20, 30], "cap": 160, "lam": 0.20},
        "C": {"pos": 500, "maxq": 50, "noise": 0.20, "hs": 0.10, "sizes": [40, 60, 80], "cap": 600, "lam": 0.50},
        "D": {"pos": 220, "maxq": 50, "noise": 0.35, "hs": 0.15, "sizes": [20, 30, 40], "cap": 300, "lam": 0.15},
    },
    "fv": {"A": {"start": 100.0, "mu": 100.0, "kappa": 0.01, "sigma": 0.30},
           "B": {"start": 250.0, "sigma": 0.35, "drift": 0.05, "p_switch": 0.004},
           "C": {"start": 60.0, "sigma": 0.12}, "floor_frac": 0.10},
    "mm": {"gamma_units": 0.2, "levels": [1, 2, 4], "ar": 0.98, "absorb": 0.85},  # absorb: how fast MM "sees" jumps
    "noise_traders": {"p_market": 0.7, "mu_ln": 1.3862943611, "sd_ln": 0.6, "max": 30, "rumour_bias": 0.8,
                      "rumour_secs": 60, "rumour_size": 1.5},
    "informed": {"lots": 8, "secs": 15},
    "arb": {"p": 0.05, "gap_units": 80, "lots": 10},
    "rounds": {
        "P": {"name": "Practice", "weight": 0, "ticks": 1200, "windows": [], "specials": [],
              "news": [N("P-01", [400, 500], "clear", f"{C_NAME} wins small supply contract (practice)", {"C": 4.0}, INF("C")),
                       N("P-02", [600, 700], "clear", f"{B_NAME} secures export deal (practice)", {"B": 3.0}, INF("B"))]},
        "R1": {"name": "Calm market", "weight": 15, "ticks": 1200, "windows": [], "specials": [], "news": []},
        "R2": {"name": "News shock", "weight": 20, "ticks": 1500, "windows": [], "specials": [],
               "news": [N("N2-01", [180, 300], "clear", f"{C_NAME} wins major government contract", {"C": 6.0}, INF("C")),
                        N("N2-06", [300, 400], "clear", f"{B_NAME} secures long-term export deal", {"B": 5.0}, INF("B")),
                        N("N2-02", [420, 540], "clear", f"{C_NAME} recalls flagship product line", {"C": -8.0}, INF("C")),
                        N("N2-03", [720, 840], "misleading", f"{C_NAME} reports record quarterly revenue", {"C": -4.0}, INF("C")),
                        N("N2-07", [900, 1000], "misleading", f"{B_NAME} raises full-year guidance", {"B": -3.0}, INF("B")),
                        N("N2-04", [1020, 1140], "rumour", f"Unconfirmed: regulator may be probing {C_NAME}", {}, None,
                          bias=-1, denial="Regulator denies any probe into Corvane Industries (C)", denial_after=90),
                        N("N2-05", [1260, 1380], "macro", MACRO, {"A": -3.0, "B": -3.0, "C": -3.0}, INF("C"))]},
        "R3": {"name": "Liquidity crunch", "weight": 20, "ticks": 1500, "windows": SQ3,
               "specials": [{"tick": 720, "kind": "gap", "assets": ["A", "B", "C"], "pct": -4.0}],
               "news": [N("N3-01", [1150, 1250], "macro", MACRO, {"A": -3.0, "B": -3.0, "C": -3.0}, INF("C"))]},
        "R4": {"name": "Final", "weight": 25, "ticks": 1800, "windows": SQ4,
               "vol": {"from": 1200, "to": 1800, "end_mult": 1.5}, "board_freeze_from": 1500,
               "specials": [{"tick": 600, "kind": "force_regime", "asset": "B"},
                            {"tick": 900, "kind": "flash", "asset": "A", "delta": -6.0, "secs": 10, "kappa": 0.04, "kappa_secs": 60}],
               "news": [N("N4-01", [250, 350], "clear", f"{C_NAME} wins major government contract", {"C": 5.0}, INF("C")),
                        N("N4-02", [750, 850], "misleading", f"{C_NAME} announces record order backlog", {"C": -5.0}, INF("C")),
                        N("N4-03", [1050, 1150], "clear", f"{C_NAME} recalls flagship product line", {"C": -7.0}, INF("C")),
                        N("N4-04", [1300, 1400], "macro", MACRO, {"A": -3.0, "B": -3.0, "C": -3.0}, INF("C"))]},
    },
}


def _merge(a, b):
    for k, v in b.items():
        if isinstance(v, dict) and isinstance(a.get(k), dict):
            _merge(a[k], v)
        else:
            a[k] = v
    return a


def load_config(path=None):
    cfg = copy.deepcopy(DEFAULT)
    if path:
        with open(path, encoding="utf-8") as f:
            _merge(cfg, json.load(f))
    d = cfg["fv"]
    cfg["assets"]["D"]["start"] = (d["A"]["start"] + d["B"]["start"] + d["C"]["start"]) / 3
    for a in "ABC":
        cfg["assets"][a]["start"] = d[a]["start"]
    return cfg
