"""FastAPI server: one process, one engine, one event loop. Run:  python -m server.app --demo 8"""
import argparse, asyncio, csv, hashlib, hmac, io, json, os, secrets, shutil, sys, time
from collections import deque
from pathlib import Path
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, Response

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from engine.config import load_config
from engine.engine import Engine
from engine.market import CODES
from server.persistence import Journal, recover

try:
    import orjson
    dumps = lambda o: orjson.dumps(o).decode()
except ImportError:
    dumps = lambda o: json.dumps(o, separators=(",", ":"))

BOARD_TYPES = {"board", "round", "news", "notice", "reveal", "reveal_total"}
TOKEN_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"
H = lambda tok: hashlib.sha256(tok.encode()).hexdigest()


def new_token(n=10):
    return "".join(secrets.choice(TOKEN_ALPHABET) for _ in range(n))


class Conn:
    def __init__(self, ws, team, kind):
        self.ws, self.team, self.kind = ws, team, kind
        self.q = asyncio.Queue(maxsize=400)
        self.bucket, self.bt = 40.0, time.monotonic()
        self.task = asyncio.create_task(self.writer())

    def put(self, s, droppable):
        try:
            self.q.put_nowait(s)
        except asyncio.QueueFull:
            if not droppable:                     # a slow client that misses a fill must resync: drop it, it reconnects
                asyncio.create_task(self.close(4002))

    async def writer(self):
        try:
            while True:
                await self.ws.send_text(await self.q.get())
        except Exception:
            pass

    async def close(self, code=1000):
        self.task.cancel()
        try:
            await self.ws.close(code)
        except Exception:
            pass

    def allow(self):
        now = time.monotonic()
        self.bucket = min(40.0, self.bucket + (now - self.bt) * 40)
        self.bt = now
        if self.bucket < 1:
            return False
        self.bucket -= 1
        return True


