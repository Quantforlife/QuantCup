"""Mean-reversion bot on asset A. Run:  python example_bot_meanrev.py ws://192.168.50.10:8000 YOURTOKEN"""
import sys
from vyron_client import Bot


class MeanRev(Bot):
    def on_tick(self, tick):
        rp = self.rp("A")
        if rp is None:
            return
        dev = (rp - 10000) / 100                      # VC away from the long-run level 100.00
        pos = self.position("A")
        if dev > 3.0 and pos > -150:
            self.sell("A", 10)
        elif dev < -3.0 and pos < 150:
            self.buy("A", 10)
        elif abs(dev) < 0.8 and pos:
            (self.sell if pos > 0 else self.buy)("A", min(10, abs(pos)))


if __name__ == "__main__":
    MeanRev(token=sys.argv[2], url=sys.argv[1]).run()
