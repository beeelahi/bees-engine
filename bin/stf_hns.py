"""
STF HNS: head-and-shoulders tops and inverse (bottoms) on short timeframes (15 minutes, 1 hour, 4 hours; daily from 15 Dec 2026) for NAS100,
gold, silver, BTC, ETH and SOL (Python 3.9 stdlib only). Runs every 5 minutes on its own timer (bees-stf.timer).

What it does each run
  * fetches the latest CLOSED candles (the candle still forming is never used) for every instrument and timeframe:
      gold    XAU  Binance XAUUSDT perpetual (falls back to PAXGUSDT spot, a gold-backed token, if it is unavailable)
      NAS100  NAS100  Binance QQQUSDT TradFi perpetual (QQQ tracks the Nasdaq-100 at about 1/41 of US100's price)
      silver  XAG  Binance XAGUSDT perpetual (watched live again from 14 Dec 2026, Bilal's request)
      BTC/ETH/SOL  Binance spot USDT pairs
  * finds patterns with the dashboard's own detector (bin/hs.py, the one behind the daily patterns), with swing sizes
    P = 5 and 10 candles and continuation patterns included (a top that forms after a fall, like a bearish flag),
    each tagged reversal or continuation;
  * adds an early stage the daily page does not have: "right shoulder forming": left shoulder, head and the first
    trough are confirmed and price has come back up (tops) / down (inverse) into the left shoulder's zone without
    passing the head. It becomes a full pattern once the right shoulder is confirmed (P candles later);
  * follows every pattern from first sighting to its outcome and keeps them all in a log (nothing is back-filled,
    so the log is an out-of-sample record of exactly what was shown):
      forming -> near the neckline -> neckline broken -> retest -> target reached | failed | expired
  * sends each new stage to Telegram once (when alerts are set up), and writes web_export/stf_hns.json for the page.

Levels (same rules as the daily patterns)
  neckline  straight line through the two troughs (tops) / peaks (inverse), extended
  height    head to the neckline, measured under the head
  target    neckline -/+ height from the break (the measured move)
  stop      before the break: beyond the right shoulder; after it: neckline + 35% of the height against the trade
  failed    right shoulder taken out before the break, or a close back through the neckline by 35% of the height
  expired   no break within 40 candles of the right shoulder, or no target within 60 candles of the break

Usage: python3 bin/stf_hns.py            one run (what the timer does)
       python3 bin/stf_hns.py --probe    data availability and the patterns in the last 1,000 candles (no writes)
       python3 bin/stf_hns.py --backtest the watcher replayed candle by candle on long history: every break alert it
                                         would have sent, traded with two stop rules (daily, bees-stf-bt.timer)
"""
import contextlib
import json
import os
import statistics as st
import sys
import time
import urllib.request
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hs as HS  # noqa: E402
import my_hns as MINE  # noqa: E402

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
OUT = os.path.join(ROOT, "web_export", "stf_hns.json")
EXAMPLES = os.path.join(ROOT, "web_export", "stf_examples.json")
STATE = os.path.join(ROOT, "data", "stf_hns_state.json")
BTSTATS = os.path.join(ROOT, "data", "stf_hns_backtest.json")

# Bilal's markets: NAS100, gold, BTC, ETH, SOL (12 Dec 2026), plus silver (14 Dec 2026, his request: track every
# silver top and inverse too).
INSTR = [("NAS100", "NAS100"), ("XAU", "Gold"), ("XAG", "Silver"), ("BTC", "Bitcoin"), ("ETH", "Ether"), ("SOL", "Solana")]
SOURCES = {"XAU": [("fapi", "XAUUSDT"), ("spot", "PAXGUSDT")], "XAG": [("fapi", "XAGUSDT")],
           "NAS100": [("fapi", "QQQUSDT")],   # Binance's QQQ TradFi perpetual: QQQ tracks the Nasdaq-100 (about 1/41 of US100)
           "BTC": [("spot", "BTCUSDT")], "ETH": [("spot", "ETHUSDT")], "SOL": [("spot", "SOLUSDT")]}
SOURCE_NAME = {"fapi": "Binance USD-M perpetual", "spot": "Binance spot"}
URL = {"spot": "https://api.binance.com/api/v3/klines", "fapi": "https://fapi.binance.com/fapi/v1/klines"}
TFS = {"15m": 900_000, "1h": 3_600_000, "4h": 14_400_000, "1d": 86_400_000}
LIMIT = 1000                 # candles fetched per series each run
MIN_BARS = {"1d": 120}       # fewest candles to scan a series (default 300): NAS100, gold and silver have under 1 year of days
P_SIZES = (5, 10)
SPAN = 200                   # longest pattern (left shoulder to right shoulder), candles
# Short-timeframe shape limits (daily page: 0.2 and 0.5). Intraday heads are often flatter: the gold 15-minute top of
# 20 Nov 2026 (the case in tests/test_stf_hns.py) had its head 16% of the height above the shoulders and troughs 54%
# apart. The backtest reports both settings side by side, so the cost of the looser limits is visible.
HEAD_MIN, TROUGH_MAX = 0.2, 0.6    # head at least 20% of the height beyond the higher shoulder
# What makes it a proper head and shoulders, not a random wiggle (all as a share of the height, head to neckline):
SHOULDER_MIN = 0.5           # each shoulder is a real swing: it reaches at least half the head's distance past the neckline
SYM_MAX = 0.25               # the shoulders are a matching pair: within 25% of the height of each other
TIME_RATIO = (0.5, 2.0)      # and roughly evenly spaced: head-to-right-shoulder time 0.5 to 2 x left-shoulder-to-head time
# Per-timeframe changes to the limits above (Bilal's decision, 25 Nov 2026, from research/stf_lab.py): on 15m a taller
# head is allowed -- shoulders at least 25% of the height past the neckline, right side 0.3 to 3 x the left. On 2 years of
# 15m history (5 markets) that gave +0.13R a trade over 462 breaks vs -0.01R over 150 with the limits above, the same in
# the earlier two thirds and the last third; on 1h and 4h the same change did worse, so they keep the limits above.
TF_RULES = {"15m": {"SHOULDER_MIN": 0.25, "TIME_RATIO": (0.3, 3.0)}}
# Neckline direction (Bilal's rule): a top's neckline slopes up, is flat, or slopes down by at most 5 degrees; an inverse
# pattern's slopes down, is flat, or slopes up by at most 5 degrees. Degrees are measured with the pattern drawn as tall
# as it is wide (left shoulder to right shoulder = head to neckline), so 5 degrees = a change of tan(5) = 8.75% of the
# height across the pattern against the break direction. With it the other way, up to 45 degrees (one full height).
NECK_AGAINST = 0.0875
NECK_WITH = 1.0
PRIOR_MIN = 0.5              # a real move into the pattern (it is a reversal): within 30 candles before the left shoulder,
                             # price was at least half a height on the other side of the neckline
