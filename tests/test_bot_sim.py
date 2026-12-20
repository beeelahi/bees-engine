"""Bot simulator (bin/bot_sim.py), the day-by-day engine behind the bot backtests and the paper accounts: when an
order fills, what it costs, how a stop exits, the 1% risk sizing, position limits, and the scorecard maths.
Hand-made candles and a stub strategy, so every expected number can be worked out by hand.
Tests only: nothing in the trading logic changes."""
import unittest

from tests import _paths  # noqa: F401
import bot_sim as S

D0 = 20_000           # first day number
N = 12                # days of candles
ADV = 50e6            # 20-day average volume: the 0.05% slippage tier, never the size cap here


def series(closes, opens=None, highs=None, lows=None, gap_days=()):
    """A feature dict shaped like bot_core.build_features output, only the fields the simulator reads."""
    days = [D0 + k for k in range(len(closes)) if (D0 + k) not in gap_days]
    pick = [k for k in range(len(closes)) if (D0 + k) not in gap_days]
    c = [closes[k] for k in pick]
    o = [(opens or closes)[k] for k in pick]
    h = [(highs[k] if highs else max(o[j], c[j]) + 1) for j, k in enumerate(pick)]
    lo = [(lows[k] if lows else min(o[j], c[j]) - 1) for j, k in enumerate(pick)]
    n = len(days)
    return {"dn": days, "idx": {d: i for i, d in enumerate(days)}, "o": o, "h": h, "l": lo, "c": c,
            "vavg20i": [ADV] * n, "seg_bar": [500] * n, "atr20": [2.0] * n, "ret90": [0.0] * n}


class Stub(S.Strategy):
    """Signals `side` on the listed (symbol, day) pairs; fixed stop distance; exits when told to."""
    name = "stub"
    defaults = dict(dist=10.0, signals=(), side="long", exit_on=())

    def signal(self, F, i, regime):
        if (F.get("sym"), F["dn"][i]) in self.p["signals"]:
            return (self.p["side"], 1.0)
        return None

    def init_stop(self, F, i, side, px):
        return px - self.p["dist"] if side == "long" else px + self.p["dist"]

    def manage(self, pos, F, i):
        return pos["stop"], F["dn"][i] in self.p["exit_on"]


def market(**pairs):
    data = {"BTCUSDT": series([100.0] * N)}
    for sym, F in pairs.items():
        F["sym"] = sym
        data[sym] = F
    regime = {D0 + k: 1 for k in range(N)}
    return data, regime


def run(data, regime, strat, cfg=None, end=None):
    return S.simulate(data, regime, strat, D0, end or D0 + N - 1, cfg)


class SlippageTest(unittest.TestCase):
    def test_tiers_and_their_edges(self):
        self.assertEqual(S.slippage(20e6), 0.0005)
        self.assertEqual(S.slippage(19_999_999), 0.0015)
        self.assertEqual(S.slippage(5e6), 0.0015)
        self.assertEqual(S.slippage(1e6), 0.003)
        self.assertEqual(S.slippage(999_999), 0.006)
        self.assertEqual(S.slippage(0), 0.006)


class FillAndStopTest(unittest.TestCase):
    def long_case(self, lows=None, opens=None):
        closes = [100.0] * N
        opens = opens or ([100.0] * 4 + [101.0] + [100.0] * (N - 5))   # the day after the signal opens at 101
        data, regime = market(ABCUSDT=series(closes, opens=opens, lows=lows))
        strat = Stub(signals={("ABCUSDT", D0 + 3)})
        return run(data, regime, strat)

    def test_enters_next_open_never_the_signal_close(self):
        st = self.long_case()
        self.assertEqual(len(st["positions"]), 1)
        p = st["positions"][0]
        self.assertEqual(p["entry_day"], D0 + 4)
        self.assertAlmostEqual(p["entry"], 101.0 * 1.0005)          # day 4 open plus slippage, not day 3's close of 100
        self.assertAlmostEqual(p["stop0"], p["entry"] - 10.0)
        self.assertAlmostEqual(p["qty"], 100.0 / 10.0)              # 1% of 10,000 over a 10-point stop

    def test_stop_hit_inside_the_day_loses_about_one_percent(self):
        lows = [99.0] * N
        lows[6] = 85.0                                              # day 6 trades through the stop at ~91.05
        st = self.long_case(lows=lows)
        self.assertEqual(st["positions"], [])
        (t,) = st["trades"]
        self.assertEqual(t["reason"], "stop")
        self.assertAlmostEqual(t["exit"], t["stop0"] * (1 - 0.0005 - 0.001))
        loss = 10_000 - st["equity"]
        fees = 0.001 * t["qty"] * (t["entry"] + t["exit"])
        self.assertAlmostEqual(loss, t["qty"] * (t["entry"] - t["exit"]) + fees, places=9)
        self.assertGreater(loss, 100.0)                             # the 1% risk, plus stop slippage and both fees
        self.assertLess(loss, 104.0)                                # ~103.29 here: costs add ~3%, not more
        self.assertAlmostEqual(t["r"], t["pnl"] / t["risk_amt"])

    def test_gap_through_stop_fills_at_the_open(self):
        opens = [100.0] * 4 + [101.0, 100.0, 80.0] + [100.0] * (N - 7)
        lows = [min(o, 100.0) - 1 for o in opens]
        st = self.long_case(lows=lows, opens=opens)
        (t,) = st["trades"]
        self.assertEqual(t["reason"], "stop_gap")
        self.assertEqual(t["exit_day"], D0 + 6)
        self.assertAlmostEqual(t["exit"], 80.0 * (1 - 0.0005 - 0.001))  # worse than the stop: the gap is real

    def test_no_trade_when_btc_regime_is_unknown(self):
        data, regime = market(ABCUSDT=series([100.0] * N))
        regime = {d: 0 for d in regime}
        st = run(data, regime, Stub(signals={("ABCUSDT", D0 + 3)}))
        self.assertEqual(st["trades"] + st["positions"], [])


