"""Telegram alerts: nothing marked as sent unless it was in the message, problems first, credentials file rules. No network."""
import json
import os
import sqlite3
import tempfile
import unittest
import unittest.mock

from tests import _paths  # noqa: F401
import alerts as A

TODAY = "2026-12-15"


class RunTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir, self.msgs, self.reply, self.evs = tmp.name, [], {"ok": True}, []

        def curl(url, payload=None):
            with open(payload) as f:
                self.msgs.append(json.load(f)["text"])
            return self.reply
        for name, val in (("ROOT", tmp.name), ("EXPORT", os.path.join(tmp.name, "none.json")), ("MOVES", os.path.join(tmp.name, "none.json")),
                          ("read_cred", lambda: ("token", "chat")), ("_curl", curl), ("events", lambda con, today: self.evs)):
            p = unittest.mock.patch.object(A, name, val)
            p.start()
            self.addCleanup(p.stop)
        self.con = sqlite3.connect(":memory:")
        self.addCleanup(self.con.close)

    def recorded(self):
        return {t for (t,) in self.con.execute("SELECT text FROM alerts_sent")}

    def test_long_alerts_are_never_cut_off_and_lost(self):
        self.evs = [(f"k{i}", f"event {i:02d} " + "x" * 400) for i in range(12)]
        self.assertLess(A.run(self.con), 12)
        self.assertEqual(self.recorded(), {t for _, t in self.evs if t in self.msgs[0]})   # recorded = really in the message
        self.assertTrue(self.msgs[0].endswith(A.SITE))
        self.assertIn(f"and {12 - len(self.recorded())} more on the site", self.msgs[0])
        while A.run(self.con):
            pass
        for _, t in self.evs:
            self.assertEqual(sum(t in m for m in self.msgs), 1)                           # each event once, whole
        self.assertTrue(all(len(m) <= A.MAX_TEXT for m in self.msgs))

    def test_one_oversized_alert_does_not_block_the_queue(self):
        self.evs = [("big", "y" * 9000), ("next", "next event")]
        self.assertEqual(A.run(self.con), 1)
        self.assertLessEqual(len(self.msgs[0]), A.MAX_TEXT)
        self.assertTrue(self.msgs[0].endswith(A.SITE))
        self.assertEqual(A.run(self.con), 1)
        self.assertIn("next event", self.msgs[1])

    def test_engine_problems_come_first_and_once_a_day(self):
        self.evs = [(f"k{i}", f"event {i}") for i in range(30)]
        self.assertEqual(A.run(self.con, problems=["sync incomplete"]), A.MAX_PER_RUN)
        self.assertIn("Dashboard problem: sync incomplete", self.msgs[0].splitlines()[1])
        A.run(self.con, problems=["sync incomplete"])
        self.assertNotIn("sync incomplete", self.msgs[1])

    def test_refused_message_is_tried_again(self):
        path = os.path.join(self.dir, "a.db")
        self.evs, self.reply = [("k", "event")], {"ok": False, "description": "nope"}
        con = sqlite3.connect(path)
        with self.assertRaises(RuntimeError):
            A.run(con)
        con.close()                                                                      # as the engine does: no commit
        self.reply = {"ok": True}
        con = sqlite3.connect(path)
        self.addCleanup(con.close)
        self.assertEqual(A.run(con), 1)

    def test_silent_when_nothing_new_or_not_the_publisher(self):
        self.assertEqual(A.run(self.con), 0)
        self.evs = [("k", "event")]
        open(os.path.join(self.dir, ".no_publish"), "w").close()
        self.assertEqual(A.run(self.con), 0)
        self.assertEqual(self.msgs, [])


class EventsTest(unittest.TestCase):
    def events(self, body):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "highlights.json")
            with open(path, "w") as f:
                json.dump(body, f)
            with unittest.mock.patch.object(A, "EXPORT", path):
                return A.events(None, TODAY)

    def test_bot_rows_old_ones_skipped(self):
        cols = ["kind", "period_start", "symbol", "detail"]
        buy = json.dumps({"bot": "b1", "bot_name": "Bee", "entry": 100.5, "stop": 90, "size_pct": 10})
        out = self.events({"columns": cols, "rows": [["bot_buy", "2026-12-14", "SOLUSDT", buy], ["bot_buy", "2026-12-12", "ETHUSDT", buy],
                                                     ["btc_regime", "2026-12-14", "BTCUSDT", '{"on": false}'], ["new_high", "2026-12-14", "XRPUSDT", "{}"]]})
        self.assertEqual([k for k, _ in out], ["bot_buy:b1:SOLUSDT:2026-12-14", "btc_regime::BTCUSDT:2026-12-14"])
        self.assertIn("bought SOL at 100.50, stop 90", out[0][1])
        self.assertIn("Market filter OFF", out[1][1])

    def test_weekly_top_is_marked_major(self):
        row = {"kind": "top_w_div", "symbol": "ETHUSDT", "date": "2026-12-14", "tf": "1w", "close": 1435.0, "stop": 1600.0, "liq_rank": 2}
        (key, text), = self.events({"setups": {"rows": [row]}})
        self.assertEqual(key, "setup:top_w_div:ETHUSDT:2026-12-14")
        self.assertTrue(text.startswith("MAJOR: "))
        self.assertIn("invalid beyond 1,600.00", text)


class CredentialFileTest(unittest.TestCase):
    """Made-up values only; the real file is never touched."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = os.path.join(tmp.name, "cred")
        p = unittest.mock.patch.object(A, "CRED", self.path)
        p.start()
        self.addCleanup(p.stop)

    def write(self, text):
        with open(self.path, "w") as f:
            f.write(text)                 # default permissions, usually readable by others: read_cred must tighten them

    def test_missing_file_means_alerts_off(self):
        self.assertIsNone(A.read_cred())

    def test_valid_file_is_made_private(self):
        fake = "1" * 8 + ":" + "a" * 35
        self.write(fake + "\n12345\n")
        self.assertEqual(A.read_cred(), (fake, "12345"))
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o600)

    def test_wrong_shape_and_links_are_refused(self):
        self.write("not a token\n12345\n")
        with self.assertRaises(RuntimeError) as e:
            A.read_cred()
        self.assertNotIn("not a token", str(e.exception))        # the content never reaches an error message
        target = self.path + ".real"
        os.rename(self.path, target)
        os.symlink(target, self.path)
        with self.assertRaises(RuntimeError):
            A.read_cred()


if __name__ == "__main__":
    unittest.main()
