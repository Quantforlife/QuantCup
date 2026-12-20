# VYRON Exchange: run guide

Fictional-money market simulator for the Quant Cup. One Python process = engine + web server. No database server, no internet needed while running.

## 1. Run it on a laptop (2 minutes)
```
python -m venv .venv
.venv\Scripts\activate            (Mac/Linux: source .venv/bin/activate)
pip install -r requirements.txt   (offline: pip install --no-index --find-links vendor -r requirements.txt)
python -m server.app --demo 8     (8 throw-away demo teams; tokens and the admin token print on screen)
```
Open `http://localhost:8000/?t=<TOKEN>` (team), `/board` (projector), `/admin` (operator).
In `/admin`: pick **R1 > Prepare > Start** (tick "waive" if not every team is connected).

## 2. The real event
```
python -m tools.make_tokens config/teams.csv --url http://192.168.50.10:8000   # prints cards -> data/cards.html (print, then delete)
set VYRON_ADMIN_TOKEN=<long random string>
python -m tools.run_forever --teams config/teams.csv                           # auto-restart wrapper
```
`teams.csv` columns: `team_id,team_name,college,track(B|A),pod(optional),members`. Teams in the same track and pod share one market.
Back-up: `python -m tools.mirror data E:\backup` (every 30 s). Standby laptop: copy `data/`, run the same command; it recovers PAUSED.

## 3. Host it in the cloud
The server is one process holding the market in memory, so run **exactly one instance**.
```
docker build -t vyron .
docker run -d --restart unless-stopped -p 8000:8000 -v vyron-data:/data \
  -e VYRON_ADMIN_TOKEN=<long-random> -e VYRON_TEAMS=/app/config/teams.csv vyron
```
or `docker compose up -d` (edit the token first). Works on any VM (a 1 vCPU / 512 MB instance is enough) or a container host
(Render, Fly.io, Railway, Cloud Run with min-instances=1 and max-instances=1, Azure Container Apps with 1 replica).
Checklist: persistent volume on `/data` (event log, snapshots, results), HTTPS from the platform (the pages use `wss://` automatically),
WebSocket support on, health check path `/health`, session affinity not needed because there is one instance.
Env vars: `PORT`, `HOST`, `VYRON_DATA`, `VYRON_ADMIN_TOKEN`, `VYRON_TEAMS`, `VYRON_CONFIG` (JSON overrides, see `engine/config.py`), `VYRON_ADMIN_IPS`, `VYRON_DEMO`.
Before the event, publish the seed hash printed at start-up (sha256 of `data/master_seed.txt`); reveal the seed afterwards and anyone can verify with `python -m tools.replay data --seed <seed> --audit`.

## 4. Why it is light
Integer money (no float drift), heap + deque order books with lazy cancel, one shared fair-value path per round, JSON built once per market and fanned out
to all clients, 4 book pushes/s, 1 tick/s. Measured here (single core, Python 3.12): 0.2 ms per engine tick for a 2-market round; 40 simulated teams at ~5 orders/s each
gave p50 0.7 ms / p99 5 ms order round-trip at about 8% of one core and 55 MB RAM. A whole round simulates in ~1 s (`tools/sim_batch.py`).

## 5. Tests and calibration
```
python -m pytest tests -q                                    # 26 tests: matching, risk codes, scoring, conservation, determinism, crash recovery, no hidden-value leaks
python -m tools.sim_batch --rounds R1 R2 R3 R4 --seeds 200 --workers 4
python -m tools.loadtest --url ws://localhost:8000 --tokens-file tokens.txt --rate 5 --secs 600
```
Crash test by hand: start a round, `kill -9` the server, start it again: it returns **paused at the same tick**; press Resume.

## 6. Bot API (Advanced track)
`client/vyron_client.py` (needs `pip install websockets`). See the two example bots. Prices are integer units (100 units = 1.00 VC).
