"""Terugtest van de adviesregel vóór het nieuws (24/8/3/2/1 uur en 5 min vooraf).

Precies dezelfde regel als live (instruments.hourly + trade_levels):
  richting = trend uur + dag (EMA 20/50/200), bij gelijkspel de laatste 4 uur;
  SL = max(minimum, 1,5x uur-ATR), TP = 1,5x de stopafstand, sluiten 15 min na het nieuws.
Instap = open van de eerste 5-minuutcandle op of na het adviesmoment.
Uitkomst met 5-minuutcandles: eerst geraakt telt (beide in één candle = SL), anders sluiten op tijd.
Kosten: normale spread uit config. Ter vergelijking: dezelfde trade de andere kant op.

Events: rode events uit het Forex Factory-archief (Wayback), zoals in backtest.py.
"""
import time
from datetime import datetime, timedelta

from . import backtest as bt
from . import calendar as cal
from . import indicators as ind
from . import instruments as ins
from . import track
from .market import _binance, _twelve
from .util import UTC, FetchError, iso, parse_iso

OFFSETS = [("24u vooraf", 24 * 60), ("8u vooraf", 8 * 60), ("3u vooraf", 180), ("2u vooraf", 120),
           ("1u vooraf", 60), ("final (5 min)", 5)]
TD = {"XAUUSD": "XAU/USD", **{s: td for s, td, _ in ins.PAIRS.values()}}
STEP = {"5m": 5, "1h": 60, "1d": 1440}


class Fetcher:
    def __init__(self, td_key, log):
        self.key, self.log, self.calls = td_key, log, 0

    def _td(self, sym, iv, limit, start):
        if self.calls:
            time.sleep(8)            # Twelve Data: max 8 verzoeken per minuut
        self.calls += 1
        return _twelve(TD[sym], iv, limit, self.key, start)

    def range(self, sym, iv, start, end):
        """Alle candles tussen start en end, in stukken."""
        out, cur = [], start
        limit = 1000 if sym == "BTCUSD" else 5000
        while cur < end:
            try:
                if sym == "BTCUSD":
                    cs = _binance("BTCUSDT", iv, limit, cur.timestamp() * 1000)
                else:
                    cs = self._td(sym, iv, limit, cur)
            except FetchError as e:
                self.log(f"  {sym} {iv} vanaf {cur:%Y-%m-%d}: {e}")
                cs = []
            out += cs
            cur = cur + timedelta(minutes=STEP[iv] * limit)
        seen, uniq = set(), []
        for c in sorted(out, key=lambda c: c["t"]):
            if c["t"] not in seen:
                seen.add(c["t"])
                uniq.append(c)
        return uniq


def advice_at(cfg, sym, a_ms, h1, d1, entry):
    """De live-regel op tijdstip a (alleen candles die toen al gesloten waren)."""
    hs = [c for c in h1 if c["t"] + 3600_000 <= a_ms][-260:]
    ds = [c for c in d1 if c["t"] + 86400_000 <= a_ms][-220:]
    if len(hs) < 210 or len(ds) < 60:
        return None
    ch, cd = [c["c"] for c in hs], [c["c"] for c in ds]
    t_h1 = ind.trend_label(entry, ind.ema(ch, 20), ind.ema(ch, 50), ind.ema(ch, 200))
    t_d1 = ind.trend_label(entry, ind.ema(cd, 20), ind.ema(cd, 50), ind.ema(cd, 200))
    score = ins.TREND_SCORE.get(t_h1, 0) + ins.TREND_SCORE.get(t_d1, 0)
    c4 = entry - ch[-4] if len(ch) >= 4 else 0
    side = ("BUY" if score > 0 else "SELL") if score else ("BUY" if c4 > 0 else "SELL")
    lv = ins.trade_levels(cfg, sym, side, entry, ind.atr(hs), 1.09)
    if not lv:
        return None
    return {"side": side, "strength": "duidelijk" if abs(score) >= 1.5 else ("zwak" if score else "gelijkspel"),
            "h1": t_h1, "d1": t_d1, **lv}


def outcome(cfg, sym, side, entry, sl, tp, path, a, end):
    res = track.simulate(path, side, entry, sl, tp, a, end)
    if res is None:
        return None
    why, exit_ = res
    d = 1 if side == "BUY" else -1
    pnl = d * (exit_ - entry) - ins.spec(cfg, sym)["spread"]
    dist = abs(entry - sl)
    return {"result": why, "r": round(pnl / dist, 3) if dist else 0.0}


