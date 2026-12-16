"""Can the watcher find head and shoulders the way Bilal draws them, and do those trades pay? (read-only research)

Bilal's own patterns (bin/my_hns.json) are mostly missed by the live watcher. This tests the likely reasons, one added
at a time, on the same history and with the same trade as research/stf_lab.py (entry at the next open after the first
close through the neckline, measured target, stop beyond the right shoulder):

  live       the live rules
  pre        + the neckline may also start at the swing low BEFORE the left shoulder (tops; inverse: the high), his way
  weekend    live rules, with NAS100, gold and silver weekend candles removed (his broker's chart has none)
  swings     the shoulders may be any swing beside the head, not only the next one (small wiggles between no longer
             hide a wide pattern); live limits otherwise
  wide       swings + up to 350 candles wide (live 200), 80 candles from right shoulder to break (live 40)
  wide_pre   wide + his neckline start
  shoulders  wide_pre + shoulders >= 35% of the height, time ratio 0.3-3, on every timeframe
  bee        shoulders + weekend candles removed: everything above together
  bee_dip    bee, and the neckline may skip one brief dip: at most 2 closes beyond the line, by at most 15% of the height
             (as Bilal drew BTC's 7-14 Dec top)

These nine were fixed before the first run. Guards: earlier two thirds vs last third of each history; the standard
error; and what share of Bilal's own patterns each variant finds. His patterns are in the test history too, so finding
them is a check that the rule matches his eye, not evidence that it pays.

Two exits: 'R' closes after 60 candles like the live backtest; 'patient' allows 300 (his 1h patterns often need more).
'net' is R after 0.10% of the price for getting in and out (0.05% each way, the fee bin/plans.py assumes for a limit
fill); the lab's and the page's R figures are before costs.
Part 2 measures each of his drawings against every live limit: the exact reason each one is refused.
Writes data/stf_neck.json. Usage: python3 research/stf_neck.py [--report]
"""
import bisect
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import stf_lab as L  # noqa: E402  (adds bin/ to the path)
import my_hns as M  # noqa: E402

S, HS = L.S, L.HS
OUT = os.path.join(S.ROOT, "data", "stf_neck.json")
LOOSE = {"SHOULDER_MIN": 0.35, "TIME_RATIO": (0.3, 3.0)}
VARIANTS = [  # name, search, neckline starts, weekend candles kept, may skip a dip, limits, MAX_WAIT
    ("live", "next", ("mid",), True, False, {}, 40),
    ("pre", "next", ("mid", "pre"), True, False, {}, 40),
    ("weekend", "next", ("mid",), False, False, {}, 40),
    ("swings", "any", ("mid",), True, False, {}, 40),
    ("wide", "any", ("mid",), True, False, {"SPAN": 350}, 80),
    ("wide_pre", "any", ("mid", "pre"), True, False, {"SPAN": 350}, 80),
    ("shoulders", "any", ("mid", "pre"), True, False, {"SPAN": 350, **LOOSE}, 80),
    ("bee", "any", ("mid", "pre"), False, False, {"SPAN": 350, **LOOSE}, 80),
    ("bee_dip", "any", ("mid", "pre"), False, True, {"SPAN": 350, **LOOSE}, 80),
]
COST = 0.001                 # in and out, share of the price
CROSS = 0.15                 # a neckline from before the left shoulder must hold: no close beyond it by more than this
Q, HEADS = 5, (10, 20)       # 'any' search: shoulders are 5-candle swings, the head a 10- or 20-candle swing
NEAR_LS, NEAR_RS = 14, 14    # swings tried on each side of the head


def line(kind, sg, P, lsh, hd, rsh, a, b, Y, X, h, l, c, pre, dip=False):
    """The pattern with its neckline through a and b, or None when it breaks a rule."""
    if b <= a:
        return None
    m = (Y[b] - Y[a]) / (b - a)
    H = sg * (X[hd] - (Y[a] + m * (hd - a)))
    if H <= 0 or (not pre and abs(Y[a] - Y[b]) > S.TROUGH_MAX * H):
        return None
    p = {"kind": kind, "sg": sg, "P": P, "lsh": lsh, "hd": hd, "rsh": rsh, "t1": a, "t2": b, "m": m, "b": Y[a] - m * a,
         "height": H, "known": rsh + P, "context": "reversal", "pre": pre}
    if not S.valid(p, h, l, c):
        return None
    if pre or dip:
        past = [x for x in (sg * (p["m"] * k + p["b"] - c[k]) for k in range(a, rsh + 1)) if x > 0]
        if any(x > CROSS * H for x in past) or (dip and len(past) > 2):
            return None
    return p