class Hub:
    def __init__(self, cfg, teams, tokens, seed, data_dir, admin_token):
        self.cfg, self.data_dir, self.admin_token = cfg, data_dir, admin_token
        self.tokens = tokens                                  # sha256(token) -> team_id
        self.by_team, self.boards = {}, set()
        self.journal = Journal(data_dir)
        self.engine, bad, mid = recover(cfg, teams, seed, self.journal)
        self.recovered = {"diverged": bad, "mid_round": mid}
        if mid:                                               # never auto-resume after a crash
            self.log_apply({"kind": "admin", "op": "pause", "args": {"reason": "recovery"}})
        self.cmds = deque(maxlen=200)
        self.admin_log = deque(maxlen=60)
        self.last_snap = 0.0
        self.loop_lag_ms = 0.0
        self.tasks = []

    # ---- journaled entry point: write first, then apply, then send
    def log_apply(self, entry):
        e = self.engine
        entry["tick"] = e.rt.tick if e.rt else 0
        self.journal.append(entry)
        res = e.apply(entry)
        self.dispatch()
        return res

    def dispatch(self):
        eng = self.engine
        for target, msg in eng.drain():
            s, drop, typ = dumps(msg), msg["type"] in ("book", "tape", "board"), msg["type"]
            if target == "*":
                conns = [c for cs in self.by_team.values() for c in cs] + [c for c in self.boards if typ in BOARD_TYPES]
            elif target[0] == "t":
                conns = list(self.by_team.get(target[2:], ()))
            else:
                key, tm = target[2:], eng.rt.team_market
                conns = [c for t, cs in self.by_team.items() if tm.get(t) == key for c in cs]
            for c in conns:
                c.put(s, drop)

    def connected(self, team):
        return {c.kind for c in self.by_team.get(team, ())}

    def snapshot_now(self):
        self.last_snap = time.time()
        self.journal.save_snapshot(self.engine.dumps(), self.engine.rt.tick if self.engine.rt else 0)

    # ---- background loops
    async def tick_loop(self):
        loop, eng, nxt = asyncio.get_running_loop(), self.engine, None
        while True:
            if eng.state != "running":
                nxt = None
                await asyncio.sleep(0.05)
                continue
            if nxt is None:
                nxt = loop.time() + 1.0
            wait = nxt - loop.time()
            if wait > 0:
                await asyncio.sleep(wait)
            if eng.state != "running":
                continue
            self.loop_lag_ms = max(0.0, (loop.time() - nxt) * 1000)
            t0 = time.perf_counter()
            eng.step_tick()
            eng.tick_ms = (time.perf_counter() - t0) * 1000
            ent = {"kind": "tick", "tick": eng.rt.tick}
            if eng.rt.tick % 10 == 0:
                ent["h"] = eng.state_hash()
            self.journal.append(ent)
            self.dispatch()
            if eng.rt.tick % 5 == 0 or eng.state != "running":
                self.snapshot_now()
            await loop.run_in_executor(None, self.journal.fsync)
            nxt += 1.0
            if loop.time() - nxt > 5:
                nxt = loop.time() + 1.0                       # fell far behind: re-sync clock instead of bursting

    async def publish_loop(self):
        while True:
            await asyncio.sleep(0.25)
            self.engine.flush_public()
            self.dispatch()

    # ---- connections
    async def team_socket(self, ws: WebSocket, token, kind):
        team = self.tokens.get(H(token or ""))
        await ws.accept()
        if not team:
            await ws.send_text(dumps({"type": "reject", "code": "R015", "message": CODES["R015"]}))
            return await ws.close(4003)
        if kind not in ("ui", "bot"):
            kind = "ui"
        if kind == "bot" and self.engine.teams[team]["track"] == "B":
            await ws.send_text(dumps({"type": "reject", "code": "R013", "message": CODES["R013"]}))
            return await ws.close(4004)
        for old in [c for c in self.by_team.get(team, ()) if c.kind == kind]:
            self.admin_log.append(f"{time.strftime('%H:%M:%S')} session replaced for {team} ({kind})")
            self.by_team[team].discard(old)
            await old.close(4001)
        c = Conn(ws, team, kind)
        self.by_team.setdefault(team, set()).add(c)
        e = self.engine
        c.put(dumps(e.snapshot_for(team)), False)
        try:
            while True:
                raw = await ws.receive_text()
                if len(raw) > 2048 or not c.allow():
                    continue
                try:
                    msg = json.loads(raw)
                except ValueError:
                    msg = None
                if not isinstance(msg, dict) or not isinstance(msg.get("op"), str):
                    c.put(dumps({"type": "reject", "code": "R014", "message": CODES["R014"]}), False)
                    continue
                self.cmds.append(time.monotonic())
                self.log_apply({"kind": "cmd", "team": team, "client": kind, "msg": msg, "now": round(time.monotonic(), 3)})
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            self.by_team.get(team, set()).discard(c)
            c.task.cancel()

    async def board_socket(self, ws: WebSocket):
        await ws.accept()
        c = Conn(ws, "", "board")
        self.boards.add(c)
        c.put(dumps({"type": "board", **self.engine.board()}), False)
        try:
            while True:
                await ws.receive_text()
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            self.boards.discard(c)
            c.task.cancel()

    # ---- admin
    def admin_op(self, body):
        op, args, eng = body.get("op"), body.get("args") or {}, self.engine
        if op == "end" and args.get("confirm") != "END":
            return {"ok": False, "error": "type END to confirm"}
        if op == "dq" and args.get("confirm") != eng.teams.get(args.get("team"), {}).get("name"):
            return {"ok": False, "error": "type the team name to confirm"}
        if op in ("freeze", "unfreeze", "dq", "kick") and not args.get("reason") and op != "unfreeze":
            return {"ok": False, "error": "reason required"}
        if op == "start" and not args.get("waive"):
            if eng.rt:
                missing = [t for t in eng.rt.team_market if not self.connected(t)]
                if missing:
                    return {"ok": False, "error": f"{len(missing)} teams not connected: {', '.join(missing[:8])}. Tick 'waive' to start anyway."}
        if op == "kick":
            for c in list(self.by_team.get(args.get("team"), ())):
                asyncio.create_task(c.close(4005))
            self.admin_log.append(f"{time.strftime('%H:%M:%S')} kick {args.get('team')}: {args.get('reason')}")
            return {"ok": True}
        res = self.log_apply({"kind": "admin", "op": op, "args": args})
        self.admin_log.append(f"{time.strftime('%H:%M:%S')} {op} {json.dumps(args)[:80]} -> {res}")
        self.snapshot_now()
        if op in ("prepare", "end"):                          # give every client a fresh view of the new state
            for team, cs in self.by_team.items():
                for c in cs:
                    c.put(dumps(self.engine.snapshot_for(team)), False)
        if op in ("end", "reveal", "memo"):
            self.export_round()
        return res

    def export_round(self):
        out = Path(self.data_dir) / "results"
        out.mkdir(exist_ok=True)
        (out / "standings.json").write_text(json.dumps(self.engine.standings(), indent=1))
        for rid, r in self.engine.results.items():
            with open(out / f"{rid}_scores.csv", "w", newline="") as f:
                w = csv.writer(f)
                w.writerow(["team", "track", "pnl_vc", "mdd_vc", "score_vc", "rank_points", "frozen", "status"])
                for t, x in r["teams"].items():
                    w.writerow([t, x["track"], x["pnl"] / 100, x["mdd"] / 100, x["score"] / 100, x["pts"], x["frozen"], x["status"]])
            for t, s in r["stmts"].items():
                with open(out / f"{rid}_{t}_fills.csv", "w", newline="") as f:
                    w = csv.writer(f)
                    w.writerow(["tick", "asset", "side", "price_vc", "qty", "fee_vc"])
                    for x in s["fills"]:
                        w.writerow([x[0], x[1], x[2], x[3] / 100, x[4], x[5] / 100])

    def admin_state(self):
        e, now = self.engine, time.monotonic()
        ops = sum(1 for t in self.cmds if now - t < 5) / 5
        teams = [{"id": t, "name": v["name"], "track": v["track"], "pod": v.get("pod", ""), "status": v["status"],
                  "conn": sorted(self.connected(t)), "frozen": bool(e.rt and e.rt.team_market.get(t) and e.rt.markets[e.rt.team_market[t]].accts[t].frozen)}
                 for t, v in e.teams.items()]
        return {"round": {"state": e.state, "id": e.rt.id if e.rt else None, "name": e.rt.rc["name"] if e.rt else "",
                          "tick": e.rt.tick if e.rt else 0, "duration": e.rt.duration if e.rt else 0},
                "rounds": list(self.cfg["rounds"]), "teams": teams, "standings": e.standings(),
                "health": {**e.health(), "orders_per_s": round(ops, 1), "loop_lag_ms": round(self.loop_lag_ms, 1),
                           "connected": sum(1 for t in e.teams if self.connected(t)), "boards": len(self.boards),
                           "disk_free_mb": shutil.disk_usage(self.data_dir).free // 2**20,
                           "last_snapshot_s": round(time.time() - self.last_snap) if self.last_snap else None,
                           "recovered": self.recovered},
                "log": list(self.admin_log)}