ATR_MIN = 2.0                # the pattern stands out from the noise: height at least 2 x the typical candle range, the larger
                             # of the last 14 candles' average and the last 100 candles' median (spikes do not inflate it,
                             # quiet spells do not shrink it)
WIDTH_MIN, SIDE_MIN = 20, 6  # a pattern, not a wiggle: at least 20 candles shoulder to shoulder, 6 on each side of the head
SHAPE_ABS = False            # research switch (off): head prominence and shoulder symmetry in plain price, not from the neckline
HEAD_CLOSE = True            # the head is a real peak, not a one-candle wick: its closes (2 candles either side) go beyond
                             # the shoulders' closes too
TURN_MIN = 0.25              # a right shoulder still forming has turned: price came back at least 25% of its depth
CHART_BARS = 240             # candles per series sent to the page
CHART_ALL = True             # False: only for series with an active pattern (bin/stf_stocks.py, 80 series)
DRAWN = True                 # also follow the patterns Bilal draws himself (bin/my_hns.py)
BT_BARS = {"15m": 35000, "1h": 26000, "4h": 6600, "1d": 3000}  # about 1, 3, 3 and 8 years
STAGE = {"forming": 0, "near_neckline": 1, "pattern": 1, "broken": 2, "retest": 3, "after_break": 3}
LABEL = {"forming": "Right shoulder forming", "pattern": "Pattern complete", "near_neckline": "Near the neckline",
         "broken": "Neckline broken", "retest": "Retesting the neckline", "after_break": "Broken, under way",
         "target": "Target reached", "failed": "Failed", "expired": "Expired"}


# ------------------------------------------------------------------ data
def _get(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": "BeesDashboard/stf"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def klines(src, sym, tf, limit=LIMIT, end_ms=None, now_ms=None):
    """Closed candles only: [(open_ms, o, h, l, c)], oldest first."""
    q = f"{URL[src]}?symbol={sym}&interval={tf}&limit={min(limit, 1500 if src == 'fapi' else 1000)}"
    if end_ms:
        q += f"&endTime={end_ms}"
    rows = _get(q)
    now_ms = now_ms or int(time.time() * 1000)
    return [(int(r[0]), float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[5])) for r in rows if int(r[6]) < now_ms]


def long_history(src, sym, tf, n):
    """Up to n closed candles, paging back in time."""
    out, end = [], None
    while len(out) < n:
        part = klines(src, sym, tf, 1000, end)
        if not part:
            break
        out = part + [x for x in out if x[0] > part[-1][0]]
        end = part[0][0] - 1
        if len(part) < 900:
            break
        time.sleep(0.2)
    return out[-n:]


def source_for(code, log=print):
    for src, sym in SOURCES[code]:
        try:
            if klines(src, sym, "1h", 3):
                return src, sym
        except Exception as e:  # noqa: BLE001 - try the next source
            log(f"stf: {code} {src} {sym} unavailable ({type(e).__name__})")
    return None, None


# ------------------------------------------------------------------ detection
def _series(rows):
    t = [r[0] for r in rows]
    o, h, l, c = ([r[k] for r in rows] for k in range(1, 5))
    return t, o, h, l, c


def typical_range(h, l, c, k):
    """At candle k: the larger of the 14-candle average true range and the 100-candle median true range."""
    tr = lambda j: max(h[j] - l[j], abs(h[j] - c[j - 1]), abs(l[j] - c[j - 1])) if j > 0 else h[0] - l[0]  # noqa: E731
    a = [tr(j) for j in range(max(0, k - 99), k + 1)]
    return max(st.mean(a[-14:]), st.median(a))


@contextlib.contextmanager
def rules(tf):
    """Apply the timeframe's limits (TF_RULES) while scanning that timeframe, then restore the defaults."""
    g = globals()
    old = {k: g[k] for k in TF_RULES.get(tf, {})}
    g.update(TF_RULES.get(tf, {}))
    try:
        yield
    finally:
        g.update(old)


