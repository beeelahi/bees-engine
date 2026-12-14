"""One thin external pair that skips a day must not freeze the whole universe's 'synced through' date."""
import unittest
from datetime import datetime, timezone
from unittest import mock

from tests import _paths  # noqa: F401
import binance_sync as B
import venues as V


def ms(y, mo, d, h=0, mi=0):
    return int(datetime(y, mo, d, h, mi, tzinfo=timezone.utc).timestamp() * 1000)


class HoldsBackTest(unittest.TestCase):
    def setUp(self):
        p = mock.patch.dict(V.EXTERNAL, {"DIAMUSDT": "kucoin"})
        p.start()
        self.addCleanup(p.stop)

    def test_binance_pair_always_holds_back(self):
        self.assertTrue(B.holds_back("BTCUSDT", "2026-12-13", ms(2026, 12, 14, 4, 30)))
        self.assertTrue(B.holds_back("BTCUSDT", "2026-12-13", ms(2026, 12, 15, 23)))

    def test_pinned_pair_always_holds_back(self):
        self.assertTrue(V.is_pinned("ZIGUSDT"))
        self.assertTrue(B.holds_back("ZIGUSDT", "2026-12-13", ms(2026, 12, 14, 12)))

    def test_external_pair_holds_back_only_within_the_grace(self):
        self.assertTrue(B.holds_back("DIAMUSDT", "2026-12-13", ms(2026, 12, 14, 0, 15)))   # the day just closed
        self.assertTrue(B.holds_back("DIAMUSDT", "2026-12-13", ms(2026, 12, 14, 5, 59)))
        self.assertFalse(B.holds_back("DIAMUSDT", "2026-12-13", ms(2026, 12, 14, 6, 0)))
        self.assertFalse(B.holds_back("DIAMUSDT", "2026-12-13", ms(2026, 12, 14, 23, 0)))


if __name__ == "__main__":
    unittest.main()
