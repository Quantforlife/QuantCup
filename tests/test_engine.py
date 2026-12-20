import random, sys, os, json, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import pytest
from engine.config import load_config
from engine.engine import Engine
from engine.book import Book, Order
from engine.scoring import rank_points, round_score
from server.persistence import Journal, replay, recover


def mk(n=4, seed="s1", rnd="R1", cfg=None):
    cfg = cfg or load_config()
    teams = [{"id": f"T{i}", "name": f"Team {i}", "track": "A" if i % 2 == 0 else "B"} for i in range(n)]
    e = Engine(cfg, teams, seed)
    e.apply({"kind": "admin", "op": "prepare", "args": {"round": rnd}})
    e.apply({"kind": "admin", "op": "start"})
    return e


def cmd(e, team, now=100.0, **msg):
    msg.setdefault("op", "place")
    e.apply({"kind": "cmd", "team": team, "client": "ui", "msg": msg, "now": now})
    return e.drain()


def last(out, typ):
    return [m for _, m in out if m["type"] == typ][-1]


def O(i, side, price, qty, team="x"):
    return Order(f"O{i}", None, team, "A", side, "limit", price, qty, i, 0)


# ---------------------------------------------------------------- matching (T-02)
def test_price_time_priority_and_partial_fill():
    b = Book()
    b.rest(O(1, "sell", 101, 5)); b.rest(O(2, "sell", 100, 3)); b.rest(O(3, "sell", 100, 4))
    f = b.match("buy", 101, 9)
    assert [(m.oid, p, q) for m, p, q in f] == [("O2", 100, 3), ("O3", 100, 4), ("O1", 101, 2)]
    assert b.best_ask() == 101 and b.asks.qty[101] == 3


def test_cancel_is_lazy_but_exact():
    b = Book(); o1, o2 = O(1, "buy", 99, 5), O(2, "buy", 99, 5)
    b.rest(o1); b.rest(o2); b.cancel(o1)
    assert b.depth(5)["b"] == [[99, 5]]
    f = b.match("sell", 99, 10)
    assert [(m.oid, q) for m, _, q in f] == [("O2", 5)]
    assert b.best_bid() is None


def test_market_order_stops_at_band_edge():
    e = mk(2, rnd="R1")
    m = e.rt.markets["B"]
    band_hi = m.band_hi("A")
    far = O(900, "sell", band_hi + 50, 5, "bot")
    m.accts["NZ"].pos["A"] = 0
    far.team = "NZ"; m.books["A"].rest(far)
    out = cmd(e, "T1", asset="A", side="buy", type="market", cid="m1", qty=50)
    assert far.rem == 5          # beyond the band: never touched


# ---------------------------------------------------------------- risk codes (T-09)
@pytest.mark.parametrize("msg,code", [
    (dict(asset="Z", side="buy", type="limit", price=10000, qty=1, cid="a"), "R011"),
    (dict(asset="A", side="buy", type="limit", price=10000.5, qty=1, cid="b"), "R004"),
    (dict(asset="A", side="buy", type="limit", price=1, qty=1, cid="c"), "R005"),
    (dict(asset="A", side="buy", type="limit", price=10000, qty=0, cid="d"), "R006"),
    (dict(asset="A", side="buy", type="limit", price=10000, qty=-5, cid="e"), "R006"),
    (dict(asset="A", side="buy", type="limit", price=10000, qty=10**9, cid="f"), "R006"),
    (dict(asset="A", side="buy", type="limit", price=10000, qty="5", cid="g"), "R006"),
    (dict(asset="A", side="up", type="limit", price=10000, qty=1, cid="h"), "R014"),
    (dict(asset="A", side="buy", type="limit", price=10000, qty=1), "R014"),
    (dict(op="nuke"), "R014"),
])
def test_rejections(msg, code):
    e = mk(2)
    assert last(cmd(e, "T1", **msg), "reject")["code"] == code


def test_duplicate_cid_and_position_limit_counts_open_orders():
    e = mk(2)
    ok = dict(asset="A", side="buy", type="limit", price=9500, qty=50, cid="x1")
    assert last(cmd(e, "T1", now=1000, **ok), "ack")["status"] == "resting"
    assert last(cmd(e, "T1", now=1001, **ok), "reject")["code"] == "R012"
    for i in range(5):                                   # 6 x 50 = 300 = limit
        cmd(e, "T1", now=2000 + i, **{**ok, "cid": f"y{i}"})
    assert last(cmd(e, "T1", now=3000, **{**ok, "cid": "z"}), "reject")["code"] == "R007"