def find(rows, search, starts, dip):
    """Every pattern, earliest right shoulder first for each head. No look-ahead: a pattern is used from the candle its
    right shoulder is confirmed (its swing size later); the head is then confirmed too (checked)."""
    t, o, h, l, c = S._series(rows)
    out = []
    for kind, X, W, sg in (("top", h, l, 1), ("inverse", l, h, -1)):
        Y = W
        low = (lambda i, j: min(range(i, j), key=Y.__getitem__)) if sg == 1 else (lambda i, j: max(range(i, j), key=Y.__getitem__))
        for P in (S.P_SIZES if search == "next" else HEADS):
            q = P if search == "next" else Q
            side, heads = HS.pivots(X, q, sg == 1), HS.pivots(X, P, sg == 1)
            turns = HS.pivots(W, q, sg != 1) if "pre" in starts or dip else []
            at = {k: n for n, k in enumerate(side)}
            for hd in heads:
                n = at.get(hd)
                if n is None:
                    continue
                if search == "next":
                    lefts, rights = side[max(0, n - 2):n][::-1], side[n + 1:n + 2]
                else:
                    lefts, rights = side[max(0, n - NEAR_LS):n][::-1], side[n + 1:n + 1 + NEAR_RS]
                # the head is the extreme between the shoulders; each shoulder is the extreme on its own side of its trough
                ok_l = []
                for k in lefts:
                    if hd - k < 3 or sg * X[k] > sg * X[hd] or hd - k > S.SPAN:
                        if sg * X[k] > sg * X[hd]:
                            break
                        continue
                    a = low(k + 1, hd)
                    if search == "any" and any(sg * X[z] > sg * X[k] for z in range(k + 1, a)):
                        continue
                    ok_l.append((k, a))
                for r in rights:
                    if sg * X[r] > sg * X[hd]:
                        break
                    if r - hd < 3:
                        continue
                    if r - hd > S.SPAN:
                        break
                    b = low(hd + 1, r)
                    if search == "any" and any(sg * X[z] > sg * X[r] for z in range(b + 1, r)):
                        continue
                    for k, a in ok_l:
                        if r - k > S.SPAN:
                            continue
                        firsts = [(a, False)] if "mid" in starts else []
                        if "pre" in starts:
                            tn = bisect.bisect_left(turns, k)
                            if tn and k - turns[tn - 1] <= (r - k) // 2:
                                firsts.append((turns[tn - 1], True))
                        # the second point: the deepest point between head and right shoulder; with 'dip', the other swings there too
                        seconds = [(b, False)]
                        if dip:
                            seconds += [(x, True) for x in turns[bisect.bisect_right(turns, hd):bisect.bisect_left(turns, r)] if x != b]
                        p = next((x for x in (line(kind, sg, q, k, hd, r, f, e, Y, X, h, l, c, pre, d) for e, d in seconds for f, pre in firsts) if x), None)
                        if p:
                            p["known"] = max(r + q, hd + P)
                            out.append(p)
                            break
    return out


def breaks(rows, pats):
    """The first 'neckline broken' alert of each head (as stf_lab.direct_breaks)."""
    t, o, h, l, c = S._series(rows)
    best = {}
    for p in pats:
        ext = h if p["sg"] == 1 else l
        for i in range(p["known"], min(len(c), p["rsh"] + HS.MAX_WAIT + 2)):
            s = HS.state(p, o, h, l, c, i)
            if s is None:
                break
            if s["brk"] is not None:
                key = (p["kind"], p["hd"])
                if s["status"] == "broken" and (key not in best or i < best[key]["n"]):
                    best[key] = {"n": i, "kind": p["kind"], "sg": p["sg"], "target": s["target"], "stop_shoulder": ext[p["rsh"]],
                                 "bar_ms": t[i], "head_ms": t[p["hd"]], "ls_ms": t[p["lsh"]], "rs_ms": t[p["rsh"]], "pre": p.get("pre", False),
                                 "width": p["rsh"] - p["lsh"], "neck": s["neck"]}
                break
    return sorted(best.values(), key=lambda b: b["n"])


def keep_weekdays(code, rows):
    return rows if code not in M.WEEKEND else [r for r in rows if M.is_open(code, r[0])]


def limits(tf, over, wait):
    for k, v in {**L.LIVE, **S.TF_RULES.get(tf, {}), **over}.items():
        setattr(S, k, v)
    HS.MAX_WAIT = wait


def refs():
    with open(M.CFG) as f:
        C = json.load(f)
    return C["patterns"], C.get("scale", {})


def caught(e, br):
    """His pattern: same market, timeframe and direction, the head within 6 candles of his, a break of its own."""
    hd = M.ms(e["head"][0])
    x = [b for b in br if b["kind"] == e["kind"] and abs(b["head_ms"] - hd) <= 6 * M.STEP[e["tf"]]]
    return x[0] if x else None


