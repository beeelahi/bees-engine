"""tools/live_check.py reports what a visitor downloads and flags a data file too big for the page's offline copy.
No network: the site is a dictionary of fake files."""
import contextlib
import importlib.util
import io
import json
import os
import re
import unittest
from datetime import datetime, timedelta, timezone

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
spec = importlib.util.spec_from_file_location("live_check", os.path.join(ROOT, "tools", "live_check.py"))
L = importlib.util.module_from_spec(spec)
spec.loader.exec_module(L)


def fake_site(extra=None):
    now = datetime.now(timezone.utc)
    iso = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    bar = int((now - timedelta(hours=1, minutes=30)).timestamp())
    rows = {"ZIGUSDT": [[bar, 1.0]]}
    files = {
        "data/overview.json": {"generated_utc": iso, "last_date": (now - timedelta(days=1)).strftime("%Y-%m-%d"),
                               "counts": {"pairs_filtered": 200}, "status": {"last_run_ok": True}},
        "data/prices.json": {"as_of": iso, "rows": {f"P{i}USDT": [1] for i in range(199)} | {"ZIGUSDT": [1]}},
        "data/h4/index.json": {"ZIGUSDT": "s0.json"}, "data/h4/s0.json": {"pairs": rows},
        "data/h1/index.json": {"ZIGUSDT": "s0.json"}, "data/h1/s0.json": {"pairs": {"ZIGUSDT": [[bar + 3600, 1.0]]}},
        "data/bot.json": {"portfolio": {"integrity": "ok"}},
    }
    for f in ("screener", "highlights", "signals", "moves", "shortlist", "pairs/index", "listings", "weekly", "watch"):
        files.setdefault(f"data/{f}.json", {"x": 1})
    body = {k: json.dumps(v) for k, v in files.items()}
    body["index.html"] = '<meta http-equiv="Content-Security-Policy" content="x"><nav id="hlNav"></nav>'
    body["privacy.html"] = body["terms.html"] = "ok"
    body.update(extra or {})
    return body


def run(site):
    def get(base, path):
        if path not in site:
            raise OSError("HTTP Error 404: Not Found")
        return 200, site[path]
    real, L.get = L.get, get
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out):
            code = L.main("https://example.test")
    finally:
        L.get = real
    return code, out.getvalue()


class LiveCheckSize(unittest.TestCase):
    def test_reports_first_paint_and_background_sizes(self):
        site = fake_site()
        code, out = run(site)
        self.assertEqual(code, 0, out)
        first = sum(len(site[f"data/{f}.json"]) for f in L.FIRST if f"data/{f}.json" in site)
        m = re.search(r"first paint: page ([\d.]+) MB \+ (\d+) data files ([\d.]+) MB", out)
        self.assertIsNotNone(m, out)
        self.assertEqual(int(m.group(2)), sum(f"data/{f}.json" in site for f in L.FIRST))   # absent optional files are not counted
        self.assertEqual(m.group(3), f"{first / 1e6:.2f}")
        self.assertIn("loaded after: signals", out)
        self.assertIn("watch", out)

    def test_optional_files_missing_is_not_a_problem(self):
        code, out = run(fake_site())       # derivs, paper4h, bot_live are absent
        self.assertEqual(code, 0, out)

    def test_file_too_big_for_offline_copy_is_a_problem(self):
        big = json.dumps({"rows": "x" * L.CACHE_LIMIT})
        code, out = run(fake_site({"data/signals.json": big}))
        self.assertEqual(code, 1)
        self.assertIn("data/signals.json is", out)
        self.assertIn("too big for the page's offline copy", out)

    def test_limit_matches_the_page(self):
        with open(os.path.join(ROOT, "web", "index.html"), encoding="utf-8") as f:
            page = f.read()
        self.assertIn(f"t.length < {L.CACHE_LIMIT:.0e}".replace("+0", ""), page)
        for name in L.FIRST + L.BACKGROUND:   # every file the check measures is one the page actually loads
            self.assertIn(f'"{name}"', page, name)


if __name__ == "__main__":
    unittest.main()
