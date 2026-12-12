"""Which volatile Nasdaq stocks print the most (and best) head-and-shoulders patterns? (read-only research)

Universe: the stock perpetuals on Hyperliquid's xyz market (trade.xyz HIP-3: USDC margin, 24/7, the venue the trade
plans engine already prices from), kept to companies listed on Nasdaq. For each: 24h volume and open interest (can it
be traded), and volatility (average daily high-low range as % of price over the last 30 days of 1-day candles).

The five most volatile with real liquidity are then scanned with the STF HNS watcher's own live rules (bin/stf_hns.py,
per-timeframe limits) on 15m, 1h and 4h candles from Hyperliquid: every valid pattern, every 'Neckline broken'
alert, and that alert traded the watcher's way (entry next open, measured target, stop beyond the right shoulder).
Counts are also given per 30 days of history so timeframes and stocks with different histories compare fairly.

Caveat printed with the results: the stock perps trade around the clock, but the stock itself trades only in US
hours; outside them the perp drifts on little volume, which can draw shapes that would not exist on the stock chart.
Usage: python3 research/stock_hns.py
"""
import os
import statistics as st
import sys
import time
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bin"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import plans as PL  # noqa: E402
import stf_lab as L  # noqa: E402

S, HS = L.S, L.HS
NASDAQ = {"AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "GOOG", "META", "TSLA", "AVGO", "AMD", "NFLX", "COIN", "PLTR", "MSTR",
          "HOOD", "MU", "INTC", "SMCI", "ARM", "ADBE", "QCOM", "TXN", "AMAT", "LRCX", "ASML", "PDD", "CRWD", "PANW", "SNOW",
          "DDOG", "ZS", "MRVL", "ABNB", "SHOP", "TTD", "MELI", "COST", "PEP", "CSCO", "INTU", "ISRG", "BKNG", "APP", "RIVN",
          "LCID", "SOFI", "RKLB", "IONQ", "MARA", "RIOT", "CRCL", "AFRM", "DKNG", "ROKU", "ZM", "OKTA", "LULU", "WDAY", "ORCL"}
TF_MS = {"15m": 900_000, "1h": 3_600_000, "4h": 14_400_000, "1d": 86_400_000}
MIN_VOL = 2_000_000          # USDC of 24h volume to count as tradeable


def info(body):
    return PL._post(PL.HL_INFO, body, timeout=30)


def candles(coin, tf, n):
    now = int(time.time() * 1000)
    rows = info({"type": "candleSnapshot", "req": {"coin": coin, "interval": tf, "startTime": now - n * TF_MS[tf], "endTime": now}})
    out = [(int(r["t"]), float(r["o"]), float(r["h"]), float(r["l"]), float(r["c"]), float(r["v"])) for r in rows or [] if int(r["T"]) < now]
    return sorted(out)


def universe():
    meta, ctx = info({"type": "metaAndAssetCtxs", "dex": "xyz"})
    out = []
    for a, cx in zip(meta["universe"], ctx):
        name = a["name"]
        tick = name.split(":")[-1]
        if a.get("isDelisted"):
            continue
        px = float(cx.get("markPx") or 0)
        out.append({"coin": name, "ticker": tick, "nasdaq": tick in NASDAQ, "px": px, "vol24": float(cx.get("dayNtlVlm") or 0),
                    "oi": float(cx.get("openInterest") or 0) * px, "max_lev": a.get("maxLeverage")})
    return out


def volatility(coin):
    d = candles(coin, "1d", 31)[-30:]
    if len(d) < 10:
        return None, len(d)
    return st.mean((r[2] - r[3]) / r[4] * 100 for r in d), len(d)


