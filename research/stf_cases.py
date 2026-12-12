"""Bilal's reference trades, checked against the watcher's current rules (per timeframe, TF_RULES) on Binance candles.

For each case: the highest high (top) in the head window, whether the watcher's own rules produce a break alert for a
head there, and the closest-to-passing layouts with every rule they fail. Read-only. Usage: python3 research/stf_cases.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import stf_lab as L  # noqa: E402
import stf_ref as R  # noqa: E402

S, HS = L.S, L.HS
# (market, timeframe, head window from, to (UTC), what Bilal showed). Earlier cases (silver/gold Oct-Nov 2026) are
# recorded in git history and the BEESELLS project notes.
CASES = [
    ("NAS100", "1h", "2026-12-03 00:00", "2026-12-04 08:00", "NAS100 1h top, head 3-4 Dec (~27,700 on US100), retesting now"),
    ("NAS100", "15m", "2026-12-03 00:00", "2026-12-04 08:00", "NAS100 15m top, head 3-4 Dec"),
    ("NAS100", "4h", "2026-12-03 00:00", "2026-12-04 08:00", "NAS100 4h top, head 3-4 Dec"),
    ("NAS100", "1h", "2026-11-12 00:00", "2026-11-14 00:00", "NAS100 1h top, head 12-13 Nov (~28,600), pink rising neckline"),
    ("NAS100", "1h", "2026-11-25 00:00", "2026-11-26 06:00", "NAS100 1h inverse, head 25 Nov (~25,000)"),
]


# Bilal's drawn layouts: (market, tf, kind, left-shoulder window, head window, right-shoulder window, label); each point is
# the extreme candle in its window, the neckline runs through the extremes between them (as the watcher draws it)
LAYOUTS = [
    ("BTC", "1h", "inverse", ("2026-12-11 00:00", "2026-12-11 09:00"), ("2026-12-11 10:00", "2026-12-11 16:00"), ("2026-12-11 16:00", "2026-12-11 23:00"), "BTC 1h inverse 10-12 Dec as drawn"),
    ("NAS100", "1h", "top", ("2026-12-01 00:00", "2026-12-02 23:00"), ("2026-12-03 00:00", "2026-12-04 08:00"), ("2026-12-09 12:00", "2026-12-10 23:00"), "NAS100 1h top 1-10 Dec as drawn"),
    ("NAS100", "1h", "top", ("2026-11-09 00:00", "2026-11-11 00:00"), ("2026-11-12 00:00", "2026-11-14 00:00"), ("2026-11-18 12:00", "2026-11-19 23:00"), "NAS100 1h top 9-19 Nov as drawn"),
    ("NAS100", "1h", "inverse", ("2026-11-24 00:00", "2026-11-24 23:00"), ("2026-11-25 00:00", "2026-11-26 06:00"), ("2026-11-26 06:00", "2026-11-27 23:00"), "NAS100 1h inverse 24-27 Nov as drawn"),
]


def layout(rows, tf, kind, lw, hw, rw, what, P=5):
    t, o, h, l, c = S._series(rows)
    sg = 1 if kind == "top" else -1
    X, Y = (h, l) if sg == 1 else (l, h)
    pick = lambda w: max([k for k in range(len(t)) if w[0] <= L.utc(t[k]) <= w[1]], key=lambda k: sg * X[k])  # noqa: E731
    lsh, hd, rsh = pick(lw), pick(hw), pick(rw)
    lo = lambda k: sg * Y[k]  # noqa: E731
    t1, t2 = min(range(lsh + 1, hd), key=lo), min(range(hd + 1, rsh), key=lo)
    m = (Y[t2] - Y[t1]) / (t2 - t1)
    H = sg * (X[hd] - (Y[t1] + m * (hd - t1)))
    p = {"kind": kind, "sg": sg, "P": P, "lsh": lsh, "hd": hd, "rsh": rsh, "t1": t1, "t2": t2, "m": m, "b": Y[t1] - m * t1,
         "height": H, "known": rsh + P, "context": "reversal"}
    with S.rules(tf):
        f = R.fails(p, h, l, c)
    swing = max(k for k in range(1, 30) if all(sg * X[rsh] >= sg * X[j] for j in range(max(0, rsh - k), min(len(X), rsh + k + 1))))
    print(f"\n== {what}: LS {L.utc(t[lsh])[5:]} {X[lsh]} | H {L.utc(t[hd])[5:]} {X[hd]} | RS {L.utc(t[rsh])[5:]} {X[rsh]} | neck {Y[t1]}@{L.utc(t[t1])[5:]} -> {Y[t2]}@{L.utc(t[t2])[5:]} | height {H:.4g}")
    print(f"   shape: {'; '.join(f) or 'passes'}; the right shoulder is a {swing}-candle swing (the watcher uses 5 and 10)")
    print(f"   last close {c[-1]} at {L.utc(t[-1])}; extreme since the head: high {max(h[hd:])} / low {min(l[hd:])}")
    for i in range(p["known"], min(len(c), rsh + HS.MAX_WAIT + 2)):
        st = HS.state(p, o, h, l, c, i)
        if st is None:
            print(f"   {L.utc(t[i])}: no longer valid (right shoulder taken out, or expired)")
            break
        if st["brk"] is not None:
            b = {"n": i, "kind": kind, "sg": sg, "target": st["target"], "stop_shoulder": X[rsh],
                 "stop_neck": st["neck"] + sg * HS.FAIL * H}
            tr = S.trade(rows, b, "stop_shoulder") if i + 1 < len(rows) else None
            print(f"   close through the neckline {L.utc(t[st['brk']])}, alert would be {L.utc(t[i])} ({st['status']}), target {st['target']:.6g}"
                  f" -> {tr and (tr['exit'], tr['r'])}")
            break
    else:
        print("   no close through the neckline yet")


def main():
    cache = {}
    for code, tf, a, b, what in CASES:
        if (code, tf) not in cache:
            cache[(code, tf)] = L.history(code, tf, log=lambda *x: None)[0]
        rows = cache[(code, tf)]
        t, o, h, l, c = S._series(rows)
        idx = [k for k in range(len(t)) if a <= L.utc(t[k]) <= b]
        print(f"\n== {code} {tf}: {what}")
        if not idx:
            print("   no candles in that window")
            continue
        top = max(idx, key=lambda k: h[k])
        print(f"   highest high {h[top]} at {L.utc(t[top])}; window low {min(l[k] for k in idx)}")
        with S.rules(tf):
            br = [x for x in L.direct_breaks(rows) if a <= L.utc(x["head_ms"]) <= b]
            for x in br:
                tr = S.trade(rows, x, "stop_shoulder")
                print(f"   CAUGHT {x['kind']} head {L.utc(x['head_ms'])} break alert {L.utc(x['bar_ms'])} -> {tr and (tr['exit'], tr['r'])}")
            if not br:
                cands = []
                for P in (2, 3, 5, 10):
                    for sg, X, Y in ((1, h, l), (-1, l, h)):
                        pk = HS.pivots(X, P, sg == 1)
                        for j, hd in enumerate(pk):
                            if not a <= L.utc(t[hd]) <= b:
                                continue
                            for lsh in pk[max(0, j - 4):j]:
                                for rsh in pk[j + 1:j + 4]:
                                    if max(sg * X[k] for k in range(lsh, rsh + 1)) > sg * X[hd] or hd - lsh < 2 or rsh - hd < 2:
                                        continue
                                    lo = (lambda k: Y[k]) if sg == 1 else (lambda k: -Y[k])
                                    t1, t2 = min(range(lsh + 1, hd), key=lo), min(range(hd + 1, rsh), key=lo)
                                    m = (Y[t2] - Y[t1]) / (t2 - t1)
                                    H = sg * (X[hd] - (Y[t1] + m * (hd - t1)))
                                    if H <= 0:
                                        continue
                                    p = {"sg": sg, "lsh": lsh, "hd": hd, "rsh": rsh, "m": m, "b": Y[t1] - m * t1, "height": H}
                                    f = R.fails(p, h, l, c)
                                    cands.append((len(f), P, sg, lsh, hd, rsh, t1, t2, H, f))
                seen = set()
                for n, P, sg, lsh, hd, rsh, t1, t2, H, f in sorted(cands, key=lambda x: x[0]):
                    if (lsh, hd, rsh) in seen:
                        continue
                    seen.add((lsh, hd, rsh))
                    X, Y = (h, l) if sg == 1 else (l, h)
                    print(f"   P{P} {'top' if sg == 1 else 'inverse'} LS {L.utc(t[lsh])[5:]} {X[lsh]} H {L.utc(t[hd])[5:]} {X[hd]} RS {L.utc(t[rsh])[5:]} {X[rsh]}"
                          f" neck {Y[t1]}@{L.utc(t[t1])[5:]}->{Y[t2]}@{L.utc(t[t2])[5:]} H {H:.3g}: {'; '.join(f) or 'passes shape rules'}")
                    if len(seen) >= 5:
                        break


if __name__ == "__main__":
    main()
    for code, tf, kind, lw, hw, rw, what in LAYOUTS:
        layout(L.history(code, tf, log=lambda *x: None)[0], tf, kind, lw, hw, rw, what)