def valid(p, h, l, c, atr=None):
    """The proportions of a textbook head and shoulders (the constants above): wide enough, both shoulders real swings
    of matching size and spacing, a head that clearly stands out (on closes too), the neckline sloping the allowed
    way, the pattern larger than normal candle noise, and price coming into it from the other side (a reversal)."""
    sg, H = p["sg"], p["height"]
    X, Y = (h, l) if sg == 1 else (l, h)
    rs = p["rsh"] if p["rsh"] is not None else p["rs_k"]
    nk = lambda k: p["m"] * k + p["b"]  # noqa: E731
    if rs - p["lsh"] < WIDTH_MIN or p["hd"] - p["lsh"] < SIDE_MIN or rs - p["hd"] < SIDE_MIN:
        return False
    if min(sg * (X[p["lsh"]] - nk(p["lsh"])), sg * (X[rs] - nk(rs))) < SHOULDER_MIN * H:
        return False
    d = sg * (nk(rs) - nk(p["lsh"])) / H                  # > 0: neckline slopes up (tops) / down (inverse)
    if d < -NECK_AGAINST or d > NECK_WITH:
        return False
    dl, dr = sg * (X[p["lsh"]] - nk(p["lsh"])), sg * (X[rs] - nk(rs))   # each shoulder's height above the neckline
    if SHAPE_ABS:
        dl, dr = H - sg * (X[p["hd"]] - X[p["lsh"]]), H - sg * (X[p["hd"]] - X[rs])
    if H - max(dl, dr) < HEAD_MIN * H or abs(dl - dr) > SYM_MAX * H:   # (measured from the neckline, so a sloped
        return False                                                   # neckline does not distort the comparison)
    if not TIME_RATIO[0] <= (rs - p["hd"]) / (p["hd"] - p["lsh"]) <= TIME_RATIO[1]:
        return False
    if HEAD_CLOSE:
        zone = lambda k: max(sg * c[j] for j in range(max(0, k - 2), min(len(c), k + 3)))  # noqa: E731
        if zone(p["hd"]) <= max(zone(p["lsh"]), zone(rs)):
            return False
    if H < ATR_MIN * typical_range(h, l, c, p["hd"]):
        return False
    pre = max(0, p["lsh"] - 30)
    if not min(sg * Y[k] for k in range(pre, p["lsh"] + 1)) <= sg * nk(p["hd"]) - PRIOR_MIN * H:
        return False
    return True


def find(h, l, c, P):
    """Complete patterns (right shoulder confirmed: a swing point P candles either side), the STF rules (valid()).
    The left shoulder may be the swing just before the head or the one before that, so a small wiggle between them
    does not hide a proper shoulder. Same dict shape as hs.find, usable with hs.state."""
    out = []
    for kind, X, Y, sg in (("top", h, l, 1), ("inverse", l, h, -1)):
        peaks = HS.pivots(X, P, sg == 1)
        pick = (lambda t: Y[t]) if sg == 1 else (lambda t: -Y[t])
        for j in range(2, len(peaks)):
            hd, rsh = peaks[j - 1], peaks[j]
            for lsh in [peaks[j - 2]] + ([peaks[j - 3]] if j >= 3 else []):
                if rsh - lsh > SPAN or hd - lsh < 3 or rsh - hd < 3:
                    continue
                Hd = sg * X[hd]
                if max(sg * X[k] for k in range(lsh, rsh + 1)) > Hd:   # the head is the extreme of the pattern
                    continue
                t1, t2 = min(range(lsh + 1, hd), key=pick), min(range(hd + 1, rsh), key=pick)
                m = (Y[t2] - Y[t1]) / (t2 - t1)
                height = Hd - sg * (Y[t1] + m * (hd - t1))
                if height <= 0 or abs(Y[t1] - Y[t2]) > TROUGH_MAX * height:
                    continue
                p = {"kind": kind, "sg": sg, "P": P, "lsh": lsh, "hd": hd, "rsh": rsh, "t1": t1, "t2": t2, "m": m,
                     "b": Y[t1] - m * t1, "height": height, "known": rsh + P, "context": "reversal"}
                if valid(p, h, l, c):
                    out.append(p)
                    break
    return out


def forming(h, l, c, P):
    """Patterns whose right shoulder is not confirmed yet (a confirmed one needs P more candles; hs.find takes over
    then). The last two swing points are the left shoulder and the head; the right shoulder candidate is the highest
    point (tops; lowest for inverse) since the head that nothing later has exceeded, with the second trough the
    deepest point between the head and it. Same rules as the complete patterns, and the right shoulder must have turned.
    Only 'forming' is reported here: a break before the shoulder is confirmed is reported once it is (early breaks did
    clearly worse in the backtest). Returns [(p, state)]."""
    out, n, i = [], len(c), len(c) - 1
    for kind, X, Y, sg in (("top", h, l, 1), ("inverse", l, h, -1)):
        peaks = HS.pivots(X, P, sg == 1)
        pick = (lambda t: Y[t]) if sg == 1 else (lambda t: -Y[t])
        if len(peaks) < 2:
            continue
        hd = peaks[-1]
        for lsh in peaks[-3:-1][::-1]:                       # the left shoulder: the swing before the head, or the one before
            got = _forming_one(h, l, c, P, kind, X, Y, sg, pick, lsh, hd, n, i)
            if got:
                out.append(got)
                break
    return out


def _forming_one(h, l, c, P, kind, X, Y, sg, pick, lsh, hd, n, i):
    if hd - lsh < 3 or n - 1 - lsh > SPAN:
        return None
    Hd, Ls = sg * X[hd], sg * X[lsh]
    if not Hd > Ls or max(sg * X[k] for k in range(lsh, n)) > Hd:   # the head is the extreme of the whole pattern
        return None
    t1 = min(range(lsh + 1, hd), key=pick)
    cands, top_ = [], None                              # right-shoulder candidates: never exceeded afterwards
    for k in range(n - 1, hd + 1, -1):
        if top_ is None or sg * X[k] > top_:
            top_ = sg * X[k]
            cands.append(k)
    for rs_k in reversed(cands):                         # earliest (highest) first
        if not TIME_RATIO[0] * (hd - lsh) <= rs_k - hd <= TIME_RATIO[1] * (hd - lsh) or rs_k - hd < 2:
            continue
        t2 = min(range(hd + 1, rs_k), key=pick)
        m = (Y[t2] - Y[t1]) / (t2 - t1)
        nk_hd = Y[t1] + m * (hd - t1)
        height = Hd - sg * nk_hd
        Rs = sg * X[rs_k]
        if height <= 0 or Rs >= Hd:
            continue
        if abs(Y[t1] - Y[t2]) > TROUGH_MAX * height or Rs <= sg * (Y[t2]):
            continue
        neck = lambda k: m * k + Y[t1] - m * t1  # noqa: E731
        if any(sg * c[k] < sg * neck(k) for k in range(t2, rs_k + 1)):
            continue                                     # already through the neckline before the shoulder
        pre = max(0, lsh - 30)
        prior = min(sg * Y[k] for k in range(pre, lsh + 1))
        context = "reversal" if prior < sg * nk_hd - 0.5 * height else "continuation"
        p = {"kind": kind, "sg": sg, "P": P, "lsh": lsh, "hd": hd, "rsh": None, "rs_k": rs_k, "t1": t1, "t2": t2,
             "m": m, "b": Y[t1] - m * t1, "height": height, "context": context, "early": True}
        if not valid(p, h, l, c):
            continue
        if any(sg * c[k] < sg * neck(k) for k in range(rs_k + 1, n)):
            return None      # already through the neckline: it is reported (as broken) once the shoulder is confirmed
        turn = sg * (Rs - min(sg * Y[k] for k in range(rs_k, n))) if rs_k < n - 1 else 0.0
        if n - 1 - rs_k < 2 or turn < TURN_MIN * sg * (X[rs_k] - neck(rs_k)):
            continue                                     # the right shoulder has not turned yet
        if i - rs_k > HS.MAX_WAIT:
            return None
        nk = neck(i)
        return (p, {"status": "forming", "dist": sg * (nk - c[i]) / height, "neck": nk, "target": nk - sg * height, "brk": None})
    return None


