"""The engine: round state machine, command routing, scoring. Pure logic, no I/O. Single-threaded by design:
the server feeds it entries one at a time (apply) and clock ticks (step_tick)."""
import hashlib, pickle
from collections import deque
from .fairvalue import FairValue
from .market import Market, CODES
from .scoring import rank_points, statement


class RoundRT:
    def __init__(self, eng, rid):
        self.id, self.rc, self.tick = rid, eng.cfg["rounds"][rid], 0
        self.duration = self.rc["ticks"]
        self.fv = FairValue(eng.cfg, eng.seed, rid)
        self.markets, self.team_market, self.news_log = {}, {}, []

    def mult(self, t):
        for w in self.rc["windows"]:
            if w["t"][0] <= t < w["t"][1]:
                return w["depth"], w["spread"], w["noise"]
        return 1.0, 1.0, 1.0


class Engine:
    def __init__(self, cfg, teams, seed):
        self.cfg, self.seed = cfg, str(seed)
        self.teams = {t["id"]: {"status": "active", "pod": "", "college": "", "members": "", **t} for t in teams}
        self.state, self.rt = "idle", None
        self.results, self.memo = {}, {}
        self.outbox, self.seq, self.tick_ms = [], 0, 0.0
        self.board_cache, self.board_frozen, self.board_hist = None, False, {}
        self.notice = ""

    # ------------------------------------------------------------------ output
    def emit(self, target, msg):
        self.seq += 1
        msg["seq"], msg["ts"] = self.seq, self.rt.tick if self.rt else 0
        self.outbox.append((target, msg))

    def drain(self):
        o, self.outbox = self.outbox, []
        return o

    def flush_public(self):
        """Throttled by the server (4/s): changed books and batched tape, per market."""
        if not self.rt:
            return
        for k, m in self.rt.markets.items():
            v = m.version()
            if v != m.pub_ver:
                m.pub_ver = v
                self.emit("m:" + k, m.depth_msg())
            if m.tape:
                self.emit("m:" + k, {"type": "tape", "trades": m.tape})
                m.tape = []

    # ------------------------------------------------------------------ entries (live and replay)
    def apply(self, e):
        if e["kind"] == "cmd":
            t = e["team"]
            m = self.rt.markets.get(self.rt.team_market.get(t)) if self.rt else None
            msg = e["msg"]
            if not m or t not in m.accts:
                return self.emit("t:" + t, {"type": "reject", "cid": msg.get("cid"), "code": "R003", "message": CODES["R003"]})
            m.handle(t, msg, e.get("client", "ui"), e["now"])
            self.rt  # noqa
            return None
        return self._admin(e["op"], e.get("args") or {})

    def step_tick(self):
        if self.state != "running":
            return
        rt = self.rt
        rt.tick += 1
        t = rt.tick
        heads = rt.fv.advance(t)
        for m in rt.markets.values():
            m.bots_act(t)
            m.compute_rp(t)
            m.mark(t)
        for h in heads:
            h["tick"] = t
            rt.news_log.append(h)
            self.emit("*", {"type": "news", **h})
        fz = rt.rc.get("board_freeze_from")
        if fz and t == fz:
            self.board_cache, self.board_frozen = self.board(), True
            self.emit("*", {"type": "board", **self.board_cache, "frozen": True})
        elif t % 2 == 0 and not self.board_frozen:
            self.emit("*", {"type": "board", **self.board()})
        if t % 30 == 0:
            self._rank_history()
        if t >= rt.duration:
            self._finish()

    # ------------------------------------------------------------------ admin / state machine
    def _round_msg(self):
        rt = self.rt
        self.emit("*", {"type": "round", "state": self.state, "id": rt.id if rt else None,
                        "name": rt.rc["name"] if rt else "", "duration": rt.duration if rt else 0,
                        "tick": rt.tick if rt else 0})

    def _admin(self, op, a):
        st = self.state
        if op == "prepare":
            if st in ("running", "paused"):
                return {"ok": False, "error": "a round is in progress"}
            rid = a.get("round")
            if rid not in self.cfg["rounds"]:
                return {"ok": False, "error": "unknown round"}
            self.rt = RoundRT(self, rid)
            groups = {}
            for tid, t in self.teams.items():
                if t["status"] == "active":
                    groups.setdefault((t["track"], t.get("pod", "")), []).append(tid)
            for (track, pod), ids in groups.items():
                key = f"{track}{pod}"
                self.rt.markets[key] = Market(self, key, track, ids)
                for i in ids:
                    self.rt.team_market[i] = key
            self.state, self.board_frozen, self.board_cache, self.board_hist = "ready", False, None, {}
            self._round_msg()
            return {"ok": True}
        if op == "start" and st == "ready":
            self.state = "running"
            for m in self.rt.markets.values():
                m.bots_act(0)
                m.compute_rp(0)
                m.mark(0)
            self._round_msg()
            return {"ok": True}
        if op == "pause" and st == "running":
            self.state = "paused"
            self._round_msg()
            return {"ok": True}
        if op == "resume" and st == "paused":
            self.state = "running"
            self._round_msg()
            return {"ok": True}
        if op == "end" and st in ("running", "paused"):
            self._finish()
            return {"ok": True}
        if op in ("freeze", "unfreeze", "dq"):
            return self._team_admin(op, a)
        if op == "notice":
            self.notice = str(a.get("text", ""))[:140]
            self.emit("*", {"type": "notice", "text": self.notice})
            return {"ok": True}
        if op == "memo":
            self.memo[a["team"]] = max(0, min(20, float(a["points"])))
            return {"ok": True}
        if op == "reveal" and st == "ended":
            self.state = "revealed"
            self.emit("*", {"type": "reveal", "round": self.rt.id, "tracks": self.reveal_rows(self.rt.id)})
            self._round_msg()
            return {"ok": True}
        if op == "reveal_total":
            self.emit("*", {"type": "reveal_total", "tracks": self.standings(reverse=True)})
            return {"ok": True}
        return {"ok": False, "error": f"'{op}' not allowed in state '{st}'"}

    def _team_admin(self, op, a):
        t = a.get("team")
        if t not in self.teams:
            return {"ok": False, "error": "unknown team"}
        if op == "dq":
            self.teams[t]["status"] = "disqualified"
        m = self.rt.markets.get(self.rt.team_market.get(t)) if self.rt else None
        ac = m.accts.get(t) if m else None
        if ac:
            if op == "unfreeze" and self.teams[t]["status"] == "active":
                ac.frozen, ac.exempt = False, True
                self.emit("t:" + t, {"type": "unfrozen"})
            elif op in ("freeze", "dq"):
                m.freeze(ac, str(a.get("reason") or ("disqualified" if op == "dq" else "operator")))
        return {"ok": True}

    # ------------------------------------------------------------------ round end and scoring
    def _finish(self):
        rt, S = self.rt, self.cfg["start_cash"]
        fvu = {a: rt.fv.units(a) for a in "ABCD"}
        per_track, rows, stm = {}, {}, {}
        for m in rt.markets.values():
            for tid, ac in m.accts.items():
                if ac.bot:
                    continue
                final = ac.cash + sum(q * fvu[a] for a, q in ac.pos.items())
                pnl = final - S
                rows[tid] = {"pnl": pnl, "mdd": ac.mdd, "score": pnl - ac.mdd / 2, "final_equity": final,
                             "frozen": ac.frozen, "track": m.track, "pts": 0.0}
                stm[tid] = statement(tid, ac.fills, fvu, ac.series, ac.fees)
                stm[tid]["fills"] = ac.fills
                if self.teams[tid]["status"] == "active":
                    per_track.setdefault(m.track, {})[tid] = rows[tid]["score"]
        w = rt.rc["weight"]
        for track, sc in per_track.items():
            for tid, p in rank_points(sc, w).items():
                rows[tid]["pts"] = p
        for tid in rows:
            rows[tid]["status"] = self.teams[tid]["status"]
        self.results[rt.id] = {"weight": w, "teams": rows, "stmts": stm, "fv_final": fvu, "news": rt.news_log}
        self.state, self.board_frozen = "ended", False
        self._round_msg()
        self.emit("*", {"type": "board", **self.board()})

    def reveal_rows(self, rid):
        res, out = self.results[rid]["teams"], {}
        for track in self.cfg["tracks"]:
            rs = sorted(((t, r) for t, r in res.items() if r["track"] == track), key=lambda kv: kv[1]["score"])
            out[track] = [{"team": t, "name": self.teams[t]["name"], "college": self.teams[t]["college"],
                           "score": r["score"] / 100, "pts": r["pts"], "pnl": r["pnl"] / 100} for t, r in rs]
        return out

    def standings(self, reverse=False):
        """Totals per track, ordered by the tie-break chain: total, R4 points, lower sum MDD, memo."""
        out = {}
        for track in self.cfg["tracks"]:
            rows = []
            for tid, t in self.teams.items():
                if t["track"] != track:
                    continue
                pts = {r: self.results[r]["teams"][tid]["pts"] for r in self.results
                       if tid in self.results[r]["teams"] and self.results[r]["weight"]}
                mdd = sum(self.results[r]["teams"][tid]["mdd"] for r in self.results if tid in self.results[r]["teams"])
                tot = round(sum(pts.values()) + self.memo.get(tid, 0), 6)
                rows.append({"team": tid, "name": t["name"], "college": t["college"], "status": t["status"],
                             "trading": round(sum(pts.values()), 4), "memo": self.memo.get(tid, 0), "total": tot,
                             "r4": pts.get("R4", 0), "mdd": mdd / 100, "rounds": pts})
            rows.sort(key=lambda r: (-r["total"], -r["r4"], r["mdd"], -r["memo"]))
            for i, r in enumerate(rows):
                r["rank"] = i + 1
            out[track] = rows[::-1] if reverse else rows
        return out

    # ------------------------------------------------------------------ boards, snapshots, hashes
    def _rank_history(self):
        self.board_hist = {t: r for tr in self._live_rows().values() for t, r in ((x["team"], x["rank"]) for x in tr)}

    def _live_rows(self):
        S = self.cfg["start_cash"]
        tot = {r["team"]: r["total"] for rows in self.standings().values() for r in rows}
        out = {}
        for track in self.cfg["tracks"]:
            rows = []
            for tid, t in self.teams.items():
                if t["track"] != track:
                    continue
                score, ac = 0.0, None
                if self.rt and self.state in ("running", "paused", "ready"):
                    m = self.rt.markets.get(self.rt.team_market.get(tid))
                    ac = m.accts.get(tid) if m else None
                    score = (m.live_score(tid) / 100) if ac else 0.0
                elif self.rt and self.rt.id in self.results and tid in self.results[self.rt.id]["teams"]:
                    score = self.results[self.rt.id]["teams"][tid]["score"] / 100
                rows.append({"team": tid, "name": t["name"], "college": t["college"], "score": round(score, 2),
                             "pts": tot.get(tid, 0), "status": "frozen" if ac and ac.frozen and t["status"] == "active" else t["status"]})
            rows.sort(key=lambda r: -r["score"])
            for i, r in enumerate(rows):
                r["rank"] = i + 1
                r["move"] = self.board_hist.get(r["team"], r["rank"]) - r["rank"]
            out[track] = rows
        return out

    def board(self):
        if self.board_frozen and self.board_cache:
            return {**self.board_cache, "frozen": True}
        rt = self.rt
        return {"tracks": self._live_rows(), "frozen": False, "round": rt.id if rt else None,
                "round_name": rt.rc["name"] if rt else "", "state": self.state,
                "tick": rt.tick if rt else 0, "duration": rt.duration if rt else 0,
                "track_names": self.cfg["track_names"], "notice": self.notice}

    def snapshot_for(self, team):
        rt = self.rt
        base = {"type": "snapshot", "state": self.state, "team": team, "name": self.teams[team]["name"],
                "track": self.teams[team]["track"], "round": rt.id if rt else None, "round_name": rt.rc["name"] if rt else "",
                "tick": rt.tick if rt else 0, "duration": rt.duration if rt else 0, "notice": self.notice,
                "start_cash": self.cfg["start_cash"], "limits": {a: {"pos": c["pos"], "maxq": c["maxq"]} for a, c in self.cfg["assets"].items()},
                "seq": self.seq, "ts": rt.tick if rt else 0}
        m = rt.markets.get(rt.team_market.get(team)) if rt else None
        if not m or team not in m.accts:
            return {**base, "assets": self.cfg["tracks"][self.teams[team]["track"]], "account": None}
        ac = m.accts[team]
        base.update({"assets": m.assets, "book": m.depth_msg(), "news": rt.news_log[-20:],
                     "rp_hist": {a: list(h) for a, h in m.rp_hist.items()}, "tape": list(m.tape_hist),
                     "account": {"equity": ac.equity, "drawdown": ac.peak - ac.equity, "mdd": ac.mdd, "fees": ac.fees, "cash": ac.cash,
                                 "frozen": ac.frozen, "reason": ac.reason, "positions": dict(ac.pos)},
                     "orders": [{"order_id": o.oid, "cid": o.cid, "asset": o.asset, "side": o.side, "price": o.price, "rem": o.rem}
                                for o in ac.open.values()],
                     "fills": [{"tick": f[0], "asset": f[1], "side": f[2], "price": f[3], "qty": f[4], "fee": f[5]} for f in ac.fills[-50:]]})
        return base

    def state_hash(self):
        parts = [self.state, self.rt.tick if self.rt else 0]
        if self.rt:
            parts.append(sorted((a, round(v, 9)) for a, v in self.rt.fv.fv.items()))
            for k in sorted(self.rt.markets):
                m = self.rt.markets[k]
                parts.append((k, m.seq, sorted(m.rp.items()), [(a, m.books[a].depth(3)) for a in m.assets],
                              [(t, ac.cash, sorted(ac.pos.items()), ac.fees) for t, ac in sorted(m.accts.items())]))
        return hashlib.sha256(repr(parts).encode()).hexdigest()[:16]

    def health(self):
        rt = self.rt
        inv = {}
        if rt:
            for k, m in rt.markets.items():
                inv[k] = dict(m.accts["MM"].pos)
        return {"state": self.state, "tick": rt.tick if rt else 0, "mm_inventory": inv, "tick_ms": round(self.tick_ms, 2)}

    def dumps(self):
        self.outbox = []
        return pickle.dumps(self, protocol=pickle.HIGHEST_PROTOCOL)
