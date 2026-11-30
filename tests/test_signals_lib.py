"""Signal library (bin/signals_lib.py): crossings, swing pivots, divergences, market structure, and the full
event scan (no look-ahead, every emitted name documented in CATALOG)."""
import random
import unittest
from datetime import date, timedelta

from tests import _paths  # noqa: F401
import analytics
import signals_lib as SL


def candles(n=700, seed=7):
    """Daily candles in the analytics layout [period_start, o, h, l, c, vb, vq, trades, tb, n_days, complete]."""
    rnd, p, out, d0 = random.Random(seed), 100.0, [], date(2022, 1, 1)
    for i in range(n):
        o = p
        p = max(1.0, p * (1 + rnd.gauss(0.0005, 0.03)))
        h = max(o, p) * (1 + abs(rnd.gauss(0, 0.01)))
        l = min(o, p) * (1 - abs(rnd.gauss(0, 0.01)))
        vb = rnd.uniform(1000, 5000) * (4 if rnd.random() < 0.03 else 1)
        vq = vb * p
        tb = vq * rnd.uniform(0.3, 0.7)
        out.append([(d0 + timedelta(days=i)).isoformat(), o, h, l, p, vb, vq, 100, tb, 1, 1])
    return out


def btc_closes(cs, seed=3):
    rnd, p, out = random.Random(seed), 30000.0, {}
    for c in cs:
        p *= 1 + rnd.gauss(0, 0.02)
        out[c[0]] = p
    return out


def scan(cs, btc):
    X = analytics.compute(cs, "1d", btc)
    return SL.events("TESTUSDT", "1d", cs, X, lambda col: analytics.warm_from(col, "1d"))


class Crosses(unittest.TestCase):
    def test_up_down_and_none(self):
        a, b = [1, 3, 3, 1], [2, 2, 2, 2]
        self.assertEqual(SL.crosses(a, b, 1), "bullish")
        self.assertIsNone(SL.crosses(a, b, 2))            # stays above: no new cross
        self.assertEqual(SL.crosses(a, b, 3), "bearish")

    def test_touch_then_break_counts_once(self):
        # Pine crossover: previous bar <= other, current bar > other
        a, b = [1, 2, 3], [2, 2, 2]
        self.assertIsNone(SL.crosses(a, b, 1))            # touching is not crossing
        self.assertEqual(SL.crosses(a, b, 2), "bullish")

    def test_missing_values(self):
        self.assertIsNone(SL.crosses([None, 3], [2, 2], 1))
        self.assertIsNone(SL.crosses([1, 3], [2, None], 1))


class Pivots(unittest.TestCase):
    def test_strict_left_inclusive_right(self):
        src = [1, 2, 3, 4, 5, 9, 9, 3, 2, 1, 0, 0]
        # bar 5 beats every left bar and ties bar 6 on the right: a pivot; bar 6 ties bar 5 on the left: not one
        self.assertEqual(SL.pivots(src, high=True), [5])

    def test_low_pivot_and_edges(self):
        src = [9, 8, 7, 6, 5, 1, 5, 6, 7, 8, 9]
        self.assertEqual(SL.pivots(src, high=False), [5])
        self.assertEqual(SL.pivots(src[:10], high=False), [])  # needs PIVOT_R bars after the swing

    def test_none_in_window_skips(self):
        src = [1, 2, 3, None, 5, 9, 4, 3, 2, 1, 0]
        self.assertEqual(SL.pivots(src, high=True), [])


class Divergences(unittest.TestCase):
    def series(self, gap, osc_lows, price_lows):
        # two clean swing lows `gap` bars apart on a flat background, 10 bars of lead-in and tail
        n = 10 + gap + 10
        osc, low = [60.0] * n, [110.0] * n
        p1, p2 = 10, 10 + gap
        osc[p1], osc[p2] = osc_lows
        low[p1], low[p2] = price_lows
        return osc, low, [200.0] * n, p1, p2

    def test_regular_bullish_confirmed_after_swing(self):
        osc, low, high, _, p2 = self.series(20, (20.0, 30.0), (90.0, 80.0))   # price lower low, osc higher low
        self.assertEqual(SL.divergences(osc, low, high, 0), [(p2 + SL.PIVOT_R, "regular", "bullish")])

    def test_hidden_bullish(self):
        osc, low, high, _, p2 = self.series(20, (30.0, 20.0), (80.0, 90.0))   # price higher low, osc lower low
        self.assertEqual(SL.divergences(osc, low, high, 0), [(p2 + SL.PIVOT_R, "hidden", "bullish")])

    def test_outside_range_or_cold_is_ignored(self):
        too_close = SL.DIV_RANGE[0] - 1
        osc, low, high, _, _ = self.series(too_close + 1, (20.0, 30.0), (90.0, 80.0))
        self.assertEqual(SL.divergences(osc, low, high, 0), [])
        osc, low, high, p1, _ = self.series(20, (20.0, 30.0), (90.0, 80.0))
        self.assertEqual(SL.divergences(osc, low, high, p1 + 1), [])           # first pivot not warm yet


