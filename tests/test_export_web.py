"""export_web: the trade-idea scorecard on the site is measured honestly (next-day open entry, reference stop,
gaps filled at the open), liquidity ranks use a 20-day average, and display rounding never writes NaN or inf."""
import json
import math
import os
import sqlite3
import tempfile
import unittest

from tests import _paths  # noqa: F401
import export_web as E


def db(bars):
    """bars: {symbol: [(date, open, high, low, close, volume_usdt), ...]}"""
    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE daily (symbol TEXT, date TEXT, open REAL, high REAL, low REAL, close REAL, volume_usdt REAL)")
    for s, rows in bars.items():
        con.executemany("INSERT INTO daily VALUES (?,?,?,?,?,?,?)", [(s,) + tuple(x) for x in rows])
    return con


def days(n, start=1):
    return [f"2026-01-{d:02d}" for d in range(start, start + n)]


class Base(unittest.TestCase):
    def db(self, bars):
        con = db(bars)
        self.addCleanup(con.close)
        return con


class RoundingTest(Base):
    def test_r(self):
        self.assertEqual(E.r(1.23456789), 1.234568)
        self.assertEqual(E.r(0.000123456789, 3), 0.000123)
        self.assertIsNone(E.r(float("nan")))
        self.assertIsNone(E.r(float("inf")))
        self.assertIsNone(E.r(float("-inf")))
        self.assertIsNone(E.r(None))
        self.assertEqual(E.r(7), 7)            # ints and strings pass through untouched
        self.assertEqual(E.r("BTCUSDT"), "BTCUSDT")

    def test_median(self):
        self.assertIsNone(E._median([]))
        self.assertIsNone(E._median([None, None]))
        self.assertEqual(E._median([3, None, 1, 2]), 2)
        self.assertEqual(E._median([4, 1, 3, 2]), 2.5)

    def test_table_rounds_and_maps_nan(self):
        con = sqlite3.connect(":memory:")
        self.addCleanup(con.close)
        con.execute("CREATE TABLE t (a TEXT, b REAL)")
        con.executemany("INSERT INTO t VALUES (?,?)", [("x", 1.123456789), ("y", None)])
        t = E.table(con, "SELECT a, b FROM t ORDER BY a")
        self.assertEqual(t, {"columns": ["a", "b"], "rows": [["x", 1.123457], ["y", None]]})

    def test_write_is_atomic_and_strict_json(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "sub", "x.json")
            E.write(p, {"a": E.r(float("nan")), "b": [1, 2]})
            with open(p) as f:
                self.assertEqual(json.load(f), {"a": None, "b": [1, 2]})
            self.assertFalse(os.path.exists(p + ".tmp"))
            with self.assertRaises(ValueError):        # a raw NaN never reaches the site
                E.write(p, {"a": math.nan})


class LiquidityRanksTest(Base):
    def test_twenty_day_average_and_warmup(self):
        ds = days(21)
        con = self.db({"AAA": [(d, 1, 1, 1, 1, 100.0) for d in ds],
                  "BBB": [(d, 1, 1, 1, 1, 50.0 if i < 20 else 5000.0) for i, d in enumerate(ds)],
                  "NEW": [(d, 1, 1, 1, 1, 1e9) for d in ds[-5:]]})          # too little history: no rank
        rk = E.liquidity_ranks(con, [ds[19], ds[20]])
        self.assertEqual(rk[ds[19]], {"AAA": 1, "BBB": 2})
        # day 21: BBB averages (19 x 50 + 5000) / 20 = 297.5 > 100
        self.assertEqual(rk[ds[20]], {"BBB": 1, "AAA": 2})
        self.assertEqual(E.liquidity_ranks(con, []), {})


