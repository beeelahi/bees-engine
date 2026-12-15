"""Bee's own patterns: break on a close, target / stop / both in one candle, a shoulder that grows before the break, void
past the head, weekend candles, frozen outcomes, what is counted, and the real pattern list is well formed."""
import json
import os
import tempfile
import unittest

from tests import _paths  # noqa: F401
import my_hns as M

H = 3_600_000
T0 = M.ms("2026-12-08T00:00")      # a Tuesday


def at(k):
    return M.datetime.fromtimestamp((T0 + k * H) / 1000, M.timezone.utc).strftime("%Y-%m-%dT%H:%M")


def entry(**kw):
    e = {"id": "x", "inst": "BTC", "tf": "1h", "kind": "top", "ls": [at(0), 110], "head": [at(5), 120], "rs": [at(10), 110],
         "neck": [[at(2), 100], [at(8), 100]], "target": 80, "start": at(11), "logged": at(12), "recorded": "before_break"}
    e.update(kw)
    return e


def rows(cs, k0=11):
    """[(high, low, close)] from hour k0 on."""
    return [(T0 + (k0 + k) * H, c, h, lo, c) for k, (h, lo, c) in enumerate(cs)]


class FollowTest(unittest.TestCase):
    def test_a_wick_is_not_a_break_then_target(self):
        s = M.follow(entry(), rows([(105, 98, 102), (103, 97, 98), (99, 85, 86), (87, 79, 82)]))
        self.assertEqual((s["status"], s["break_ms"], s["entry"]), ("target", T0 + 12 * H, 98))
        self.assertAlmostEqual(s["r"], (98 - 80) / (110 * 1.001 - 98))
        self.assertEqual(s["progress"], 1.0)

    def test_stop_and_both_in_one_candle_fail(self):
        for last in ((111, 97, 105), (111, 79, 90)):
            s = M.follow(entry(), rows([(103, 97, 98), last]))
            self.assertEqual((s["status"], s["r"]), ("failed", -1.0))

    def test_retest_above_the_neckline_survives(self):
        s = M.follow(entry(), rows([(103, 97, 98), (109, 97, 106), (100, 90, 91)]))
        self.assertEqual((s["status"], s["progress"]), ("broken", 0.5))

    def test_shoulder_grows_until_the_break_and_the_head_voids(self):
        s = M.follow(entry(), rows([(115, 104, 110), (106, 97, 98)]))
        self.assertEqual((s["status"], s["rs"]), ("broken", 115))
        self.assertAlmostEqual(s["stop"], 115 * 1.001)
        self.assertEqual(M.follow(entry(), rows([(121, 104, 110), (106, 97, 98)]))["status"], "void")

    def test_expires_without_a_break(self):
        self.assertEqual(M.follow(entry(), rows([(105, 101, 103)] * 120))["status"], "expired")

    def test_inverse(self):
        e = entry(kind="inverse", ls=[at(0), 90], head=[at(5), 80], rs=[at(10), 90], target=120)
        s = M.follow(e, rows([(103, 99, 102), (121, 101, 119)]))
        self.assertEqual(s["status"], "target")
        self.assertAlmostEqual(s["r"], (120 - 102) / (102 - 90 * 0.999))
        self.assertEqual(M.follow(e, rows([(103, 99, 102), (104, 89, 95)]))["status"], "failed")


class WeekendTest(unittest.TestCase):
    def test_closed_hours(self):
        for t, want in (("2026-12-11T21:00", True), ("2026-12-11T22:00", False), ("2026-12-13T22:00", False), ("2026-12-13T23:00", True)):
            self.assertEqual(M.is_open("NAS100", M.ms(t)), want, t)
        self.assertTrue(M.is_open("BTC", M.ms("2026-12-12T12:00")))
        self.assertEqual(M.trading_ms("XAG", M.ms("2026-12-13T23:00")) - M.trading_ms("XAG", M.ms("2026-12-11T21:00")), H)

    def test_weekend_candles_are_ignored_and_the_neckline_waits(self):
        k = (M.ms("2026-12-12T10:00") - T0) // H
        e = entry(inst="NAS100", start=at(k - 2), neck=[[at(2), 100], [at(8), 101]])
        self.assertEqual(M.follow(e, rows([(130, 70, 75)], k))["status"], "forming")
        self.assertAlmostEqual(M.neck(e, M.ms("2026-12-11T22:00")), M.neck(e, M.ms("2026-12-13T23:00")))


class UpdateTest(unittest.TestCase):
    def setUp(self):
        d = tempfile.mkdtemp()
        self.old = M.STATE, M.OUT
        M.STATE, M.OUT = os.path.join(d, "s.json"), os.path.join(d, "o.json")

    def tearDown(self):
        M.STATE, M.OUT = self.old

    def go(self, es, r):
        r = [(T0 - (40 - k) * H, 105, 106, 104, 105) for k in range(51)] + r
        ch = M.update({("BTC", "1h"): r}, lambda *a: [], "2026-12-09T00:00:00Z", log=lambda *a: None, cfg={"patterns": es})
        with open(M.OUT) as f:
            return ch, json.load(f)

    def test_alert_once_counted_only_and_outcome_frozen(self):
        es = [entry(), entry(id="late", recorded="after_outcome")]
        a = [(105, 101, 103)]
        self.assertEqual(self.go(es, rows(a))[0], [])                      # first sighting is silent
        ch, o = self.go(es, rows(a + [(103, 97, 98)]))
        self.assertEqual([(c["id"], c["status"]) for c in ch], [("x", "broken")])
        self.assertIn("broken", M.alert_text(ch[0], str))
        ch, o = self.go(es, rows(a + [(103, 97, 98), (99, 79, 81)]))
        self.assertEqual([c["status"] for c in ch], ["target"])
        self.assertEqual((o["summary"]["counted"]["target"], o["summary"]["counted"]["patterns"]), (1, 1))
        self.assertEqual(o["summary"]["shown_after"]["target"], 1)
        ch, o = self.go(es, rows(a + [(130, 97, 98)]))                     # settled: later candles change nothing
        self.assertEqual((ch, o["summary"]["counted"]["target"]), ([], 1))

    def test_one_bad_entry_does_not_stop_the_others(self):
        _, o = self.go([entry(id="bad", tf="9h"), entry()], rows([(105, 101, 103)]))
        self.assertEqual([i["id"] for i in o["items"]], ["x"])
        self.assertEqual(len(o["problems"]), 1)


class ListTest(unittest.TestCase):
    def test_the_real_list(self):
        with open(M.CFG) as f:
            es = json.load(f)["patterns"]
        self.assertEqual(len({e["id"] for e in es}), len(es))
        for e in es:
            sg = 1 if e["kind"] == "top" else -1
            self.assertIn(e["recorded"], M.COUNTED + ("after_outcome",))
            self.assertIn(e["tf"], M.STEP)
            nk = M.neck(e, M.ms(e["start"]))
            self.assertTrue(sg * (e["head"][1] - e["rs"][1]) > 0 and sg * (e["rs"][1] - nk) > 0 and sg * (nk - e["target"]) > 0, e["id"])
            self.assertLess(M.ms(e["neck"][0][0]), M.ms(e["neck"][1][0]))
            self.assertLessEqual(M.ms(e["rs"][0]), M.ms(e["start"]))


if __name__ == "__main__":
    unittest.main()
