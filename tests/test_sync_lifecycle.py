"""4h / 1h candles at the end of a pair's life: a delisted pair the exchange no longer answers for is closed, not
retried forever; a pair that trades again is picked up where it stopped (fake exchange)."""
import sqlite3
import unittest

from tests import _paths  # noqa: F401
import sync_1h
import sync_4h
import venues

DAY = 86_400_000
T0 = 1_760_000_000_000 // DAY * DAY          # a UTC midnight
TODAY = "2025-10-11"                         # two days after T0


class FakeApi:
    """Serves candles up to `end`, or raises `error`."""

    def __init__(self, step, end):
        self.step, self.end, self.error, self.calls = step, end, None, 0

    def __call__(self, path, q):
        self.calls += 1
        if self.error:
            raise self.error
        out, t = [], (q["startTime"] + self.step - 1) // self.step * self.step
        while t + self.step <= self.end and len(out) < q["limit"]:
            out.append([t, "100", "101", "99", "100.5", "10", t + self.step - 1, "1000", 5, "4", "400"])
            t += self.step
        return out


class LifecycleTest(unittest.TestCase):
    CASES = ((sync_4h, "h4_state", "H4_DAYS", sync_4h.H4_MS), (sync_1h, "h1_state", "H1_DAYS", sync_1h.H1_MS))

    def setUp(self):
        for mod, _, days, _ in self.CASES:
            self.addCleanup(setattr, mod, days, getattr(mod, days))
            setattr(mod, days, 3)                       # keep the fake history small

    def start(self, mod, step):
        """One TRADING pair, fully downloaded up to T0 + 2 days."""
        con = sqlite3.connect(":memory:")
        con.executescript("CREATE TABLE pairs(symbol, token, status);"
                          "CREATE TABLE daily(symbol, date, open, high, low, close, volume_usdt);"
                          "INSERT INTO pairs VALUES('ABCUSDT','ABC','TRADING');"
                          "INSERT INTO daily VALUES('ABCUSDT','2025-10-09',100,101,99,100.5,240000);")
        self.addCleanup(con.close)
        api, end = FakeApi(step, T0 + 2 * DAY), T0 + 2 * DAY
        r = mod.run(con, api, TODAY, "s1", now_ms=end)
        self.assertEqual((r["complete"], r["errors"]), (1, 0))
        return con, api, end

    def status(self, con, st):
        con.execute("UPDATE pairs SET status=?", (st,))

    def test_delisted_and_refused_is_closed_once(self):
        for mod, tb, _, step in self.CASES:
            with self.subTest(mod.__name__):
                con, api, end = self.start(mod, step)
                have = con.execute(f"SELECT last_ms FROM {tb}").fetchone()[0]
                self.status(con, "DELISTED")
                api.error = venues.Refused("api.mexc.com /api/v3/klines HTTP 400: Invalid symbol.")
                r = mod.run(con, api, TODAY, "s2", now_ms=end + 3 * step)
                self.assertEqual((r["complete"], r["errors"]), (1, 0))
                self.assertEqual(con.execute(f"SELECT last_ms, backfilled, finished FROM {tb}").fetchone(), (have, 1, 1))
                n = api.calls
                mod.run(con, api, TODAY, "s3", now_ms=end + 6 * step)
                self.assertEqual(api.calls, n)          # no more requests for it

    def test_other_failures_still_count_and_retry(self):
        for mod, tb, _, step in self.CASES:
            for st, err in (("TRADING", venues.Refused("bad request")), ("DELISTED", ConnectionError("network"))):
                with self.subTest(mod=mod.__name__, status=st):
                    con, api, end = self.start(mod, step)
                    self.status(con, st)
                    api.error = err
                    r = mod.run(con, api, TODAY, "s2", now_ms=end + 3 * step)
                    self.assertEqual(r["errors"], 1)
                    self.assertEqual(con.execute(f"SELECT finished FROM {tb}").fetchone()[0], 0)

    def test_a_pair_that_trades_again_catches_up(self):
        for mod, tb, _, step in self.CASES:
            with self.subTest(mod.__name__):
                con, api, end = self.start(mod, step)
                self.status(con, "BREAK")
                mod.run(con, api, TODAY, "s2", now_ms=end + 3 * step)
                self.assertEqual(con.execute(f"SELECT finished FROM {tb}").fetchone()[0], 1)
                self.status(con, "TRADING")
                api.end = end + 6 * step
                r = mod.run(con, api, TODAY, "s3", now_ms=end + 6 * step)
                self.assertEqual(r["added"], 6)         # every candle since it stopped, none skipped
                self.assertEqual(con.execute(f"SELECT finished FROM {tb}").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
