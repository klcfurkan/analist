"""Markten naast goud: BTCUSD en valutaparen.

Per markt: koersdata, de normale kwartierbeweging en de positiegrootte in
euro's (met de juiste waarde per koerseenheid, ook voor paren als USD/JPY).
Alleen rekenwerk; er worden geen orders geplaatst.
"""
import math

from . import indicators as ind
from . import risk as rk
from .market import _binance, _twelve
from .util import FetchError

# land -> (MT5-symbool, Twelve Data-symbool, richting: +1 als een sterkere munt het paar laat stijgen)
PAIRS = {"EUR": ("EURUSD", "EUR/USD", 1), "GBP": ("GBPUSD", "GBP/USD", 1), "AUD": ("AUDUSD", "AUD/USD", 1),
         "NZD": ("NZDUSD", "NZD/USD", 1), "JPY": ("USDJPY", "USD/JPY", -1), "CAD": ("USDCAD", "USD/CAD", -1),
         "CHF": ("USDCHF", "USD/CHF", -1)}
LAND = {"EUR": "de eurozone", "GBP": "het VK", "JPY": "Japan", "CAD": "Canada", "AUD": "Australië",
        "NZD": "Nieuw-Zeeland", "CHF": "Zwitserland", "USD": "de VS"}
MUNT = {"EUR": "euro", "GBP": "pond", "JPY": "yen", "CAD": "Canadese dollar", "AUD": "Australische dollar",
        "NZD": "Nieuw-Zeelandse dollar", "CHF": "Zwitserse frank"}
VLAG = {"EUR": "🇪🇺", "GBP": "🇬🇧", "JPY": "🇯🇵", "CAD": "🇨🇦", "AUD": "🇦🇺", "NZD": "🇳🇿", "CHF": "🇨🇭"}
NAAM = {"XAUUSD": "goud", "BTCUSD": "BTC"}

DEFAULT_SPEC = {"XAUUSD": {"contract": 100, "spread": 0.42}, "BTCUSD": {"contract": 1, "spread": 17.0}}


def spec(cfg, sym):
    s = {"contract": 100000, "spread": 0.0003, "min_lot": 0.01, "step": 0.01}
    s.update(DEFAULT_SPEC.get(sym, {}))
    s.update({k: v for k, v in ((cfg.get("instruments") or {}).get(sym) or {}).items() if not k.startswith("_")})
    return s


def pip(sym):
    return 0.01 if "JPY" in sym else 0.0001


def is_fx(sym):
    return sym not in ("XAUUSD", "BTCUSD")


def fmt_price(sym, x):
    if x is None:
        return "n.b."
    dec = 2 if not is_fx(sym) else (3 if "JPY" in sym else 5)
    s = f"{x:,.{dec}f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return ("$" + s) if not is_fx(sym) else s


def fmt_dist(sym, d):
    """Afstand in dollars (goud, BTC) of pips (valuta)."""
    if d is None:
        return "n.b."
    if is_fx(sym):
        return f"{abs(d) / pip(sym):.0f} pips".replace(".", ",")
    return fmt_price(sym, abs(d))


def candles(market, sym, interval, limit, start=None):
    key = ("inst", sym, interval, limit, start)
    if key in market._cache:
        return market._cache[key]
    cs = []
    try:
        if sym == "XAUUSD":
            cs = market.gold(interval, limit, start)
        elif sym == "BTCUSD":
            cs = _binance("BTCUSDT", interval, limit, start.timestamp() * 1000 if start else None)
        elif market.td_key:
            td = next((t for s, t, _ in PAIRS.values() if s == sym), None)
            cs = _twelve(td, interval, limit, market.td_key, start) if td else []
        else:
            market.errors.append(f"{sym}: geen koersdata zonder Twelve Data-key.")
    except FetchError as e:
        market.errors.append(f"{sym}: koersdata niet beschikbaar ({e})")
    market._cache[key] = cs
    return cs


