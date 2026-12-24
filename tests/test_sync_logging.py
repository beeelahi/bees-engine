"""A pair that fails in the 4h or 1h candle sync must be named in sync.log.

binance_sync.py attaches the sync.log handler to the "binance_sync" logger. The 4h and 1h syncs used to log to a
logger called "binance", which has no handler, so their per-pair warnings never reached sync.log: the run summary said
"5 errors" with nothing saying which pairs or why, and the daily check's log scan could not see them.
"""
import sqlite3
import unittest
from datetime import datetime, timezone

from tests import _paths  # noqa: F401
import binance_sync
import sync_1h
import sync_4h

DAY = 86_400_000
T0 = 1_760_000_000_000 // DAY * DAY          # a UTC midnight


def failing_api(path, q):
    raise RuntimeError("HTTP 400 Invalid symbol")


class SyncLoggingTest(unittest.TestCase):
    def test_same_logger_as_sync_log(self):
        self.assertIs(sync_4h.log, binance_sync.log)
        self.assertIs(sync_1h.log, binance_sync.log)

    def _db(self):
        con = sqlite3.connect(":memory:")
        con.executescript("CREATE TABLE pairs(symbol, token, status); "
                          "CREATE TABLE daily(symbol, date, open, high, low, close, volume_usdt);")
        con.execute("INSERT INTO pairs VALUES('ABCUSDT','ABC','TRADING')")
        days = [datetime.fromtimestamp((T0 + k * DAY) / 1000, tz=timezone.utc).strftime("%Y-%m-%d") for k in range(3)]
        for d in days:
            con.execute("INSERT INTO daily VALUES('ABCUSDT',?,100,101,99,100.5,1e9)", (d,))
        return con, days[-1]

    def test_failed_pair_is_named_in_sync_log(self):
        for mod, tag in ((sync_4h, "4h"), (sync_1h, "1h")):
            with self.subTest(tf=tag):
                con, today = self._db()
                with self.assertLogs("binance_sync", "WARNING") as cm:
                    r = mod.run(con, failing_api, today, "s1", now_ms=T0 + 3 * DAY)
                self.assertEqual(r["errors"], 1)
                self.assertTrue(any(f"{tag} ABCUSDT" in m and "Invalid symbol" in m for m in cm.output), cm.output)


if __name__ == "__main__":
    unittest.main()
