"""signals_lib: crossings, swing pivots, divergences and market structure, plus the no-look-ahead promise
(an event stamped on bar i must be computable from candles 0..i only)."""
import random
import unittest

from tests import _paths  # noqa: F401
import signals_lib as S


def walk(n, seed):
    """A reproducible random price path with highs/lows around the close."""
    rnd = random.Random(seed)
    c, close, high, low = 100.0, [], [], []
    for _ in range(n):
        c = max(1.0, c * (1 + rnd.gauss(0, 0.02)))
        close.append(c)
        high.append(c * (1 + abs(rnd.gauss(0, 0.01))))
        low.append(c * (1 - abs(rnd.gauss(0, 0.01))))
    return close, high, low


class Crosses(unittest.TestCase):
    def test_cross_up_down_and_none(self):
        self.assertEqual(S.crosses([1, 3], [2, 2], 1), "bullish")
        self.assertEqual(S.crosses([3, 1], [2, 2], 1), "bearish")
        self.assertEqual(S.crosses([2, 3], [2, 2], 1), "bullish")      # touching then above counts (Pine crossover)
        self.assertIsNone(S.crosses([3, 4], [2, 2], 1))                  # already above: no cross
        self.assertIsNone(S.crosses([2, 2], [2, 2], 1))                  # equal both bars: no cross

    def test_missing_values_give_none(self):
        self.assertIsNone(S.crosses([None, 3], [2, 2], 1))
        self.assertIsNone(S.crosses([1, 3], [2, None], 1))


class Pivots(unittest.TestCase):
    def test_swing_high_strict_left_inclusive_right(self):
        src = [1, 2, 3, 4, 5, 9, 9, 4, 3, 2, 1, 0]
        # index 5: strictly above the 5 bars before, equal to the next bar -> pivot; index 6 ties on its left -> not
        self.assertEqual(S.pivots(src, 5, 5, high=True), [5])

    def test_swing_low(self):
        src = [5, 4, 3, 2, 1, 0, 1, 2, 3, 4, 5]
        self.assertEqual(S.pivots(src, 5, 5, high=False), [5])
        self.assertEqual(S.pivots(src, 5, 5, high=True), [])

    def test_none_in_window_skips(self):
        src = [1, 2, 3, None, 5, 9, 4, 3, 2, 1, 0]
        self.assertEqual(S.pivots(src, 5, 5, high=True), [])

    def test_needs_right_bars_to_confirm(self):
        src = [1, 2, 3, 4, 5, 9, 4, 3, 2, 1, 0]
        self.assertEqual(S.pivots(src, 5, 5), [5])
        self.assertEqual(S.pivots(src[:10], 5, 5), [])                   # only 4 bars after the swing: unknown yet


class Divergences(unittest.TestCase):
    def series(self, gap):
        n = 10 + gap + 20
        osc, low = [50.0] * n, [100.0] * n
        a, b = 10, 10 + gap
        osc[a], low[a] = 20.0, 90.0
        osc[b], low[b] = 30.0, 85.0                                      # oscillator higher low, price lower low
        return osc, low, [110.0] * n, a, b

    def test_regular_bullish_on_confirmation_bar(self):
        osc, low, high, a, b = self.series(20)
        self.assertEqual(S.divergences(osc, low, high, 0), [(b + S.PIVOT_R, "regular", "bullish")])

    def test_hidden_bullish(self):
        osc, low, high, a, b = self.series(20)
        low[b] = 95.0                                                    # price higher low, oscillator lower low
        osc[a], osc[b] = 30.0, 20.0
        self.assertEqual(S.divergences(osc, low, high, 0), [(b + S.PIVOT_R, "hidden", "bullish")])

    def test_first_pivot_inside_warmup_is_ignored(self):
        osc, low, high, a, b = self.series(20)
        self.assertEqual(S.divergences(osc, low, high, a + 1), [])

    def test_pivots_too_far_apart_are_ignored(self):
        osc, low, high, a, b = self.series(S.DIV_RANGE[1] + 10)
        self.assertEqual(S.divergences(osc, low, high, 0), [])


class Structure(unittest.TestCase):
    def test_higher_highs_and_lows_then_break(self):
        # zigzag with rising swings: lows 10, 12, highs 20, 22, then a close above the last swing high
        seg = lambda a, b: [a + (b - a) * k / 6 for k in range(6)]      # noqa: E731
        close = seg(15, 10) + seg(10, 20) + seg(20, 12) + seg(12, 22) + seg(22, 16) + seg(16, 30) + [30] * 8
        ev, state = S.structure(close, close, close)
        names = [e[1] for e in ev]
        self.assertIn("structure_up", names)
        self.assertIn("bos_up", names)
        self.assertNotIn("structure_down", names)
        self.assertEqual(state[-1], 1)
        bos = [e[0] for e in ev if e[1] == "bos_up"]
        for i in bos:                                                    # each break really closes above a prior close
            self.assertGreater(close[i], close[i - 1])


class NoLookAhead(unittest.TestCase):
    """Events computed on a prefix of the candles must match the full run's events up to that bar."""

    def test_structure_is_prefix_stable(self):
        for seed in range(5):
            close, high, low = walk(300, seed)
            full, full_state = S.structure(high, low, close)
            for k in (60, 150, 299):
                part, part_state = S.structure(high[:k], low[:k], close[:k])
                self.assertEqual(part, [e for e in full if e[0] < k], (seed, k))
                self.assertEqual(part_state, full_state[:k], (seed, k))

    def test_divergences_are_prefix_stable(self):
        for seed in range(5):
            close, high, low = walk(300, seed)
            osc, _, _ = walk(300, seed + 100)
            full = S.divergences(osc, low, high, 0)
            for k in (60, 150, 299):
                part = S.divergences(osc[:k], low[:k], high[:k], 0)
                self.assertEqual(part, [e for e in full if e[0] < k], (seed, k))

    def test_pivots_are_stamped_after_right_bars(self):
        close, high, low = walk(300, 7)
        full = S.pivots(high)
        for k in (60, 150, 299):
            self.assertEqual(S.pivots(high[:k]), [p for p in full if p + S.PIVOT_R < k])


if __name__ == "__main__":
    unittest.main()
