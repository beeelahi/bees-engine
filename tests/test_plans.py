"""Trade plans: Bilal's plan text is read step by step, sized so the worst way it can unfold loses exactly the amount
he set, and executed on paper candle by candle (adverse side first, limits at their price, stops with slippage)."""
import json
import os
import tempfile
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
        self.assertEqual((p["market"], p["side"], p["cmp"]), ("BTC", "short", 47650))
        self.assertEqual((p["target_zone"], p["target"], p["target_px"]), ([39980, 40020], 40020, 40060))   # just before the zone
        kinds = [(s["kind"], s["src"]) for s in p["steps"]]
        self.assertEqual(kinds, [("entries", 1), ("stop", 1), ("close", 2), ("entries", 3), ("stop", 3)])
        self.assertEqual([(o["level"], o["px"], o["w"]) for o in p["steps"][0]["orders"]], [(47800, 47752, .25), (48400, 48352, .5), (48600, 48551, .25)])
        self.assertEqual((p["steps"][1]["level"], p["steps"][1]["px"]), (49600, 49650))     # the stop sits just beyond
        self.assertEqual((p["steps"][2]["level"], p["steps"][2]["px"], p["steps"][2]["pct"]), (43600, 43644, .5))
        self.assertEqual([o["px"] for o in p["steps"][3]["orders"]], [45355, 45754, 46454])
        self.assertEqual(p["steps"][4]["px"], 48548)
        self.assertTrue(any("hedge" in w for w in r["warnings"]))           # the optional ideas are flagged, not acted on
        self.assertTrue(any("zone" in w for w in r["warnings"]))            # 40,200 vs the zone is flagged

    def test_offset_line_and_single_target(self):
        p = P.parse("BTC\nOffset: 20\nShort 48000\nStop 49000\nTarget: 40000")["plan"]
        self.assertEqual((p["steps"][0]["orders"][0]["px"], p["steps"][1]["px"], p["target_px"]), (47980, 49020, 40020))
        p = P.parse("BTC\nOffset: 0%\nShort 48000\nStop 49000\nTarget: 40000")["plan"]
        self.assertEqual((p["steps"][0]["orders"][0]["px"], p["target_px"]), (48000, 40000))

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
        # step 3 only runs after step 2 closed something, sized from step 1's fill: the worst is step 1 full and stopped
        self.assertEqual(z["worst_story"], ["step 1: all entries fill", "stopped at 49650"])
        avg = .25 * 47752 + .5 * 48352 + .25 * 48551
        stop = 49650 * 1.0005
        per = (stop - avg) + avg * P.FEE_MAKER + stop * P.FEE_TAKER
        self.assertAlmostEqual(z["q"], 1000 / per, places=5)
        self.assertIn("plan ends", sum((x["story"] for x in z["paths"]), []))

    def test_carry_on_option_brings_back_the_trap(self):
        p = P.parse(BTC_PLAN + "\nContinue even if nothing to close")["plan"]
        z = P.size(p, 1000)
        self.assertIn("step 1: no entries fill", z["worst_story"])


class PaperTest(unittest.TestCase):
    def run_plan(self, bars, extra=""):
        p = P.parse(BTC_PLAN + extra)["plan"]
        z = P.size(p, 1000)
        st = P.new_state("x", p, z, 0)
        for k, b in enumerate(bars, start=1):
            P.candle(st, c(k, *b))
        return st, z

    def test_full_plan_to_target(self):
        bars = [(47650, 48000, 47600, 47900),    # 47,752 fills
                (47900, 48600, 47900, 48500),    # 48,352 and 48,551 fill
                (48500, 48500, 43600, 43700),    # 43,644: half closed, step 3 armed (stop 48,548)
                (43700, 46500, 43700, 46400),    # bounce: all of step 3 fills
                (46400, 46400, 40050, 40100)]    # target 40,060
        st, z = self.run_plan(bars)
        self.assertEqual(st["status"], "done")
        self.assertEqual(st["pos"], 0)
        self.assertAlmostEqual(st["realized"] - st["fees"], z["best"], delta=0.05)   # the paper result equals the plan's best path

    def test_stop_and_adverse_first(self):
        st, z = self.run_plan([(47650, 49700, 43000, 45000)])     # one candle: stop (high) and 43,644 (low): stop taken
        self.assertEqual(st["status"], "stopped")
        self.assertAlmostEqual(st["realized"] - st["fees"], -1000, delta=0.5)
        self.assertEqual(st["stop"], 49650)

    def test_nothing_to_close_ends_the_plan(self):
        st, z = self.run_plan([(47650, 47700, 43500, 43600)])     # straight to 43,644 with nothing filled
        self.assertEqual(st["status"], "ended")
        self.assertFalse([o for o in st["orders"] if o["open"]])

    def test_step3_sized_from_what_step1_filled(self):
        st, z = self.run_plan([(47650, 47900, 47600, 47700),       # only 47,752 fills (a quarter of step 1)
                               (47700, 47700, 43550, 43600)])      # 43,644: half closed, 48,352/48,551 cancelled
        q1 = z["q"] * 0.25
        self.assertEqual(st["stop"], 48548)
        self.assertAlmostEqual(st["pos"], q1 * 0.5, places=8)
        self.assertEqual([(o["price"], round(o["qty"], 8)) for o in st["orders"] if o["open"]],
                         [(45355, round(q1 * .25, 8)), (45754, round(q1 * .5, 8)), (46454, round(q1 * .25, 8))])

    def test_cancel_closes_at_market(self):
        st, z = self.run_plan([(47650, 47900, 47600, 47700)])
        P.cancel(st, 999, 47000)
        self.assertEqual((st["status"], st["pos"]), ("cancelled", 0))


if __name__ == "__main__":
    unittest.main()


class StateFileTest(unittest.TestCase):
    """The paper record is never silently overwritten: a damaged file is kept aside, a good one round-trips."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "plans_state.json")
        self.logs = []

    def tearDown(self):
        self.dir.cleanup()

    def test_missing_file_is_a_quiet_fresh_start(self):
        self.assertEqual(P.load_state(self.logs.append, self.path), {"plans": {}, "reviews": {}})
        self.assertEqual(self.logs, [])

    def test_round_trip(self):
        S = {"plans": {"a": {"status": "active"}}, "reviews": {"a": {"hash": "x"}}}
        P.save_state(S, self.path)
        self.assertEqual(P.load_state(self.logs.append, self.path), S)
        self.assertFalse(os.path.exists(self.path + ".tmp"))

    def test_damaged_file_is_kept_aside(self):
        for bad in ('{"plans": {"a": {"status": "act', '[1, 2]', '{"plans": []}'):
            with open(self.path, "w") as f:
                f.write(bad)
            self.logs.clear()
            self.assertEqual(P.load_state(self.logs.append, self.path), {"plans": {}, "reviews": {}})
            kept = [n for n in os.listdir(self.dir.name) if n.startswith("plans_state.json.unreadable-")]
            self.assertEqual(len(kept), 1, bad)
            with open(os.path.join(self.dir.name, kept[0])) as f:
                self.assertEqual(f.read(), bad)                     # the damaged record is intact, for recovery by hand
            self.assertFalse(os.path.exists(self.path))
            self.assertTrue(any("kept as" in m for m in self.logs))
            os.remove(os.path.join(self.dir.name, kept[0]))
            P.save_state({"plans": {}, "reviews": {}}, self.path)  # the next save no longer touches the old record
            with open(self.path) as f:
                self.assertEqual(json.load(f), {"plans": {}, "reviews": {}})
            os.remove(self.path)