def summarize(rows):
    def agg(xs, key="r"):
        xs = [x for x in xs if x.get(key) is not None]
        if not xs:
            return {"n": 0}
        h = len(xs) // 2
        avg = lambda ys: round(sum(y[key] for y in ys) / len(ys), 3) if ys else None
        return {"n": len(xs), "hit": round(sum(1 for x in xs if x[key] > 0) / len(xs) * 100),
                "avg_r": avg(xs), "total_r": round(sum(x[key] for x in xs), 2),
                "halves": [avg(xs[:h]), avg(xs[h:])],
                "tp": sum(1 for x in xs if x.get("result") == "TP"),
                "sl": sum(1 for x in xs if x.get("result") == "SL")}
    group = lambda s: "goud" if s == "XAUUSD" else ("BTC" if s == "BTCUSD" else "valuta")
    out = {}
    for lab, _ in OFFSETS:
        xs = sorted([r for r in rows if r["label"] == lab], key=lambda r: r["time"])
        out[lab] = {"alle": agg(xs), "tegenovergesteld": agg(xs, "r_opp"),
                    **{g: agg([x for x in xs if group(x["symbol"]) == g]) for g in ("goud", "BTC", "valuta")}}
    return out


def run(cfg, td_key, start, end, log=print):
    stamps = bt.snapshots(start, end)
    weeks = bt.pick_weekly(stamps)
    raws = []
    for cands in weeks:
        for ts, mime in sorted(cands, key=lambda x: "json" not in x[1])[:6]:
            try:
                raws.append(bt.fetch_snapshot(ts))
                break
            except (FetchError, ValueError):
                pass
            finally:
                time.sleep(1.5)
    log(f"{len(raws)} archiefweken")
    rel = [e for e in bt.build_events(raws, cfg) if e["impact"] == "High"]
    s_dt = datetime.strptime(start, "%Y%m%d").replace(tzinfo=UTC)
    e_dt = datetime.strptime(end, "%Y%m%d").replace(tzinfo=UTC) + timedelta(days=1)
    rel = [e for e in rel if s_dt <= parse_iso(e["time"]) < e_dt]
    clusters = cal.clusters(rel)
    log(f"{len(clusters)} rode momenten")
    # instrumenten per moment, zoals live
    jobs = {}
    for c in clusters:
        cur = c.get("currency", "USD")
        syms = ["XAUUSD", "BTCUSD"] if cur == "USD" else ([ins.PAIRS[cur][0]] if cur in ins.PAIRS else [])
        for s in syms:
            jobs.setdefault(s, []).append(c)
    f = Fetcher(td_key, log)
    rows = []
    for sym, cs in jobs.items():
        if sym != "BTCUSD" and not td_key:
            log(f"{sym}: geen Twelve Data-key, overgeslagen")
            continue
        h1 = f.range(sym, "1h", s_dt - timedelta(days=16), e_dt)
        d1 = f.range(sym, "1d", s_dt - timedelta(days=330), e_dt)
        log(f"{sym}: {len(cs)} momenten, {len(h1)} uurcandles, {len(d1)} dagcandles")
        for c in cs:
            t = parse_iso(c["time"])
            first = t - timedelta(minutes=OFFSETS[0][1] + 5)
            try:
                if sym == "BTCUSD":
                    path = _binance("BTCUSDT", "5m", 310, first.timestamp() * 1000)
                else:
                    path = f._td(sym, "5m", 310, first)
            except FetchError as e:
                log(f"  {sym} {c['time']}: {e}")
                continue
            close = t + timedelta(minutes=int(cfg.get("tactics", {}).get("news_entry_hold_minutes", 15)))
            for lab, mins in OFFSETS:
                a = t - timedelta(minutes=mins)
                a_ms = a.timestamp() * 1000
                nxt = [p for p in path if p["t"] >= a_ms]
                if not nxt or nxt[0]["t"] - a_ms > 30 * 60000:
                    continue                      # markt dicht op het adviesmoment
                entry = nxt[0]["o"]
                adv = advice_at(cfg, sym, a_ms, h1, d1, entry)
                if not adv:
                    continue
                res = outcome(cfg, sym, adv["side"], entry, adv["sl"], adv["tp"], path, a, close)
                if res is None:
                    continue
                opp = "SELL" if adv["side"] == "BUY" else "BUY"
                sl_o, tp_o = 2 * entry - adv["sl"], 2 * entry - adv["tp"]
                res_o = outcome(cfg, sym, opp, entry, sl_o, tp_o, path, a, close)
                rows.append({"time": c["time"], "title": c["title"], "symbol": sym, "label": lab,
                             "side": adv["side"], "strength": adv["strength"], "entry": entry,
                             "sl": adv["sl"], "tp": adv["tp"], "result": res["result"], "r": res["r"],
                             "r_opp": res_o["r"] if res_o else None})
    return {"generated": iso(datetime.now(UTC)), "period": [start, end], "rules": __doc__.split("\n\n")[1],
            "summary": summarize(rows), "rows": rows}
