"""Technische indicatoren op candles: {'t': ms, 'o','h','l','c'} (oud -> nieuw)."""
from datetime import datetime, timedelta

from .util import UTC


def ema(values, n):
    if len(values) < n:
        return None
    k = 2 / (n + 1)
    e = sum(values[:n]) / n
    for v in values[n:]:
        e = v * k + e * (1 - k)
    return e


def atr(candles, n=14):
    """Average True Range (Wilder)."""
    if len(candles) < n + 1:
        return None
    trs = []
    for prev, c in zip(candles, candles[1:]):
        trs.append(max(c["h"] - c["l"], abs(c["h"] - prev["c"]), abs(c["l"] - prev["c"])))
    a = sum(trs[:n]) / n
    for tr in trs[n:]:
        a = (a * (n - 1) + tr) / n
    return a


def rsi(values, n=14):
    if len(values) < n + 1:
        return None
    gains = losses = 0.0
    for a, b in zip(values[:n], values[1:n + 1]):
        d = b - a
        gains += max(d, 0)
        losses += max(-d, 0)
    ag, al = gains / n, losses / n
    for a, b in zip(values[n:], values[n + 1:]):
        d = b - a
        ag = (ag * (n - 1) + max(d, 0)) / n
        al = (al * (n - 1) + max(-d, 0)) / n
    if al == 0:
        return 100.0
    return 100 - 100 / (1 + ag / al)


def trend_label(price, e20, e50, e200=None):
    if None in (price, e20, e50):
        return "onbekend"
    if price > e20 > e50 and (e200 is None or e50 > e200):
        return "stijgend"
    if price < e20 < e50 and (e200 is None or e50 < e200):
        return "dalend"
    if price > e50:
        return "licht stijgend / zijwaarts"
    return "licht dalend / zijwaarts"


def _day(ts_ms):
    return datetime.fromtimestamp(ts_ms / 1000, UTC).date()


def hl(candles):
    if not candles:
        return None, None
    return max(c["h"] for c in candles), min(c["l"] for c in candles)


def session_levels(h1, now):
    """Niveaus op basis van UTC-dagen: vandaag, gisteren, vorige week, Aziatische sessie."""
    today = now.astimezone(UTC).date()
    by_day = {}
    for c in h1:
        by_day.setdefault(_day(c["t"]), []).append(c)
    days = sorted(d for d in by_day if d < today and d.weekday() < 5)
    out = {}
    out["today_high"], out["today_low"] = hl(by_day.get(today, []))
    if days:
        out["yday_high"], out["yday_low"] = hl(by_day[days[-1]])
        out["yday_date"] = days[-1].isoformat()
    monday = today - timedelta(days=today.weekday())
    prev_week = [c for d in days if monday - timedelta(days=7) <= d < monday for c in by_day[d]]
    out["pweek_high"], out["pweek_low"] = hl(prev_week)
    asia = [c for c in by_day.get(today, []) if datetime.fromtimestamp(c["t"] / 1000, UTC).hour < 7]
    out["asia_high"], out["asia_low"] = hl(asia)
    return out


def swings(candles, left=3, right=3, max_age=72):
    """Swing-highs en -lows (fractals) in de laatste `max_age` candles."""
    cs = candles[-max_age:]
    highs, lows = [], []
    for i in range(left, len(cs) - right):
        w = cs[i - left:i + right + 1]
        if cs[i]["h"] == max(c["h"] for c in w):
            highs.append(cs[i]["h"])
        if cs[i]["l"] == min(c["l"] for c in w):
            lows.append(cs[i]["l"])
    return highs, lows


def nearest_levels(price, named, step=25):
    """Dichtstbijzijnde steun (onder) en weerstand (boven), met naam.

    named: lijst van (naam, prijs). Ronde getallen worden toegevoegd.
    """
    lv = [(n, p) for n, p in named if p is not None]
    base = int(price // step) * step
    for k in range(-2, 4):
        r = base + k * step
        lv.append((f"rond getal {r:.0f}", float(r)))
    # niveaus die (bijna) samenvallen samenvoegen: 'high vandaag + swing-high H1'
    lv.sort(key=lambda x: x[1])
    merged = []
    for n, p in lv:
        if merged and abs(p - merged[-1][1]) <= max(0.5, price * 0.0002):
            if n not in merged[-1][0]:
                merged[-1] = (merged[-1][0] + " + " + n, merged[-1][1])
        else:
            merged.append((n, p))
    above = [x for x in merged if x[1] > price * 1.0002]
    below = sorted([x for x in merged if x[1] < price * 0.9998], key=lambda x: -x[1])
    return below[:3], above[:3]