def load_teams(path):
    with open(path, newline="", encoding="utf-8") as f:
        return [{"id": r["team_id"], "name": r["team_name"], "college": r.get("college", ""), "track": r["track"].strip().upper(),
                 "pod": r.get("pod", "") or "", "members": r.get("members", "")} for r in csv.DictReader(f)]


def build_hub(a):
    cfg = load_config(a.config)
    data = Path(a.data)
    data.mkdir(parents=True, exist_ok=True)
    seed_f = data / "master_seed.txt"
    if not seed_f.exists():
        seed_f.write_text(secrets.token_hex(16))
    seed = seed_f.read_text().strip()
    print(f"[vyron] seed commitment (publish before the event): sha256 = {hashlib.sha256(seed.encode()).hexdigest()}")
    tok_f = data / "tokens.json"
    if a.demo:
        teams = [{"id": f"T{i:02d}", "name": f"Demo Team {i}", "college": "Demo College", "track": "A" if i % 3 == 0 else "B"}
                 for i in range(1, a.demo + 1)]
        toks = {t["id"]: new_token() for t in teams}
        tokens = {H(v): k for k, v in toks.items()}
        print("[vyron] DEMO team tokens (use ?t=TOKEN):")
        for t in teams:
            print(f"   {t['id']} {t['track']}  {toks[t['id']]}")
    else:
        teams = load_teams(a.teams)
        tokens = {h: tid for tid, h in json.loads(tok_f.read_text()).items()} if tok_f.exists() else {}
        if not tokens:
            sys.exit("No data/tokens.json - run: python -m tools.make_tokens config/teams.csv")
    (data / "teams.json").write_text(json.dumps(teams))          # roster used by this event (replay needs it)
    admin = os.environ.get("VYRON_ADMIN_TOKEN") or new_token(16)
    if not os.environ.get("VYRON_ADMIN_TOKEN"):
        print(f"[vyron] ADMIN TOKEN (set VYRON_ADMIN_TOKEN to choose your own): {admin}")
    return Hub(cfg, teams, tokens, seed, str(data), admin)