class Structure(unittest.TestCase):
    def test_uptrend_and_single_break(self):
        # rising zig-zag: swing lows 10 -> 12 -> 14, swing highs 20 -> 22 -> 24
        legs = [10, 20, 12, 22, 14, 24]
        path = []
        for a, b in zip(legs, legs[1:]):
            step = (b - a) / 6
            path += [a + step * k for k in range(6)]
        path += [24 - k for k in range(1, 7)] + [18 + k * 2 for k in range(1, 8)]   # pull back, then break 24
        high = [p + 0.5 for p in path]
        low = [p - 0.5 for p in path]
        ev, state = SL.structure(high, low, path)
        names = [e[1] for e in ev]
        self.assertIn("structure_up", names)
        self.assertNotIn("structure_down", names)
        self.assertEqual(state[-1], 1)
        ups = [e for e in ev if e[1] == "bos_up"]
        self.assertTrue(ups)
        for bar, _, _ in ups:   # each break is the first close beyond a level, never two bars in a row
            self.assertGreater(path[bar], path[bar - 1])
        self.assertEqual(len({b for b, _, _ in ups}), len(ups))


class EventScan(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cs = candles()
        cls.btc = btc_closes(cls.cs)
        cls.ev = scan(cls.cs, cls.btc)

    def test_produces_events_with_valid_fields(self):
        self.assertGreater(len(self.ev), 100)
        dates = {c[0] for c in self.cs}
        for sym, tf, ps, name, direction, warm, prov, close, conf, rvol in self.ev:
            self.assertEqual((sym, tf), ("TESTUSDT", "1d"))
            self.assertIn(ps, dates)
            self.assertIn(direction, ("bullish", "bearish", "neutral"))
            self.assertIn(warm, (0, 1))
            self.assertEqual(prov, 0)                  # every test candle is complete
            self.assertIn(conf, (0, 1))
            if conf:
                self.assertGreaterEqual(rvol, SL.CONFIRM_RVOL)

    def test_every_emitted_name_is_documented(self):
        missing = sorted({e[3] for e in self.ev} - set(SL.CATALOG))
        self.assertEqual(missing, [], "signals without a CATALOG label: %s" % missing)

    def test_one_way_signals_keep_their_direction(self):
        for e in self.ev:
            if e[3] in SL.ONE_WAY:
                self.assertEqual(e[4], SL.ONE_WAY[e[3]], e)

    def test_no_look_ahead(self):
        """An event stamped on bar i must already be there when the series ends at bar i: later candles
        can never add, remove or change it."""
        full = {}
        for e in self.ev:
            full.setdefault(e[2], set()).add(e)
        index = {c[0]: i for i, c in enumerate(self.cs)}
        # end the series exactly on every bar that carries a swing-based signal (the ones that wait for
        # PIVOT_R later bars), plus a regular sample of other bars
        swing = ("_div_", "structure_", "bos_")
        cuts = {index[e[2]] + 1 for e in self.ev if any(k in e[3] for k in swing)}
        cuts |= set(range(60, len(self.cs), 25))
        self.assertGreater(len(cuts), 50)
        for cut in sorted(cuts):
            part = scan(self.cs[:cut], self.btc)
            last = self.cs[cut - 1][0]
            got = {e for e in part}
            want = {e for d, es in full.items() if d <= last for e in es}
            self.assertEqual(got, want, "events differ when the series is cut at %s" % last)

    def test_provisional_flag_follows_last_candle(self):
        cs = [list(c) for c in self.cs]
        cs[-1][-1] = 0
        last = cs[-1][0]
        for e in scan(cs, self.btc):
            self.assertEqual(e[6], 1 if e[2] == last else 0)


if __name__ == "__main__":
    unittest.main()
