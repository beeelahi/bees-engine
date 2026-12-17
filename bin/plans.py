"""
Trade plans: Bilal writes a plan in his own words on beesells.xyz (signed in), this reads it, shows back exactly how it
understood every step, sizes it from the most he is willing to lose, and -- once he confirms -- executes it on PAPER
against live prices, step by step: laddered entries, stop-loss, partial closes, re-entries, stop moves and the target.
(Python 3.9 stdlib only.)

Plan language (forgiving, case-insensitive; one instruction per line):
  BTC                                 market: BTC, ETH, SOL, NAS100 (US100/NAS), XAU (gold)
  CMP: 47650                          current price (a sanity check only)
  Step 1:                             steps run in order; a step that waits for a price holds up the steps after it
  Short between: 47800 (25%) ...      a ladder of limit orders (weights in %, equal if left out); "long"/"buy" too
  Stoploss: 49600                     the stop for the whole position
  Square 50% at 43,600                close part of the position when price gets there (also close/book/take profit)
  Move stoploss to: 48,500            from this step on the stop is here
  Size: 100%                          a later entry step's size, relative to what step 1 actually FILLED (default 100%)
  Target: 40,200  (or a zone: 39,980-40,020)   close everything there (just before the zone's near edge)
  Offset: 0.1%  (or Offset: 20)       orders sit this far BEFORE each level (entries, closes, target) so they fill as
                                      price gets there, and stops this far BEYOND it (default 0.1%)
  Keep unfilled orders                (optional) do not cancel earlier unfilled entries when a close level is reached
  Continue even if nothing to close   (optional) by default (Bilal, 12 Dec) a step after a partial close only runs if
                                      that close actually closed something; otherwise the plan ends there

How it is executed (paper): closed 1-minute candles from Hyperliquid (the venue for live trading later), checked every
10 seconds. Inside one candle the adverse side is assumed to come first (for a short: the high, so entries fill and the
stop is checked before any close or target on the low). Limit orders fill at their price, never better; the stop fills
at the stop or at the candle's open if it opened beyond it, plus slippage. Fees are an assumption shown on the page.

Sizing: every way the plan can unfold is played out (each entry step filled or not, stopped after any step, or the
target), and the size is the largest whose WORST outcome, fees and slippage included, is the loss Bilal set.

Channel: Supabase (the site's own accounts), table trade_plans (his rows) and plan_results (this engine's answers);
this engine signs in as a separate bot user whose rights come from public.plan_roles (see
supabase/migrations/20261212000000_trade_plans.sql). Credentials: ~/BinanceData/.plans_bot (mode 600), saved with
bin/plans_setup.py (hidden input). Nothing is live: mode 'paper' is the only mode the database accepts.
"""
import hashlib
import itertools
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
CRED = os.path.join(ROOT, ".plans_bot")
STATE = os.path.join(ROOT, "data", "plans_state.json")
AUTH_CFG = os.path.join(ROOT, "web", "auth.json")
HL_INFO = "https://api.hyperliquid.xyz/info"

MARKETS = {   # code -> Hyperliquid coin, words that name it, price decimals shown
    "BTC": ("BTC", ("BTC", "BITCOIN", "BTCUSDT", "BTCUSD"), 0),
    "ETH": ("ETH", ("ETH", "ETHER", "ETHEREUM", "ETHUSDT", "ETHUSD"), 1),
    "SOL": ("SOL", ("SOL", "SOLANA", "SOLUSDT", "SOLUSD"), 2),
    "NAS100": ("xyz:XYZ100", ("NAS100", "NAS", "US100", "NDX", "NASDAQ", "XYZ100", "USTEC"), 1),
    "XAU": ("xyz:GOLD", ("XAU", "XAUUSD", "GOLD"), 1),
}
FEE_MAKER = 0.0005     # assumed, per fill, as a fraction (0.05%): kept on the high side on purpose
FEE_TAKER = 0.0006     # stops and market closes
SLIPPAGE = 0.0005      # stops and market closes fill this much worse
OFFSET_PCT = 0.1       # default: orders 0.1% before each level (entries, closes, target), stops 0.1% beyond it
MAX_STEPS = 12
MAX_ORDERS = 20

NUM = r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?"


def num(s):
    return float(s.replace(",", ""))


def nums(s):
    return [num(x) for x in re.findall(NUM, s)]