def context(market, sym, now=None):
    """Kleine context voor een markt: prijs en normale kwartierbeweging."""
    m15 = candles(market, sym, "15m", 60)
    price = m15[-1]["c"] if m15 else None
    a15 = ind.atr(m15[:-1]) if len(m15) > 16 else None
    missing = [] if price else [f"Koers van {sym} niet beschikbaar."]
    return {"symbol": sym, "price": price, "atr_m15": a15, "atr_h1": None, "resistances": [], "supports": [],
            "missing": missing, "errors": list(market.errors), "notes": [], "source": sym}


INST_NAME = {"XAUUSD": "goud", "BTCUSD": "BTC"}

TREND_SCORE = {"omhoog": 1.0, "zijwaarts, licht omhoog": 0.5, "zijwaarts, licht omlaag": -0.5, "omlaag": -1.0}


def lean(market, sym, h1_label=None, d1_label=None):
    """Gedwongen keuze vóór het cijfer, alleen uit de trend (uur + dag).

    NIET GETEST: de terugtest gaat over instappen ná het cijfer. Dit is een
    voorkeur op verzoek, geen signaal met een bewezen voordeel.
    """
    if h1_label is None or d1_label is None:
        h1 = candles(market, sym, "1h", 250)
        d1 = candles(market, sym, "1d", 210)
        price = h1[-1]["c"] if h1 else None
        e = lambda cs, n: ind.ema([c["c"] for c in cs], n)
        h1_label = ind.trend_label(price, e(h1, 20), e(h1, 50), e(h1, 200)) if h1 else "onbekend"
        d1_label = ind.trend_label(price, e(d1, 20), e(d1, 50), e(d1, 200)) if d1 else "onbekend"
    score = TREND_SCORE.get(h1_label, 0) + TREND_SCORE.get(d1_label, 0)
    side = "BUY" if score > 0 else "SELL" if score < 0 else None
    strength = "duidelijk" if abs(score) >= 1.5 else "zwak" if side else "geen"
    if side:
        text = (f"{side} {sym}: trend uur {h1_label}, dag {d1_label}. "
                f"{'Beide wijzen dezelfde kant op.' if strength == 'duidelijk' else 'Zwakke voorkeur: de trends zijn niet eensgezind.'}")
    else:
        text = f"Geen keuze voor {sym}: trend uur {h1_label}, dag {d1_label} heffen elkaar op."
    return {"symbol": sym, "side": side, "score": score, "strength": strength,
            "h1": h1_label, "d1": d1_label, "text": text}


TP_R = 1.5          # take profit = 1,5x de stopafstand
STOP_ATR_H1 = 1.5   # stop = 1,5x de normale uurbeweging (± 3x de kwartierbeweging), minimaal de regel per markt


def trade_levels(cfg, sym, side, price, atr_h1, eurusd):
    """Instap (huidige koers), stop loss, take profit en lotsize binnen het risicobudget."""
    if not price or not atr_h1:
        return {}
    cfg = cfg or {}
    min_stop = cfg.get("tactics", {}).get("red_stop_min_usd", 0) if sym == "XAUUSD" else 0
    dist = max(min_stop, STOP_ATR_H1 * atr_h1)
    d = 1 if side == "BUY" else -1
    sl, tp = price - d * dist, price + d * TP_R * dist
    sz = size(cfg, sym, price, sl, price, eurusd) if cfg else None
    return {"entry": price, "sl": sl, "tp": tp, "stop_dist": dist,
            "lots": sz["lots"] if sz else None, "loss": sz["loss"] if sz else None,
            "gain": (sz["loss"] - sz["spread_cost"]) * TP_R - sz["spread_cost"] if sz and sz.get("loss") else None,
            "too_small": sz["too_small"] if sz else None}