def evaluate(hist, log=print):
    mine, res = refs()[0], {}
    for name, search, starts, weekends, dip, over, wait in VARIANTS:
        t0, per, per_mk, ref = time.time(), {}, {}, {}
        for (code, tf), rows in hist.items():
            rows = rows if weekends else keep_weekdays(code, rows)
            limits(tf, over, wait)
            br = breaks(rows, find(rows, search, starts, dip))
            cut = rows[0][0] + L.SPLIT * (rows[-1][0] - rows[0][0])
            d = per.setdefault(tf, {k: [] for k in ("all", "early", "late", "patient", "patient_early", "patient_late", "net", "net_early", "net_late", "net_patient", "top", "inverse", "pre", "hit", "hit_patient")})
            for b in br:
                x = S.trade(rows, b, "stop_shoulder")
                age, HS.MAX_AGE = HS.MAX_AGE, 300
                y = S.trade(rows, b, "stop_shoulder")
                HS.MAX_AGE = age
                if not x:
                    continue
                half = "early" if b["bar_ms"] < cut else "late"
                for k in ("all", half, b["kind"]) + (("pre",) if b["pre"] else ()):
                    d[k].append(x["r"])
                entry = rows[b["n"] + 1][1]
                fee = COST * entry / abs(b["stop_shoulder"] - entry)
                for k in ("net", "net_" + half):
                    d[k].append(x["r"] - fee)
                d["net_patient"].append(y["r"] - fee)
                d["patient"].append(y["r"])
                d["patient_" + half].append(y["r"])
                d["hit"].append(x["exit"] == "target")
                d["hit_patient"].append(y["exit"] == "target")
                per_mk.setdefault(f"{code} {tf}", []).append(x["r"] - fee)
            for e in mine:
                if (e["inst"], e["tf"]) == (code, tf):
                    b = caught(e, br)
                    ref[e["id"]] = b and {"break": L.utc(b["bar_ms"]), "head": L.utc(b["head_ms"]), "target": round(b["target"], 4), "pre": b["pre"]}
        res[name] = {"tf": {tf: dict({k: L.stats(v) for k, v in d.items() if not k.startswith("hit")},
                                     **{k: round(100 * sum(d[k]) / len(d[k]), 1) if d[k] else None for k in ("hit", "hit_patient")})
                            for tf, d in per.items()}, "market": {k: L.stats(v) for k, v in per_mk.items()}, "refs": ref}
        log(f"neck {name}: {sum(1 for x in ref.values() if x)}/{len(ref)} of his found ({time.time() - t0:.0f}s)")
    limits("1h", {}, 40)
    return res


def diagnose(hist):
    """His drawings against each live limit, measured on the candles with HIS points and HIS neckline."""
    out, (mine, scale) = {}, refs()
    for e in mine:
        rows = hist.get((e["inst"], e["tf"]))
        if not rows or not e.get("ls"):
            continue
        rows = keep_weekdays(e["inst"], rows)
        k_, sg = e.get("scale") or scale.get(e["inst"], 1), 1 if e["kind"] == "top" else -1
        t, o, h, l, c = S._series(rows)
        X = h if sg == 1 else l
        idx = lambda s, w=3: max((i for i in range(len(t)) if abs(t[i] - M.ms(s)) <= w * M.STEP[e["tf"]]), key=lambda i: sg * X[i], default=None)  # noqa: B023, E731
        ls, hd, rs = idx(e["ls"][0]), idx(e["head"][0]), idx(e["rs"][0], 1)
        if None in (ls, hd, rs) or not ls < hd < rs:
            continue
        nk = lambda i: M.neck(e, t[i]) / k_  # noqa: B023, E731
        H = sg * (X[hd] - nk(hd))
        dl, dr = sg * (X[ls] - nk(ls)) / H, sg * (X[rs] - nk(rs)) / H
        limits(e["tf"], {}, 40)
        zone = lambda i: max(sg * c[j] for j in range(max(0, i - 2), min(len(c), i + 3)))  # noqa: B023, E731
        Y = l if sg == 1 else h
        prior = (sg * nk(hd) - min(sg * Y[j] for j in range(max(0, ls - 30), ls + 1))) / H
        v = {"width": rs - ls, "shoulder_l": dl, "shoulder_r": dr, "uneven": abs(dl - dr), "head_above": 1 - max(dl, dr),
             "time_ratio": (rs - hd) / (hd - ls), "neck_against": -sg * (nk(rs) - nk(ls)) / H, "prior": prior,
             "size": H / S.typical_range(h, l, c, hd)}
        side = [i for i in HS.pivots(X, 5, sg == 1) if ls <= i <= rs]
        bad = [n for n, x in (("width over 200", rs - ls > 200), ("width under 20", rs - ls < 20), ("shoulder too shallow", min(dl, dr) < S.SHOULDER_MIN),
                              ("shoulders uneven", abs(dl - dr) > S.SYM_MAX), ("head too flat", v["head_above"] < S.HEAD_MIN),
                              ("time ratio", not S.TIME_RATIO[0] <= v["time_ratio"] <= S.TIME_RATIO[1]), ("neckline slope", v["neck_against"] > S.NECK_AGAINST),
                              ("no prior move", prior < S.PRIOR_MIN), ("too small", v["size"] < S.ATR_MIN), ("head only a wick", zone(hd) <= max(zone(ls), zone(rs))),
                              ("swings between shoulder and head", len(side) > 4)) if x]
        out[e["id"]] = {"measure": {k: round(x, 2) for k, x in v.items()}, "swings": len(side), "refused_for": bad}
    return out