def exit_reason(p, h, l, c, i):
    """Why a pattern is no longer active at candle i (mirrors hs.state's exits): target | failed | expired."""
    sg, H = p["sg"], p["height"]
    ext = (h if sg == 1 else l)
    shoulder = sg * ext[p["rsh"]]
    brk = None
    for k in range(p["known"] - p["P"] + 1, i + 1):
        if brk is None:
            if sg * ext[k] > shoulder:
                return "failed", k
            if sg * c[k] < sg * HS.neck(p, k):
                brk = k
            elif k - p["rsh"] > HS.MAX_WAIT:
                return "expired", k
            continue
        if k - brk > HS.MAX_AGE:
            return "expired", k
        if sg * c[k] > sg * HS.neck(p, k) + HS.FAIL * H:
            return "failed", k
        if (sg == 1 and l[k] <= HS.neck(p, k) - H) or (sg == -1 and h[k] >= HS.neck(p, k) + H):
            return "target", k
    return None, None


def scan(t, o, h, l, c):
    """Active patterns at the last candle: complete ones (hs.state) and right shoulders forming."""
    i, out, heads = len(c) - 1, [], set()
    for P in P_SIZES:
        for p in find(h, l, c, P):
            if p["hd"] in heads:
                continue
            s = HS.state(p, o, h, l, c, i)
            if s:
                heads.add(p["hd"])
                out.append((p, s))
    for P in P_SIZES:
        for p, st_ in forming(h, l, c, P):
            if p["hd"] in heads:
                continue
            heads.add(p["hd"])
            out.append((p, st_))
    return out


def _r(x):
    return None if x is None else float(f"{x:.7g}")


def row(code, tf, t, o, h, l, c, p, s):
    i, sg, H = len(c) - 1, p["sg"], p["height"]
    ext = (h if sg == 1 else l)
    rs = p["rsh"] if p["rsh"] is not None else p["rs_k"]
    if s["brk"] is None:
        stop = ext[rs]
    else:
        stop = s["neck"] + sg * HS.FAIL * H
    nk = s["neck"]
    return {"key": f"{code}:{tf}:{p['kind']}:{t[p['hd']]}", "inst": code, "tf": tf, "kind": p["kind"], "context": p["context"],
            "status": s["status"], "label": LABEL[s["status"]], "P": p["P"], "rs_confirmed": p["rsh"] is not None, "close": _r(c[i]), "bar_ms": t[i],
            "neck": _r(nk), "target": _r(s["target"]), "stop": _r(stop), "height_pct": round(100 * H / nk, 2) if nk else None,
            "dist_h": round(s["dist"], 2), "to_neck_pct": round(100 * (nk / c[i] - 1), 2), "to_target_pct": round(100 * (s["target"] / c[i] - 1), 2),
            "to_stop_pct": round(100 * (stop / c[i] - 1), 2), "stop_shoulder": _r(ext[rs]), "to_stop_shoulder_pct": round(100 * (ext[rs] / c[i] - 1), 2), "rr": round(abs(s["target"] - c[i]) / abs(stop - c[i]), 2) if stop != c[i] else None,
            "break_ms": t[s["brk"]] if s.get("brk") is not None else None,
            "retest_ms": t[s["retest_k"]] if s.get("retest_k") is not None else None,
            "geo": {"t1_ms": t[p["t1"]], "y1": HS.neck(p, p["t1"]), "slope_ms": p["m"] / (t[1] - t[0]) if len(t) > 1 else 0.0,
                    "height": H, "sg": sg, "rs_px": ext[rs], "rs_ms": t[rs], "brk_ms": t[s["brk"]] if s.get("brk") is not None else None},
            "pts": {"ls": [t[p["lsh"]], _r(ext[p["lsh"]])], "head": [t[p["hd"]], _r(ext[p["hd"]])], "rs": [t[rs], _r(ext[rs])],
                    "t1": [t[p["t1"]], _r(HS.neck(p, p["t1"]))], "t2": [t[p["t2"]], _r(HS.neck(p, p["t2"]))],
                    "neck_now": [t[i], _r(nk)]}}


# ------------------------------------------------------------------ the forward log
def load_state():
    try:
        with open(STATE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"since": None, "patterns": {}, "events": []}


def save_json(path, d):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(d, f, separators=(",", ":"))
    os.replace(tmp, path)


