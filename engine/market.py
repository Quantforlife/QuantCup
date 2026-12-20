"""One market (a track, optionally a pod): books, accounts, risk checks, matching glue, and the four robots."""
import math
from collections import deque
from .book import Book, Order
from .rng import stream, poisson
from .fairvalue import rhe

CODES = {"R001": "Round not active", "R002": "Market paused", "R003": "Account frozen or disqualified",
         "R004": "Price must be a whole number of units", "R005": "Price outside the allowed band",
         "R006": "Quantity out of range", "R007": "Position limit would be exceeded (counting open orders)",
         "R008": "Too many open orders in this asset", "R009": "Rate limit exceeded", "R010": "Order would trade against your own order",
         "R011": "Asset not available on your track", "R012": "Duplicate client order id", "R013": "Bot connections not allowed on this track",
         "R014": "Malformed message", "R015": "Unauthorised", "R016": "Unknown order"}


class Account:
    __slots__ = ("team", "bot", "cash", "pos", "fees", "peak", "mdd", "frozen", "reason", "exempt", "open", "ob", "os",
                 "ocnt", "tok", "tok_t", "cids", "equity", "series", "fills")

    def __init__(self, team, bot, cash):
        self.team, self.bot, self.cash, self.pos, self.fees = team, bot, cash, {}, 0
        self.peak = self.equity = cash
        self.mdd, self.frozen, self.reason, self.exempt = 0, False, "", False
        self.open, self.ob, self.os, self.ocnt = {}, {}, {}, {}
        self.tok, self.tok_t, self.cids, self.series, self.fills = 10.0, 0.0, set(), [], []


