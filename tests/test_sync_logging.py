"""The 4h and 1h candle syncs must log through the logger that binance_sync sends to sync.log, so a failing pair
shows up in the log (and in the daily check) instead of being lost on stderr."""
import logging
import unittest

from tests import _paths  # noqa: F401
import binance_sync
import sync_1h
import sync_4h


class _Keep(logging.Handler):
    def __init__(self):
        super().__init__()
        self.lines = []

    def emit(self, record):
        self.lines.append(record.getMessage())


class SyncLoggingTest(unittest.TestCase):
    def test_candle_warnings_reach_the_sync_log_handler(self):
        keep = _Keep()
        binance_sync.log.addHandler(keep)
        try:
            sync_4h.log.warning("  4h ABCUSDT: test")
            sync_1h.log.warning("  1h ABCUSDT: test")
        finally:
            binance_sync.log.removeHandler(keep)
        self.assertEqual(keep.lines, ["  4h ABCUSDT: test", "  1h ABCUSDT: test"])


if __name__ == "__main__":
    unittest.main()