def settle(e, t, h, l, c):
    """Why a logged pattern left the active list, from its stored levels and the candles after it was last active:
    target | failed | expired, or 'dropped' when it never broke and simply stopped qualifying (shape changed)."""
    g, last = e["last"].get("geo"), e["last"]
    if not g:
        return "dropped"
    sg, H = g["sg"], g["height"]
    neck = lambda ms: g["y1"] + g["slope_ms"] * (ms - g["t1_ms"])  # noqa: E731
    brk_ms = g.get("brk_ms")
    step = t[1] - t[0] if len(t) > 1 else 1
    # before the break, a confirmed right shoulder fails when it is taken out; one still forming only when the head is
    limit = g["rs_px"] if last.get("rs_confirmed", True) else last["pts"]["head"][1]
    for k in range(len(t)):
        if t[k] <= last["bar_ms"]:
            continue
        if brk_ms is None:
            if sg * (h if sg == 1 else l)[k] > sg * limit:
                return "failed"
            if sg * c[k] < sg * neck(t[k]):
                brk_ms = t[k]
            elif (t[k] - g["rs_ms"]) / step > HS.MAX_WAIT:
                return "expired"
            continue
        if sg * c[k] > sg * neck(t[k]) + HS.FAIL * H:
            return "failed"
        if (sg == 1 and l[k] <= neck(t[k]) - H) or (sg == -1 and h[k] >= neck(t[k]) + H):
            return "target"
        if (t[k] - brk_ms) / step > HS.MAX_AGE:
            return "expired"
    return "dropped" if brk_ms is None else "expired"


def update_log(S, code, tf, t, o, h, l, c, active, now_s):
    """New patterns and stage changes become events; patterns that left the active list get their outcome. A new
    pattern on a head whose earlier pattern is already settled is a new record (key suffix #2, #3, ...)."""
    events, keys = [], set()
    alias = S.setdefault("alias", {})
    for p, s in active:
        r = row(code, tf, t, o, h, l, c, p, s)
        base = r["key"]
        key = alias.get(base, base)
        e = S["patterns"].get(key)
        if e is not None and not e.get("open"):
            n = 2
            while f"{base}#{n}" in S["patterns"]:
                n += 1
            key = alias[base] = f"{base}#{n}"
            e = None
        r["key"] = key
        keys.add(key)
        if e is None:
            e = S["patterns"][key] = {"inst": code, "tf": tf, "kind": r["kind"], "context": r["context"], "first_ms": r["bar_ms"],
                                      "first_px": r["close"], "first_status": r["status"], "stages": [], "open": True}
        e.update(last=r, open=True)
        st_now = r["status"]
        seen = [x[0] for x in e["stages"]]
        if st_now not in seen and st_now not in ("pattern", "after_break"):
            if not seen or STAGE.get(st_now, 0) >= STAGE.get(seen[-1], 0):   # never step back to an earlier stage
                e["stages"].append([st_now, r["bar_ms"], r["close"]])
                events.append({"key": key, "inst": code, "tf": tf, "kind": r["kind"], "context": r["context"], "status": st_now,
                               "bar_ms": r["bar_ms"], "price": r["close"], "neck": r["neck"], "target": r["target"], "stop": r["stop"],
                               "stop_shoulder": r["stop_shoulder"], "rs_confirmed": r["rs_confirmed"], "logged_utc": now_s})
    step = t[1] - t[0] if len(t) > 1 else 1
    for k, e in S["patterns"].items():
        if not e.get("open") or e["inst"] != code or e["tf"] != tf or k in keys:
            continue
        out = settle(e, t, h, l, c)
        last = e.get("last") or {}
        if out != "failed" and last.get("status") == "forming" and (t[-1] - last["bar_ms"]) / step <= 2 * last.get("P", 5):
            continue        # a right shoulder still forming moved on (or price broke before it was confirmed): keep the
                            # record open until the confirmed pattern takes it over, unless the head has been passed
        e["open"] = False
        last = e.get("last") or {}
        e["outcome"], e["end_ms"], e["end_px"] = out, t[-1], c[-1]
        if out != "dropped":
            events.append({"key": k, "inst": code, "tf": tf, "kind": e["kind"], "context": e["context"], "status": out,
                           "bar_ms": t[-1], "price": _r(c[-1]), "neck": last.get("neck"), "target": last.get("target"),
                           "stop": last.get("stop"), "logged_utc": now_s})
    return events


def record(S):
    """Forward record of settled patterns that broke their neckline: how many reached the target vs failed."""
    out = {}
    for tf in TFS:
        done = [e for e in S["patterns"].values() if e["tf"] == tf and not e.get("open") and not e.get("backfill") and any(x[0] == "broken" for x in e["stages"])]
        hit = sum(1 for e in done if e.get("outcome") == "target")
        fail = sum(1 for e in done if e.get("outcome") == "failed")
        out[tf] = {"settled": len(done), "target": hit, "failed": fail, "expired": len(done) - hit - fail,
                   "hit_pct": round(100 * hit / len(done), 1) if done else None,
                   "open": sum(1 for e in S["patterns"].values() if e["tf"] == tf and e.get("open"))}
    return out


# ------------------------------------------------------------------ backtest: a replay of the watcher itself
REPLAY_W = 600               # candles the replay sees at each step (patterns are at most SPAN = 200 long)


def replay_breaks(rows, code, tf):
    """Run the watcher candle by candle over past candles, exactly as the timer would have (same scan, same log),
    and return every 'Neckline broken' alert it would have sent, with what was known at that moment."""
    with rules(tf):
        return _replay_breaks(rows, code, tf)


def _replay_breaks(rows, code, tf):
    St, out = {"since": None, "patterns": {}, "events": []}, []
    for n in range(REPLAY_W, len(rows)):
        t, o, h, l, c = _series(rows[n - REPLAY_W:n + 1])
        for e in update_log(St, code, tf, t, o, h, l, c, scan(t, o, h, l, c), "replay"):
            if e["status"] == "broken":
                last = St["patterns"][e["key"]]["last"]
                g = last["geo"]
                out.append({"n": n, "kind": e["kind"], "context": e["context"], "early": not e["rs_confirmed"],
                            "target": e["target"], "stop_neck": e["stop"], "stop_shoulder": g["rs_px"], "sg": g["sg"],
                            "pts": last["pts"], "neck": e["neck"], "price": e["price"], "bar_ms": e["bar_ms"],
                            "f": features(rows, n, last)})
    return out


