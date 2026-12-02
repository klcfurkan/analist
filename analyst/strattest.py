"""Strategietest: instappen ná het cijfer, met realistische vertraging en varianten.

Stap 1 (GitHub, kost Twelve Data-credits): `collect` haalt per rood moment de
1-minuutcandles (4 uur ervoor t/m 65 min erna) en het werkelijke cijfer op en
bewaart alles in strat_data.json. Daarna kan de analyse onbeperkt opnieuw.

Stap 2 (`analyse`): rooster van varianten
  min. verrassing  0,25 / 0,5 / 1,0  (in vuistregel-eenheden, gewogen over de cijfers)
  vertraging       0 / 1 / 2 min     (instap = open van de candle op T+vertraging)
  stop             2 / 3 / 4 x ATR15 (goud minimaal $20)
  uitstap          na 5 / 15 / 30 min, take profit geen / 1,5 / 2 x de stop
Kosten: spread bij nieuws (goud $1,50, BTC 2x de normale, valuta 2x de normale).
Keuze op mei-aug (train), controle op sep-nov (test). Alleen wat in beide werkt telt.
"""
import itertools
import time
from datetime import datetime, timedelta

from . import analysis
from . import backtest as bt
from . import calendar as cal
from . import instruments as ins
from .util import UTC, FetchError, iso, parse_iso

THR = (0.25, 0.5, 1.0)
DELAY = (0, 1, 2)
STOP_K = (2, 3, 4)
HOLD = (5, 15, 30)
TP_K = (None, 1.5, 2.0)
SPLIT = "2026-09-01"


def collect(cfg, td_key, start, end, log=print, instruments=("XAU", "BTC")):
    stamps = bt.snapshots(start, end)
    raws = []
    for cands in bt.pick_weekly(stamps):
        for ts, mime in sorted(cands, key=lambda x: "json" not in x[1])[:6]:
            try:
                raws.append(bt.fetch_snapshot(ts))
                break
            except (FetchError, ValueError):
                pass
            finally:
                time.sleep(1.5)
    try:
        raws.append(cal.fetch_ff())
    except (FetchError, ValueError):
        pass
    s_dt = datetime.strptime(start, "%Y%m%d").replace(tzinfo=UTC)
    e_dt = datetime.strptime(end, "%Y%m%d").replace(tzinfo=UTC) + timedelta(days=1)
    rel = [e for e in bt.build_events(raws, cfg) if e["impact"] == "High" and s_dt <= parse_iso(e["time"]) < e_dt]
    from .market import Market
    market = Market()
    out = []
    for c in cal.clusters(rel):
        cur = c.get("currency", "USD")
        t = parse_iso(c["time"])
        if t > datetime.now(UTC) - timedelta(minutes=70):
            continue
        acts = {e["id"]: {"value": e["actual_v"]} for e in c["events"] if e.get("actual_v") is not None}
        s, parts, conflict = analysis.surprise(c, acts)
        if s is None:
            continue
        item = {"time": c["time"], "title": c["title"], "currency": cur, "surprise_gold": round(s, 3),
                "conflict": conflict, "candles": {}}
        wanted = (["XAU", "BTC"] if cur == "USD" else (["FX"] if "FX" in instruments else []))
        for inst in wanted:
            if inst not in instruments:
                continue
            try:
                m1 = bt.fetch_minutes(market, t, instrument=inst, currency=cur)
            except FetchError as e:
                log(f"  {c['time']} {inst}: {e}")
                m1 = []
            item["candles"][inst] = [[x["t"], x["o"], x["h"], x["l"], x["c"]] for x in m1]
            if inst != "BTC":
                time.sleep(8)
        log(f"{c['time']} {cur} s={s:+.2f} " + " ".join(f"{k}:{len(v)}" for k, v in item["candles"].items()))
        out.append(item)
    return {"generated": iso(datetime.now(UTC)), "period": [start, end], "items": out}


def _cs(rows):
    return [{"t": r[0], "o": r[1], "h": r[2], "l": r[3], "c": r[4]} for r in rows]


def trade(m1, t_ms, side, thr_ok, delay, stop_k, hold, tp_k, spread, min_stop):
    """Eén trade; geeft R (netto) of None."""
    if not thr_ok:
        return None
    a15 = bt.atr15_before(m1, t_ms)
    after = [c for c in m1 if c["t"] >= t_ms]
    if not a15 or len(after) < delay + hold + 1:
        return None
    entry = after[delay]["o"]
    dist = max(min_stop, stop_k * a15)
    sl = entry - side * dist
    tp = entry + side * tp_k * dist if tp_k else None
    for c in after[delay:delay + hold]:
        if (c["l"] <= sl) if side > 0 else (c["h"] >= sl):
            return (-dist - spread) / dist
        if tp is not None and ((c["h"] >= tp) if side > 0 else (c["l"] <= tp)):
            return (tp_k * dist - spread) / dist
    exit_ = after[delay + hold - 1]["c"]
    return (side * (exit_ - entry) - spread) / dist


def analyse(data, cfg):
    spreads = {"XAU": cfg["account"].get("spread_news_usd", 1.5),
               "BTC": 2 * ins.spec(cfg, "BTCUSD")["spread"]}
    min_stop = {"XAU": cfg.get("tactics", {}).get("red_stop_min_usd", 20), "BTC": 0}
    results = []
    for thr, delay, k, hold, tpk in itertools.product(THR, DELAY, STOP_K, HOLD, TP_K):
        for inst in ("XAU", "BTC"):
            tr, te = [], []
            for it in data["items"]:
                rows = it["candles"].get(inst)
                if not rows or it["conflict"]:
                    continue
                s = it["surprise_gold"]
                side = 1 if s > 0 else -1          # BTC reageert als goud op de dollar
                r = trade(_cs(rows), parse_iso(it["time"]).timestamp() * 1000, side, abs(s) >= thr,
                          delay, k, hold, tpk, spreads[inst], min_stop[inst])
                if r is None:
                    continue
                (tr if it["time"] < SPLIT else te).append(r)
            if not tr or not te:
                continue
            avg = lambda xs: sum(xs) / len(xs)
            results.append({"inst": inst, "thr": thr, "delay": delay, "stop_k": k, "hold": hold, "tp_k": tpk,
                            "n_train": len(tr), "avg_train": round(avg(tr), 3), "hit_train": round(100 * sum(x > 0 for x in tr) / len(tr)),
                            "n_test": len(te), "avg_test": round(avg(te), 3), "hit_test": round(100 * sum(x > 0 for x in te) / len(te)),
                            "avg_all": round(avg(tr + te), 3), "n_all": len(tr + te)})
    return results