def hourly(market, sym, cfg=None, eurusd=None):
    """Uuranalyse: trend uur + dag, momentum (RSI, verandering 1u/4u/24u) en een BUY/SELL-keuze.

    Keuze = teken van de trendscore (uur + dag); bij gelijkspel beslist de beweging van de laatste 4 uur.
    NIET GETEST als signaal.
    """
    h1 = candles(market, sym, "1h", 250)
    d1 = candles(market, sym, "1d", 210)
    if not h1:
        return None
    closes = [c["c"] for c in h1]
    price = closes[-1]
    e = lambda cs, n: ind.ema([c["c"] for c in cs], n)
    t_h1 = ind.trend_label(price, e(h1, 20), e(h1, 50), e(h1, 200))
    t_d1 = ind.trend_label(price, e(d1, 20), e(d1, 50), e(d1, 200)) if d1 else "onbekend"
    chg = lambda n: price - closes[-1 - n] if len(closes) > n else None
    rsi = ind.rsi(closes)
    a_h1 = ind.atr(h1[:-1]) if len(h1) > 16 else None
    score = TREND_SCORE.get(t_h1, 0) + TREND_SCORE.get(t_d1, 0)
    c4 = chg(4)
    tie = False
    if score:
        side = "BUY" if score > 0 else "SELL"
    else:
        tie = True
        side = "BUY" if (c4 or 0) > 0 else "SELL"
    strength = "duidelijk" if abs(score) >= 1.5 else "zwak"
    against = []
    if rsi is not None and ((side == "BUY" and rsi >= 70) or (side == "SELL" and rsi <= 30)):
        against.append(f"RSI {rsi:.0f}: de beweging is al ver gelopen, kans op een terugval.")
    if c4 is not None and ((side == "BUY" and c4 < 0) or (side == "SELL" and c4 > 0)):
        against.append("De laatste 4 uur ging de koers de andere kant op.")
    lv = trade_levels(cfg, sym, side, price, a_h1, eurusd)
    text = f"{side} {sym}: trend uur {t_h1}, dag {t_d1}."
    return {**lv, "text": text, "symbol": sym, "price": price, "side": side, "strength": "gelijkspel" if tie else strength,
            "score": score, "h1": t_h1, "d1": t_d1, "rsi": rsi, "atr_h1": a_h1,
            "chg_1h": chg(1), "chg_4h": c4, "chg_24h": chg(24),
            "day_high": max(c["h"] for c in h1[-24:]), "day_low": min(c["l"] for c in h1[-24:]),
            "against": against}


def _usd_per_unit(sym, price, contract):
    """Waarde in dollars van 1,0 koersbeweging per lot."""
    if sym.startswith("USD") and is_fx(sym):
        return contract / price if price else None      # winst in JPY/CAD/CHF -> omrekenen
    return contract


def _notional_usd(sym, lots, contract, price):
    if sym.startswith("USD") and is_fx(sym):
        return lots * contract
    return lots * contract * price


def size(cfg, sym, entry, stop, price, eurusd, spread=None):
    """Positiegrootte binnen het risicobudget, met dezelfde velden als risk.size."""
    if entry is None or stop is None or not price:
        return None
    acc = rk.account(cfg)
    sp = spec(cfg, sym)
    spread = sp["spread"] if spread is None else spread
    unit = _usd_per_unit(sym, price, sp["contract"])
    if not unit:
        return None
    to_eur = (lambda usd: usd / eurusd) if (acc["currency"] == "EUR" and eurusd) else (lambda usd: usd)
    risk_dist = abs(entry - stop) + spread
    per_lot = to_eur(risk_dist * unit)
    budget = rk.budget(acc)
    step, min_lot = sp.get("step", 0.01), sp.get("min_lot", 0.01)
    lots = round(math.floor((budget / per_lot if per_lot else 0) / step + 1e-9) * step, 2)
    too_small = lots < min_lot
    if too_small:
        lots = min_lot
        if acc.get("risk_max_eur") and per_lot * lots <= float(acc["risk_max_eur"]):
            too_small = False
    lev = acc.get("leverage") or 200
    margin = to_eur(_notional_usd(sym, lots, sp["contract"], price) / lev)
    return {"lots": lots, "risk_budget": budget, "loss": per_lot * lots, "gain": None,
            "spread_cost": to_eur(spread * unit * lots), "spread_usd": spread, "margin": margin,
            "margin_pct": margin / acc["balance"] * 100 if acc["balance"] else None,
            "per_dollar": to_eur(unit * lots), "too_small": too_small,
            "loss_01": per_lot * 0.1, "margin_01": to_eur(_notional_usd(sym, 0.1, sp["contract"], price) / lev),
            "currency": acc["currency"], "symbol": sym}