FEATURES = {"vol_rs_vs_ls": "Volume at the right shoulder vs the left (classic: lower)",
            "vol_head_vs_ls": "Volume at the head vs the left shoulder",
            "vol_break": "Volume on the break candle vs its 20-candle average (classic: higher)",
            "neck_tilt": "Neckline tilt, heights across the pattern (+ = up for tops, down for inverse)",
            "symmetry": "Shoulder mismatch, share of the height (0 = identical)",
            "head_prom": "Head above the higher shoulder, share of the height",
            "width": "Width, candles from shoulder to shoulder",
            "size": "Height vs the typical candle range",
            "height_pct": "Height, % of price"}


def features(rows, n, last):
    """The classic quality factors of a pattern at its break alert, from candles up to the alert only."""
    idx = {r[0]: k for k, r in enumerate(rows[max(0, n - REPLAY_W):n + 1], max(0, n - REPLAY_W))}
    g, pts = last["geo"], last["pts"]
    ls, hd, rs = (idx.get(pts[x][0]) for x in ("ls", "head", "rs"))
    if None in (ls, hd, rs) or len(rows[0]) < 6:
        return {}
    v = lambda k: st.mean(r[5] for r in rows[max(0, k - 2):k + 3]) or 1e-12  # noqa: E731
    nk = lambda ms: g["y1"] + g["slope_ms"] * (ms - g["t1_ms"])  # noqa: E731
    H, sg = g["height"], g["sg"]
    h = [r[2] for r in rows]
    l_ = [r[3] for r in rows]
    c = [r[4] for r in rows]
    X = h if sg == 1 else l_
    dl, dr = sg * (X[ls] - nk(rows[ls][0])), sg * (X[rs] - nk(rows[rs][0]))
    avg20 = st.mean(r[5] for r in rows[max(0, n - 20):n]) or 1e-12
    return {"vol_rs_vs_ls": round(v(rs) / v(ls), 3), "vol_head_vs_ls": round(v(hd) / v(ls), 3),
            "vol_break": round(rows[n][5] / avg20, 3),
            "neck_tilt": round(sg * (nk(rows[rs][0]) - nk(rows[ls][0])) / H, 3),
            "symmetry": round(abs(dl - dr) / H, 3), "head_prom": round((H - max(dl, dr)) / H, 3), "width": rs - ls,
            "size": round(H / typical_range(h, l_, c, hd), 2), "height_pct": round(100 * H / abs(nk(rows[hd][0])), 3)}


def feature_study(rows_breaks):
    """For each quality factor: split the trades at its median and compare the two halves (stop beyond the right
    shoulder). What the data says works, rather than what the textbook says."""
    tr = [(b, trade(rows, b, "stop_shoulder")) for rows, b in rows_breaks]
    tr = [(b, x) for b, x in tr if x and b.get("f")]
    out = {}
    for k in FEATURES:
        vals = sorted(b["f"][k] for b, _ in tr if k in b["f"])
        if len(vals) < 6:
            continue
        med = st.median(vals)
        out[k] = {"median": med, "low": summarize([x for b, x in tr if b["f"].get(k, med) <= med]),
                  "high": summarize([x for b, x in tr if b["f"].get(k, med) > med])}
    return out


def trade(rows, b, stop_key):
    """Entry at the open after the alert candle, the alert's target, the chosen stop; first hit within MAX_AGE
    candles, else closed then. A gap through the stop fills at the open; R capped at -1.5."""
    n, sg = b["n"], b["sg"]
    if n + 1 >= len(rows):
        return None
    e, stop, target = rows[n + 1][1], b[stop_key], b["target"]
    risk = sg * (stop - e)
    if risk <= 0 or sg * (e - target) <= 0:
        return None
    end = min(len(rows) - 1, n + HS.MAX_AGE)
    for k in range(n + 1, end + 1):
        o, h, l = rows[k][1], rows[k][2], rows[k][3]
        if (sg == 1 and h >= stop) or (sg == -1 and l <= stop):
            fill = max(o, stop) if sg == 1 else min(o, stop)
            return {"exit": "stop", "r": round(max(-1.5, sg * (e - fill) / risk), 3)}
        if (sg == 1 and l <= target) or (sg == -1 and h >= target):
            return {"exit": "target", "r": round(sg * (e - target) / risk, 3)}
    return {"exit": "time", "r": round(max(-1.5, sg * (e - rows[end][4]) / risk), 3)}


def summarize(tr):
    tr = [x for x in tr if x]
    if not tr:
        return {"n": 0}
    rs = [x["r"] for x in tr]
    return {"n": len(tr), "target_pct": round(100 * sum(x["exit"] == "target" for x in tr) / len(tr), 1),
            "stop_pct": round(100 * sum(x["exit"] == "stop" for x in tr) / len(tr), 1),
            "avg_r": round(st.mean(rs), 2), "median_r": round(st.median(rs), 2),
            "win_pct": round(100 * sum(r > 0 for r in rs) / len(rs), 1)}


def _sets(rows_breaks):
    """Summaries per stop rule and subset."""
    res = {}
    for sk, name in (("stop_shoulder", "shoulder"), ("stop_neck", "neckline")):
        tr = [(b, trade(rows, b, sk)) for rows, b in rows_breaks]
        res[name] = {"all": summarize([x for _, x in tr]),
                     "top": summarize([x for b, x in tr if b["kind"] == "top"]),
                     "inverse": summarize([x for b, x in tr if b["kind"] == "inverse"]),
                     "reversal": summarize([x for b, x in tr if b["context"] == "reversal"]),
                     "continuation": summarize([x for b, x in tr if b["context"] == "continuation"]),
                     "early": summarize([x for b, x in tr if b["early"]]),
                     "confirmed": summarize([x for b, x in tr if not b["early"]])}
    return res


EX_DAYS = 100                # the page's "Inactive" section: every break alert of the last 100 days


