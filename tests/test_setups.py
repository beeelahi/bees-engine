"""Leading setups (bin/setups.py): swing pivots, the liquidity filter, accumulation breakouts, no look-ahead,
de-duplication, forward returns, the stop/outcome bookkeeping and the market regime. setups.py had no tests."""
import math
import sqlite3
import unittest
from datetime import date, timedelta

from tests import _paths  # noqa: F401
import setups as S

START = date(2024, 1, 1)
BREAK = 300                      # index of the breakout day in the synthetic series


def day(k):
    return (START + timedelta(days=k)).isoformat()


def base_series(n, breakout=True, vol=5e6):
    """A quiet 300-day range around 10 (high/low +-2%), then (optionally) a close at 12 on 4x volume, then a slow drift."""
    rows = []
    for k in range(n):
        c = 10 + 0.3 * math.sin(k / 5.0)
        v = vol
        if breakout and k >= BREAK:
            c = 12 + 0.01 * (k - BREAK)
            if k == BREAK:
                v = 4 * vol
        rows.append((k, c, c * 1.02, c * 0.98, c, v))          # (k, open, high, low, close, volume)
    return rows


def make_db(pairs):
    """pairs: {symbol: (token, rows)} with rows from base_series."""
    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE pairs (symbol TEXT, token TEXT, first_candle TEXT)")
    con.execute("CREATE TABLE daily (symbol TEXT, date TEXT, open REAL, high REAL, low REAL, close REAL, volume_usdt REAL)")
    for sym, (tok, rows) in pairs.items():
        con.execute("INSERT INTO pairs VALUES (?,?,?)", (sym, tok, day(0)))
        con.executemany("INSERT INTO daily VALUES (?,?,?,?,?,?,?)", [(sym, day(k), o, h, l, c, v) for k, o, h, l, c, v in rows])
    return con


def kinds(events, kind):
    return [e for e in events if e["kind"] == kind]


class HelpersTest(unittest.TestCase):
    def test_iso_round_trips_day_num(self):
        for d in ("2000-01-01", "2024-02-29", "2026-12-05"):
            self.assertEqual(S.iso(S.day_num(d)), d)

    def test_pivots_need_strict_left_and_skip_none(self):
        x = [1, 2, 3, 5, 3, 2, 1, 2, 3]
        self.assertEqual(S._pivots(x, 2, 2, True), [3])
        self.assertEqual(S._pivots(x, 2, 2, False), [6])
        self.assertEqual(S._pivots([1, 2, 3, 3, 2, 1], 2, 2, True), [2])     # equal right neighbour still a pivot, equal left is not
        self.assertEqual(S._pivots([None, 1, 5, 1, 0], 2, 1, True), [])      # a None in the window means no pivot
        self.assertEqual(S._pivots([1, 2, None, 2, 1], 1, 1, True), [])

    def test_summ(self):
        self.assertEqual(S._summ([None, None]), {"n": 0})
        s = S._summ([0.1, -0.2, 3.0, None])
        self.assertEqual(s["n"], 3)
        self.assertEqual(s["median_pct"], 10.0)
        self.assertEqual(s["avg_capped_pct"], round(100 * (0.1 - 0.2 + 1.0) / 3, 2))   # +300% capped at +100%
        self.assertEqual(s["win_pct"], 66.7)


class ScanTest(unittest.TestCase):
    def test_accumulation_breakout_found_on_the_day_and_measured_from_next_open(self):
        rows = base_series(BREAK + 70)
        kept, P = S.scan(make_db({"AAAUSDT": ("AAA", rows)}))
        ab = kinds(kept, "accum_breakout")
        self.assertEqual(len(ab), 1)
        e = ab[0]
        self.assertEqual(S.iso(e["dn"]), day(BREAK))
        self.assertEqual(e["liq_rank"], 1)
        ent = rows[BREAK + 1][1]
        for H in S.HORIZONS:
            self.assertAlmostEqual(e["fwd"][H], rows[BREAK + H][4] / ent - 1)

    def test_no_look_ahead_event_identical_when_later_days_are_removed(self):
        full = kinds(S.scan(make_db({"AAAUSDT": ("AAA", base_series(BREAK + 70))}))[0], "accum_breakout")
        cut = kinds(S.scan(make_db({"AAAUSDT": ("AAA", base_series(BREAK + 1))}))[0], "accum_breakout")
        self.assertEqual([(e["dn"], e["level"]) for e in cut], [(e["dn"], e["level"]) for e in full])
        self.assertEqual(cut[0]["fwd"], {})                          # nothing to measure yet: no next open

    def test_horizon_past_the_data_is_none(self):
        e = kinds(S.scan(make_db({"AAAUSDT": ("AAA", base_series(BREAK + 20))}))[0], "accum_breakout")[0]
        self.assertIsNotNone(e["fwd"][14])
        self.assertIsNone(e["fwd"][30])
        self.assertIsNone(e["fwd"][60])

    def test_illiquid_pair_and_stablecoin_are_ignored(self):
        con = make_db({"LOWUSDT": ("LOW", base_series(BREAK + 40, vol=1e6)),        # 20-day average below $2M
                       "USDCUSDT": ("USDC", base_series(BREAK + 40))})
        kept, P = S.scan(con)
        self.assertEqual(kept, [])
        self.assertNotIn("USDCUSDT", P)

    def test_short_history_is_ignored(self):
        rows = [r for r in base_series(BREAK + 40) if r[0] >= BREAK - 150]           # under 200 days before the breakout
        self.assertEqual(kinds(S.scan(make_db({"AAAUSDT": ("AAA", rows)}))[0], "accum_breakout"), [])

    def test_second_breakout_within_dedup_window_is_dropped(self):
        rows = base_series(BREAK + 40)
        k2 = BREAK + 5                                               # back inside the range, then a second break 5 days later
        rows = [r if r[0] < BREAK + 1 or r[0] >= k2 else (r[0], 10, 10.2, 9.8, 10, 5e6) for r in rows]
        rows[k2] = (k2, 12, 12.24, 11.76, 12, 2e7)
        ab = kinds(S.scan(make_db({"AAAUSDT": ("AAA", rows)}))[0], "accum_breakout")
        self.assertEqual([S.iso(e["dn"]) for e in ab], [day(BREAK)])

    def test_liquidity_rank_orders_by_volume(self):
        con = make_db({"AAAUSDT": ("AAA", base_series(BREAK + 40, vol=3e6)),
                       "BBBUSDT": ("BBB", base_series(BREAK + 40, vol=9e6))})
        ab = {e["symbol"]: e["liq_rank"] for e in kinds(S.scan(con)[0], "accum_breakout")}
        self.assertEqual(ab, {"BBBUSDT": 1, "AAAUSDT": 2})


