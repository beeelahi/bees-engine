"""The 1h and 4h candle syncs log their per-pair errors to the same logger that writes logs/sync.log
(binance_sync), so a failing pair shows up in the server log and the daily check instead of vanishing."""
import unittest

from tests import _paths  # noqa: F401
import binance_sync
import sync_1h
import sync_4h


class SyncLoggingTest(unittest.TestCase):
    def test_candle_syncs_log_to_the_sync_log(self):
        self.assertEqual(sync_4h.log.name, binance_sync.log.name)
        self.assertEqual(sync_1h.log.name, binance_sync.log.name)
        self.assertIs(sync_4h.log, binance_sync.log)


if __name__ == "__main__":
    unittest.main()