def example_cards(rows, breaks, code, tf):
    """The latest break alerts of one series with their candles (left shoulder to 40 candles after the break) and
    their outcome with the stop beyond the right shoulder: what the watcher counts as a proper pattern."""
    out, since = [], (time.time() - EX_DAYS * 86400) * 1000
    for b in breaks:
        if b["bar_ms"] < since:
            continue
        res = trade(rows, b, "stop_shoulder")
        ls_ms = b["pts"]["ls"][0]
        a = next((k for k in range(len(rows)) if rows[k][0] >= ls_ms), 0)
        lo, hi = max(0, a - 15), min(len(rows), b["n"] + 31)
        out.append({"inst": code, "tf": tf, "kind": b["kind"], "context": b["context"], "early": b["early"], "pts": b["pts"],
                    "break_ms": b["bar_ms"], "price": b["price"], "neck": b["neck"], "target": b["target"],
                    "stop_shoulder": b["stop_shoulder"], "stop": b["stop_neck"], "outcome": res,
                    "bars": [[r[0], _r(r[1]), _r(r[2]), _r(r[3]), _r(r[4])] for r in rows[lo:hi]], "f": b.get("f", {})})
    return out


def backtest(log=print, strict=False):
    global HEAD_MIN, TROUGH_MAX
    hist, per, per_strict, series, examples = {}, {}, {}, {}, []
    for code, _ in INSTR:
        src, sym = source_for(code, log)
        if not src:
            continue
        for tf in TFS:
            rows = long_history(src, sym, tf, BT_BARS[tf])
            if len(rows) < REPLAY_W + 100:
                continue
            hist[(code, tf)] = rows
            br = replay_breaks(rows, code, tf)
            examples += example_cards(rows, br, code, tf)
            per.setdefault(tf, []).extend((rows, b) for b in br)
            series[f"{code}:{tf}"] = dict(_sets([(rows, b) for b in br])["shoulder"]["all"], first_ms=rows[0][0], last_ms=rows[-1][0], bars=len(rows))
            log(f"stf backtest {code} {tf}: {len(rows)} candles, {len(br)} break alerts")
    if strict:                                                   # the daily page's shape limits, for comparison
        keep = HEAD_MIN, TROUGH_MAX
        HEAD_MIN, TROUGH_MAX = 0.2, 0.5
        try:
            for (code, tf), rows in hist.items():
                per_strict.setdefault(tf, []).extend((rows, b) for b in replay_breaks(rows, code, tf))
        finally:
            HEAD_MIN, TROUGH_MAX = keep
    out = {"generated_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "method": "replay", "series": series, "tf": {},
           "limits": {"stf": {"head_min": HEAD_MIN, "trough_max": TROUGH_MAX}, "strict": {"head_min": 0.2, "trough_max": 0.5}},
           "bars": {tf: BT_BARS[tf] for tf in TFS}}
    for tf in TFS:
        if tf in per:
            out["tf"][tf] = _sets(per[tf])
            out["tf"][tf]["features"] = feature_study(per[tf])
            if tf in per_strict:
                out["tf"][tf]["strict"] = {k: v["all"] for k, v in _sets(per_strict[tf]).items()}
    out["features"] = {"all": feature_study([x for tf in per for x in per[tf]]), "labels": FEATURES}
    save_json(BTSTATS, out)
    save_json(EXAMPLES, {"generated_utc": out["generated_utc"], "examples": examples})
    for tf, T in out["tf"].items():
        for sk in ("shoulder", "neckline"):
            a = T[sk]["all"]
            log(f"stf backtest {tf} stop {sk}: n={a.get('n')} target {a.get('target_pct')}% stopped {a.get('stop_pct')}% avg {a.get('avg_r')}R median {a.get('median_r')}R")
    return out


# ------------------------------------------------------------------ alerts
TF_NAME = {"15m": "15-min", "1h": "1-hour", "4h": "4-hour", "1d": "daily"}


def fmt(x):
    if x is None:
        return "—"
    return f"{x:,.2f}" if x >= 100 else f"{x:,.4f}" if x >= 1 else f"{x:.6g}"


def alert_text(ev):
    name = dict(INSTR)[ev["inst"]]
    kind = "Head & shoulders TOP (bearish)" if ev["kind"] == "top" else "INVERSE head & shoulders (bullish)"
    st_ = LABEL.get(ev["status"], ev["status"])
    line = f"{name} {TF_NAME[ev['tf']]}: {kind}, {ev['context']}\n{st_} at {fmt(ev['price'])}"
    if ev["status"] in ("forming", "near_neckline", "broken", "retest"):
        line += f"\nNeckline {fmt(ev['neck'])} · target {fmt(ev['target'])}"
        line += f"\nStop beyond the right shoulder {fmt(ev.get('stop_shoulder'))} (tight: {fmt(ev['stop'])})"
        if ev.get("rs_confirmed") is False and ev["status"] == "broken":
            line += "\nEarly break: the right shoulder is not confirmed yet"
    return line


def send_alerts(events, log=print, text=alert_text):
    if not events:
        return 0
    try:
        import alerts
        cred = alerts.read_cred()
    except Exception as e:  # noqa: BLE001
        log(f"stf: alerts unavailable ({type(e).__name__})")
        return 0
    if not cred:
        return 0
    n = 0
    for ev in events[:10]:
        try:
            alerts.send(*cred, "Bee's STF HNS\n" + text(ev) + "\nhttps://beesells.xyz/#stf")
            n += 1
        except Exception as e:  # noqa: BLE001
            log(f"stf: telegram send failed ({type(e).__name__})")
            break
    if len(events) > 10:
        try:
            alerts.send(*cred, f"Bee's STF HNS: {len(events) - 10} more updates on https://beesells.xyz/#stf")
        except Exception:  # noqa: BLE001
            pass
    return n