class IdeaOutcomesTest(Base):
    def idea(self, side, stop, sym="AAA", date="2026-01-01"):
        return {"symbol": sym, "date": date, "side": side, "stop": stop}

    def test_long_open_entry_is_next_open(self):
        con = self.db({"AAA": [("2026-01-01", 9, 9, 9, 9, 0), ("2026-01-02", 10, 11, 9.5, 10.5, 0),
                          ("2026-01-03", 10.5, 12, 10, 11, 0)]})
        x = self.idea("long", 9.0)
        s = E.idea_outcomes(con, [x])
        self.assertEqual((x["out_status"], x["out_pct"], x["out_days"], x["out_best_pct"]), ("open", 10.0, 2, 20.0))
        self.assertEqual(s["n"], 1)
        self.assertEqual(s["win_pct"], 100.0)
        self.assertEqual(s["long"]["n"], 1)
        self.assertEqual(s["short"], {"n": 0, "win_pct": None, "avg_pct": None})

    def test_long_stopped_and_gap_through_fills_at_open(self):
        con = self.db({"AAA": [("2026-01-02", 10, 10.5, 9.5, 10, 0), ("2026-01-03", 9.5, 9.6, 8.5, 9, 0)],
                  "BBB": [("2026-01-02", 10, 10.5, 9.5, 10, 0), ("2026-01-03", 8, 8.2, 7.5, 8, 0)]})
        a, b = self.idea("long", 9.0), self.idea("long", 9.0, sym="BBB")
        s = E.idea_outcomes(con, [a, b])
        self.assertEqual((a["out_status"], a["out_pct"], a["out_days"]), ("stopped", -10.0, 2))   # out at the stop
        self.assertEqual((b["out_status"], b["out_pct"], b["out_days"]), ("stopped", -20.0, 2))   # gapped: out at the open
        self.assertEqual(s["stopped"], 2)
        self.assertEqual(s["win_pct"], 0.0)
        self.assertEqual(s["avg_pct"], -15.0)

    def test_short_mirror(self):
        con = self.db({"AAA": [("2026-01-02", 10, 10.2, 9, 9, 0), ("2026-01-03", 9, 9.1, 8, 8, 0)],
                  "BBB": [("2026-01-02", 10, 10.2, 9.8, 10, 0), ("2026-01-03", 12, 12.5, 11.5, 12, 0)]})
        a, b = self.idea("short", 11.0), self.idea("short", 11.0, sym="BBB")
        s = E.idea_outcomes(con, [a, b])
        self.assertEqual((a["out_status"], a["out_pct"], a["out_best_pct"]), ("open", 20.0, 20.0))
        self.assertEqual((b["out_status"], b["out_pct"]), ("stopped", -20.0))   # gapped above the stop: out at the open
        self.assertEqual(s["short"]["n"], 2)
        self.assertEqual(s["short"]["avg_pct"], 0.0)

    def test_opened_beyond_stop_is_skipped_and_not_scored(self):
        con = self.db({"AAA": [("2026-01-02", 8.5, 9, 8, 8.8, 0)], "BBB": [("2026-01-02", 12, 12, 11, 11.5, 0)]})
        a, b = self.idea("long", 9.0), self.idea("short", 11.0, sym="BBB")
        self.assertEqual(E.idea_outcomes(con, [a, b]), {"n": 0})
        self.assertEqual((a["out_status"], b["out_status"]), ("skipped", "skipped"))

    def test_pending_without_next_bar_or_stop(self):
        con = self.db({"AAA": [("2026-01-01", 10, 10, 10, 10, 0)], "BBB": [("2026-01-02", 10, 11, 9, 10, 0)]})
        a, b = self.idea("long", 9.0), self.idea("long", None, sym="BBB")
        self.assertEqual(E.idea_outcomes(con, [a, b]), {"n": 0})
        self.assertEqual((a["out_status"], a["out_pct"]), ("pending", None))
        self.assertEqual(b["out_status"], "pending")

    def test_closed_after_horizon_marks_at_last_close_in_window(self):
        ds = days(6, start=2)
        con = self.db({"AAA": [(d, 10 + i, 10.5 + i, 9.8 + i, 10 + i, 0) for i, d in enumerate(ds)]})
        x = self.idea("long", 9.0)
        E.idea_outcomes(con, [x], horizon=4)
        # bars 2..5 Jan only; close of the 4th bar = 13, entry 10
        self.assertEqual((x["out_status"], x["out_pct"], x["out_days"]), ("closed", 30.0, 4))


if __name__ == "__main__":
    unittest.main()
