"""
Bee's own head-and-shoulders patterns: the ones Bilal draws by eye on his charts (bin/my_hns.json), followed on closed
candles to their outcome. Called by every bin/stf_hns.py run (5 minutes). Python 3.9 stdlib only.

The watcher (stf_hns.py) decides what is a pattern by its own rules; here the shape, neckline and target are his, and
this file only keeps score. The rules are fixed and the same for every entry:
  before the break  the right shoulder is still forming: its extreme may grow, up to the head
    void            price passes the head
    expired         no break within WAIT candles of being recorded
  broken            first candle CLOSE through his neckline (extended); the stop is set STOP_OFF beyond the shoulder
  target            price touches his target          } both inside one candle counts as failed: the order
  failed            price passes the stop            } they came in is not knowable from that candle
  there is no time limit after the break.
Result in R: from the break candle's close to the target or the stop, before costs.

Entries are counted separately by when they were recorded: "before_break" and "after_break" were on record before the
outcome and make the hit rate; "after_outcome" patterns were shown once they had played out, so they are listed but
never counted (winners are easier to spot looking back).

Gold levels are OANDA's (Binance's perpetual ran a steady 0.14% above it on 15 Dec 2026). NAS100 levels are US100 points; candles are Binance's QQQ perpetual times a fixed scale (my_hns.json), so levels are
approximate. NAS100, gold and silver candles from the weekend, when his broker's chart is closed, are ignored, and
their necklines are extended in trading time, as his chart draws them.
"""
import hashlib
import json
import os
from datetime import datetime, timezone

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
CFG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "my_hns.json")
STATE = os.path.join(ROOT, "data", "my_hns_state.json")
OUT = os.path.join(ROOT, "web_export", "my_hns.json")
STEP = {"15m": 900_000, "1h": 3_600_000, "4h": 14_400_000, "1d": 86_400_000}
HOUR, WEEK = 3_600_000, 7 * 86_400_000
WEEKEND = {"NAS100", "XAU", "XAG"}       # his chart is closed Friday 22:00 to Sunday 23:00 UTC
CLOSE_AT, CLOSED = (24 + 22) * HOUR, 49 * HOUR    # the Unix epoch was a Thursday: Friday 22:00 is 46 hours into the week
STOP_OFF = 0.001                         # his rule: stops sit slightly beyond the level
WAIT = 100
LEAD, TAIL, MAX_BARS = 20, 20, 600       # candles on the page's chart
VERSION = 1                              # raise when the rules change: every pattern is then scored again
SETTLED = ("target", "failed", "void", "expired")
COUNTED = ("before_break", "after_break")


def ms(s):
    return int(datetime.fromisoformat(s).replace(tzinfo=timezone.utc).timestamp() * 1000)


def is_open(inst, t):
    return inst not in WEEKEND or not CLOSE_AT <= t % WEEK < CLOSE_AT + CLOSED