# ------------------------------------------------------------------ one run
def run(log=print, now=None):
    now = now or datetime.now(timezone.utc)
    now_s = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    S = load_state()
    first_run = S["since"] is None
    S["since"] = S["since"] or now_s
    # a market or timeframe added later starts like a first run: what is already under way is learnt, not alerted, and
    # stays out of the live record (it was not seen before its break)
    had = S.pop("tf_since", None) or ("15m", "1h", "4h")
    seen = S.setdefault("seen", {} if first_run else {f"{code}:{tf}": S["since"] for code, _ in INSTR for tf in had})
    out = {"generated_utc": now_s, "instruments": [], "tfs": list(TFS), "series": {}, "active": [], "labels": LABEL,
           "rules": {"p_sizes": list(P_SIZES), "span": SPAN, "near": HS.NEAR, "fail": HS.FAIL, "max_wait": HS.MAX_WAIT,
                     "max_age": HS.MAX_AGE, "retest": HS.RETEST,
                     "shape": {tf: {"shoulder_min": TF_RULES.get(tf, {}).get("SHOULDER_MIN", SHOULDER_MIN),
                                    "time_ratio": list(TF_RULES.get(tf, {}).get("TIME_RATIO", TIME_RATIO))} for tf in TFS}}}
    new_events, problems, candles, found = [], [], {}, {}
    for code, name in INSTR:
        src, sym = source_for(code, log)
        out["instruments"].append({"code": code, "name": name, "source": SOURCE_NAME.get(src), "symbol": sym, "ok": bool(src)})
        if not src:
            problems.append(f"{code}: no data source")
            continue
        found[code] = (src, sym)
        for tf in TFS:
            try:
                rows = klines(src, sym, tf)
            except Exception as e:  # noqa: BLE001
                problems.append(f"{code} {tf}: {type(e).__name__}")
                continue
            if len(rows) < MIN_BARS.get(tf, 300):
                problems.append(f"{code} {tf}: only {len(rows)} candles")
                continue
            candles[code, tf] = rows
            t, o, h, l, c = _series(rows)
            with rules(tf):
                active = scan(t, o, h, l, c)
                evs = update_log(S, code, tf, t, o, h, l, c, active, now_s)
            if f"{code}:{tf}" not in seen:
                seen[f"{code}:{tf}"] = now_s
                for k in {x["key"] for x in evs if x["status"] not in ("forming", "near_neckline")}:
                    S["patterns"][k]["backfill"] = True
                evs = [] if not first_run else evs
            new_events += evs
            out["active"] += [row(code, tf, t, o, h, l, c, p, s_) for p, s_ in active]
            first = max(0, len(c) - CHART_BARS) if CHART_ALL or active else len(c)
            out["series"].setdefault(code, {})[tf] = {"last_ms": t[-1], "close": c[-1],
                                                       "bars": [[t[k], _r(o[k]), _r(h[k]), _r(l[k]), _r(c[k])] for k in range(first, len(c))]}
    S["events"] = (S["events"] + new_events)[-2000:]
    # keep settled patterns for the record; trim the oldest settled beyond 3,000
    settled = sorted((k for k, e in S["patterns"].items() if not e.get("open")), key=lambda k: S["patterns"][k].get("end_ms") or 0)
    for k in settled[:-3000]:
        del S["patterns"][k]
    save_json(STATE, S)
    order = {"retest": 0, "broken": 1, "near_neckline": 2, "forming": 3, "pattern": 4, "after_break": 5}
    tfo = {tf: k for k, tf in enumerate(TFS)}
    out["active"].sort(key=lambda r: (order.get(r["status"], 9), tfo[r["tf"]], r["inst"]))
    out["events"] = S["events"][-300:][::-1]
    out["record"] = {"since": S["since"], "by_tf": record(S)}
    try:
        with open(BTSTATS) as f:
            out["backtest"] = json.load(f)
    except (OSError, ValueError):
        out["backtest"] = None
    out["problems"] = problems
    save_json(OUT, out)
    # the first run only learns what is already there: no alert flood for patterns that were already under way
    sent = 0 if first_run else send_alerts(new_events, log)
    # the patterns Bilal draws himself (bin/my_hns.json), scored on the same candles; never allowed to stop the watcher
    try:
        mine = [] if not DRAWN else MINE.update(candles, lambda code, tf, n: long_history(*found[code], tf, n), now_s, log)
        if mine:
            sent += send_alerts(mine, log, lambda i: MINE.alert_text(i, fmt))
    except Exception as e:  # noqa: BLE001
        log(f"my_hns: failed ({type(e).__name__}: {e})")
    log(f"stf: {len(out['active'])} active, {len(new_events)} new events, {sent} alerts sent" + (f"; problems: {problems}" if problems else ""))
    return out


def probe(log=print):
    for code, name in INSTR:
        src, sym = source_for(code, log)
        log(f"{code} {name}: {src} {sym}")
        if not src:
            continue
        for tf in TFS:
            with rules(tf):
                rows = klines(src, sym, tf)
                t, o, h, l, c = _series(rows)
                f = lambda ms: datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%m-%d %H:%M")  # noqa: E731
                log(f"  {tf}: {len(rows)} candles {f(t[0])} .. {f(t[-1])} close {c[-1]}")
                for P in P_SIZES:
                    for p in find(h, l, c, P):
                        log(f"    P{P} {p['kind']:7s} {p['context']:12s} LS {f(t[p['lsh']])} {fmt((h if p['sg'] == 1 else l)[p['lsh']])}"
                            f" H {f(t[p['hd']])} {fmt((h if p['sg'] == 1 else l)[p['hd']])} RS {f(t[p['rsh']])} {fmt((h if p['sg'] == 1 else l)[p['rsh']])}"
                            f" neck {fmt(HS.neck(p, p['t1']))}->{fmt(HS.neck(p, p['t2']))} exit {exit_reason(p, h, l, c, len(c) - 1)[0]}")
                for p, s in scan(t, o, h, l, c):
                    log(f"    ACTIVE {p['kind']} {s['status']} neck {fmt(s['neck'])} target {fmt(s['target'])}")


if __name__ == "__main__":
    if "--probe" in sys.argv:
        probe()
    elif "--backtest" in sys.argv:
        backtest()
    else:
        run()
