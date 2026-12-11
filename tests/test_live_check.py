import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
from live_check import screener_problems  # noqa: E402

OV = {"last_date": "2026-12-10", "counts": {"pairs_filtered": 2}}
COLS = ["symbol", "token", "status", "listed", "last_date"]


def scr(*rows):
    return {"columns": COLS, "rows": [[s, s[:-4], "TRADING", "2020-01-01", d] for s, d in rows]}


class ScreenerCheck(unittest.TestCase):
    def test_complete_and_current_passes(self):
        self.assertEqual(screener_problems(OV, scr(("BTCUSDT", "2026-12-10"), ("ETHUSDT", "2026-12-10"))), [])

    def test_missing_rows_flagged(self):
        p = screener_problems(OV, scr(("BTCUSDT", "2026-12-10")))
        self.assertEqual(p, ["screener lists 1 pairs, the universe has 2"])

    def test_stale_rows_named(self):
        p = screener_problems(OV, scr(("BTCUSDT", "2026-12-10"), ("ETHUSDT", "2026-12-08")))
        self.assertEqual(p, ["1 screener row(s) older than 2026-12-10: ETHUSDT"])

    def test_missing_date_counts_as_stale(self):
        p = screener_problems(OV, scr(("BTCUSDT", "2026-12-10"), ("ETHUSDT", None)))
        self.assertEqual(len(p), 1)

    def test_no_data_no_crash(self):
        self.assertEqual(screener_problems({}, None), [])
        self.assertEqual(screener_problems(OV, None), [])


if __name__ == "__main__":
    unittest.main()