class Market:
    def __init__(self, eng, key, track, team_ids):
        self.eng, self.key, self.track = eng, key, track
        cfg, rt = eng.cfg, eng.rt
        self.cfg, self.rt = cfg, rt
        self.assets = cfg["tracks"][track]
        self.books = {a: Book() for a in self.assets}
        self.accts = {t: Account(t, False, cfg["start_cash"]) for t in team_ids}
        for t in team_ids:
            ac = self.accts[t]
            for a in self.assets:
                ac.pos[a], ac.ob[a], ac.os[a], ac.ocnt[a] = 0, 0, 0, 0
        for b in ("MM", "NZ", "INF", "ARB"):
            self.accts[b] = Account(b, True, 0)
        self.seq = 0
        self.rp = {a: rhe(cfg["assets"][a]["start"]) for a in self.assets}
        self.band = dict(self.rp)
        self.mm_orders = {a: [] for a in self.assets}
        self.mm_noise = {a: 0.0 for a in self.assets}
        s = lambda a, p: stream(eng.seed, rt.id, a, p)
        self.r_mm = {a: s(a, "mm_noise") for a in self.assets}
        self.r_nz = {a: s(a, "noise_traders") for a in self.assets}
        self.r_arb = s("D", "arb")
        self.nz_resting = deque()
        self.tape, self.tape_hist, self.fill_log = [], deque(maxlen=40), []
        self.rp_hist = {a: deque(maxlen=300) for a in self.assets}
        self._fm = []
        self.pub_ver = -1

    # ---------- helpers
    def emit(self, target, msg): self.eng.emit(target, msg)
    def band_hi(self, a): return self.band[a] * (100 + self.cfg["band_pct"]) // 100
    def band_lo(self, a): return self.band[a] * (100 - self.cfg["band_pct"]) // 100
    def version(self): return sum(b.version for b in self.books.values())

    def mids(self, a):
        m = self.books[a].mid()
        return self.rp[a] if m is None else m

    # ---------- core order path (teams and bots share it)
    def submit(self, team, asset, side, typ, price, qty, cid=None):
        self.seq += 1
        o = Order(f"O-{self.seq}", cid, team, asset, side, typ, price, qty, self.seq, self.rt.tick)
        lim = price if typ != "market" else (self.band_hi(asset) if side == "buy" else self.band_lo(asset))
        filled = 0
        for m, p, t in self.books[asset].match(side, lim, qty):
            self._fill(o, m, p, t)
            filled += t
        o.rem = qty - filled
        ac = self.accts[team]
        if typ == "limit" and o.rem > 0:
            self.books[asset].rest(o)
            if not ac.bot:
                ac.open[o.oid] = o
                ac.ocnt[asset] += 1
                (ac.ob if side == "buy" else ac.os)[asset] += o.rem
        elif o.rem > 0:
            o.rem = 0                                  # market / IOC remainder is cancelled
        return o, filled

    def _fill(self, taker, maker, p, t):
        a, tick, fee_u = taker.asset, self.rt.tick, self.cfg["fee"]
        buyer, seller = (taker, maker) if taker.side == "buy" else (maker, taker)
        ba, sa = self.accts[buyer.team], self.accts[seller.team]
        ba.pos[a] = ba.pos.get(a, 0) + t
        sa.pos[a] = sa.pos.get(a, 0) - t
        ba.cash -= p * t
        sa.cash += p * t
        for o, ac, side in ((buyer, ba, "buy"), (seller, sa, "sell")):
            fee = 0
            if not ac.bot:
                fee = fee_u * t
                ac.cash -= fee
                ac.fees += fee
                ac.fills.append((tick, a, side, p, t, fee))
                self._fm.append(("t:" + o.team, {"type": "fill", "order_id": o.oid, "asset": a, "side": side,
                                                 "price": p, "qty": t, "fee": fee, "tick": tick}))
        mk = self.accts[maker.team]
        if not mk.bot:
            (mk.ob if maker.side == "buy" else mk.os)[a] -= t
            if maker.rem == 0:
                mk.open.pop(maker.oid, None)
                mk.ocnt[a] -= 1
        if not ba.bot or not sa.bot:
            self.fill_log.append((tick, a, p, t, buyer.team, seller.team, self.rp[a]))
        self.tape.append({"a": a, "p": p, "q": t, "t": tick})
        self.tape_hist.append(self.tape[-1])

    def flush_fills(self):
        for tgt, m in self._fm:
            self.emit(tgt, m)
        self._fm = []

    def cancel_orders(self, ac, asset=None, oid=None):
        n = 0
        for o in list(ac.open.values()):
            if (asset and o.asset != asset) or (oid and o.oid != oid):
                continue
            rem = o.rem
            self.books[o.asset].cancel(o)
            (ac.ob if o.side == "buy" else ac.os)[o.asset] -= rem
            del ac.open[o.oid]
            ac.ocnt[o.asset] -= 1
            n += 1
        return n

    def freeze(self, ac, reason):
        ac.frozen, ac.reason = True, reason
        self.cancel_orders(ac)
        self.emit("t:" + ac.team, {"type": "frozen", "reason": reason})

    # ---------- team commands
    def handle(self, team, msg, client, now):
        op, ac, eng = msg.get("op"), self.accts[team], self.eng

        def rej(code, extra=""):
            self.emit("t:" + team, {"type": "reject", "cid": msg.get("cid"), "code": code,
                                    "message": CODES[code] + (f" ({extra})" if extra else "")})
        if op == "ping":
            return self.emit("t:" + team, {"type": "pong"})
        if op not in ("place", "cancel", "cancel_all"):
            return rej("R014")
        if eng.state != "running":
            return rej("R002" if eng.state == "paused" else "R001")
        if ac.frozen or eng.teams[team]["status"] != "active":
            return rej("R003")
        if op == "cancel":
            oid, cid = msg.get("order_id"), msg.get("cid")
            tgt = next((o for o in ac.open.values() if o.oid == oid or (cid is not None and o.cid == cid)), None)
            if not tgt:
                return rej("R016")
            self.cancel_orders(ac, oid=tgt.oid)
            return self.emit("t:" + team, {"type": "ack", "order_id": tgt.oid, "cid": tgt.cid, "status": "cancelled"})
        if op == "cancel_all":
            a = msg.get("asset")
            if a is not None and a not in self.assets:
                return rej("R011")
            n = self.cancel_orders(ac, a)
            return self.emit("t:" + team, {"type": "ack", "status": "cancelled_all", "count": n})
        # ---- place: exact check order from plan 6.2
        if client == "bot" and self.track == "B":
            return rej("R013")
        a, side, typ, cid, price, qty = (msg.get(k) for k in ("asset", "side", "type", "cid", "price", "qty"))
        if side not in ("buy", "sell") or typ not in ("limit", "market", "ioc") or not isinstance(cid, str) or not 0 < len(cid) <= 40:
            return rej("R014")
        if a not in self.assets:
            return rej("R011")
        if cid in ac.cids:
            return rej("R012")
        if typ != "market":
            if type(price) is not int:
                return rej("R004")
            if not self.band_lo(a) <= price <= self.band_hi(a):
                return rej("R005")
        if type(qty) is not int or not 1 <= qty <= self.cfg["assets"][a]["maxq"]:
            return rej("R006")
        rate = self.cfg["rate"]
        ac.tok = min(rate["burst"], ac.tok + (now - ac.tok_t) * rate["per_s"])
        ac.tok_t = now
        if ac.tok < 1:
            return rej("R009")
        ac.tok -= 1
        if typ == "limit" and ac.ocnt[a] >= self.cfg["max_open"]:
            return rej("R008")
        lim = self.cfg["assets"][a]["pos"]
        if side == "buy" and abs(ac.pos[a] + ac.ob[a] + qty) > lim or side == "sell" and abs(ac.pos[a] - ac.os[a] - qty) > lim:
            return rej("R007", f"limit {lim}")
        limit = price if typ != "market" else (self.band_hi(a) if side == "buy" else self.band_lo(a))
        if self.books[a].would_self_cross(team, side, limit, qty):
            return rej("R010")
        ac.cids.add(cid)
        o, filled = self.submit(team, a, side, typ, price, qty, cid)
        status = "resting" if o.rem > 0 else ("filled" if filled == qty else "cancelled")
        self.emit("t:" + team, {"type": "ack", "cid": cid, "order_id": o.oid, "status": status, "filled": filled,
                                "remaining": o.rem if status == "resting" else qty - filled})
        self.flush_fills()

    # ---------- robots
    def bots_act(self, t):
        rt, cfg = self.rt, self.cfg
        depth, spread, noise = rt.mult(t)
        self._mm(depth, spread)
        self._informed(t)
        self._noise(t, noise)
        self._arb()
        while self.nz_resting and t - self.nz_resting[0][0] > 30:        # old noise limit orders expire
            _, o = self.nz_resting.popleft()
            self.books[o.asset].cancel(o)
        self.flush_fills()

    def _mm(self, depth, spread):
        mm, cfg, fv = self.cfg["mm"], self.cfg, self.rt.fv
        acct = self.accts["MM"]
        for a in self.assets:
            for o in self.mm_orders[a]:
                self.books[a].cancel(o)
            self.mm_orders[a] = []
            ac = cfg["assets"][a]
            n = self.mm_noise[a] * mm["ar"] + self.r_mm[a].gauss(0, 1) * ac["noise"] * 100 * math.sqrt(1 - mm["ar"] ** 2)
            self.mm_noise[a] = n
            base = sum(self.mids(x) for x in "ABC") / 3 if a == "D" else fv.seen(a) * 100
            inv = acct.pos.get(a, 0)
            est = base + n - mm["gamma_units"] * inv
            hs = ac["hs"] * 100 * spread
            for lv, sz in zip(mm["levels"], ac["sizes"]):
                size = max(1, round(sz * depth))
                if inv < ac["cap"]:
                    self.mm_orders[a].append(self.submit("MM", a, "buy", "limit", max(1, round(est - lv * hs)), size)[0])
                if inv > -ac["cap"]:
                    self.mm_orders[a].append(self.submit("MM", a, "sell", "limit", max(2, round(est + lv * hs)), size)[0])

    def _informed(self, t):
        ic = self.cfg["informed"]
        for e in self.rt.fv.news:
            s = e["inf_start"]
            if s and s <= t < s + ic["secs"] and e["inf_asset"] in self.assets and e["inf_dir"]:
                self.submit("INF", e["inf_asset"], "buy" if e["inf_dir"] > 0 else "sell", "market", None, ic["lots"])

    def _noise(self, t, mult):
        nc = self.cfg["noise_traders"]
        for a in self.assets:
            r = self.r_nz[a]
            p_buy, size_mult = 0.5, mult
            for e in self.rt.fv.news:
                it = e["item"]
                if it["kind"] == "rumour" and e["tick"] <= t < e["tick"] + nc["rumour_secs"] and it.get("asset", "C") == a:
                    p_buy = 1 - nc["rumour_bias"] if it["bias"] < 0 else nc["rumour_bias"]
                    size_mult *= nc["rumour_size"]
            for _ in range(poisson(r, self.cfg["assets"][a]["lam"])):
                u_side, sz, u_type, k = r.random(), r.lognormvariate(nc["mu_ln"], nc["sd_ln"]), r.random(), r.randint(1, 4)
                side = "buy" if u_side < p_buy else "sell"
                size = max(1, round(min(nc["max"], 1 + round(sz)) * size_mult))
                if u_type < nc["p_market"]:
                    self.submit("NZ", a, side, "market", None, size)
                else:
                    bb, ba = self.books[a].best_bid(), self.books[a].best_ask()
                    if bb is None or ba is None:
                        continue
                    price = min(bb + k, ba - 1) if side == "buy" else max(ba - k, bb + 1)
                    o, _ = self.submit("NZ", a, side, "limit", price, size)
                    if o.rem > 0:
                        self.nz_resting.append((t, o))

    def _arb(self):
        ac = self.cfg["arb"]
        u = self.r_arb.random()
        if "D" not in self.assets or u >= ac["p"]:
            return
        mids = [self.books[x].mid() for x in "ABCD"]
        if None in mids:
            return
        gap = mids[3] - (mids[0] + mids[1] + mids[2]) / 3
        if abs(gap) > ac["gap_units"]:
            bk = self.books["D"]
            if gap > 0 and bk.best_bid() is not None:
                self.submit("ARB", "D", "sell", "ioc", bk.best_bid(), ac["lots"])
            elif gap < 0 and bk.best_ask() is not None:
                self.submit("ARB", "D", "buy", "ioc", bk.best_ask(), ac["lots"])

    # ---------- per-tick bookkeeping
    def compute_rp(self, t):
        for a in self.assets:
            bids = [o.price for o in self.mm_orders[a] if o.rem > 0 and o.side == "buy"]
            asks = [o.price for o in self.mm_orders[a] if o.rem > 0 and o.side == "sell"]
            if bids and asks:
                self.rp[a] = round((max(bids) + min(asks)) / 2)
            self.rp_hist[a].append(self.rp[a])
            if t % self.cfg["band_every"] == 0:
                self.band[a] = self.rp[a]

    def mark(self, t):
        S, thr = self.cfg["start_cash"], self.cfg["freeze_dd_pct"]
        for team, ac in self.accts.items():
            if ac.bot:
                continue
            eq = ac.cash + sum(q * self.rp[a] for a, q in ac.pos.items())
            ac.equity = eq
            ac.series.append(eq)
            if eq > ac.peak:
                ac.peak = eq
            dd = ac.peak - eq
            if dd > ac.mdd:
                ac.mdd = dd
            if not ac.frozen and not ac.exempt and dd > S * thr:
                self.freeze(ac, f"drawdown above {int(thr * 100)}%")
            self.emit("t:" + team, {"type": "account", "equity": eq, "drawdown": dd, "mdd": ac.mdd, "fees": ac.fees,
                                    "cash": ac.cash, "frozen": ac.frozen, "positions": dict(ac.pos), "tick": t})

    def depth_msg(self):
        return {"type": "book", "books": {a: self.books[a].depth(10) for a in self.assets}, "rp": dict(self.rp)}

    def live_score(self, team):
        ac = self.accts[team]
        return (ac.equity - self.cfg["start_cash"]) - ac.mdd / 2
