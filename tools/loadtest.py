"""Hammer a running server with fake teams.  python -m tools.loadtest --url ws://localhost:8000 --tokens-file tokens.txt --rate 5 --secs 60
tokens-file: one team token per line (use --demo output). Reports order round-trip p50/p99 and drops."""
import argparse, asyncio, json, random, time
import websockets


async def team(url, tok, rate, secs, lat, stats, kind):
    rng = random.Random(tok)
    try:
        async with websockets.connect(f"{url}/ws?client={kind}&token={tok}", max_size=2**20) as ws:
            sent, end, rp = {}, time.time() + secs, {}
            pos, assets = {}, ["A", "B"]

            async def reader():
                async for raw in ws:
                    m = json.loads(raw)
                    t = m["type"]
                    if t == "snapshot":
                        assets[:] = m["assets"]; rp.update((m.get("book") or {}).get("rp", {}))
                    elif t == "book":
                        rp.update(m["rp"])
                    elif t in ("ack", "reject") and m.get("cid") in sent:
                        lat.append((time.perf_counter() - sent.pop(m["cid"])) * 1000)
                        stats[t if t == "ack" else m["code"]] = stats.get(t if t == "ack" else m["code"], 0) + 1
            r = asyncio.create_task(reader())
            n = 0
            while time.time() < end:
                await asyncio.sleep(rng.expovariate(rate))
                if not rp:
                    continue
                a = rng.choice(assets)
                if a not in rp:
                    continue
                n += 1
                cid = f"{tok}-{n}"
                side = rng.choice(["buy", "sell"])
                typ = rng.choice(["limit", "limit", "market"])
                m = {"op": "place", "cid": cid, "asset": a, "side": side, "type": typ, "qty": rng.randint(1, 5)}
                if typ == "limit":
                    m["price"] = rp[a] + rng.randint(-30, 30)
                sent[cid] = time.perf_counter()
                await ws.send(json.dumps(m))
                if rng.random() < 0.15:
                    await ws.send(json.dumps({"op": "cancel_all"}))
            await asyncio.sleep(1)
            r.cancel()
            stats["lost"] = stats.get("lost", 0) + len(sent)
    except Exception as e:
        stats["error:" + type(e).__name__] = stats.get("error:" + type(e).__name__, 0) + 1


async def main(a):
    toks = [l.strip() for l in open(a.tokens_file) if l.strip()]
    lat, stats = [], {}
    await asyncio.gather(*[team(a.url, t, a.rate, a.secs, lat, stats, "ui") for t in toks])
    lat.sort()
    if lat:
        print(f"teams={len(toks)} orders answered={len(lat)}  p50={lat[len(lat) // 2]:.1f} ms  p99={lat[int(len(lat) * .99)]:.1f} ms  max={lat[-1]:.1f} ms")
    print("outcomes:", stats)

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="ws://localhost:8000")
    ap.add_argument("--tokens-file", required=True)
    ap.add_argument("--rate", type=float, default=3.0, help="mean orders/s per team")
    ap.add_argument("--secs", type=int, default=30)
    asyncio.run(main(ap.parse_args()))
