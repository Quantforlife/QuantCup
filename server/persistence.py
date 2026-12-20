"""Append-only event log (crc per line), engine snapshots, and deterministic recovery / replay."""
import glob, json, os, pickle, zlib
from engine.engine import Engine


class Journal:
    def __init__(self, data_dir):
        self.dir = data_dir
        os.makedirs(data_dir, exist_ok=True)
        self.path = os.path.join(data_dir, "events.jsonl")
        entries, good = self.read(self.path)
        if os.path.exists(self.path) and os.path.getsize(self.path) != good:      # drop a half-written tail
            with open(self.path, "r+b") as f:
                f.truncate(good)
        self.n = entries[-1]["n"] if entries else 0
        self.entries = entries
        self.f = open(self.path, "ab", buffering=0)

    @staticmethod
    def read(path):
        out, good = [], 0
        if not os.path.exists(path):
            return out, 0
        with open(path, "rb") as f:
            for line in f:
                try:
                    crc, body = line.rstrip(b"\n").split(b" ", 1)
                    if not line.endswith(b"\n") or int(crc, 16) != zlib.crc32(body):
                        break
                    out.append(json.loads(body))
                except Exception:
                    break
                good += len(line)
        return out, good

    def append(self, entry):
        self.n += 1
        entry["n"] = self.n
        body = json.dumps(entry, separators=(",", ":")).encode()
        self.f.write(b"%08x " % zlib.crc32(body) + body + b"\n")       # unbuffered: reaches the OS immediately
        return entry

    def fsync(self):
        os.fsync(self.f.fileno())

    # ---- snapshots
    def save_snapshot(self, blob, tick):
        p = os.path.join(self.dir, f"snap_{self.n:012d}.bin")
        with open(p + ".tmp", "wb") as f:
            f.write(pickle.dumps({"n": self.n, "tick": tick, "engine": blob}))
        os.replace(p + ".tmp", p)
        for old in sorted(glob.glob(os.path.join(self.dir, "snap_*.bin")))[:-20]:
            os.remove(old)

    def load_snapshot(self):
        for p in sorted(glob.glob(os.path.join(self.dir, "snap_*.bin")), reverse=True):
            try:
                with open(p, "rb") as f:
                    d = pickle.load(f)
                return d["n"], pickle.loads(d["engine"])
            except Exception:
                continue
        return 0, None


def replay(eng, entries):
    """Apply log entries to an engine; returns the list of ticks whose state hash did not match."""
    bad = []
    for e in entries:
        while eng.state == "running" and eng.rt.tick < e["tick"]:
            eng.step_tick()
            eng.drain()
        if e["kind"] == "tick":
            if e.get("h") and eng.state_hash() != e["h"]:
                bad.append(e["tick"])
        else:
            eng.apply(e)
            eng.drain()
    return bad


def recover(cfg, teams, seed, journal):
    """Newest valid snapshot + log tail. Returns (engine, diverged_ticks, recovered_midround)."""
    n, eng = journal.load_snapshot()
    if eng is None or eng.seed != str(seed):
        n, eng = 0, Engine(cfg, teams, seed)
    bad = replay(eng, [e for e in journal.entries if e["n"] > n])
    mid = eng.state == "running"
    return eng, bad, mid
