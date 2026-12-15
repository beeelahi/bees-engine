"""
STF HNS on volatile US stocks: the same watcher as bin/stf_hns.py (same shape rules, same 15m / 1h / 4h / daily charts,
same forward log), run as a separate process with its own state and its own page data, so these never mix with Bee's
six markets (Bilal, 15 Dec 2026). No Telegram alerts: these are not his main markets. Python 3.9 stdlib only.

Which stocks, chosen by rule once a week (never by hand):
  1. a live stock perpetual future on Binance (contract type TRADIFI_PERPETUAL, underlying EQUITY);
  2. the company is in the Nasdaq-100, the S&P 500 or the Dow Jones (TradingView's index lists), so no leveraged funds;
  3. at least 30 days of history;
  4. at least $10M traded a day (median of the last 14 full days);
  5. of those, the 20 most volatile (median daily high-low range of the last 30 full days: a median, so that one bad
     candle or one wild day cannot put a stock on the list).
A stock that drops out stays on the page until its open patterns are settled.

These futures trade around the clock, the shares do not: outside US hours volume is thin and shapes mean less.

Usage: python3 bin/stf_stocks.py              one run (bees-stf-stocks.timer, every 15 minutes)
       python3 bin/stf_stocks.py --backtest   the replay on past candles (daily)
       python3 bin/stf_stocks.py --pick       choose the list again now and print it
"""
import json
import os
import re
import statistics as st
import sys
import time
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import stf_hns as S  # noqa: E402

LIST = os.path.join(S.ROOT, "data", "stf_stocks_list.json")
INFO = "https://fapi.binance.com/fapi/v1/exchangeInfo"
INDEXES = (("Nasdaq-100", "SYML:NASDAQ;NDX", 80), ("S&P 500", "SYML:SP;SPX", 400), ("Dow Jones", "SYML:DJ;DJI", 25))
MIN_VOL, TOP_N, MIN_DAYS, REFRESH_S = 10_000_000, 20, 30, 7 * 86400
RULES = 2                    # raise when the rules above change: the list is then chosen again at once
DAY = 86_400_000
SPLIT = 2.5
norm = lambda s: re.sub(r"[^A-Z0-9]", "", s.upper())  # noqa: E731 - BRK.B and BRKB are the same share


def after_split(rows):
    """Candles after the last share split. The futures' history is not adjusted: on 20 Nov 2026 Sandisk went from 787 to
    78 inside one candle (10 for 1), a step any chart pattern across it would be drawn from. A move of 2.5 times inside a
    candle, or from one close to the next open, is taken as a split and everything up to it is dropped."""
    cut = 0
    for k, r in enumerate(rows):
        if r[2] > SPLIT * r[3]:
            cut = k + 1
        elif k and max(r[1], rows[k - 1][4]) > SPLIT * min(r[1], rows[k - 1][4]):
            cut = k
    return rows[cut:]


_klines = S.klines


def klines(*a, **k):
    return after_split(_klines(*a, **k))


def perps(info):
    return {s["baseAsset"]: s["symbol"] for s in info["symbols"] if s.get("contractType") == "TRADIFI_PERPETUAL"
            and s.get("underlyingType") == "EQUITY" and s.get("status") == "TRADING" and s.get("quoteAsset") == "USDT"}


def members(fetch=None):
    """{ticker: (company, [index names])}. Raises when a list is missing or implausibly short: never guess membership."""
    if fetch is None:
        import world_markets as W
        fetch = lambda q: W.fetch(W.SCAN, data=q, timeout=25)  # noqa: E731
    out = {}
    for name, sym, least in INDEXES:
        code, body = fetch({"columns": ["name", "description"], "symbols": {"symbolset": [sym]}, "range": [0, 700],
                            "preset": "index_components_market_pages"})
        rows = json.loads(body).get("data") or [] if code == 200 else []
        if not least <= len(rows) <= 600:
            raise RuntimeError(f"{name}: {len(rows)} members (http {code})")
        for r in rows:
            e = out.setdefault(norm(r["d"][0]), (r["d"][1], []))
            e[1].append(name)
    return out


def measure(days, today_ms):
    """(median daily volume in USDT over 14 days, median daily range % over 30 days) from full daily candles."""
    d = [r for r in days if r[0] + DAY <= today_ms][-30:]
    if len(d) < MIN_DAYS:
        return None
    return st.median(r[5] * (r[2] + r[3] + r[4]) / 3 for r in d[-14:]), st.median((r[2] - r[3]) / r[4] * 100 for r in d)


