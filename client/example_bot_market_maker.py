"""Tiny market-maker: quotes around the Reference Price on A and skews with inventory."""
import sys
from vyron_client import Bot


class MM(Bot):
    live = []

    def on_tick(self, tick):
        rp = self.rp("A")
        if rp is None or tick % 3:
            return
        self.cancel_all("A")
        skew = -self.position("A") * 0.1               # units per lot
        bid, ask = int(rp - 12 + skew), int(rp + 12 + skew)
        if self.position("A") < 120:
            self.buy("A", 5, price=bid)
        if self.position("A") > -120:
            self.sell("A", 5, price=ask)


if __name__ == "__main__":
    MM(token=sys.argv[2], url=sys.argv[1]).run()
