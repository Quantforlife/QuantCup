import hashlib, random


def stream(master, round_id, asset, purpose):
    """Independent seeded stream: seed = SHA-256(master | round | asset | purpose)."""
    h = hashlib.sha256(f"{master}|{round_id}|{asset}|{purpose}".encode()).digest()
    return random.Random(int.from_bytes(h[:16], "big"))


def poisson(rng, lam):
    L, k, p = pow(2.718281828459045, -lam), 0, 1.0
    while True:
        p *= rng.random()
        if p <= L:
            return k
        k += 1