def trading_ms(inst, t):
    """Time with the weekend closures taken out."""
    if inst not in WEEKEND:
        return t
    return t - (t // WEEK) * CLOSED - min(max(t % WEEK - CLOSE_AT, 0), CLOSED)


def neck(e, t):
    (a, y1), (b, y2) = ((trading_ms(e["inst"], ms(x[0])), x[1]) for x in e["neck"])
    return y1 + (y2 - y1) * (trading_ms(e["inst"], t) - a) / (b - a)


def follow(e, rows):
    """Score one pattern on closed candles [(open_ms, o, h, l, c, ...)] in his chart's units."""
    sg = 1 if e["kind"] == "top" else -1
    far = lambda r: r[2] if sg == 1 else r[3]      # noqa: E731 - the side of the head
    near = lambda r: r[3] if sg == 1 else r[2]     # noqa: E731 - the side of the target
    start, logged, step = ms(e["start"]), ms(e["logged"]), STEP[e["tf"]]
    rs, head, waited = e["rs"][1], e["head"][1], 0
    s = {"status": "forming", "rs": rs, "stop": None, "break_ms": None, "entry": None, "end_ms": None, "r": None,
         "best": None, "best_ms": None, "progress": None}
    for r in rows:
        if r[0] < start or not is_open(e["inst"], r[0]):
            continue
        if s["status"] == "forming":
            if sg * (far(r) - head) > 0:
                s.update(status="void", end_ms=r[0])
                break
            rs = max(rs, r[2]) if sg == 1 else min(rs, r[3])
            s["rs"] = rs
            if sg * (neck(e, r[0]) - r[4]) > 0:
                s.update(status="broken", break_ms=r[0], entry=r[4], stop=rs * (1 + sg * STOP_OFF), best=near(r), best_ms=r[0])
                if sg * (e["target"] - near(r)) >= 0:      # the break candle itself reached the target: no trade was possible
                    s.update(status="target", end_ms=r[0], r=0.0)
                    break
                continue
            waited += r[0] >= logged
            if waited >= WAIT:
                s.update(status="expired", end_ms=r[0])
                break
            continue
        if sg * (s["best"] - near(r)) > 0:
            s["best"], s["best_ms"] = near(r), r[0]
        if sg * (far(r) - s["stop"]) >= 0:
            s.update(status="failed", end_ms=r[0], r=-1.0)
            break
        if sg * (e["target"] - near(r)) >= 0:
            s.update(status="target", end_ms=r[0], r=sg * (s["entry"] - e["target"]) / (sg * (s["stop"] - s["entry"])))
            break
    if s["break_ms"] is not None:
        full = neck(e, s["break_ms"]) - e["target"]
        s["progress"] = round(max(0.0, min(1.0, (neck(e, s["break_ms"]) - s["best"]) / full)), 3)
    s["step"] = step
    return s


def key(e, scale):
    return hashlib.sha256(json.dumps([VERSION, scale, {k: e[k] for k in sorted(e) if k != "note"}], sort_keys=True).encode()).hexdigest()[:16]


def first_ms(e):
    pts = [e[k][0] for k in ("ls", "head", "rs") if e.get(k)] + [x[0] for x in e["neck"]] + [e["start"]]
    return min(ms(p) for p in pts if ms(p) <= ms(e["start"])) - LEAD * STEP[e["tf"]]


def rec(e, rows, scale):
    """Everything the page shows for one pattern."""
    d = lambda v: None if v is None else round(v, 1 if abs(v) >= 1000 else 3)   # noqa: E731
    s = follow(e, rows)
    a, z = first_ms(e), (s["end_ms"] + TAIL * STEP[e["tf"]]) if s["end_ms"] else rows[-1][0]
    bars = [[r[0]] + [d(x) for x in r[1:5]] for r in rows if a <= r[0] <= z and is_open(e["inst"], r[0])][-MAX_BARS:]
    at = s["end_ms"] or rows[-1][0]
    n0 = ms(e["neck"][0][0])
    out = {k: e[k] for k in ("id", "inst", "tf", "kind", "recorded", "target")}
    out.update(note=e.get("note"), logged_ms=ms(e["logged"]), status=s["status"], rs=d(s["rs"]), stop=d(s["stop"]),
               stop_plan=d(s["rs"] * (1 + (1 if e["kind"] == "top" else -1) * STOP_OFF)), break_ms=s["break_ms"], entry=d(s["entry"]),
               end_ms=s["end_ms"], r=None if s["r"] is None else round(s["r"], 2), best=d(s["best"]), best_ms=s["best_ms"],
               progress=s["progress"], close=d(rows[-1][4]), last_ms=rows[-1][0], neck=d(neck(e, at)), scaled=scale != 1,
               pts={"ls": [ms(e["ls"][0]), e["ls"][1]] if e.get("ls") else None, "head": [ms(e["head"][0]), e["head"][1]],
                    "rs": [ms(e["rs"][0]), e["rs"][1]], "t1": [n0, e["neck"][0][1]], "neck_now": [at, d(neck(e, at))]}, bars=bars)
    return out


def summary(items):
    out = {}
    for name, keep in (("counted", COUNTED), ("shown_after", ("after_outcome",))):
        x = [i for i in items if i["recorded"] in keep]
        n = lambda *st: sum(1 for i in x if i["status"] in st)   # noqa: E731
        hit, fail = n("target"), n("failed")
        out[name] = {"patterns": len(x), "target": hit, "failed": fail, "void": n("void"), "expired": n("expired"),
                     "open": n("forming", "broken"), "hit_pct": round(100 * hit / (hit + fail), 1) if hit + fail else None}
    return out


def _load(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _save(path, d):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".tmp", "w") as f:
        json.dump(d, f, separators=(",", ":"))
    os.replace(path + ".tmp", path)


def update(candles, fetch, now_s, log=print, cfg=None):
    """candles: {(inst, tf): rows} from this run. fetch(inst, tf, n): up to n closed candles, for patterns that began
    earlier. Returns the stage changes to alert: never on a pattern's first sighting, and never for after_outcome."""
    C = cfg or _load(CFG, {"patterns": []})
    old, new, items, changes, problems = _load(STATE, {}), {}, [], [], []
    for e in C["patterns"]:
        scale = e.get("scale") or C.get("scale", {}).get(e["inst"], 1)      # an entry may carry its own: brokers differ by a few points
        k, prev = key(e, scale), old.get(e["id"])
        if prev and prev["key"] != k:
            prev = None
        if prev and prev["item"]["status"] in SETTLED:
            new[e["id"]] = prev
            items.append(prev["item"])
            continue
        try:
            rows = candles.get((e["inst"], e["tf"])) or []
            need = first_ms(e)
            if not rows or rows[0][0] > need:
                span = (rows[-1][0] if rows else ms(now_s.rstrip("Z"))) - need
                rows = fetch(e["inst"], e["tf"], span // STEP[e["tf"]] + 5)
            if not rows or rows[0][0] > ms(e["start"]):
                raise ValueError("history does not reach the pattern")
            it = rec(e, [(r[0],) + tuple(x * scale for x in r[1:5]) for r in rows], scale)
        except Exception as x:  # noqa: BLE001 - one bad entry must not stop the others, or the watcher
            problems.append(f"{e['id']}: {type(x).__name__}")
            if prev:
                new[e["id"]] = prev
                items.append(prev["item"])
            continue
        if prev and prev["item"]["status"] != it["status"] and it["recorded"] in COUNTED:
            changes.append(it)
        new[e["id"]] = {"key": k, "item": it}
        items.append(it)
    _save(STATE, new)
    order = {"broken": 0, "forming": 1}
    items.sort(key=lambda i: (order.get(i["status"], 2), -(i["end_ms"] or i["logged_ms"])))
    _save(OUT, {"generated_utc": now_s, "rules": {"stop_off_pct": STOP_OFF * 100, "wait": WAIT}, "summary": summary(items),
                "items": items, "problems": problems})
    log(f"my_hns: {len(items)} patterns, {sum(1 for i in items if i['status'] not in SETTLED)} open, {len(changes)} changes" +
        (f"; problems: {problems}" if problems else ""))
    return changes


TEXT = {"broken": "Neckline broken", "target": "Target reached", "failed": "Failed: past the right shoulder",
        "void": "Void: past the head before any break", "expired": "Expired: no break"}


def alert_text(i, fmt):
    kind = "head & shoulders TOP" if i["kind"] == "top" else "INVERSE head & shoulders"
    s = f"Your {i['inst']} {i['tf']} {kind}\n{TEXT.get(i['status'], i['status'])}"
    if i["status"] == "broken":
        return s + f" at {fmt(i['entry'])}\nTarget {fmt(i['target'])} · stop {fmt(i['stop'])}"
    return s + (f"\nResult {i['r']:+.2f}R before costs" if i["r"] is not None else "")