class AccountingTest(unittest.TestCase):
    def test_equity_equals_start_plus_every_trade_pnl(self):
        """Fees, slippage and short carry are each counted once: in cash and in the trade's own pnl."""
        closes = [100.0] * 3 + [100.0, 98.0, 96.0, 95.0, 94.0, 94.0] + [94.0] * (N - 9)
        data, regime = market(ABCUSDT=series(closes))
        strat = Stub(signals={("ABCUSDT", D0 + 3)}, side="short", exit_on={D0 + 7})
        st = run(data, regime, strat)
        (t,) = st["trades"]
        self.assertEqual((t["side"], t["reason"], t["exit_day"]), ("short", "exit_rule", D0 + 8))
        self.assertGreater(t["pnl"], 0)
        self.assertAlmostEqual(st["equity"], 10_000 + t["pnl"], places=9)
        self.assertAlmostEqual(st["curve"][-1][1], st["equity"], places=9)
        gross = t["qty"] * (t["entry"] - t["exit"])
        self.assertGreater(gross - t["pnl"], 0)                     # costs (fees + 4 days of carry) are not free

    def test_open_position_is_marked_to_the_close(self):
        closes = [100.0] * 5 + [110.0] * (N - 5)
        data, regime = market(ABCUSDT=series(closes))
        st = run(data, regime, Stub(signals={("ABCUSDT", D0 + 3)}))
        (p,) = st["positions"]
        expect = st["equity"] + p["qty"] * (110.0 - p["entry"])
        self.assertAlmostEqual(st["curve"][-1][1], expect, places=9)


class LimitsTest(unittest.TestCase):
    def test_max_positions_is_respected(self):
        pairs = {f"P{k}USDT": series([100.0] * N) for k in range(4)}
        data, regime = market(**pairs)
        strat = Stub(signals={(s, D0 + 3) for s in pairs})
        st = run(data, regime, strat, cfg={"max_pos": 2})
        self.assertEqual(len(st["positions"]), 2)

    def test_size_is_capped_at_the_per_position_share_of_equity(self):
        data, regime = market(ABCUSDT=series([100.0] * N, lows=[99.5] * N))     # never reaches the 1-point stop
        st = run(data, regime, Stub(signals={("ABCUSDT", D0 + 3)}, dist=1.0))   # 1% risk would buy 10,000 USDT
        (p,) = st["positions"]
        self.assertAlmostEqual(p["qty"] * p["entry"], 10_000 * 0.20)

    def test_a_data_gap_of_a_week_closes_the_position(self):
        gap = set(range(D0 + 5, D0 + N))
        data, regime = market(ABCUSDT=series([100.0] * N, gap_days=gap))
        st = run(data, regime, Stub(signals={("ABCUSDT", D0 + 3)}))
        (t,) = st["trades"]
        self.assertEqual(t["reason"], "data_gap")
        self.assertEqual(t["exit_day"], D0 + 11)                    # 7 days after the last candle (day 4)


class MetricsTest(unittest.TestCase):
    def trade(self, pnl, exit_day, risk=10.0, **kw):
        t = dict(sym="X", side="long", entry_day=exit_day - 1, exit_day=exit_day, entry=1, exit=1, qty=1,
                 stop0=0, risk_amt=risk, pnl=pnl, r=pnl / risk if risk else 0.0, reason="x", bars=2,
                 cid=("X", exit_day - 1, 0), partial=False)
        t.update(kw)
        return t

    def test_campaigns_merge_a_partial_take_profit_into_its_trade(self):
        part = self.trade(15.0, 5, risk=0.0, partial=True, reason="take_profit")
        rest = self.trade(5.0, 7, risk=10.0, reason="stop")
        rest["entry_day"] = part["entry_day"]
        rest["cid"] = part["cid"]
        (c,) = S.campaigns([part, rest])
        self.assertEqual(c["pnl"], 20.0)
        self.assertEqual((c["exit_day"], c["reason"], c["partial"]), (7, "stop", False))
        self.assertAlmostEqual(c["r"], 2.0)

    def test_drawdown_profit_factor_streak(self):
        st = {"curve": [(0, 100.0), (1, 120.0), (2, 90.0), (3, 110.0)],
              "trades": [self.trade(50, 1), self.trade(-10, 2), self.trade(-20, 3), self.trade(30, 4)]}
        for k, t in enumerate(st["trades"]):
            t["cid"] = ("X", k, 0)
            t["entry_day"] = 0
        m = S.metrics(st, 0, 3)
        self.assertAlmostEqual(m["maxdd"], 90 / 120 - 1)
        self.assertAlmostEqual(m["total"], 0.10)
        self.assertAlmostEqual(m["pf"], 80 / 30)
        self.assertEqual(m["worst_streak"], 2)
        self.assertEqual(m["win"], 0.5)
        self.assertEqual(m["trades"], 4)

    def test_no_losers_means_infinite_profit_factor_not_a_crash(self):
        st = {"curve": [(0, 100.0), (1, 101.0)], "trades": [self.trade(5, 1)]}
        st["trades"][0]["entry_day"] = 0
        self.assertEqual(S.metrics(st, 0, 1)["pf"], float("inf"))


if __name__ == "__main__":
    unittest.main()
