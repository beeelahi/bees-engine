"""4-hour / 1-hour chart files for the website (h4_export had no tests).

Covers: only closed candles are shown, a series restarts after a 7-day pause, the most liquid pairs are
picked (and a pinned pair such as ZIGUSDT always, in its own shard), short histories are skipped, the
warm-up bits, and the files written (columns, index, no NaN)."""
import json
import os
import sqlite3
import tempfile
import unittest

from tests import _paths  # noqa: F401
import h4_export as H

H4 = 4 * 3600 * 1000
H1 = 3600 * 1000
T0 = 1_760_000_000_000 // H4 * H4


def db():
    con = sqlite3.connect(":memory:")
    con.executescript("""
        CREATE TABLE daily(symbol, date, open, high, low, close, volume_usdt);
        CREATE TABLE candles_4h(symbol, open_ms, open, high, low, close, volume_usdt);
        CREATE TABLE h4_state(symbol, backfilled);
        CREATE TABLE candles_1h(symbol, open_ms, open, high, low, close, volume_usdt);
        CREATE TABLE h1_state(symbol, backfilled);""")
    return con


def add(con, sym, n, liq, table="candles_4h", state="h4_state", bar=H4, start=T0, backfilled=1):
    for k in range(n):
        p = 100.0 + (k % 17) - (k % 5) * 0.5
        con.execute(f"INSERT INTO {table} VALUES(?,?,?,?,?,?,?)", (sym, start + k * bar, p, p + 1, p - 1, p + 0.25, 1000.0 + k))
    con.execute(f"INSERT INTO {state} VALUES(?,?)", (sym, backfilled))
    con.execute("INSERT INTO daily VALUES(?,?,0,0,0,0,?)", (sym, "2026-01-01", liq))


class SeriesTest(unittest.TestCase):
    def test_closed_candles_only(self):
        con = db()
        add(con, "AAAUSDT", 100, 1e6)
        last_open = T0 + 99 * H4
        rows = H._series(con, "AAAUSDT", last_open + H4 - 1)        # the last candle is still open
        self.assertEqual(rows[-1][0], last_open - H4)
        rows = H._series(con, "AAAUSDT", last_open + H4)            # now it has closed
        self.assertEqual(rows[-1][0], last_open)

    def test_restart_after_seven_day_pause(self):
        con = db()
        add(con, "AAAUSDT", 50, 1e6)
        gap_start = T0 + 49 * H4 + H.BREAK_MS                        # exactly 7 days later: a new series
        for k in range(30):
            con.execute("INSERT INTO candles_4h VALUES('AAAUSDT',?,1,1,1,1,1)", (gap_start + k * H4,))
        rows = H._series(con, "AAAUSDT", gap_start + 40 * H4)
        self.assertEqual(len(rows), 30)
        self.assertEqual(rows[0][0], gap_start)

    def test_shorter_pause_keeps_the_series(self):
        con = db()
        add(con, "AAAUSDT", 50, 1e6)
        later = T0 + 49 * H4 + H.BREAK_MS - H4                       # just under 7 days
        con.execute("INSERT INTO candles_4h VALUES('AAAUSDT',?,1,1,1,1,1)", (later,))
        self.assertEqual(len(H._series(con, "AAAUSDT", later + H4)), 51)