# ------------------------------------------------------------------------------------------------ parsing
def parse(text):
    """Text -> {"plan": {...} or None, "errors": [...], "warnings": [...], "read": [(line, how it was read)]}."""
    errors, warnings, read = [], [], []
    lines = [ln.rstrip() for ln in str(text).replace("\r", "").split("\n")]
    market, side, cmp_, target, keep = None, None, None, None, False
    target_zone, offset, go_on = None, {"pct": OFFSET_PCT}, False
    blocks, cur, entry_mode = [], None, False

    def block():
        nonlocal cur
        if cur is None:
            cur = {"n": len(blocks) + 1, "items": []}
            blocks.append(cur)
        return cur

    for raw in lines:
        ln = raw.strip()
        if not ln:
            entry_mode = False
            continue
        lo = ln.lower()
        m = re.match(r"^step\s*(\d+)\s*[:.)-]?\s*(.*)$", lo)
        if m:
            cur = {"n": int(m.group(1)), "items": []}
            blocks.append(cur)
            entry_mode = False
            lo = m.group(2)
            ln = ln[len(ln) - len(m.group(2)):] if m.group(2) else ""
            if not lo:
                read.append((raw.strip(), f"start of step {m.group(1)}"))
                continue
            ln = f"[step {m.group(1)}] {ln}"
        for code, (_, words, _) in MARKETS.items():
            if market is None and re.search(r"(?<![a-z0-9])(" + "|".join(w.lower() for w in words) + r")(?![a-z0-9])", lo):
                market = code
        if re.search(r"\bcmp\b|current(ly)? price|\bprice now\b", lo) and nums(lo):
            cmp_ = nums(lo)[-1]
            read.append((ln, f"current price {cmp_:g} (a check only)"))
            continue
        if re.search(r"\b(continue|carry on|go on) even if\b|\bwithout a position\b", lo):
            go_on = True
            read.append((ln, "later steps run even if a close level is reached with nothing to close"))
            continue
        if re.search(r"\bkeep unfilled\b", lo):
            keep = True
            read.append((ln, "earlier unfilled entries stay open when a close level is reached"))
            continue
        moff = re.search(r"\boffset\b\s*[:=]?\s*(" + NUM + r")\s*(%)?", lo)
        if moff:
            offset = {"pct": num(moff.group(1))} if moff.group(2) else {"abs": num(moff.group(1))}
            read.append((ln, f"orders placed {moff.group(1)}{'%' if moff.group(2) else ''} before each level (stops: beyond it)"))
            continue
        if re.search(r"\btarget\b", lo):
            after = lo[re.search(r"\btarget\b", lo).end():]
            v = nums(after)
            zone = re.search(r"(" + NUM + r")\s*(?:-|–|—|to)\s*(" + NUM + r")", after)
            if zone and abs(num(zone.group(1)) - num(zone.group(2))) < 0.05 * max(num(zone.group(1)), 1):
                target_zone = sorted([num(zone.group(1)), num(zone.group(2))])
                target = None
                how = f"target zone {target_zone[0]:g}-{target_zone[1]:g}: everything is closed slightly before it"
                other = [x for x in v if x not in target_zone]
                if other:
                    warnings.append(f"The target line gives {', '.join(f'{x:g}' for x in other)} and the zone {target_zone[0]:g}-{target_zone[1]:g}. "
                                    f"The zone is used (closing slightly before it); write \"Target: <price>\" alone to use one price instead.")
                    how += f" ({', '.join(f'{x:g}' for x in other)} not used)"
                read.append((ln, how))
            elif v:
                target, target_zone = v[0], None
                how = f"final target {target:g}: everything is closed slightly before it"
                if len(v) > 1:
                    warnings.append(f"The target line also mentions {', '.join(f'{x:g}' for x in v[1:])}. "
                                    f"{target:g} (the first number) is used; write \"Target: <price>\" on its own to choose another.")
                    how += f" (also mentioned: {', '.join(f'{x:g}' for x in v[1:])}, not used)"
                read.append((ln, how))
            else:
                warnings.append(f"Target line without a price: \"{ln}\"")
            entry_mode = False
            continue
        mclose = re.search(r"\b(square|close|book|take profit|tp|exit)\b[^%\d]*(\d+(?:\.\d+)?)\s*%[^\d]*?\bat\b\s*(" + NUM + r")", lo)
        if mclose:
            pct, price = float(mclose.group(2)), num(mclose.group(3))
            block()["items"].append({"kind": "close", "pct": pct, "price": price})
            how = f"close {pct:g}% of the position at {price:g}"
            rest = lo[mclose.end():]
            if re.search(r"hedge|if you (like|want)|optional|can also", rest):
                warnings.append(f"Optional ideas in \"{ln}\" are not automated (only the {pct:g}% close at {price:g} is).")
                how += "; the optional ideas on this line are not automated"
            read.append((ln, how))
            entry_mode = False
            continue
        if re.search(r"stop\s*-?\s*loss|stoploss|\bsl\b|\bstop\b", lo) and nums(lo):
            price = nums(lo)[-1]
            moving = bool(re.search(r"\bmove|\bshift|\btrail|\bnew stop", lo))
            block()["items"].append({"kind": "stop", "price": price, "move": moving})
            read.append((ln, f"{'stop moves to' if moving else 'stop-loss'} {price:g}"))
            entry_mode = False
            continue
        msize = re.search(r"\bsize\b\s*[:=]?\s*(\d+(?:\.\d+)?)\s*%", lo)
        if msize:
            block()["items"].append({"kind": "size", "ratio": float(msize.group(1)) / 100})
            read.append((ln, f"this step's entries are {msize.group(1)}% of step 1's size"))
            continue
        mside = re.search(r"\b(short|sell|long|buy)\b", lo)
        if mside and not re.search(r"\b(square|close|book|take profit)\b", lo):
            s = "short" if mside.group(1) in ("short", "sell") else "long"
            if side and s != side:
                errors.append(f"The plan mixes long and short (\"{ln}\"). One direction per plan.")
            side = side or s
            entry_mode = True
            b = block()
            b["items"].append({"kind": "entries", "orders": []})
            rest = lo[mside.end():]
            for p, w in re.findall(r"(" + NUM + r")\s*(?:\(\s*(\d+(?:\.\d+)?)\s*%\s*\))?", rest):
                b["items"][-1]["orders"].append({"price": num(p), "w": float(w) if w else None})
            read.append((ln, f"{s} entries" + (" (prices follow)" if not b["items"][-1]["orders"] else "")))
            continue
        mo = re.match(r"^(" + NUM + r")\s*(?:\(\s*(\d+(?:\.\d+)?)\s*%\s*\))?\s*$", lo)
        if mo and entry_mode and cur and cur["items"] and cur["items"][-1]["kind"] == "entries":
            cur["items"][-1]["orders"].append({"price": num(mo.group(1)), "w": float(mo.group(2)) if mo.group(2) else None})
            read.append((ln, f"limit order at {num(mo.group(1)):g}" + (f", {mo.group(2)}% of the step" if mo.group(2) else "")))
            continue
        if re.search(r"\b(will|ideally|complete|expect|view|bias)\b", lo):
            read.append((ln, "a note (not an instruction)"))
            continue
        if nums(lo):
            warnings.append(f"Not understood, ignored: \"{ln}\"")
            read.append((ln, "NOT UNDERSTOOD (ignored)"))
        else:
            read.append((ln, "text (ignored)"))

    if not market:
        errors.append("No market found. Name it: BTC, ETH, SOL, NAS100 or XAU.")
    if not side:
        errors.append("No direction found: write \"Short ...\" or \"Long ...\" with the entry prices.")
    steps = []
    for b in blocks:
        ratio = next((it["ratio"] for it in b["items"] if it["kind"] == "size"), 1.0)
        bstop = [it for it in b["items"] if it["kind"] == "stop"]
        for it in b["items"]:
            if it["kind"] == "entries":
                if not it["orders"]:
                    errors.append(f"Step {b['n']}: entry prices are missing.")
                    continue
                ws = [o["w"] for o in it["orders"]]
                if all(w is None for w in ws):
                    ws = [100 / len(ws)] * len(ws)
                elif any(w is None for w in ws):
                    errors.append(f"Step {b['n']}: give every entry a % or none of them.")
                    continue
                if abs(sum(ws) - 100) > 0.5:
                    errors.append(f"Step {b['n']}: the entry weights add up to {sum(ws):g}%, not 100%.")
                    continue
                steps.append({"kind": "entries", "src": b["n"], "ratio": ratio,
                              "orders": [{"price": o["price"], "w": w / 100} for o, w in zip(it["orders"], ws)]})
            elif it["kind"] == "close":
                if not 0 < it["pct"] <= 100:
                    errors.append(f"Step {b['n']}: close {it['pct']:g}% is not between 0 and 100.")
                steps.append({"kind": "close", "src": b["n"], "price": it["price"], "pct": it["pct"] / 100})
        for it in bstop:
            steps.append({"kind": "stop", "src": b["n"], "price": it["price"]})
    # put each block's stop right after that block's entries, before anything that waits for price
    ordered = []
    for b in blocks:
        mine = [s for s in steps if s["src"] == b["n"]]
        ordered += [s for s in mine if s["kind"] == "entries"] + [s for s in mine if s["kind"] == "stop"] + [s for s in mine if s["kind"] == "close"]
    steps = ordered
    if len(steps) > MAX_STEPS or sum(len(s.get("orders", [])) for s in steps) > MAX_ORDERS:
        errors.append(f"Too many steps or orders (at most {MAX_STEPS} steps and {MAX_ORDERS} orders).")
    if not any(s["kind"] == "entries" for s in steps):
        errors.append("No entry orders found.")
    elif steps[0]["kind"] != "entries":
        errors.append("The plan must start with its entries.")
    if not any(s["kind"] == "stop" for s in steps):
        errors.append("No stop-loss found. Every plan needs one (\"Stoploss: <price>\").")
    elif steps and steps[0]["kind"] == "entries" and not any(s["kind"] == "stop" for s in steps[:2]):
        errors.append("The first entries need a stop-loss in the same step.")
    if target is None and target_zone:
        target = target_zone[1] if side == "short" else target_zone[0]      # the edge reached first
    if target is None:
        errors.append("No target found (\"Target: <price>\").")
    plan = None
    if not errors:
        plan = {"v": 2, "market": market, "side": side, "steps": steps, "target": target, "target_zone": target_zone,
                "keep_unfilled": keep, "continue_without_position": go_on, "offset": offset, "cmp": cmp_}
        errors += check(plan, warnings)
        if errors:
            plan = None
        else:
            place(plan)
    return {"plan": plan, "errors": errors, "warnings": warnings, "read": read}