class RunTest(unittest.TestCase):
    def _row(self, rows):
        con = make_db({"AAAUSDT": ("AAA", rows)})
        out = S.run(con)
        r = [x for x in out["rows"] if x["kind"] == "accum_breakout"]
        self.assertEqual(len(r), 1)
        return r[0], out

    def test_pending_on_the_breakout_day(self):
        r, out = self._row(base_series(BREAK + 1))
        self.assertEqual((r["out_status"], r["out_pct"], r["out_days"]), ("pending", None, 0))
        self.assertEqual(r["date"], day(BREAK))
        self.assertLess(r["stop"], r["close"])
        self.assertAlmostEqual(r["stop_pct"], abs(r["stop"] / r["close"] - 1) * 100, places=4)
        self.assertEqual(set(out["kinds"]), set(S.KINDS))
        self.assertEqual(out["rules"]["horizons"], list(S.HORIZONS))

    def test_open_then_stopped_at_the_stop_price(self):
        rows = base_series(BREAK + 10)
        r, _ = self._row(rows)
        self.assertEqual(r["out_status"], "open")
        self.assertEqual(r["out_days"], 9)
        self.assertAlmostEqual(r["out_pct"], round(100 * (rows[-1][4] / rows[BREAK + 1][1] - 1), 2))
        stop = r["stop"]
        k = BREAK + 4                                                # a day that trades through the stop without gapping
        rows[k] = (k, 12.0, 12.1, stop * 0.99, 11.5, 5e6)
        r2, _ = self._row(rows)
        self.assertEqual((r2["out_status"], r2["out_days"]), ("stopped", 4))       # entry day counts as day 1
        self.assertAlmostEqual(r2["out_pct"], round(100 * (stop / rows[BREAK + 1][1] - 1), 2), places=1)

    def test_gap_below_the_stop_exits_at_the_open(self):
        rows = base_series(BREAK + 10)
        stop = self._row(rows)[0]["stop"]
        k = BREAK + 3
        rows[k] = (k, stop * 0.9, stop * 0.95, stop * 0.85, stop * 0.9, 5e6)
        r, _ = self._row(rows)
        self.assertEqual(r["out_status"], "stopped")
        self.assertAlmostEqual(r["out_pct"], round(100 * (stop * 0.9 / rows[BREAK + 1][1] - 1), 2), places=1)

    def test_oldest_shown_setup_is_day_29_and_older_rows_hidden(self):
        # A setup stays on the list for SHOW_DAYS (30) days counting its own day, so it has at most 29 later bars
        # when it drops off: "closed" (30 bars) is never reached in the list today. Pinned so a change is deliberate.
        r, _ = self._row(base_series(BREAK + S.SHOW_DAYS))
        self.assertEqual((r["out_status"], r["out_days"]), ("open", S.SHOW_DAYS - 1))
        out = S.run(make_db({"AAAUSDT": ("AAA", base_series(BREAK + S.SHOW_DAYS + 1))}))
        self.assertEqual([x for x in out["rows"] if x["kind"] == "accum_breakout"], [])   # older than the 30-day window


class RegimeTest(unittest.TestCase):
    def _P(self, n, btc_up, alt_up):
        def ser(up):
            c = [100 * (1.002 ** k if up else 0.998 ** k) for k in range(n)]
            return ([S.day_num(day(k)) for k in range(n)], c, c, c, c, [1e7] * n, [(0, n)])
        P = {"BTCUSDT": ser(btc_up)}
        for j in range(25):
            P[f"A{j}USDT"] = ser(alt_up)
        return P

    def test_up_down_mixed(self):
        last = S.day_num(day(259))
        self.assertEqual(S.regimes(self._P(260, True, True))[last], "up")
        self.assertEqual(S.regimes(self._P(260, False, False))[last], "down")
        self.assertEqual(S.regimes(self._P(260, True, False))[last], "mixed")

    def test_no_regime_before_200_days_or_without_btc(self):
        reg = S.regimes(self._P(260, True, True))
        self.assertNotIn(S.day_num(day(198)), reg)
        P = self._P(260, True, True)
        del P["BTCUSDT"]
        self.assertEqual(S.regimes(P), {})


if __name__ == "__main__":
    unittest.main()