def create_app(hub: Hub):
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def life(app):
        hub.tasks = [asyncio.create_task(hub.tick_loop()), asyncio.create_task(hub.publish_loop())]
        if hub.recovered["mid_round"]:
            print(f"[vyron] recovered mid-round at tick {hub.engine.rt.tick}; market PAUSED. diverged ticks: {hub.recovered['diverged']}")
        yield
        for t in hub.tasks:
            t.cancel()
        hub.journal.fsync()

    app = FastAPI(lifespan=life, docs_url=None, redoc_url=None, openapi_url=None)
    allowed = {x for x in os.environ.get("VYRON_ADMIN_IPS", "").split(",") if x}

    def page(name):
        return HTMLResponse((ROOT / "web" / name).read_text(encoding="utf-8"), headers={"Cache-Control": "no-store"})

    def admin_ok(req: Request):
        tok = req.headers.get("x-admin-token", "")
        ip_ok = not allowed or (req.client and req.client.host in allowed)
        return ip_ok and hmac.compare_digest(tok, hub.admin_token)

    @app.get("/")
    def team_page(): return page("team.html")

    @app.get("/board")
    def board_page(): return page("board.html")

    @app.get("/admin")
    def admin_page(): return page("admin.html")

    @app.get("/health")
    def health(): return {"ok": True, "state": hub.engine.state}

    @app.get("/api/board")
    def api_board(): return hub.engine.board()

    @app.post("/api/admin/op")
    async def admin_post(req: Request):
        if not admin_ok(req):
            return JSONResponse({"ok": False, "error": "unauthorised"}, 401)
        return hub.admin_op(await req.json())

    @app.get("/api/admin/state")
    def admin_get(req: Request):
        return hub.admin_state() if admin_ok(req) else JSONResponse({"ok": False, "error": "unauthorised"}, 401)

    @app.get("/api/statement")
    def statement(token: str, round: str, fmt: str = "csv"):
        team = hub.tokens.get(H(token))
        r = hub.engine.results.get(round)
        if not team or not r or team not in r["stmts"]:
            return PlainTextResponse("not found", 404)
        s, x = r["stmts"][team], r["teams"][team]
        if fmt == "csv":
            buf = io.StringIO()
            w = csv.writer(buf)
            w.writerow(["tick", "asset", "side", "price_vc", "qty", "fee_vc"])
            for f in s["fills"]:
                w.writerow([f[0], f[1], f[2], f[3] / 100, f[4], f[5] / 100])
            return Response(buf.getvalue(), media_type="text/csv")
        rows = "".join(f"<tr><td>{a}</td><td>{v / 100:,.2f}</td></tr>" for a, v in sorted(s["pnl_by_asset"].items()))
        bw = lambda L: "".join(f"<li>tick {t['tick']} {t['asset']}: {t['pnl'] / 100:,.2f} VC</li>" for t in L)
        return HTMLResponse(f"""<meta charset=utf-8><title>Statement {team} {round}</title><body style="font:15px sans-serif;max-width:640px;margin:2em auto">
<h2>{hub.engine.teams[team]['name']} - {round}</h2><p>PnL <b>{x['pnl'] / 100:,.2f}</b> VC &middot; max drawdown <b>{x['mdd'] / 100:,.2f}</b> VC (at second {s['mdd_tick']})
&middot; score <b>{x['score'] / 100:,.2f}</b> &middot; rank points <b>{x['pts']:.2f}</b></p><h3>PnL by asset (VC)</h3><table border=1 cellpadding=4>{rows}</table>
<h3>Best trades</h3><ul>{bw(s['best_trades'])}</ul><h3>Worst trades</h3><ul>{bw(s['worst_trades'])}</ul></body>""")

    @app.websocket("/ws")
    async def ws_team(ws: WebSocket, token: str = "", client: str = "ui"):
        await hub.team_socket(ws, token, client)

    @app.websocket("/ws/board")
    async def ws_board(ws: WebSocket):
        await hub.board_socket(ws)

    return app


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--config", default=os.environ.get("VYRON_CONFIG"))
    p.add_argument("--teams", default=os.environ.get("VYRON_TEAMS", "config/teams.csv"))
    p.add_argument("--data", default=os.environ.get("VYRON_DATA", "data"))
    p.add_argument("--host", default=os.environ.get("HOST", "0.0.0.0"))
    p.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8000")))
    p.add_argument("--demo", type=int, default=int(os.environ.get("VYRON_DEMO", "0")))
    a = p.parse_args()
    import uvicorn
    hub = build_hub(a)
    uvicorn.run(create_app(hub), host=a.host, port=a.port, log_level="warning", ws_max_size=4096, workers=1)


if __name__ == "__main__":
    main()