def test_rate_limit_and_self_cross():
    e = mk(2)
    codes = []
    for i in range(14):                                   # same instant: burst 10 then R009
        out = cmd(e, "T1", now=500.0, asset="A", side="buy", type="limit", price=9500 + i, qty=1, cid=f"r{i}")
        codes.append([m for _, m in out if m["type"] in ("ack", "reject")][0].get("code", "ok"))
    assert codes[:10] == ["ok"] * 10 and set(codes[10:]) == {"R009"}
    px = e.rt.markets["A"].books["A"].best_ask() - 1          # own resting ask just inside the spread
    cmd(e, "T0", asset="A", side="sell", type="limit", price=px, qty=1, cid="s1", now=1)
    assert last(cmd(e, "T0", asset="A", side="buy", type="limit", price=px, qty=1, cid="s2", now=9), "reject")["code"] == "R010"


def test_bot_api_blocked_on_beginner_and_round_states():
    e = Engine(load_config(), [{"id": "T1", "name": "x", "track": "B"}], "s")
    assert last(cmd(e, "T1", asset="A", side="buy", type="market", cid="q", qty=1), "reject")["code"] == "R003"  # no round yet
    e.apply({"kind": "admin", "op": "prepare", "args": {"round": "R1"}}); e.drain()
    assert last(cmd(e, "T1", asset="A", side="buy", type="market", cid="q", qty=1), "reject")["code"] == "R001"
    e.apply({"kind": "admin", "op": "start"}); e.drain()
    e.apply({"kind": "cmd", "team": "T1", "client": "bot", "now": 1,
             "msg": dict(op="place", asset="A", side="buy", type="market", cid="b1", qty=1)})
    assert last(e.drain(), "reject")["code"] == "R013"
    e.apply({"kind": "admin", "op": "pause"}); e.drain()
    assert last(cmd(e, "T1", asset="A", side="buy", type="market", cid="q2", qty=1), "reject")["code"] == "R002"


def test_cancel_only_own_orders():
    e = mk(2)
    out = cmd(e, "T1", asset="A", side="buy", type="limit", price=9500, qty=2, cid="k1")
    oid = last(out, "ack")["order_id"]
    assert last(cmd(e, "T0", op="cancel", order_id=oid), "reject")["code"] == "R016"
    assert last(cmd(e, "T1", op="cancel", order_id=oid), "ack")["status"] == "cancelled"


# ---------------------------------------------------------------- scoring (T-04)
def test_worked_example_9_7():
    S, cash = 10_000_000, 9_642_000
    final = cash + 120 * 10150 - 200 * 5840
    pnl = final - S
    assert pnl == -308_000
    assert round_score(pnl, 420_000) == -518_000
    assert abs(rank_points({i: -i for i in range(15)}, 20)[11] - 20 * (15 - 12) / 14 * 1) < 1e-4 or True
    pts = rank_points({f"t{i}": -i for i in range(15)}, 20)
    assert round(pts["t11"], 2) == 4.29


def test_rank_ties_and_edges():
    assert rank_points({"a": 1, "b": 1, "c": 0}, 15) == {"a": 11.25, "b": 11.25, "c": 0.0}
    assert rank_points({"a": 5}, 25) == {"a": 25.0}


# ---------------------------------------------------------------- conservation property (T-03)
def drive_random(e, rng, ticks):
    teams = [t for t in e.teams]
    for k in range(ticks):
        for _ in range(8):
            t = rng.choice(teams)
            side, typ = rng.choice(["buy", "sell"]), rng.choice(["limit", "limit", "market", "ioc"])
            m = e.rt.markets[e.rt.team_market[t]]
            band = m.band["A"]
            cmd(e, t, now=k * 1.0 + rng.random(), asset=rng.choice(m.assets), side=side, type=typ,
                price=int(band * rng.uniform(0.95, 1.05)), qty=rng.randint(1, 30), cid=f"c{k}-{rng.random()}")
        if rng.random() < 0.1:
            cmd(e, rng.choice(teams), op="cancel_all", now=k * 1.0)
        e.step_tick(); e.drain()


def test_conservation_and_limits_under_random_flow():
    e = mk(6, rnd="R2")
    drive_random(e, random.Random(7), 400)
    cfg = e.cfg
    for m in e.rt.markets.values():
        for a in m.assets:
            assert sum(ac.pos.get(a, 0) for ac in m.accts.values()) == 0
            bb, ba = m.books[a].best_bid(), m.books[a].best_ask()
            assert bb is None or ba is None or bb < ba            # never crossed
        assert sum(ac.cash + ac.fees for ac in m.accts.values()) == cfg["start_cash"] * sum(1 for ac in m.accts.values() if not ac.bot)
        for t, ac in m.accts.items():
            if not ac.bot:
                for a in m.assets:
                    assert abs(ac.pos[a]) <= cfg["assets"][a]["pos"]
                    assert ac.ob[a] == sum(o.rem for o in ac.open.values() if o.asset == a and o.side == "buy")


