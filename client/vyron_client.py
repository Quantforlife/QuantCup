"""Single-file bot library for the Advanced track.  Needs only:  pip install websockets
   from vyron_client import Bot
   class MyBot(Bot):
       def on_book(self, asset, bids, asks): ...
   MyBot(url="ws://192.168.50.10:8000", token="ABCDE12345").run()"""
import asyncio, json, itertools

try:
    import websockets
except ImportError:
    raise SystemExit("pip install websockets")


class Bot:
    def __init__(self, token, url="ws://192.168.50.10:8000"):
        self.token, self.url = token, url.rstrip("/")
        self._ws, self._cid, self.state = None, itertools.count(1), {}
        self.positions, self.rps, self.books, self.orders, self.tick = {}, {}, {}, {}, 0
        self.account = {}

    # ---- override these
    def on_start(self, state): pass
    def on_book(self, asset, bids, asks): pass          # lists of [price_units, qty], best first
    def on_trade(self, asset, price, qty, tick): pass
    def on_news(self, headline, tick): pass
    def on_fill(self, fill): pass
    def on_tick(self, tick): pass                        # once per second, after account update
    def on_reject(self, code, message): pass

    # ---- helpers (prices are integer units: 100 units = 1.00 VC)
    def position(self, a): return self.positions.get(a, 0)
    def rp(self, a): return self.rps.get(a)
    def equity(self): return self.account.get("equity")

    def buy(self, asset, qty, price=None, ioc=False): return self._place(asset, "buy", qty, price, ioc)
    def sell(self, asset, qty, price=None, ioc=False): return self._place(asset, "sell", qty, price, ioc)

    def _place(self, asset, side, qty, price, ioc):
        cid = f"b{next(self._cid)}"
        m = {"op": "place", "cid": cid, "asset": asset, "side": side, "qty": int(qty),
             "type": "market" if price is None else ("ioc" if ioc else "limit")}
        if price is not None:
            m["price"] = int(price)
        self._send(m)
        return cid

    def cancel(self, order_id): self._send({"op": "cancel", "order_id": order_id})
    def cancel_all(self, asset=None): self._send({"op": "cancel_all", **({"asset": asset} if asset else {})})

    def _send(self, m):
        if self._ws is not None:
            asyncio.get_event_loop().create_task(self._ws.send(json.dumps(m)))

    # ---- plumbing
    def run(self):
        asyncio.run(self._main())

    async def _main(self):
        while True:
            try:
                async with websockets.connect(f"{self.url}/ws?client=bot&token={self.token}", max_size=2**20) as ws:
                    self._ws = ws
                    async for raw in ws:
                        self._on(json.loads(raw))
            except (OSError, websockets.ConnectionClosed) as e:
                print("disconnected:", e, "- retrying in 2 s")
            self._ws = None
            await asyncio.sleep(2)

    def _on(self, m):
        t = m["type"]
        if t == "snapshot":
            self.state = m
            self.positions = (m.get("account") or {}).get("positions", {})
            self.rps = (m.get("book") or {}).get("rp", {})
            self.on_start(m)
        elif t == "book":
            self.rps = m["rp"]
            for a, d in m["books"].items():
                self.books[a] = (d["b"], d["a"])
                self.on_book(a, d["b"], d["a"])
        elif t == "tape":
            for x in m["trades"]:
                self.on_trade(x["a"], x["p"], x["q"], x["t"])
        elif t == "account":
            self.account, self.positions, self.tick = m, m["positions"], m["tick"]
            self.on_tick(m["tick"])
        elif t == "fill":
            self.on_fill(m)
        elif t == "news":
            self.on_news(m["headline"], m["tick"])
        elif t == "reject":
            self.on_reject(m["code"], m["message"])