def report(R, log=print):
    log(f"=== STF neckline study {R['generated_utc']} ({R['minutes']} min)")
    f = lambda s: f"{s['avg_r']:+.2f}/{s['n']}" if s.get("n") else "-"  # noqa: E731
    for tf in L.BARS:
        log(f"--- {tf}: variant | trades | hit% | R (+-se) | earlier | later || patient: hit% R (+-se) earlier later || NET of costs: R (+-se) earlier later, patient || tops | inverse | his neckline start")
        for name, v in R["variants"].items():
            d = v["tf"].get(tf)
            if d and d["all"].get("n"):
                a, p = d["all"], d["patient"]
                log(f"{name:10s} {a['n']:5d} {d['hit']:5.1f} {a['avg_r']:+.3f} (+-{a['se'] or 0:.3f}) {f(d['early'])} {f(d['late'])} || "
                    f"{d['hit_patient']:5.1f} {p['avg_r']:+.3f} (+-{p['se'] or 0:.3f}) {f(d['patient_early'])} {f(d['patient_late'])} || "
                    f"NET {d['net']['avg_r']:+.3f} (+-{d['net']['se'] or 0:.3f}) {f(d['net_early'])} {f(d['net_late'])}, {f(d['net_patient'])} || {f(d['top'])} | {f(d['inverse'])} | {f(d['pre'])}")
    log("--- by market, NET R/trades: " + " | ".join(R["variants"]))
    for mk in sorted({k for v in R["variants"].values() for k in v["market"]}):
        log(f"{mk:10s} " + " | ".join(f(v["market"].get(mk, {})) for v in R["variants"].values()))
    log("--- his patterns found")
    for i in R["variants"]["live"]["refs"]:
        log(f"{i:20s} " + " ".join(f"{n}={'YES' if v['refs'].get(i) else 'no'}" for n, v in R["variants"].items()))
    b = R["variants"]["bee"]["refs"]
    log("bee details: " + json.dumps({k: v for k, v in b.items() if v}))
    log("--- his drawings against the live limits")
    for i, x in R["diagnosis"].items():
        log(f"{i:20s} {x['refused_for'] or 'passes every limit'} {json.dumps(x['measure'])} swings {x['swings']}")


def main(log=print):
    t0, hist = time.time(), {}
    for code, _ in S.INSTR:
        for tf in L.BARS:
            try:
                rows, _n = L.history(code, tf, log)
            except Exception as e:  # noqa: BLE001
                log(f"neck data {code} {tf}: failed ({type(e).__name__})")
                continue
            if rows and len(rows) > (120 if tf == "1d" else 300):
                hist[code, tf] = rows
                log(f"neck data {code} {tf}: {len(rows)} candles {L.utc(rows[0][0])} .. {L.utc(rows[-1][0])}")
    # the new search must give the live watcher's alerts when asked for the live rules
    for (code, tf), rows in hist.items():
        limits(tf, {}, 40)
        a = {(b["kind"], b["bar_ms"]) for b in breaks(rows, find(rows, "next", ("mid",), False))}
        b = {(b["kind"], b["bar_ms"]) for b in L.direct_breaks(rows)}
        if a != b:
            log(f"neck CHECK {code} {tf}: this search {len(a)}, the lab's {len(b)}, same {len(a & b)}")
    R = {"generated_utc": L.datetime.now(L.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "diagnosis": diagnose(hist)}
    S.save_json(OUT, dict(R, variants={}, minutes=0))
    R["variants"] = evaluate(hist, log)
    R["minutes"] = round((time.time() - t0) / 60, 1)
    S.save_json(OUT, R)
    report(R, log)
    return R


if __name__ == "__main__":
    if "--report" in sys.argv:
        with open(OUT) as f_:
            report(json.load(f_))
    else:
        main()
