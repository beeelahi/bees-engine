"""The neckline study (research/stf_neck.py): with the live rules it gives exactly the lab's alerts, it finds a wide top
with small swings inside it, it can skip one brief dip under the neckline, and it never uses later candles."""
import os
import random
import sys
import unittest

from tests import _paths  # noqa: F401
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "research"))
import stf_neck as N  # noqa: E402
from tests.test_hs import ohlc, path  # noqa: E402

S, L = N.S, N.L


def walk(n, seed):
    random.seed(seed)
    p, out = 100.0, []
    for k in range(n):
        x = [p]
        for _ in range(5):
            x.append(x[-1] * (1 + random.gauss(0, .002)))
        out.append((k * 3_600_000, p, max(x), min(x), x[-1], 1.0))
        p = x[-1]
    return out


def rows(c):
    o, h, lo, c = ohlc(c)
    return [(k * 3_600_000, o[k], h[k], lo[k], c[k], 1.0) for k in range(len(c))]


class NeckTest(unittest.TestCase):
    def setUp(self):
        keep, wait = {k: getattr(S, k) for k in L.LIVE}, N.HS.MAX_WAIT
        self.addCleanup(lambda: ([setattr(S, k, v) for k, v in keep.items()], setattr(N.HS, "MAX_WAIT", wait)))

    def run_(self, r, name):
        _, search, starts, _, dip, over, wait = next(v for v in N.VARIANTS if v[0] == name)
        N.limits("1h", over, wait)
        return N.breaks(r, N.find(r, search, starts, dip))

    def test_live_rules_give_the_labs_alerts(self):
        r = walk(15000, 3)
        key = lambda bs: {(b["kind"], b["bar_ms"], round(b["target"], 6)) for b in bs}  # noqa: E731
        a = key(self.run_(r, "live"))
        self.assertTrue(a)
        self.assertEqual(a, key(L.direct_breaks(r)))

    def test_small_swings_inside_a_wide_top(self):
        # small swings on both sides of the head hide the right shoulder from the live search
        c = path([30, 60, 108, 95, 99, 85, 101, 96, 125, 104, 109, 94, 98, 85, 108, 90, 80, 76])
        self.assertFalse([b for b in self.run_(rows(c), "live") if b["kind"] == "top" and b["width"] > 40])
        x = [b for b in self.run_(rows(c), "swings") if b["kind"] == "top"]
        self.assertTrue(x)

    def test_no_look_ahead(self):
        r = walk(4000, 5)
        full = self.run_(r, "bee_dip")
        self.assertTrue(full)
        for b in full[:6]:
            cut = self.run_(r[:b["n"] + 1], "bee_dip")           # nothing after the alert candle exists yet
            self.assertIn((b["kind"], b["head_ms"], b["bar_ms"], b["target"]), [(x["kind"], x["head_ms"], x["bar_ms"], x["target"]) for x in cut])


if __name__ == "__main__":
    unittest.main()
