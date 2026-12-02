"""Track record van alle adviezen (vooraf, uur, final).

Na de sluittijd van een advies loopt het systeem de koers van 5-minuutcandles na:
eerst geraakt = uitkomst (SL of TP; zitten beide in dezelfde candle, dan telt SL),
anders sluiten op de sluittijd. De normale spread gaat eraf. Resultaat in pips,
R (winst / stopafstand) en euro's (R x risico van het advies).

Aannames (eerlijk vermeld op het dashboard): instap op de koers van het advies,
geen slippage, spread = normale spread uit config (bij nieuws vaak hoger).
"""
from datetime import timedelta

from . import instruments as ins
from .util import iso, parse_iso

ADVICE_KINDS = ("lean", "hourly", "ready")
MAX_PER_RUN = 6          # Twelve Data: max 8 verzoeken per minuut
GIVE_UP_DAYS = 3         # zonder koersdata na zoveel dagen: overslaan


def label(report):
    k = report["kind"]
    if k == "lean":
        return f"{report.get('hours')}u vooraf"
    if k == "hourly":
        return "uuranalyse"
    return "final (5 min)"


def close_time(report, h, event_time, cfg):
    if h.get("close_iso"):
        return parse_iso(h["close_iso"])
    if event_time:
        return parse_iso(event_time) + timedelta(minutes=int(cfg.get("tactics", {}).get("news_entry_hold_minutes", 15)))
    return None


def simulate(cs, side, entry, sl, tp, start, end):
    """Geeft (uitkomst, exitkoers) of None als er te weinig data is."""
    s_ms, e_ms = start.timestamp() * 1000, end.timestamp() * 1000
    path = [c for c in cs if c["t"] + 5 * 60000 > s_ms and c["t"] < e_ms]
    need = max(1, int((e_ms - s_ms) / (5 * 60000) * 0.5))
    if not path:
        return None
    for c in path:
        if side == "BUY":
            if c["l"] <= sl:
                return "SL", sl
            if c["h"] >= tp:
                return "TP", tp
        else:
            if c["h"] >= sl:
                return "SL", sl
            if c["l"] <= tp:
                return "TP", tp
    if len(path) < need or path[-1]["t"] + 10 * 60000 < e_ms:
        return None                      # te weinig data om te zeggen dat er niets geraakt is
    return "tijd", path[-1]["c"]


def evaluate_one(market, cfg, report, h, event_time, now):
    sym, side = h["symbol"], h.get("side")
    if not side or not h.get("sl") or not h.get("tp") or not h.get("entry"):
        return {"skip": "geen niveaus"}
    start, end = parse_iso(report["created"]), close_time(report, h, event_time, cfg)
    if end is None or end <= start:
        return {"skip": "geen sluittijd"}
    if now < end + timedelta(minutes=10):
        return None                                   # nog niet klaar
    n = int((end - start).total_seconds() / 300) + 3
    cs = ins.candles(market, sym, "5m", min(n, 1000), start=start)
    res = simulate(cs, side, h["entry"], h["sl"], h["tp"], start, end)
    if res is None:
        return {"skip": "geen koersdata"} if now - end > timedelta(days=GIVE_UP_DAYS) else None
    why, exit_ = res
    d = 1 if side == "BUY" else -1
    spread = ins.spec(cfg, sym)["spread"]
    pnl = d * (exit_ - h["entry"]) - spread
    dist = abs(h["entry"] - h["sl"])
    r = pnl / dist if dist else 0.0
    out = {"symbol": sym, "side": side, "strength": h.get("strength"), "entry": h["entry"], "exit": exit_,
           "sl": h["sl"], "tp": h["tp"], "result": why, "r": round(r, 2),
           "eur": round(r * h["loss"], 2) if h.get("loss") and not h.get("too_small") else None,
           "pips": round(pnl / ins.pip(sym), 1) if ins.is_fx(sym) else round(pnl, 2),
           "close": iso(end)}
    return out


def summarize(items):
    def agg(xs):
        xs = [x for x in xs if "r" in x]
        if not xs:
            return {"n": 0}
        wins = sum(1 for x in xs if x["r"] > 0)
        eurs = [x["eur"] for x in xs if x.get("eur") is not None]
        return {"n": len(xs), "wins": wins, "hit": round(wins / len(xs) * 100),
                "avg_r": round(sum(x["r"] for x in xs) / len(xs), 2),
                "total_r": round(sum(x["r"] for x in xs), 2),
                "eur": round(sum(eurs), 2) if eurs else None,
                "tp": sum(1 for x in xs if x["result"] == "TP"), "sl": sum(1 for x in xs if x["result"] == "SL")}
    vals = list(items.values())
    by_label, by_sym = {}, {}
    for x in vals:
        if "r" in x:
            by_label.setdefault(x["label"], []).append(x)
            by_sym.setdefault(x["symbol"], []).append(x)
    return {"all": agg(vals), "by_label": {k: agg(v) for k, v in by_label.items()},
            "by_symbol": {k: agg(v) for k, v in by_sym.items()}}


def update(st, market, cfg, now, cluster_times=None):
    """Rekent openstaande adviezen na. Geeft het aantal nieuwe uitkomsten."""
    tr = st.read("tracker.json", {"items": {}}) or {"items": {}}
    items = tr.setdefault("items", {})
    idx = st.read("index.json", {"reports": []}) or {"reports": []}
    cluster_times = cluster_times or {}
    done = 0
    for meta in sorted(idx.get("reports", []), key=lambda r: r["created"]):
        if meta["kind"] not in ADVICE_KINDS or done >= MAX_PER_RUN:
            continue
        rep = None
        for sym_key in ("XAUUSD", "BTCUSD", "USDCHF", "EURUSD", "GBPUSD", "USDJPY", "USDCAD", "AUDUSD", "NZDUSD"):
            key = f"{meta['id']}:{sym_key}"
            if key in items:
                continue
            if rep is None:
                rep = st.read(f"reports/{meta['id']}.json") or {}
            hs = [h for h in (rep.get("advice") or rep.get("lean") or []) if h and h.get("symbol") == sym_key]
            if not hs:
                continue
            ev_time = rep.get("event_time") or cluster_times.get(rep.get("cluster"))
            res = evaluate_one(market, cfg, rep, hs[0], ev_time, now)
            if res is None:
                continue
            res.update({"report": meta["id"], "kind": meta["kind"], "label": label(rep),
                        "cluster": rep.get("cluster"), "created": rep["created"], "title": rep.get("title")})
            items[key] = res
            done += 1
    if done:
        tr["summary"] = summarize(items)
        tr["updated"] = iso(now)
        st.write("tracker.json", tr)
    return done
