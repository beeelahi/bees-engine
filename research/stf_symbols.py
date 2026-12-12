"""List Binance USD-M perpetuals that look like stock indices or metals (read-only, public endpoint), with their
contract type, status and first candle. Usage: python3 research/stf_symbols.py"""
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bin"))
import stf_hns as S  # noqa: E402

KEYS = ("NAS", "NDX", "US100", "QQQ", "SPX", "SPY", "US500", "US30", "DJI", "XAU", "XAG", "TSLA", "NVDA")
info = json.loads(S._get("https://fapi.binance.com/fapi/v1/exchangeInfo", timeout=30))
rows = [s for s in info["symbols"] if any(k in s["symbol"] for k in KEYS)]
for s in rows:
    first = S._get(f"{S.URL['fapi']}?symbol={s['symbol']}&interval=1h&limit=1&startTime=0")
    k = json.loads(first)
    print(s["symbol"], s.get("contractType"), s.get("status"), s.get("underlyingType"), s.get("underlyingSubType"),
          "first 1h candle", S.datetime.fromtimestamp(k[0][0] / 1000, S.timezone.utc).strftime("%Y-%m-%d") if k else "-")
print(len(rows), "matching of", len(info["symbols"]))