class BuildTest(unittest.TestCase):
    def test_picks_most_liquid_and_always_the_pinned_pair(self):
        con = db()
        add(con, "BIGUSDT", 120, 9e6)
        add(con, "MIDUSDT", 120, 5e6)
        add(con, "LOWUSDT", 120, 1e6)
        add(con, "ZIGUSDT", 120, 10.0)                                # pinned, least liquid
        add(con, "NOTUSDT", 120, 8e6, backfilled=0)                   # not backfilled yet: never shown
        now = T0 + 120 * H4
        index, shards = H.build(con, ["BIGUSDT", "MIDUSDT", "LOWUSDT", "ZIGUSDT", "NOTUSDT"], now, n_pairs=2)
        self.assertEqual(set(index), {"BIGUSDT", "MIDUSDT", "ZIGUSDT"})
        self.assertEqual(index["ZIGUSDT"], f"s{H.SHARDS:02d}.json")    # the long-history shard
        self.assertEqual(index["BIGUSDT"], "s00.json")
        self.assertEqual(index["MIDUSDT"], "s01.json")
        self.assertEqual(len(shards), H.SHARDS + 1)
        for sym, f in index.items():
            self.assertIn(sym, shards[int(f[1:3])])

    def test_outside_universe_is_ignored(self):
        con = db()
        add(con, "AAAUSDT", 120, 1e6)
        add(con, "BBBUSDT", 120, 9e6)
        index, _ = H.build(con, ["AAAUSDT"], T0 + 120 * H4)
        self.assertEqual(set(index), {"AAAUSDT"})

    def test_short_history_skipped(self):
        con = db()
        add(con, "NEWUSDT", 59, 1e6)
        add(con, "OLDUSDT", 60, 1e6)
        index, _ = H.build(con, ["NEWUSDT", "OLDUSDT"], T0 + 200 * H4)
        self.assertEqual(set(index), {"OLDUSDT"})

    def test_missing_table_gives_none(self):
        con = sqlite3.connect(":memory:")
        self.assertIsNone(H.build(con, ["AAAUSDT"], T0))

    def test_rows_columns_window_and_warm_bits(self):
        con = db()
        n = H.H4_SHOW_BARS + 400
        add(con, "AAAUSDT", n, 1e6)
        index, shards = H.build(con, ["AAAUSDT"], T0 + n * H4)
        rows = shards[0]["AAAUSDT"]
        self.assertEqual(len(rows), H.H4_SHOW_BARS)
        self.assertTrue(all(len(r) == len(H.COLS) for r in rows))
        self.assertEqual(rows[-1][0], (T0 + (n - 1) * H4) // 1000)    # seconds, candle open
        self.assertEqual(rows[-1][4], 100.0 + ((n - 1) % 17) - ((n - 1) % 5) * 0.5 + 0.25)
        first = n - H.H4_SHOW_BARS                                     # index of the first shown candle
        for r, i in ((rows[0], first), (rows[-1], n - 1)):
            want = 1 + sum(b for key, b in H.BITS if i >= H.WARM[key])
            self.assertEqual(r[-1], want)
        self.assertEqual(rows[0][-1] & 8, 0)                            # EMA 200 not warmed up at candle 400
        self.assertEqual(rows[-1][-1] & 8, 8 if n - 1 >= H.WARM["e200"] else 0)
        self.assertEqual(rows[0][-1] & 2, 2)                            # EMA 21 warmed up long before


class WriteTest(unittest.TestCase):
    def test_files_written_and_valid(self):
        con = db()
        add(con, "AAAUSDT", 120, 1e6)
        add(con, "ZIGUSDT", 120, 1.0)
        with tempfile.TemporaryDirectory() as d:
            n = H.write(con, ["AAAUSDT", "ZIGUSDT"], d, T0 + 120 * H4)
            self.assertEqual(n, 2)
            names = sorted(os.listdir(os.path.join(d, "h4")))
            self.assertEqual(names, ["index.json"] + [f"s{k:02d}.json" for k in range(H.SHARDS + 1)])
            with open(os.path.join(d, "h4", "index.json")) as f:
                index = json.load(f)
            for sym, name in index.items():
                with open(os.path.join(d, "h4", name)) as f:
                    sh = json.load(f)
                self.assertEqual(sh["columns"], H.COLS)
                self.assertIn(sym, sh["pairs"])

    def test_no_data_writes_empty_files(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(H.write(sqlite3.connect(":memory:"), ["AAAUSDT"], d, T0), 0)
            with open(os.path.join(d, "h4", "index.json")) as f:
                self.assertEqual(json.load(f), {})
            with open(os.path.join(d, "h4", "s00.json")) as f:
                self.assertEqual(json.load(f)["pairs"], {})

    def test_h1_uses_hourly_tables(self):
        con = db()
        add(con, "AAAUSDT", 100, 1e6, "candles_1h", "h1_state", H1)
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(H.write_h1(con, ["AAAUSDT"], d, T0 + 100 * H1), 1)
            self.assertTrue(os.path.exists(os.path.join(d, "h1", "index.json")))
            self.assertFalse(os.path.exists(os.path.join(d, "h4")))


if __name__ == "__main__":
    unittest.main()
