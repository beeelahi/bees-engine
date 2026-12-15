"""Volatile-stocks watcher: the list is chosen by rule (index member, history, volume, then volatility), never from a
doubtful source, and the run never touches the six main markets' files or sends Telegram."""
import json
import os
import tempfile
import unittest

from tests import _paths  # noqa: F401
import stf_stocks as K

S, DAY = K.S, K.DAY
NOW = 1_797_000_000
TODAY = NOW * 1000


def days(n, vol, rng):
    """n full days closing at 100 with a daily range of rng %."""
    return [(TODAY - (n - k) * DAY - 1, 100, 100 + rng / 2, 100 - rng / 2, 100, vol / 100) for k in range(n)]


def reply(names):
    return 200, json.dumps({"data": [{"s": "X:" + n, "d": [n, n + " Inc"]} for n in names]})


class ChooseTest(unittest.TestCase):
    def test_rules_in_order(self):
        perp = {f"S{i}": f"S{i}USDT" for i in range(60)}
        perp.update(FUND="FUNDUSDT", NEW="NEWUSDT", BRKB="BRKBUSDT")
        member = {K.norm(x): (x, ["S&P 500"]) for x in perp if x != "FUND"}
        # volatility rises with the number; S40..S59 are the most volatile but trade under $10M a day
        data = {f"S{i}USDT": days(30, 5e7 if i < 40 else 9e6, 1 + i * 0.1) for i in range(60)}
        data.update(NEWUSDT=days(29, 9e9, 50), BRKBUSDT=days(30, 1, 1), FUNDUSDT=days(30, 9e9, 60))
        L = K.choose(perp, member, data.get, TODAY, log=lambda *a: None)
        self.assertEqual([p["code"] for p in L["picks"]], [f"S{i}" for i in range(39, 19, -1)])
        self.assertEqual(L["counts"], {"perps": 63, "in_index": 62, "too_new": 1, "liquid": 40})
        self.assertAlmostEqual(L["picks"][0]["range_pct"], 4.9)

    def test_one_bad_candle_does_not_make_a_stock_volatile(self):
        d = days(30, 1e8, 2)
        d[10] = (d[10][0], 100, 100, 1, 100, d[10][5])
        self.assertAlmostEqual(K.measure(d, TODAY)[1], 2)

    def test_new_rules_replace_the_list_at_once(self):
        seen, keep = [], (K.load, S._get)
        self.addCleanup(lambda: (setattr(K, "load", keep[0]), setattr(S, "_get", keep[1])))
        K.load, S._get = (lambda p: {"picks": [], "at": NOW, "rules": K.RULES - 1}), (lambda *a, **k: seen.append(1) or {"symbols": []})
        save = S.save_json
        S.save_json = lambda *a: None
        self.addCleanup(setattr, S, "save_json", save)
        members = K.members
        K.members = dict                                          # no network in tests
        self.addCleanup(setattr, K, "members", members)
        K.current(lambda *a: None, now=NOW)
        self.assertEqual(seen, [1])

    def test_todays_unfinished_candle_is_ignored(self):
        d = days(30, 1e8, 2)
        self.assertEqual(K.measure(d + [(TODAY - 1000, 100, 200, 50, 100, 9e9)], TODAY), K.measure(d, TODAY))

    def test_history_starts_after_a_split(self):
        a, b = [(k, 780, 790, 770, 787, 1) for k in range(5)], [(k, 80, 82, 78, 81, 1) for k in range(6, 10)]
        self.assertEqual(K.after_split(a + [(5, 787, 788, 78, 81, 1)] + b), b)      # inside a candle
        self.assertEqual(K.after_split(a + b), b)                                   # between two candles
        wild = a + [(5, 787, 1100, 700, 900, 1)]                                    # a wild day is not a split
        self.assertEqual(K.after_split(wild), wild)

    def test_only_live_stock_futures(self):
        s = dict(baseAsset="A", symbol="AUSDT", contractType="TRADIFI_PERPETUAL", underlyingType="EQUITY", status="TRADING", quoteAsset="USDT")
        info = {"symbols": [s, dict(s, baseAsset="XAU", underlyingType="COMMODITY"), dict(s, baseAsset="B", status="SETTLING"),
                            dict(s, baseAsset="C", contractType="PERPETUAL")]}
        self.assertEqual(K.perps(info), {"A": "AUSDT"})


class MembersTest(unittest.TestCase):
    def test_merges_and_refuses_a_short_list(self):
        n = {"SYML:NASDAQ;NDX": 100, "SYML:SP;SPX": 503, "SYML:DJ;DJI": 30}
        f = lambda q: reply([f"T{i}" for i in range(n[q["symbols"]["symbolset"][0]])] )  # noqa: E731
        m = K.members(f)
        self.assertEqual((len(m), m["T5"][1]), (503, ["Nasdaq-100", "S&P 500", "Dow Jones"]))
        n["SYML:DJ;DJI"] = 3
        self.assertRaises(RuntimeError, K.members, f)
        self.assertRaises(RuntimeError, K.members, lambda q: (403, ""))


class RunTest(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        names = ("INSTR", "SOURCES", "BT_BARS", "CHART_ALL", "DRAWN", "send_alerts", "klines", "source_for", "OUT", "EXAMPLES", "STATE", "BTSTATS", "ROOT")
        keep, lst = {k: getattr(S, k) for k in names}, K.LIST
        self.addCleanup(lambda: ([setattr(S, k, v) for k, v in keep.items()], setattr(K, "LIST", lst)))
        S.ROOT, K.LIST = self.d, os.path.join(self.d, "data", "list.json")
        self.pick = {"code": "AAA", "symbol": "AAAUSDT", "name": "Aaa Inc", "indexes": ["Dow Jones"], "vol_usd": 1, "range_pct": 2.0}

    def test_own_files_only_and_no_alerts(self):
        S.save_json(K.LIST, {"picks": [self.pick], "kept": [], "counts": {}, "rules": K.RULES, "at": K.time.time()})
        rows = [(k * 900_000, 100, 101, 99, 100, 1.0) for k in range(400)]
        raw = K._klines
        self.addCleanup(setattr, K, "_klines", raw)
        K._klines, S.source_for = (lambda *a, **k: rows), (lambda code, log=print: ("fapi", code + "USDT"))
        out = K.main([], log=lambda *a: None)
        self.assertEqual([x["code"] for x in out["instruments"]], ["AAA"])
        self.assertEqual(out["instruments"][0]["range_pct"], 2.0)
        self.assertEqual(out["series"]["AAA"]["1h"]["bars"], [])                 # no active pattern: no candles published
        self.assertEqual(sorted(os.listdir(os.path.join(self.d, "web_export"))), ["stf_stocks.json"])
        self.assertEqual(S.send_alerts([{"x": 1}]), 0)

    def test_a_failed_refresh_keeps_the_old_list(self):
        S.save_json(K.LIST, {"picks": [self.pick], "kept": [], "counts": {}, "rules": K.RULES, "at": NOW - K.REFRESH_S - 1})
        keep = S._get
        self.addCleanup(setattr, S, "_get", keep)

        def boom(*a, **k):
            raise OSError("down")
        S._get = boom
        L = K.current(lambda *a: None, now=NOW)
        self.assertEqual((L["picks"], L["error"]), ([self.pick], "OSError"))


if __name__ == "__main__":
    unittest.main()
