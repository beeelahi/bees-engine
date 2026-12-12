"""Trade plans: Bilal's plan text is read step by step, sized so the worst way it can unfold loses exactly the amount
he set, and executed on paper candle by candle (adverse side first, limits at their price, stops with slippage)."""
import os
import unittest

from tests import _paths  # noqa: F401
import plans as P

BTC_PLAN = open(os.path.join(os.path.dirname(__file__), "data_plan_btc.txt")).read()


def c(t, o, h, l, cl):
    return {"t": t * 60_000, "o": o, "h": h, "l": l, "c": cl}


class ParseTest(unittest.TestCase):
    def test_bilals_btc_plan(self):
        r = P.parse(BTC_PLAN)
        self.assertEqual(r["errors"], [])
        p = r["plan"]
        self.assertEqual((p["market"], p["side"], p["target"], p["cmp"]), ("BTC", "short", 40200, 47650))
        kinds = [(s["kind"], s["src"]) for s in p["steps"]]
        self.assertEqual(kinds, [("entries", 1), ("stop", 1), ("close", 2), ("entries", 3), ("stop", 3)])
        self.assertEqual([(o["price"], o["w"]) for o in p["steps"][0]["orders"]], [(47800, .25), (48400, .5), (48600, .25)])
        self.assertEqual((p["steps"][2]["price"], p["steps"][2]["pct"]), (43600, .5))
        self.assertEqual([o["price"] for o in p["steps"][3]["orders"]], [45400, 45800, 46500])
        self.assertEqual(p["steps"][4]["price"], 48500)
        self.assertTrue(any("hedge" in w for w in r["warnings"]))           # the optional ideas are flagged, not acted on
        self.assertTrue(any("39980" in w for w in r["warnings"]))           # the second target number is flagged

    def test_refuses_bad_plans(self):
        self.assertTrue(P.parse("BTC\nShort 48000\nTarget 40000")["errors"])                 # no stop
        self.assertTrue(P.parse("BTC\nShort 48000\nStoploss 47000\nTarget 40000")["errors"])  # stop on the profit side
        self.assertTrue(P.parse("BTC\nShort 48000 (60%) 48500 (30%)\nStop 49000\nTarget 40000")["errors"])   # 90%
        self.assertTrue(P.parse("Short 48000\nStop 49000\nTarget 40000")["errors"])           # no market
        self.assertFalse(P.parse("NAS100 long 26000 26100\nSL 25800\nTarget 26900")["errors"])


class SizeTest(unittest.TestCase):
    def test_worst_path_is_the_loss_set(self):
        p = P.parse(BTC_PLAN)["plan"]
        z = P.size(p, 1000, 10000, 5)
        self.assertAlmostEqual(z["worst"], -1000, delta=0.5)
        # worst: step 1 never fills, 43,600 is reached, step 3 fills (avg 45,875) and is stopped at 48,500
        self.assertIn("step 1 entries do not fill", z["paths"][0]["story"])
        per = (48500 * 1.0005 - 45875) + 45875 * P.FEE_MAKER + 48500 * 1.0005 * P.FEE_TAKER
        self.assertAlmostEqual(z["q"], 1000 / per, places=5)
        self.assertGreater(z["best"], 4 * 1000)


class PaperTest(unittest.TestCase):
    def run_plan(self, bars):
        p = P.parse(BTC_PLAN)["plan"]
        z = P.size(p, 1000)
        st = P.new_state("x", p, z, 0)
        for k, b in enumerate(bars, start=1):
            P.candle(st, c(k, *b))
        return st, z

    def test_full_plan_to_target(self):
        bars = [(47650, 48000, 47600, 47900),    # 47,800 fills
                (47900, 48650, 47900, 48600),    # 48,400 and 48,600 fill
                (48600, 48600, 43500, 43700),    # 43,600: half closed, unfilled none, step 3 armed
                (43700, 46600, 43700, 46400),    # bounce: all of step 3 fills (stop now 48,500)
                (46400, 46400, 40100, 40150)]    # target 40,200
        st, z = self.run_plan(bars)
        self.assertEqual(st["status"], "done")
        self.assertEqual(st["pos"], 0)
        q = z["q"]
        expect = 0.5 * q * (48300 - 43600) + 0.5 * q * (48300 - 40200) + q * (45875 - 40200)
        self.assertAlmostEqual(st["realized"], expect, places=4)
        self.assertAlmostEqual(st["realized"] - st["fees"], z["best"], delta=0.05)   # the paper result equals the plan's best path

    def test_stop_and_adverse_first(self):
        # one candle reaches both the stop (high) and 43,600 (low): the stop is taken, never the profit
        st, z = self.run_plan([(47650, 49700, 43000, 45000)])
        self.assertEqual(st["status"], "stopped")
        self.assertAlmostEqual(st["realized"] - st["fees"], -510.39, delta=0.5)   # = the "step 1 fills, stopped" path
        self.assertEqual(st["stop"], 49600)

    def test_close_cancels_unfilled_and_moves_stop(self):
        st, z = self.run_plan([(47650, 47900, 47600, 47700),       # only 47,800 fills
                               (47700, 47700, 43550, 43600)])      # 43,600: half closed, 48,400/48,600 cancelled
        self.assertEqual([o["price"] for o in st["orders"] if o["open"]], [45400, 45800, 46500])
        self.assertEqual(st["stop"], 48500)
        self.assertAlmostEqual(st["pos"], z["q"] * 0.25 * 0.5, places=8)

    def test_entries_not_filled_on_arming_candle(self):
        st, z = self.run_plan([(47650, 47700, 43500, 43600),       # straight to 43,600, no fills; step 3 armed now
                               (43600, 45500, 43600, 45450)])      # next candle: 45,400 fills
        self.assertAlmostEqual(st["pos"], z["q"] * 0.25, places=8)

    def test_cancel_closes_at_market(self):
        st, z = self.run_plan([(47650, 47900, 47600, 47700)])
        P.cancel(st, 999, 47000)
        self.assertEqual((st["status"], st["pos"]), ("cancelled", 0))


if __name__ == "__main__":
    unittest.main()
