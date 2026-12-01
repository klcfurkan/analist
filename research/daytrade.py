"""Onderzoek dagtrade-regels op uurkoersen (PAXG 2021-2026, later XAU/USD).

Vooraf vastgelegde regels en instellingen; niets wordt achteraf geoptimaliseerd.
Bedragen in dollar per 0,01 lot (= 1 ounce): $1 koersbeweging = $1.
Kosten: $0,50 per trade (spread $0,42 + slippage). Geen posities 's nachts.
"""
import json
import sys
from collections import defaultdict
from datetime import datetime, timezone

COST = 0.50
ENTRY_FROM, ENTRY_TO, EXIT_AT = 7, 17, 20      # UTC-uren: instappen 07-17, sluiten bij slot 20:00-bar
UTC = timezone.utc


def load(path):
    rows = json.load(open(path))
    bars = []
    for r in rows:
        t = datetime.fromtimestamp(r[0] / 1000, UTC)
        if t.weekday() >= 5 or t.year < 2021:
            continue
        bars.append({"t": t, "o": r[1], "h": r[2], "l": r[3], "c": r[4]})
    return bars


def ema_series(vals, n):
    out, k, e = [], 2 / (n + 1), None
    for i, v in enumerate(vals):
        if i < n - 1:
            out.append(None)
            continue
        e = sum(vals[i - n + 1:i + 1]) / n if e is None else v * k + e * (1 - k)
        out.append(e)
    return out


def atr_series(bars, n=14):
    out, a = [], None
    for i, b in enumerate(bars):
        if i == 0:
            out.append(None)
            continue
        p = bars[i - 1]["c"]
        tr = max(b["h"] - b["l"], abs(b["h"] - p), abs(b["l"] - p))
        a = tr if a is None else (a * (n - 1) + tr) / n
        out.append(a if i >= n else None)
    return out


def rsi_series(vals, n=14):
    out, ag, al = [None] * len(vals), None, None
    for i in range(1, len(vals)):
        d = vals[i] - vals[i - 1]
        g, l = max(d, 0), max(-d, 0)
        if ag is None:
            if i >= n:
                ag = sum(max(vals[j] - vals[j - 1], 0) for j in range(1, n + 1)) / n
                al = sum(max(vals[j - 1] - vals[j], 0) for j in range(1, n + 1)) / n
        else:
            ag, al = (ag * (n - 1) + g) / n, (al * (n - 1) + l) / n
        if ag is not None:
            out[i] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    return out


def prepare(bars):
    closes = [b["c"] for b in bars]
    e20, e50, atr, rsi = ema_series(closes, 20), ema_series(closes, 50), atr_series(bars), rsi_series(closes)
    for i, b in enumerate(bars):
        b.update(e20=e20[i], e50=e50[i], atr=atr[i], rsi=rsi[i])
    days = defaultdict(list)
    for b in bars:
        days[b["t"].date()].append(b)
    dkeys = sorted(days)
    dclose = [days[d][-1]["c"] for d in dkeys]
    d50 = ema_series(dclose, 50)
    d20 = ema_series(dclose, 20)
    info = {}
    for i, d in enumerate(dkeys):
        if i == 0:
            continue
        prev = dkeys[i - 1]
        info[d] = {"pdh": max(b["h"] for b in days[prev]), "pdl": min(b["l"] for b in days[prev]),
                   "trend": (0 if d50[i - 1] is None else (1 if dclose[i - 1] > d50[i - 1] and d20[i - 1] > d50[i - 1]
                                                         else -1 if dclose[i - 1] < d50[i - 1] and d20[i - 1] < d50[i - 1]
                                                         else 0))}
    return days, dkeys, info


def manage(day_bars, i, side, entry, stop, target, exit_rule=None):
    """Volg de trade vanaf bar i (de instapbar telt mee voor stop/doel na instap)."""
    for j in range(i, len(day_bars)):
        b = day_bars[j]
        hit_stop = b["l"] <= stop if side > 0 else b["h"] >= stop
        hit_tgt = target is not None and (b["h"] >= target if side > 0 else b["l"] <= target)
        if hit_stop:
            return side * (stop - entry) - COST, "stop"
        if hit_tgt:
            return side * (target - entry) - COST, "doel"
        if exit_rule and exit_rule(b):
            return side * (b["c"] - entry) - COST, "regel"
        if b["t"].hour >= EXIT_AT:
            return side * (b["c"] - entry) - COST, "avond"
    return side * (day_bars[-1]["c"] - entry) - COST, "avond"


