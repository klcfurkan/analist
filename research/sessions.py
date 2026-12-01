"""Vaste momenten: sessie-openingen, London Fix, maandafsluiting, BTC-weekend en -expiratie.

Vooraf vastgelegde regels en instellingen (niets achteraf geoptimaliseerd).
Uurkoersen; stop en uitstap op uurbasis (raakt een uur zowel stop als doel, dan telt de stop).
Uitkomst in R = winst / (stopafstand + kosten).
Toets om te slagen: gem >= +0,10R, beide helften > 0, minstens 4 van de 6 jaar > 0.
"""
import json
import statistics as st
import sys
from collections import defaultdict
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo

UTC = timezone.utc
LON, NY = ZoneInfo("Europe/London"), ZoneInfo("America/New_York")
COST = {"XAU": 0.50, "BTC": 20.0, "EUR": 0.00035}


def load(path):
    out = []
    for r in json.load(open(path)):
        t = datetime.fromtimestamp(r[0] / 1000, UTC)
        if t.year < 2021:
            continue
        out.append({"t": t, "o": r[1], "h": r[2], "l": r[3], "c": r[4]})
    # ATR14 op uurbasis (alleen eerdere uren)
    a = None
    for i, b in enumerate(out):
        b["atr"] = a
        if i:
            p = out[i - 1]["c"]
            tr = max(b["h"] - b["l"], abs(b["h"] - p), abs(b["l"] - p))
            a = tr if a is None else (a * 13 + tr) / 14
    return out


def index(bars):
    return {b["t"]: i for i, b in enumerate(bars)}


def at_local(day, hour, tz):
    """UTC-tijdstip van <day> <hour>:00 in tijdzone tz."""
    return datetime(day.year, day.month, day.day, hour, tzinfo=tz).astimezone(UTC)


def run_trade(bars, i, side, entry, stop, exit_t, cost):
    """Volg vanaf bar i (inclusief) tot exit_t; geeft R."""
    risk = abs(entry - stop) + cost
    if risk <= 0:
        return None
    for j in range(i, len(bars)):
        b = bars[j]
        if b["t"] >= exit_t:
            return (side * (bars[j - 1]["c"] - entry) - cost) / risk if j > i else None
        if (b["l"] <= stop) if side > 0 else (b["h"] >= stop):
            return (side * (stop - entry) - cost) / risk
    return None


def days(bars, weekdays_only=True):
    ds = sorted({b["t"].date() for b in bars})
    return [d for d in ds if not weekdays_only or d.weekday() < 5]


def orb(bars, idx, cost, tz, open_h, last_entry_h, exit_h):
    """Doorbraak van het eerste uur na de opening; stop aan de overkant van de range."""
    res = []
    for d in days(bars):
        t0 = at_local(d, open_h, tz)
        i0 = idx.get(t0)
        if i0 is None or bars[i0]["atr"] is None:
            continue
        hi, lo, a = bars[i0]["h"], bars[i0]["l"], bars[i0]["atr"]
        rng = max(hi - lo, 0.5 * a)
        exit_t = at_local(d, exit_h, tz)
        for j in range(i0 + 1, len(bars)):
            b = bars[j]
            if b["t"] >= at_local(d, last_entry_h, tz):
                break
            if b["h"] > hi:
                r = run_trade(bars, j, 1, hi, hi - rng, exit_t, cost)
                if r is not None:
                    res.append((d, r))
                break
            if b["l"] < lo:
                r = run_trade(bars, j, -1, lo, lo + rng, exit_t, cost)
                if r is not None:
                    res.append((d, r))
                break
    return res


def fix(bars, idx, cost, follow, month_end_only=False):
    """Beweging 08:00 -> 15:00 Londen; om 15:00 terugdraaien (of meegaan), sluiten om 18:00."""
    res = []
    ds = days(bars)
    last_of_month = {}
    for d in ds:
        last_of_month[(d.year, d.month)] = d
    for d in ds:
        if month_end_only and last_of_month[(d.year, d.month)] != d:
            continue
        i8, i15 = idx.get(at_local(d, 8, LON)), idx.get(at_local(d, 15, LON))
        if i8 is None or i15 is None or bars[i15]["atr"] is None:
            continue
        move = bars[i15 - 1]["c"] - bars[i8]["o"]
        a = bars[i15]["atr"]
        if not month_end_only and abs(move) < a:
            continue
        side = (1 if move > 0 else -1) * (1 if follow else -1)
        e = bars[i15]["o"]
        r = run_trade(bars, i15, side, e, e - side * 1.5 * a, at_local(d, 18, LON), cost)
        if r is not None:
            res.append((d, r))
    return res