def scan(coin, tf):
    rows = candles(coin, tf, 5000)
    if len(rows) < 300:
        return {"bars": len(rows)}
    t, o, h, l, c = S._series(rows)
    days = (t[-1] - t[0]) / 86_400_000
    with S.rules(tf):
        heads = {}
        for P in S.P_SIZES:
            for p in S.find(h, l, c, P):
                heads.setdefault((p["kind"], p["hd"]), p)
        br = L.direct_breaks(rows)
        live = [(p["kind"], s["status"], L.utc(t[p["hd"]])) for p, s in S.scan(t, o, h, l, c)]
    trades = [x for x in (S.trade(rows, b, "stop_shoulder") for b in br) if x]
    rs = [x["r"] for x in trades]
    return {"bars": len(rows), "days": round(days, 1), "from": L.utc(t[0]), "patterns": len(heads),
            "tops": sum(1 for k in heads if k[0] == "top"), "inverse": sum(1 for k in heads if k[0] == "inverse"),
            "per30": round(len(heads) / days * 30, 2) if days else None, "breaks": len(br),
            "target_pct": round(100 * sum(1 for x in trades if x["exit"] == "target") / len(trades), 1) if trades else None,
            "avg_r": round(st.mean(rs), 2) if rs else None, "sum_r": round(sum(rs), 1) if rs else None, "live": live,
            "last": [(b["kind"], L.utc(b["head_ms"]), L.utc(b["bar_ms"]), x and x["exit"], x and x["r"])
                     for b, x in zip(br[-3:], [S.trade(rows, b, "stop_shoulder") for b in br[-3:]])]}


def main():
    print(f"== {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC, Hyperliquid xyz stock perpetuals")
    u = universe()
    print(f"universe: {len(u)} xyz markets; Nasdaq-listed: {', '.join(sorted(x['ticker'] for x in u if x['nasdaq']))}")
    print(f"not Nasdaq (left out): {', '.join(sorted(x['ticker'] for x in u if not x['nasdaq']))}")
    cand = []
    for x in u:
        if not x["nasdaq"]:
            continue
        v, n = volatility(x["coin"])
        x["vol30"], x["days"] = v, n
        cand.append(x)
        print(f"  {x['ticker']:6s} px {x['px']:>10.2f}  24h vol ${x['vol24'] / 1e6:8.2f}M  OI ${x['oi'] / 1e6:7.2f}M  "
              f"max lev {x['max_lev']}  avg daily range {v if v is None else round(v, 2)}% ({n} days)")
    ok = sorted([x for x in cand if x["vol30"] and x["vol24"] >= MIN_VOL], key=lambda x: -x["vol30"])
    five = ok[:5]
    print(f"\n== five most volatile with >= ${MIN_VOL / 1e6:.0f}M 24h volume: {', '.join(x['ticker'] for x in five)}")
    tot = {}
    for x in five:
        for tf in ("15m", "1h", "4h"):
            r = scan(x["coin"], tf)
            tot.setdefault(x["ticker"], {})[tf] = r
            print(f"{x['ticker']:6s} {tf:3s} {r.get('bars')} candles from {r.get('from')} ({r.get('days')} d): patterns {r.get('patterns')} "
                  f"(tops {r.get('tops')}, inverse {r.get('inverse')}; {r.get('per30')} per 30 d), break alerts {r.get('breaks')}, "
                  f"target {r.get('target_pct')}%, avg {r.get('avg_r')}R, total {r.get('sum_r')}R")
            if r.get("live"):
                print(f"         now: {r['live']}")
            if r.get("last"):
                print(f"         last alerts: {r['last']}")
    print("\n== ranking (patterns per 30 days, all three charts; then average R over all break alerts)")
    rank = []
    for tk, d in tot.items():
        per = sum(d[tf].get("per30") or 0 for tf in d)
        rs_n = sum(d[tf].get("breaks") or 0 for tf in d)
        rs_sum = sum(d[tf].get("sum_r") or 0 for tf in d)
        rank.append((per, tk, rs_n, rs_sum / rs_n if rs_n else None))
    for per, tk, n, avg in sorted(rank, reverse=True):
        print(f"  {tk:6s} {per:6.2f} patterns / 30 days; {n} break alerts, avg {avg if avg is None else round(avg, 2)}R")
    print("caveat: these perps trade 24/7, the stocks only in US hours; off-hours candles are thin and can draw shapes.")


if __name__ == "__main__":
    main()