def strategies(days, dkeys, info):
    res = defaultdict(list)
    for d in dkeys:
        if d not in info:
            continue
        bs = [b for b in days[d] if b["t"].hour <= EXIT_AT]
        if len(bs) < 18 or bs[0]["atr"] is None:
            continue
        inf = info[d]
        trend = inf["trend"]
        # 0: nulmeting long
        b7 = next((b for b in bs if b["t"].hour == ENTRY_FROM), None)
        if b7:
            k = bs.index(b7)
            res["0 nulmeting kopen"].append((d, manage(bs, k, 1, b7["o"], -1e9, None)[0]))
            if trend:
                res["0b nulmeting trend"].append((d, manage(bs, k, trend, b7["o"], -1e9 if trend > 0 else 1e9, None)[0]))
        # 1: doorbraak top/bodem van gisteren in trendrichting
        if trend:
            lvl = inf["pdh"] if trend > 0 else inf["pdl"]
            for k, b in enumerate(bs):
                if not (ENTRY_FROM <= b["t"].hour <= ENTRY_TO) or b["atr"] is None:
                    continue
                if k > 0 and (bs[k - 1]["c"] > lvl if trend > 0 else bs[k - 1]["c"] < lvl):
                    break  # al voorbij het niveau vóór het instapvenster: geen doorbraak meer
                if (b["h"] >= lvl if trend > 0 else b["l"] <= lvl):
                    entry = max(lvl, b["o"]) if trend > 0 else min(lvl, b["o"])
                    a = b["atr"]
                    stop, tgt = entry - trend * 1.5 * a, entry + trend * 3.0 * a
                    res["1 doorbraak gisteren"].append((d, manage(bs, k, trend, entry, stop, tgt)[0]))
                    break
        # 2: doorbraak nachtrange (00-07 UTC) in trendrichting
        night = [b for b in bs if b["t"].hour < ENTRY_FROM]
        if trend and len(night) >= 5:
            hi, lo = max(b["h"] for b in night), min(b["l"] for b in night)
            lvl = hi if trend > 0 else lo
            for k, b in enumerate(bs):
                if not (ENTRY_FROM <= b["t"].hour <= ENTRY_TO):
                    continue
                if (b["h"] >= lvl if trend > 0 else b["l"] <= lvl):
                    entry = max(lvl, b["o"]) if trend > 0 else min(lvl, b["o"])
                    a = b["atr"]
                    stop, tgt = entry - trend * 1.5 * a, entry + trend * 3.0 * a
                    res["2 doorbraak nacht"].append((d, manage(bs, k, trend, entry, stop, tgt)[0]))
                    break
        # 3: terugval naar EMA20 in trend (dag en uur dezelfde kant op)
        if trend:
            for k in range(1, len(bs) - 1):
                b = bs[k]
                if not (ENTRY_FROM <= b["t"].hour <= ENTRY_TO) or b["e20"] is None or b["e50"] is None:
                    continue
                h1_ok = (b["e20"] > b["e50"]) if trend > 0 else (b["e20"] < b["e50"])
                touch = (b["l"] <= b["e20"] < b["c"]) if trend > 0 else (b["h"] >= b["e20"] > b["c"])
                if h1_ok and touch:
                    nb = bs[k + 1]
                    entry, a = nb["o"], b["atr"]
                    stop, tgt = entry - trend * 1.5 * a, entry + trend * 3.0 * a
                    res["3 terugval in trend"].append((d, manage(bs, k + 1, trend, entry, stop, tgt)[0]))
                    break
        # 4: te ver gezakt (RSI) in stijgende dagtrend, en omgekeerd
        if trend:
            for k in range(1, len(bs) - 1):
                b = bs[k]
                if not (ENTRY_FROM <= b["t"].hour <= ENTRY_TO) or b["rsi"] is None:
                    continue
                if (b["rsi"] < 35) if trend > 0 else (b["rsi"] > 65):
                    nb = bs[k + 1]
                    entry, a = nb["o"], b["atr"]
                    stop = entry - trend * 2.0 * a
                    rule = (lambda x: x["rsi"] is not None and x["rsi"] > 55) if trend > 0 else \
                        (lambda x: x["rsi"] is not None and x["rsi"] < 45)
                    res["4 te ver gezakt in trend"].append((d, manage(bs, k + 1, trend, entry, stop, None, rule)[0]))
                    break
    return res


def stats(trades):
    xs = [p for _, p in trades]
    if not xs:
        return None
    eq = peak = dd = 0.0
    streak = mx = 0
    for p in xs:
        eq += p
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
        streak = streak + 1 if p < 0 else 0
        mx = max(mx, streak)
    years = defaultdict(float)
    for d, p in trades:
        years[d.year] += p
    span = (trades[-1][0] - trades[0][0]).days / 365.25 or 1
    return {"n": len(xs), "per_jaar": round(len(xs) / span), "win": round(100 * sum(p > 0 for p in xs) / len(xs)),
            "gem": round(sum(xs) / len(xs), 2), "totaal": round(sum(xs), 1), "max_terugval": round(dd, 1),
            "verliesreeks": mx, "jaren": {y: round(v, 1) for y, v in sorted(years.items())}}


if __name__ == "__main__":
    bars = load(sys.argv[1])
    prepare_out = prepare(bars)
    res = strategies(*prepare_out)
    for name in sorted(res):
        tr = sorted(res[name])
        is_ = [x for x in tr if x[0].year <= 2023]
        oos = [x for x in tr if x[0].year >= 2024]
        s, si, so = stats(tr), stats(is_), stats(oos)
        print(f"\n{name}")
        print(f"  alles   : {s['n']} trades ({s['per_jaar']}/jaar), win {s['win']}%, gem ${s['gem']}, totaal ${s['totaal']}, "
              f"max terugval ${s['max_terugval']}, langste verliesreeks {s['verliesreeks']}")
        print(f"  2021-23 : {si['n']} trades, win {si['win']}%, gem ${si['gem']}, totaal ${si['totaal']}, terugval ${si['max_terugval']}")
        print(f"  2024-26 : {so['n']} trades, win {so['win']}%, gem ${so['gem']}, totaal ${so['totaal']}, terugval ${so['max_terugval']}")
        print(f"  per jaar: {s['jaren']}")