def check(plan, warnings):
    """Price logic: entries between the stop and the target, closes on the profit side, and so on."""
    errors, sg = [], (-1 if plan["side"] == "short" else 1)      # sg: +1 long (profit when price rises)
    steps, stop, entries_seen = plan["steps"], None, []
    for i, s in enumerate(steps):
        if s["kind"] == "entries":
            entries_seen += [o["price"] for o in s["orders"]]
            st_ = stop                                           # the stop that guards these entries: one set later in
            for x in steps[i + 1:]:                              # the same stretch (before the next close) replaces it
                if x["kind"] == "close":
                    break
                if x["kind"] == "stop":
                    st_ = x["price"]
            if st_ is not None:
                bad = [o["price"] for o in s["orders"] if sg * (o["price"] - st_) <= 0]
                if bad:
                    errors.append(f"Step {s['src']}: entries {', '.join(f'{p:g}' for p in bad)} are on the wrong side of the stop {st_:g}.")
            bad = [o["price"] for o in s["orders"] if sg * (plan["target"] - o["price"]) <= 0]
            if bad:
                errors.append(f"Step {s['src']}: entries {', '.join(f'{p:g}' for p in bad)} are beyond the target {plan['target']:g}.")
        elif s["kind"] == "stop":
            stop = s["price"]
        elif s["kind"] == "close":
            worst_entry = min(entries_seen, key=lambda p: sg * p) if entries_seen else None   # nearest to the profit side
            if worst_entry is not None and sg * (s["price"] - worst_entry) <= 0:
                errors.append(f"Step {s['src']}: the close at {s['price']:g} is not on the profit side of the entries.")
            if sg * (plan["target"] - s["price"]) < 0:
                warnings.append(f"Step {s['src']}: the close at {s['price']:g} is beyond the target {plan['target']:g}; the target is reached first.")
    if plan.get("cmp") is not None:
        first = plan["steps"][0]["orders"]
        now_fill = [o["price"] for o in first if sg * (o["price"] - plan["cmp"]) > 0]
        if now_fill:
            warnings.append(f"With price at {plan['cmp']:g}, step 1 orders at {', '.join(f'{p:g}' for p in now_fill)} would fill at once "
                            f"(a {'buy' if sg == 1 else 'sell'} limit on the far side of the price).")
    return errors