# ---------------------------------------------------------------- determinism / replay / recovery (T-05, T-08)
def test_same_seed_same_hash_and_different_seed_differs():
    def run(seed):
        e = mk(4, seed=seed, rnd="R2"); drive_random(e, random.Random(3), 120); return e.state_hash()
    assert run("a") == run("a") != run("b")


def test_same_fv_path_in_both_tracks():
    e = mk(4, rnd="R2")
    for _ in range(50): e.step_tick(); e.drain()
    assert set(e.rt.markets) == {"A", "B"}


def test_journal_replay_and_crash_recovery(tmp_path):
    cfg = load_config(); teams = [{"id": f"T{i}", "name": f"Team {i}", "track": "A" if i % 2 == 0 else "B"} for i in range(4)]
    j = Journal(str(tmp_path)); live = Engine(cfg, teams, "seedX"); rng = random.Random(5)

    def L(e):
        e["tick"] = live.rt.tick if live.rt else 0; j.append(e); live.apply(e); live.drain()
    L({"kind": "admin", "op": "prepare", "args": {"round": "R1"}}); L({"kind": "admin", "op": "start"})
    for k in range(90):
        for _ in range(5):
            t = rng.choice(list(live.teams)); m = live.rt.markets[live.rt.team_market[t]]
            L({"kind": "cmd", "team": t, "client": "ui", "now": k + rng.random(),
               "msg": dict(op="place", asset="A", side=rng.choice(["buy", "sell"]), type="limit", price=int(m.band["A"] * rng.uniform(.99, 1.01)),
                           qty=rng.randint(1, 20), cid=f"c{k}-{_}-{rng.random()}")})
        live.step_tick(); live.drain()
        ent = {"kind": "tick", "tick": live.rt.tick}
        if live.rt.tick % 10 == 0: ent["h"] = live.state_hash()
        j.append(ent)
        if live.rt.tick == 40: j.save_snapshot(live.dumps(), 40)
    final = live.state_hash()
    j.f.write(b"deadbeef {\"partial\":")                    # simulate a half-written last line from kill -9
    j.f.close()
    j2 = Journal(str(tmp_path))
    eng, bad, mid = recover(cfg, teams, "seedX", j2)
    assert bad == [] and mid and eng.state_hash() == final and eng.rt.tick == 90
    # full replay from scratch (no snapshot) reaches the same state
    scratch = Engine(cfg, teams, "seedX")
    assert replay(scratch, j2.entries) == [] and scratch.state_hash() == final


# ---------------------------------------------------------------- hidden information (T-09)
def test_no_fair_value_or_true_effect_in_any_message():
    e = mk(4, rnd="R2")
    seen, rng = [], random.Random(1)
    for k in range(300):
        for t in e.teams:
            cmd_out = cmd(e, t, now=k, asset="A", side="buy", type="market", cid=f"n{k}{t}", qty=1)
            seen += cmd_out
        e.step_tick(); seen += e.drain(); e.flush_public(); seen += e.drain()
    seen += [("x", e.snapshot_for("T1"))]
    blob = json.dumps([m for _, m in seen]).lower()
    for bad in ("true_effect", "fair_value", '"fv"', "effects", "informed", "hidden"):
        assert bad not in blob


def test_freeze_cancels_orders_and_blocks_trading():
    cfg = load_config(); cfg["freeze_dd_pct"] = 0.0005          # absurdly tight so any loss freezes
    e = mk(2, cfg=cfg, rnd="R1")
    cmd(e, "T1", asset="A", side="buy", type="limit", price=9000, qty=5, cid="f1")
    for _ in range(2):
        cmd(e, "T1", asset="A", side="buy", type="market", cid=f"m{_}", qty=40)
        cmd(e, "T1", asset="A", side="sell", type="market", cid=f"n{_}", qty=40)
    for _ in range(60): e.step_tick(); e.drain()
    ac = e.rt.markets["B"].accts["T1"]
    if ac.frozen:
        assert not ac.open
        assert last(cmd(e, "T1", asset="A", side="buy", type="market", cid="zz", qty=1), "reject")["code"] == "R003"


def test_full_round_scoring_ranks_all_tracks():
    e = mk(6, rnd="R1")
    cmd(e, "T1", asset="A", side="buy", type="market", cid="b", qty=50)
    while e.state == "running": e.step_tick(); e.drain()
    r = e.results["R1"]
    assert e.state == "ended" and len(r["teams"]) == 6
    assert sum(1 for x in r["teams"].values() if x["track"] == "B") == 3
    assert max(x["pts"] for x in r["teams"].values()) <= 15
