"""Price-time priority order book. Heap of price levels + FIFO deque per level; cancels are lazy (O(1))."""
import heapq
from collections import deque


class Order:
    __slots__ = ("oid", "cid", "team", "asset", "side", "type", "price", "qty", "rem", "seq", "tick")

    def __init__(self, oid, cid, team, asset, side, typ, price, qty, seq, tick):
        self.oid, self.cid, self.team, self.asset, self.side, self.type = oid, cid, team, asset, side, typ
        self.price, self.qty, self.rem, self.seq, self.tick = price, qty, qty, seq, tick


class Side:
    __slots__ = ("sign", "lv", "qty", "heap")

    def __init__(self, sign):          # sign +1 = asks (min-heap on price), -1 = bids (min-heap on -price)
        self.sign, self.lv, self.qty, self.heap = sign, {}, {}, []

    def add(self, o):
        p = o.price
        if p not in self.lv:
            self.lv[p] = deque()
            self.qty[p] = 0
            heapq.heappush(self.heap, p * self.sign)
            if len(self.heap) > 4 * len(self.lv) + 64:      # compact stale heap entries
                self.heap = [q * self.sign for q in self.lv]
                heapq.heapify(self.heap)
        self.lv[p].append(o)
        self.qty[p] += o.rem

    def best(self):
        h = self.heap
        while h:
            p = h[0] * self.sign
            if self.qty.get(p, 0) > 0:
                return p
            heapq.heappop(h)
            self.lv.pop(p, None)
            self.qty.pop(p, None)
        return None

    def top(self, n):
        ps = [p for p, q in self.qty.items() if q > 0]
        ps = heapq.nsmallest(n, ps) if self.sign == 1 else heapq.nlargest(n, ps)
        return [[p, self.qty[p]] for p in ps]


class Book:
    def __init__(self):
        self.bids, self.asks = Side(-1), Side(1)
        self.version = 0

    def best_bid(self): return self.bids.best()
    def best_ask(self): return self.asks.best()

    def mid(self):
        b, a = self.bids.best(), self.asks.best()
        return None if b is None or a is None else (b + a) / 2

    def rest(self, o):
        (self.bids if o.side == "buy" else self.asks).add(o)
        self.version += 1

    def cancel(self, o):
        if o.rem > 0:
            s = self.bids if o.side == "buy" else self.asks
            s.qty[o.price] -= o.rem
            o.rem = 0
            self.version += 1

    def match(self, side, limit, qty):
        """Walk the opposite side. Returns [(maker_order, price, qty)]; makers are mutated."""
        opp = self.asks if side == "buy" else self.bids
        out = []
        while qty > 0:
            p = opp.best()
            if p is None or (side == "buy" and p > limit) or (side == "sell" and p < limit):
                break
            dq = opp.lv[p]
            while qty > 0 and dq:
                m = dq[0]
                if m.rem <= 0:
                    dq.popleft()
                    continue
                t = m.rem if m.rem < qty else qty
                m.rem -= t
                qty -= t
                opp.qty[p] -= t
                out.append((m, p, t))
                if m.rem == 0:
                    dq.popleft()
        if out:
            self.version += 1
        return out

    def would_self_cross(self, team, side, limit, qty):
        opp = self.asks if side == "buy" else self.bids
        ps = sorted((p for p, q in opp.qty.items() if q > 0), reverse=(side == "sell"))
        need = qty
        for p in ps:
            if (side == "buy" and p > limit) or (side == "sell" and p < limit):
                break
            for m in opp.lv[p]:
                if m.rem <= 0:
                    continue
                if m.team == team:
                    return True
                need -= m.rem
                if need <= 0:
                    return False
        return False

    def depth(self, n=10):
        return {"b": self.bids.top(n), "a": self.asks.top(n)}