# ------------------------------------------------------------------------------------------------ order prices
def place(plan):
    """Order prices: slightly BEFORE each level for entries, partial closes and the target (so they fill as price
    gets there), slightly BEYOND it for stops (room for a wick). 'level' is what Bilal wrote, 'px' the order."""
    sg = -1 if plan["side"] == "short" else 1
    dec = MARKETS[plan["market"]][2]
    off = plan.get("offset") or {"pct": OFFSET_PCT}

    for s in plan["steps"]:
        if s["kind"] == "entries":
            for o in s["orders"]:
                o["level"] = o.get("level", o["price"])
                d = off["abs"] if "abs" in off else o["level"] * off["pct"] / 100
                o["px"] = round(o["level"] + sg * d, dec)          # short sells a bit lower, long buys a bit higher
        elif s["kind"] == "close":
            s["level"] = s.get("level", s["price"])
            d = off["abs"] if "abs" in off else s["level"] * off["pct"] / 100
            s["px"] = round(s["level"] - sg * d, dec)              # short buys back a bit higher
        elif s["kind"] == "stop":
            s["level"] = s.get("level", s["price"])
            d = off["abs"] if "abs" in off else s["level"] * off["pct"] / 100
            s["px"] = round(s["level"] - sg * d, dec)              # short: stop a bit above the level
    plan["target_level"] = plan.get("target_level", plan["target"])
    d = off["abs"] if "abs" in off else plan["target_level"] * off["pct"] / 100
    plan["target_px"] = round(plan["target_level"] - sg * d, dec)
    return plan


# ------------------------------------------------------------------------------------------------ sizing
def _entry_steps(plan):
    return [i for i, s in enumerate(plan["steps"]) if s["kind"] == "entries"]


def play(plan, q, fills, upto, end, fee_m=FEE_MAKER, fee_t=FEE_TAKER, slip=SLIPPAGE):
    """P&L of one path for step-1 size q. fills[k] = how many orders of entry step k fill (they fill nearest first,
    as price moves to them). Later entry steps are sized from what the first entry step actually filled. A close
    level reached with nothing to close ends the plan (unless the plan says to carry on).
    Returns (pnl, max_notional, story, ended_early)."""
    sg = -1 if plan["side"] == "short" else 1
    pos, cost, pnl, stop, max_not, story, k, base = 0.0, 0.0, 0.0, None, 0.0, [], 0, None
    steps = plan["steps"]
    for i, s in enumerate(steps[:upto]):
        if s["kind"] == "entries":
            n = fills[k]
            orders = sorted(s["orders"], key=lambda o: -sg * o["px"])           # nearest to price first
            size_ref = q if base is None or (base == 0 and plan.get("continue_without_position")) else base
            filled = 0.0
            for o in orders[:n]:
                qq = size_ref * s["ratio"] * o["w"]
                pos += qq
                cost += qq * o["px"]
                filled += qq
                pnl -= qq * o["px"] * fee_m
                max_not = max(max_not, pos * o["px"])
            if base is None:
                base = filled
            story.append(f"step {s['src']}: " + ("no entries fill" if n == 0 else "all entries fill" if n == len(orders) else f"{n} of {len(orders)} entries fill"))
            k += 1
        elif s["kind"] == "stop":
            stop = s["px"]
        elif s["kind"] == "close":
            if pos > 0:
                avg = cost / pos
                qq = pos * s["pct"]
                pnl += sg * (s["px"] - avg) * qq - qq * s["px"] * fee_m
                pos -= qq
                cost = avg * pos
                story.append(f"{s['pct'] * 100:g}% closed at {s['px']:g}")
            else:
                story.append(f"{s['level']:g} reached with nothing to close")
                if not plan.get("continue_without_position"):
                    story.append("plan ends")
                    return pnl, max_not, story, True
    if pos > 0:
        avg = cost / pos
        if end == "stop":
            px = stop * (1 - sg * slip)
            pnl += sg * (px - avg) * pos - pos * px * fee_t
            story.append(f"stopped at {stop:g}")
        else:
            pnl += sg * (plan["target_px"] - avg) * pos - pos * plan["target_px"] * fee_m
            story.append(f"target {plan['target_px']:g}")
    else:
        story.append("stopped (no position open)" if end == "stop" else f"target {plan['target_px']:g} with no position")
    return pnl, max_not, story, False