def choose(perp, member, daily, today_ms, log=print):
    rows, short = [], []
    for base, sym in sorted(perp.items()):
        m = member.get(norm(base))
        if not m:
            continue
        x = measure(daily(sym), today_ms)
        if not x:
            short.append(base)
            continue
        rows.append({"code": base, "symbol": sym, "name": m[0], "indexes": m[1], "vol_usd": round(x[0]), "range_pct": round(x[1], 2)})
    liquid = [r for r in rows if r["vol_usd"] >= MIN_VOL]
    picks = sorted(liquid, key=lambda r: -r["range_pct"])[:TOP_N]
    log(f"stf_stocks: {len(perp)} stock perpetuals, {len(rows) + len(short)} in an index, {len(short)} under {MIN_DAYS} days, {len(liquid)} trade ${MIN_VOL / 1e6:.0f}M a day, {len(picks)} picked")
    return {"picks": picks, "counts": {"perps": len(perp), "in_index": len(rows) + len(short), "too_new": len(short), "liquid": len(liquid)}, "rules": RULES}


def load(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def current(log=print, force=False, now=None):
    """The week's list: rebuilt when it is a week old; if a source fails, last week's list stays (and the page says so)."""
    now = now or time.time()
    old = load(LIST)
    if old and not force and old.get("rules") == RULES and now - old["at"] < REFRESH_S:
        return old
    if old and not force and now - old.get("tried", 0) < 3600:      # a failed refresh is tried once an hour
        return old
    try:
        def daily(sym):
            time.sleep(0.05)
            return S.klines("fapi", sym, "1d", 40)
        new = choose(perps(S._get(INFO, timeout=30)), members(), daily, int(now * 1000), log)
        if len(new["picks"]) < 5:
            raise RuntimeError(f"only {len(new['picks'])} stocks qualify")
        open_ = {e["inst"] for e in (load(S.STATE) or {}).get("patterns", {}).values() if e.get("open")}
        have = {p["code"] for p in new["picks"]}
        new["kept"] = [p for p in (old or {}).get("picks", []) + (old or {}).get("kept", []) if p["code"] in open_ - have]
        new["at"] = now
    except Exception as e:  # noqa: BLE001
        log(f"stf_stocks: list not refreshed ({type(e).__name__}: {e})")
        if not old:
            raise
        new = dict(old, tried=now, error=type(e).__name__)
    S.save_json(LIST, new)
    return new


def setup(L):
    """Point this process's copy of the watcher at the stocks: own markets, own files, no Telegram, no drawn patterns."""
    stocks = L["picks"] + L.get("kept", [])
    S.INSTR = [(p["code"], p["name"]) for p in stocks]
    S.SOURCES = {p["code"]: [("fapi", p["symbol"])] for p in stocks}
    S.BT_BARS = {"15m": 6000, "1h": 8000, "4h": 3000, "1d": 1000}
    S.CHART_ALL = S.DRAWN = False
    S.klines = klines                                  # only in this process; the list above is ranked on the raw days
    S.send_alerts = lambda *a, **k: 0


def files():
    for k, v in (("OUT", "web_export/stf_stocks.json"), ("EXAMPLES", "web_export/stf_stocks_examples.json"),
                 ("STATE", "data/stf_stocks_state.json"), ("BTSTATS", "data/stf_stocks_backtest.json")):
        setattr(S, k, os.path.join(S.ROOT, *v.split("/")))


def main(args, log=print):
    files()
    L = current(log, force="--pick" in args)
    if "--pick" in args:
        for p in L["picks"]:
            log(f"  {p['code']:6s} {p['name'][:32]:32s} ${p['vol_usd'] / 1e6:8.1f}M a day  range {p['range_pct']:5.2f}%  {', '.join(p['indexes'])}")
        return L
    setup(L)
    if "--backtest" in args:
        return S.backtest(log)
    out = S.run(log)
    info = {p["code"]: p for p in L["picks"] + L.get("kept", [])}
    for x in out["instruments"]:
        x.update({k: info[x["code"]][k] for k in ("vol_usd", "range_pct", "indexes")})
    out["picked"] = {"utc": datetime.fromtimestamp(L["at"], timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "min_vol_usd": MIN_VOL, "top_n": TOP_N,
                     "kept": [p["code"] for p in L.get("kept", [])], "counts": L["counts"], "error": L.get("error")}
    S.save_json(S.OUT, out)
    return out


if __name__ == "__main__":
    main(sys.argv[1:])