def btc_weekend(bars, idx, cost, follow):
    res = []
    for d in days(bars, weekdays_only=False):
        if d.weekday() != 0:      # maandag
            continue
        fri = d - timedelta(days=3)
        i_f = idx.get(datetime(fri.year, fri.month, fri.day, 20, tzinfo=UTC))
        i_m = idx.get(datetime(d.year, d.month, d.day, 0, tzinfo=UTC))
        if i_f is None or i_m is None or bars[i_m]["atr"] is None:
            continue
        move = bars[i_m - 1]["c"] - bars[i_f]["o"]
        a = bars[i_m]["atr"]
        if abs(move) < 2 * a:
            continue
        side = (1 if move > 0 else -1) * (1 if follow else -1)
        e = bars[i_m]["o"]
        r = run_trade(bars, i_m, side, e, e - side * 1.5 * a, datetime(d.year, d.month, d.day, 12, tzinfo=UTC), cost)
        if r is not None:
            res.append((d, r))
    return res


def btc_expiry(bars, idx, cost):
    res = []
    for d in days(bars, weekdays_only=False):
        if d.weekday() != 4:      # vrijdag
            continue
        i8 = idx.get(datetime(d.year, d.month, d.day, 8, tzinfo=UTC))
        if i8 is None or bars[i8]["atr"] is None:
            continue
        b = bars[i8]
        side = 1 if b["c"] > b["o"] else -1
        e, a = bars[i8 + 1]["o"], b["atr"]
        r = run_trade(bars, i8 + 1, side, e, e - side * 1.5 * a, datetime(d.year, d.month, d.day, 16, tzinfo=UTC), cost)
        if r is not None:
            res.append((d, r))
    return res


def verdict(trades):
    if len(trades) < 20:
        return None
    trades.sort()
    rs = [r for _, r in trades]
    half = len(rs) // 2
    years = defaultdict(float)
    for d, r in trades:
        years[d.year] += r
    span = (trades[-1][0] - trades[0][0]).days / 365.25 or 1
    s = {"n": len(rs), "per_jaar": round(len(rs) / span), "win": round(100 * sum(r > 0 for r in rs) / len(rs)),
         "gem": st.mean(rs), "h1": sum(rs[:half]), "h2": sum(rs[half:]),
         "jaren_plus": sum(v > 0 for v in years.values()), "jaren": len(years),
         "per_jaar_R": {y: round(v, 1) for y, v in sorted(years.items())}}
    s["slaagt"] = s["gem"] >= 0.10 and s["h1"] > 0 and s["h2"] > 0 and s["jaren_plus"] >= 4
    return s


if __name__ == "__main__":
    data = {"XAU": sys.argv[1], "BTC": sys.argv[2], "EUR": sys.argv[3]}
    out = []
    for inst, path in data.items():
        bars = load(path)
        idx = index(bars)
        c = COST[inst]
        tests = {
            "1 doorbraak opening Londen": orb(bars, idx, c, LON, 8, 12, 16),
            "2 doorbraak opening New York": orb(bars, idx, c, NY, 8, 12, 16),
            "3 London Fix terugdraaien": fix(bars, idx, c, follow=False),
            "4 London Fix meegaan": fix(bars, idx, c, follow=True),
            "5 maandafsluiting Fix terugdraaien": fix(bars, idx, c, follow=False, month_end_only=True),
        }
        if inst == "BTC":
            tests["6 BTC weekend terugdraaien"] = btc_weekend(bars, idx, c, follow=False)
            tests["7 BTC weekend meegaan"] = btc_weekend(bars, idx, c, follow=True)
            tests["8 BTC opties-expiratie volgen"] = btc_expiry(bars, idx, c)
        for name, tr in tests.items():
            v = verdict(tr)
            out.append((inst, name, v))
            if v:
                print(f"{'✅' if v['slaagt'] else '❌'} {inst:3s} {name:36s} n={v['n']:4d} ({v['per_jaar']:3d}/jr) win {v['win']:2d}% "
                      f"gem {v['gem']:+.2f}R helften {v['h1']:+6.1f}/{v['h2']:+6.1f} jaren+ {v['jaren_plus']}/{v['jaren']} "
                      f"{v['per_jaar_R']}")
            else:
                print(f"–  {inst:3s} {name:36s} te weinig trades ({len(tr)})")
    print(f"\n{len(out)} tests; geslaagd: {sum(1 for *_, v in out if v and v['slaagt'])}")