def _paths(plan):
    """Every way the plan can unfold: each entry step fills 0..all of its orders (nearest first), and the end comes
    as a stop after any stretch of steps, or the target after the last one."""
    steps = plan["steps"]
    counts = [range(len(steps[i]["orders"]) + 1) for i in _entry_steps(plan)]
    cut_points = [i for i, s in enumerate(steps) if s["kind"] == "close"] + [len(steps)]
    for fills in itertools.product(*counts):
        for c in cut_points:
            yield fills, c, "stop"
        yield fills, len(steps), "target"


def size(plan, max_loss, account=None, leverage=None):
    """Largest step-1 size whose worst path loses max_loss; the distinct paths listed for the page."""
    allp, seen = [], set()
    for fills, upto, end in _paths(plan):
        k_pnl, k_not, story, early = play(plan, 1.0, fills, upto, end)
        key = " -> ".join(story)
        if key in seen:
            continue
        seen.add(key)
        allp.append({"pnl_per_unit": k_pnl, "notional_per_unit": k_not, "story": story,
                     "full": all(f in (0, len(plan["steps"][i]["orders"])) for f, i in zip(fills, _entry_steps(plan)))})
    worst = min(allp, key=lambda x: x["pnl_per_unit"])
    best = max(allp, key=lambda x: x["pnl_per_unit"])
    if worst["pnl_per_unit"] >= 0:
        raise ValueError("no losing path: check the stop")
    q = max_loss / -worst["pnl_per_unit"]
    dec = 6 if plan["market"] in ("BTC", "XAU", "NAS100") else 4
    q = float(f"{q:.{dec}f}")
    for x in allp:
        x["pnl"] = round(x["pnl_per_unit"] * q, 2)
        x["max_notional"] = round(x["notional_per_unit"] * q, 2)
    shown = [x for x in allp if x["full"] or x is worst or x is best]        # whole steps only, plus the extremes
    shown.sort(key=lambda x: x["pnl"])
    max_not = max(x["max_notional"] for x in allp)
    res = {"q": q, "unit": plan["market"] if plan["market"] in ("BTC", "ETH", "SOL") else "contracts",
           "worst": round(worst["pnl_per_unit"] * q, 2), "best": round(best["pnl_per_unit"] * q, 2),
           "worst_story": worst["story"], "reward_risk": round(best["pnl_per_unit"] / -worst["pnl_per_unit"], 2),
           "max_notional": max_not, "n_paths": len(allp),
           "paths": [{"pnl": x["pnl"], "story": x["story"], "max_notional": x["max_notional"]} for x in shown],
           "fees": {"maker": FEE_MAKER, "taker": FEE_TAKER, "slippage": SLIPPAGE}, "offset": plan.get("offset")}
    if leverage:
        res["leverage"] = leverage
        res["margin"] = round(max_not / leverage, 2)
        if account and res["margin"] > account:
            res["margin_warning"] = (f"At {leverage:g}x the largest position needs {res['margin']:,.0f} USDC of margin, "
                                     f"more than the {account:,.0f} account.")
    res["steps"], first = [], True
    for s in plan["steps"]:
        if s["kind"] == "entries":
            res["steps"].append({"src": s["src"], "kind": "entries", "ratio": s["ratio"], "first": first,
                                 "orders": [{"level": o["level"], "price": o["px"], "qty": round(q * s["ratio"] * o["w"], dec)} for o in s["orders"]]})
            first = False
        else:
            res["steps"].append({"src": s["src"], "kind": s["kind"], "level": s["level"], "price": s["px"], **({"pct": s["pct"]} if s["kind"] == "close" else {})})
    res["target"] = {"level": plan["target_level"], "price": plan["target_px"], "zone": plan.get("target_zone")}
    return res


# ------------------------------------------------------------------------------------------------ paper execution
def new_state(row_id, plan, sz, now_ms):
    st = {"id": row_id, "plan": plan, "q": sz["q"], "status": "active", "pos": 0.0, "cost": 0.0, "realized": 0.0,
          "fees": 0.0, "stop": None, "step": 0, "orders": [], "events": [], "last_t": now_ms - 60_000, "price": None,
          "started_ms": now_ms, "fills": [], "base": None}
    arm(st, now_ms)
    return st


def arm(st, t):
    """Arm steps from st['step'] until one has to wait for a price (a close)."""
    plan = st["plan"]
    while st["step"] < len(plan["steps"]):
        s = plan["steps"][st["step"]]
        if s["kind"] == "entries":
            if st["base"] is None:
                ref, st["first_entry"] = st["q"], st["step"]
            else:
                ref = st["base"]
            for o in s["orders"]:
                st["orders"].append({"price": o["px"], "level": o["level"], "qty": ref * s["ratio"] * o["w"], "step": s["src"],
                                     "si": st["step"], "open": True, "from_t": t})
            log(st, t, f"step {s['src']}: {len(s['orders'])} {plan['side']} limit orders placed at " + ", ".join(f"{o['px']:g}" for o in s["orders"])
                + (f" (sized from step 1's filled {ref:.6g})" if st["base"] is not None else ""))
        elif s["kind"] == "stop":
            old = st["stop"]
            st["stop"] = s["px"]
            log(st, t, f"stop {'moved to' if old is not None else 'set at'} {s['px']:g}" + (f" (was {old:g})" if old is not None else ""))
        elif s["kind"] == "close":
            log(st, t, f"waiting for {s['px']:g} to close {s['pct'] * 100:g}%")
            return
        st["step"] += 1


def log(st, t, text):
    st["events"].append({"t": t, "text": text})
    st["events"] = st["events"][-300:]


def _fill(st, t, side_open, qty, price, fee_rate, why):
    sg = -1 if st["plan"]["side"] == "short" else 1
    fee = qty * price * fee_rate
    st["fees"] += fee
    if side_open:
        st["pos"] += qty
        st["cost"] += qty * price
    else:
        avg = st["cost"] / st["pos"] if st["pos"] else price
        pnl = sg * (price - avg) * qty
        st["realized"] += pnl
        st["pos"] -= qty
        st["cost"] = avg * st["pos"]
        if st["pos"] < 1e-12:
            st["pos"], st["cost"] = 0.0, 0.0
    st["fills"].append({"t": t, "open": side_open, "qty": qty, "price": price, "fee": round(fee, 4), "why": why})
    log(st, t, f"{'opened' if side_open else 'closed'} {qty:.6g} at {price:g} ({why})")


def candle(st, c):
    """Process one closed 1-minute candle (dict t,o,h,l,c). Adverse side first."""
    if st["status"] != "active" or c["t"] <= st["last_t"]:
        return
    plan, t = st["plan"], c["t"]
    sg = -1 if plan["side"] == "short" else 1
    adverse = c["h"] if sg == -1 else c["l"]
    favour = c["l"] if sg == -1 else c["h"]
    st["price"], st["last_t"] = c["c"], t
    # 1) entries resting on the adverse side, nearest first
    for o in sorted([o for o in st["orders"] if o["open"] and o["from_t"] < t], key=lambda o: -sg * o["price"]):
        if sg * (adverse - o["price"]) <= 0:
            o["open"] = False
            _fill(st, t, True, o["qty"], o["price"], FEE_MAKER, f"step {o['step']} entry")
            if o.get("si") == st.get("first_entry"):
                st["base_filled"] = st.get("base_filled", 0.0) + o["qty"]
    # 2) stop
    if st["stop"] is not None and sg * (adverse - st["stop"]) <= 0:
        if st["pos"] > 0:
            px = st["stop"] if sg * (c["o"] - st["stop"]) > 0 else c["o"]
            px = px * (1 - sg * SLIPPAGE)
            _fill(st, t, False, st["pos"], px, FEE_TAKER, "stop-loss")
        finish(st, t, "stopped", f"stop {st['stop']:g} reached")
        return
    # 3) target
    if sg * (favour - plan["target_px"]) >= 0:
        if st["pos"] > 0:
            _fill(st, t, False, st["pos"], plan["target_px"], FEE_MAKER, "target")
        finish(st, t, "done", f"target {plan['target_px']:g} reached")
        return
    # 4) the waiting close step
    if st["step"] < len(plan["steps"]):
        s = plan["steps"][st["step"]]
        if s["kind"] == "close" and sg * (favour - s["px"]) >= 0:
            had = st["pos"] > 0
            if had:
                _fill(st, t, False, st["pos"] * s["pct"], s["px"], FEE_MAKER, f"step {s['src']}: {s['pct'] * 100:g}% close")
            if not plan.get("keep_unfilled"):
                n = sum(1 for o in st["orders"] if o["open"])
                for o in st["orders"]:
                    o["open"] = False
                if n:
                    log(st, t, f"{n} unfilled earlier order{'s' if n > 1 else ''} cancelled")
            if not had and not plan.get("continue_without_position"):
                finish(st, t, "ended", f"step {s['src']}: {s['level']:g} reached with nothing to close, so the later steps do not run")
                return
            if st["base"] is None:                                 # later entry steps are sized from what step 1 filled
                st["base"] = st.get("base_filled", 0.0) or (st["q"] if plan.get("continue_without_position") else 0.0)
            st["step"] += 1
            arm(st, t)


def finish(st, t, status, why):
    for o in st["orders"]:
        o["open"] = False
    st["status"] = status
    log(st, t, f"plan {status}: {why}")


def cancel(st, t, price):
    if st["status"] != "active":
        return
    if st["pos"] > 0 and price:
        sg = -1 if st["plan"]["side"] == "short" else 1
        _fill(st, t, False, st["pos"], price * (1 - sg * SLIPPAGE), FEE_TAKER, "cancelled by you (market close)")
    finish(st, t, "cancelled", "cancelled by you")


def summary(st):
    sg = -1 if st["plan"]["side"] == "short" else 1
    avg = st["cost"] / st["pos"] if st["pos"] else None
    unreal = sg * (st["price"] - avg) * st["pos"] if (avg and st["price"]) else 0.0
    return {"status": st["status"], "price": st["price"], "pos": round(st["pos"], 8), "avg": avg, "stop": st["stop"],
            "realized": round(st["realized"], 2), "unrealized": round(unreal, 2), "fees": round(st["fees"], 2),
            "net": round(st["realized"] + unreal - st["fees"], 2),
            "open_orders": [{"price": o["price"], "level": o.get("level"), "qty": o["qty"], "step": o["step"]} for o in st["orders"] if o["open"]],
            "target": st["plan"].get("target_px"),
            "waiting": (lambda s: {"price": s["px"], "level": s["level"], "pct": s["pct"]} if s and s["kind"] == "close" else None)(
                st["plan"]["steps"][st["step"]] if st["step"] < len(st["plan"]["steps"]) else None),
            "fills": st["fills"][-50:], "events": st["events"][-60:], "last_candle": st["last_t"]}


# ------------------------------------------------------------------------------------------------ prices
def _post(url, body, headers=None, timeout=15):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "User-Agent": "BeesDashboard/plans", **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def candles_1m(market, start_ms, now_ms):
    """Closed 1-minute candles from Hyperliquid for one market, from start_ms (at most 5000)."""
    coin = MARKETS[market][0]
    rows = _post(HL_INFO, {"type": "candleSnapshot", "req": {"coin": coin, "interval": "1m", "startTime": int(start_ms), "endTime": int(now_ms)}})
    out = []
    for r in rows or []:
        if int(r["T"]) < now_ms:
            out.append({"t": int(r["t"]), "o": float(r["o"]), "h": float(r["h"]), "l": float(r["l"]), "c": float(r["c"])})
    return sorted(out, key=lambda x: x["t"])


# ------------------------------------------------------------------------------------------------ Supabase channel
def read_cred(path=CRED):
    if not os.path.exists(path):
        return None
    if os.path.islink(path):
        raise RuntimeError("plans: credentials must be a regular file")
    if os.stat(path).st_mode & 0o077:
        raise RuntimeError("plans: credentials file must be mode 600")
    with open(path) as f:
        d = json.load(f)
    return d if {"email", "password", "owner"} <= set(d) else None


def auth_config(path=AUTH_CFG):
    with open(path) as f:
        c = json.load(f)
    if not re.fullmatch(r"https://[a-z0-9]{10,40}\.supabase\.co", c.get("url", "")):
        raise RuntimeError("plans: bad Supabase URL in web/auth.json")
    return c["url"], c["key"]


class Supa:
    def __init__(self, url, key, email, password):
        self.url, self.key, self.email, self.password = url, key, email, password
        self.token, self.exp = None, 0

    def login(self):
        d = _post(f"{self.url}/auth/v1/token?grant_type=password", {"email": self.email, "password": self.password}, {"apikey": self.key})
        self.token, self.exp, self.uid = d["access_token"], time.time() + int(d.get("expires_in", 3600)) - 120, d["user"]["id"]

    def req(self, method, path, body=None, params=None):
        if not self.token or time.time() > self.exp:
            self.login()
        url = f"{self.url}/rest/v1/{path}" + ("?" + urllib.parse.urlencode(params, safe="(),.*") if params else "")
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method, headers={
            "apikey": self.key, "Authorization": f"Bearer {self.token}", "Content-Type": "application/json",
            "Prefer": "return=minimal,resolution=merge-duplicates", "User-Agent": "BeesDashboard/plans"})
        with urllib.request.urlopen(req, timeout=15) as r:
            raw = r.read()
            return json.loads(raw) if raw else None


# ------------------------------------------------------------------------------------------------ the loop
def text_hash(row):
    return hashlib.sha256(json.dumps([row["text"], float(row["max_loss"]), row.get("account"), row.get("leverage")]).encode()).hexdigest()[:16]


def review(row):
    p = parse(row["text"])
    res = {"kind": "review", "errors": p["errors"], "warnings": p["warnings"], "read": p["read"], "plan": p["plan"],
           "hash": text_hash(row), "at": now_iso()}
    if p["plan"]:
        try:
            lev = float(row["leverage"]) if row.get("leverage") else None
            acc = float(row["account"]) if row.get("account") else None
            res["sizing"] = size(p["plan"], float(row["max_loss"]), acc, lev)
        except ValueError as e:
            res["errors"].append(str(e))
            res["plan"] = None
    return res


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def load_state(log_=print, path=None):
    """The paper record of every plan (fills, position, which plans already started). Missing: a fresh start.
    Present but unreadable (a cut-off or damaged write): the file is kept beside it as plans_state.json.unreadable-<time>
    before a fresh start, so the record can be recovered by hand instead of being overwritten by the next save."""
    path = path or STATE
    try:
        with open(path) as f:
            d = json.load(f)
        if not isinstance(d, dict) or not isinstance(d.get("plans"), dict) or not isinstance(d.get("reviews"), dict):
            raise ValueError("not a plans record")
        return d
    except FileNotFoundError:
        return {"plans": {}, "reviews": {}}
    except (OSError, ValueError) as e:
        kept = f"{path}.unreadable-{now_iso().replace(':', '')}"
        try:
            os.replace(path, kept)
        except OSError:
            kept = None
        log_(f"plans: state file unreadable ({type(e).__name__}); "
             + (f"kept as {os.path.basename(kept)}, " if kept else "could not move it aside, ") + "started a fresh one")
        return {"plans": {}, "reviews": {}}


def save_state(S, path=None):
    path = path or STATE
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".tmp", "w") as f:
        json.dump(S, f, separators=(",", ":"))
        f.flush()
        os.fsync(f.fileno())                # on disk before it replaces the old file (a crash leaves old or new, whole)
    os.replace(path + ".tmp", path)


def tick(db, S, owner, now_ms, log_=print):
    """One pass: answer new plans, start confirmed ones, cancel on request, run active ones on new candles."""
    rows = db.req("GET", "trade_plans", params={"select": "id,user_id,text,max_loss,account,leverage,status,mode",
                                                "user_id": f"eq.{owner}", "status": "in.(submitted,confirmed,cancel_requested,active)",
                                                "order": "created_at.asc", "limit": "50"}) or []
    changed = []
    for row in rows:
        rid = row["id"]
        if row["status"] == "submitted":
            r = review(row)
            S["reviews"][rid] = r
            db.req("POST", "plan_results", {"plan_id": rid, "user_id": owner, "result": r})
            db.req("PATCH", f"trade_plans?id=eq.{rid}", {"status": "review" if r["plan"] else "rejected"})
            log_(f"plans: {rid} {'reviewed' if r['plan'] else 'rejected'} ({len(r['errors'])} errors)")
        elif row["status"] == "confirmed":
            if rid in S["plans"]:                               # already started once: a plan never restarts
                db.req("PATCH", f"trade_plans?id=eq.{rid}", {"status": S["plans"][rid]["status"]})
                continue
            r = S["reviews"].get(rid)
            if not r or not r.get("plan") or r["hash"] != text_hash(row):
                r = review(row)                                 # never run a plan the engine has not itself just read
                S["reviews"][rid] = r
            if not r.get("plan"):
                db.req("PATCH", f"trade_plans?id=eq.{rid}", {"status": "rejected"})
                continue
            S["plans"][rid] = new_state(rid, r["plan"], r["sizing"], now_ms)
            db.req("PATCH", f"trade_plans?id=eq.{rid}", {"status": "active"})
            changed.append(rid)
            log_(f"plans: {rid} started on paper, size {r['sizing']['q']}")
        elif row["status"] == "cancel_requested":
            st = S["plans"].get(rid)
            if st:
                cancel(st, now_ms, st.get("price"))
                changed.append(rid)
            db.req("PATCH", f"trade_plans?id=eq.{rid}", {"status": "cancelled"})
    by_market = {}
    for rid, st in S["plans"].items():
        if st["status"] == "active":
            by_market.setdefault(st["plan"]["market"], []).append(st)
    for mk, sts in by_market.items():
        start = min(st["last_t"] for st in sts) + 60_000
        try:
            cs = candles_1m(mk, start, now_ms)
        except (urllib.error.URLError, OSError, ValueError, KeyError) as e:
            log_(f"plans: {mk} prices failed: {e}")
            continue
        for st in sts:
            before = (st["status"], len(st["fills"]), st["price"], st["step"])
            for c in cs:
                candle(st, c)
            if (st["status"], len(st["fills"]), st["price"], st["step"]) != before:
                changed.append(st["id"])
    for rid in dict.fromkeys(changed):
        st = S["plans"][rid]
        res = {"kind": "paper", "review": S["reviews"].get(rid), "paper": summary(st), "at": now_iso()}
        db.req("POST", "plan_results", {"plan_id": rid, "user_id": owner, "result": res})
        if st["status"] in ("done", "stopped", "ended"):
            db.req("PATCH", f"trade_plans?id=eq.{rid}", {"status": st["status"]})
    return changed


def run(log_=print):
    cred = read_cred()
    if not cred:
        log_("plans: no bot credentials yet (run bin/plans_setup.py); waiting")
        while not read_cred():
            time.sleep(60)
        cred = read_cred()
    url, key = auth_config()
    db = Supa(url, key, cred["email"], cred["password"])
    S = load_state(log_)
    log_(f"plans: running for owner {cred['owner'][:8]}..")
    while True:
        try:
            tick(db, S, cred["owner"], int(time.time() * 1000), log_)
            save_state(S)
        except urllib.error.HTTPError as e:
            log_(f"plans: database error {e.code}: {e.read()[:200]!r}")
            db.token = None
            time.sleep(30)
        except (urllib.error.URLError, OSError, ValueError, KeyError) as e:
            log_(f"plans: error {type(e).__name__}: {e}")
            time.sleep(30)
        time.sleep(10)


def probe():
    now = int(time.time() * 1000)
    for mk in MARKETS:
        try:
            cs = candles_1m(mk, now - 10 * 60_000, now)
            print(f"{mk:7s} {MARKETS[mk][0]:11s} {len(cs)} closed 1m candles, last close {cs[-1]['c'] if cs else '-'} "
                  f"at {datetime.fromtimestamp(cs[-1]['t'] / 1000, timezone.utc):%Y-%m-%d %H:%M} UTC" if cs else f"{mk}: no candles")
        except Exception as e:  # noqa: BLE001 - a probe reports every failure
            print(f"{mk}: failed {type(e).__name__}: {e}")


def main(argv):
    if "--probe" in argv:
        probe()
    elif "--review" in argv:
        text = sys.stdin.read()
        ml = float(argv[argv.index("--max-loss") + 1]) if "--max-loss" in argv else 1000.0
        print(json.dumps(review({"text": text, "max_loss": ml, "account": 10000, "leverage": 5}), indent=1))
    else:
        run()


if __name__ == "__main__":
    main(sys.argv[1:])
