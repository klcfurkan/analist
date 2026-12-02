"""De analyse: marktcontext, scenario's vóór een event, beoordeling na publicatie.

Beslisregels (bewust eenvoudig en controleerbaar; NIET gekalibreerd op
historische data — dat volgt in de backtestfase):

Vóór publicatie
  Altijd NO TRADE. De richting hangt af van het cijfer; vooraf positie nemen is
  vooral gokken op de uitkomst, met het hoogste spread- en slippagerisico.
  Het rapport geeft wel scenario's met voorwaarden.

Na publicatie (T+5 en bevestiging op T+30 / T+45)
  1. Verrassing S: per event (werkelijk - verwachting) / drempel, omgerekend
     naar de verwachte richting voor goud en gewogen.  |S| < 0,5 = in lijn.
  2. Reactie R: koersbeweging sinds de publicatie in ATR(M15)-eenheden.
  BUY/SELL alleen als ALLES klopt:
     - duidelijke verrassing (|S| >= 0,5), of bij events zonder cijfer een
       duidelijke, standhoudende beweging (alleen bij de bevestiging);
     - goud beweegt in de richting die het cijfer doet verwachten;
     - de beweging is groot genoeg (|R| >= 0,3 op T+5, >= 0,5 op T+30);
     - niet doorgeschoten (|R| <= 3,5);
     - de spike is niet voor meer dan de helft teruggedraaid;
     - er ligt geen belangrijk niveau vlak voor de prijs (< 0,5 x ATR).
  Anders NO TRADE, met de reden en wat de conclusie zou veranderen.

Het systeem kent geen quotum: als er geen goede kans is, blijft het NO TRADE.
"""
from datetime import timedelta

from . import events as ev
from . import indicators as ind
from . import instruments as ins
from . import risk as rk
from .util import UTC, fmt_local, iso, local, num, parse_iso, pct, usd

DIR_NL = {1: "bullish", -1: "bearish", 0: "neutraal"}
GOLD_NL = {1: "stijging", -1: "daling"}


# ======================================================================
# marktcontext
# ======================================================================

def build_context(market, now, cfg):
    ctx = {"now": iso(now), "source": market.source, "missing": []}
    spot = market.spot()
    h1 = market.gold("1h", 400)
    m15 = market.gold("15m", 200)
    d1 = market.gold("1d", 260)
    ctx["spot"] = spot
    last = h1[-1]["c"] if h1 else None
    price = spot or last
    ctx["price"] = price
    if not h1 or not d1 or not m15:
        ctx["missing"].append("Koershistorie (candles) deels niet beschikbaar: technische analyse onvolledig.")
    closes_h1 = [c["c"] for c in h1]
    closes_d1 = [c["c"] for c in d1]
    ctx["atr_m15"] = ind.atr(m15[:-1]) if m15 else None
    ctx["atr_h1"] = ind.atr(h1[:-1]) if h1 else None
    ctx["atr_d1"] = ind.atr(d1[:-1]) if d1 else None
    ctx["ema_h1"] = {n: ind.ema(closes_h1, n) for n in (20, 50, 200)}
    ctx["ema_d1"] = {n: ind.ema(closes_d1, n) for n in (20, 50, 200)}
    ctx["rsi_h1"] = ind.rsi(closes_h1)
    ctx["trend_h1"] = ind.trend_label(price, ctx["ema_h1"][20], ctx["ema_h1"][50], ctx["ema_h1"][200])
    ctx["trend_d1"] = ind.trend_label(price, ctx["ema_d1"][20], ctx["ema_d1"][50], ctx["ema_d1"][200])

    lv = ind.session_levels(h1, now) if h1 else {}
    ctx["levels"] = lv
    sw_hi, sw_lo = ind.swings(h1) if h1 else ([], [])
    named = [("hoogste punt vorige week", lv.get("pweek_high")), ("laagste punt vorige week", lv.get("pweek_low")),
             ("hoogste punt gisteren", lv.get("yday_high")), ("laagste punt gisteren", lv.get("yday_low")),
             ("hoogste punt vandaag", lv.get("today_high")), ("laagste punt vandaag", lv.get("today_low")),
             ("top Aziatische sessie", lv.get("asia_high")), ("bodem Aziatische sessie", lv.get("asia_low"))]
    named += [("recente top", p) for p in sw_hi[-4:]] + [("recente bodem", p) for p in sw_lo[-4:]]
    step = cfg.get("market", {}).get("round_level_step", 25)
    gap = 0.15 * ctx["atr_h1"] if ctx["atr_h1"] else None
    ctx["supports"], ctx["resistances"] = ind.nearest_levels(price, named, step, gap) if price else ([], [])

    # bewegingen
    today = now.astimezone(UTC).date()
    today_h1 = [c for c in h1 if parse_ms(c["t"]).date() == today]
    ctx["change_today"] = (price / today_h1[0]["o"] - 1) * 100 if today_h1 and price else None
    ctx["change_24h"] = (price / h1[-25]["c"] - 1) * 100 if len(h1) > 25 and price else None
    ctx["change_5d"] = (price / d1[-6]["c"] - 1) * 100 if len(d1) > 6 and price else None
    if lv.get("today_high") and ctx["atr_d1"]:
        ctx["range_today_atr"] = (lv["today_high"] - lv["today_low"]) / ctx["atr_d1"]
    else:
        ctx["range_today_atr"] = None
    ctx["move_4h_atr"] = ((price - h1[-5]["c"]) / ctx["atr_h1"]
                          if len(h1) > 5 and ctx["atr_h1"] and price else None)

    # dollar (EUR/USD omgekeerd)
    eu = market.eurusd("1h", 150)
    if len(eu) > 25:
        ctx["eurusd"] = eu[-1]["c"]
        ctx["eurusd_24h"] = (eu[-1]["c"] / eu[-25]["c"] - 1) * 100
        ctx["eurusd_5d"] = (eu[-1]["c"] / eu[-121]["c"] - 1) * 100 if len(eu) > 121 else None
    else:
        ctx["eurusd"] = ctx["eurusd_24h"] = ctx["eurusd_5d"] = None
        ctx["missing"].append("EUR/USD (dollarsterkte) niet beschikbaar.")

    # rente
    ctx["rates"] = {}
    allrates = market.rates()
    for sid, name in (("DGS2", "2-jaars"), ("DGS10", "10-jaars"), ("DFII10", "10-jaars reëel")):
        obs = allrates.get(sid)
        if obs:
            prev = obs[-6][1] if len(obs) > 5 else None
            ctx["rates"][sid] = {"name": name, "date": obs[-1][0], "value": obs[-1][1],
                                 "chg5": (obs[-1][1] - prev) if prev is not None else None}
    if not ctx["rates"]:
        ctx["missing"].append("Rentecijfers (FRED) niet beschikbaar.")

    ctx["errors"] = list(market.errors)
    ctx["notes"] = list(market.notes)
    return ctx


def parse_ms(ms):
    from datetime import datetime
    return datetime.fromtimestamp(ms / 1000, UTC)


def market_summary(ctx):
    """Kort marktbeeld voor het dashboard (market.json)."""
    return {
        "updated": ctx["now"], "price": ctx["price"], "source": ctx["source"],
        "trend_h1": ctx["trend_h1"], "trend_d1": ctx["trend_d1"],
        "change_today": ctx["change_today"], "atr_h1": ctx["atr_h1"], "atr_d1": ctx["atr_d1"],
        "support": ctx["supports"][0] if ctx["supports"] else None,
        "resistance": ctx["resistances"][0] if ctx["resistances"] else None,
        "watch": watch_list(ctx), "summary": market_sentences(ctx),
        "eurusd_24h": ctx["eurusd_24h"], "missing": ctx["missing"], "errors": ctx["errors"],
    }


# ======================================================================
# gewone taal
# ======================================================================

LABEL = {"BUY": "Kopen overwegen", "SELL": "Verkopen overwegen", "NO TRADE": "Niet handelen"}
DIR_PLAIN = {"bullish": "omhoog", "bearish": "omlaag", "neutraal": "geen duidelijke richting"}


def _pct_words(x, since):
    if x is None:
        return ""
    if abs(x) < 0.05:
        return f"vrijwel gelijk aan {since}"
    return f"{num(abs(x), 1)}% {'hoger' if x > 0 else 'lager'} dan {since}"


def dollar_sentence(ctx):
    e = ctx.get("eurusd_24h")
    if e is None:
        return None
    if e < -0.1:
        return "De dollar is het afgelopen etmaal sterker geworden; dat drukt meestal op goud."
    if e > 0.1:
        return "De dollar is het afgelopen etmaal zwakker geworden; dat helpt goud meestal."
    return "De dollar is het afgelopen etmaal stabiel."


def market_sentences(ctx):
    out = []
    if ctx["price"]:
        out.append(f"Goud staat op {usd(ctx['price'])}, {_pct_words(ctx['change_today'], 'vannacht')}.")
    out.append(f"Korte termijn (uurgrafiek): {ctx['trend_h1']}. Lange termijn (daggrafiek): {ctx['trend_d1']}.")
    d = dollar_sentence(ctx)
    if d:
        out.append(d)
    if ctx["atr_h1"]:
        out.append(f"Een normale beweging is nu ongeveer {usd(ctx['atr_h1'], 0)} per uur.")
    return out


def watch_list(ctx):
    """Belangrijke prijzen met uitleg, van hoog naar laag."""
    out = []
    for i, lv in enumerate(ctx["resistances"][:2]):
        out.append({"type": "plafond", "name": lv[0], "price": lv[1],
                    "note": "Hier kan een stijging stokken. Komt goud er duidelijk boven, dan is verdere stijging "
                            "waarschijnlijker." if i == 0 else "Volgend plafond."})
    for i, lv in enumerate(ctx["supports"][:2]):
        out.append({"type": "vloer", "name": lv[0], "price": lv[1],
                    "note": "Hier kan een daling stoppen. Zakt goud er duidelijk onder, dan is verdere daling "
                            "waarschijnlijker." if i == 0 else "Volgende vloer."})
    out.sort(key=lambda x: -x["price"])
    return out


def finalize(r):
    """Voegt de leesbare velden toe die het dashboard en de meldingen gebruiken."""
    c = r["conclusion"]
    c["label"] = LABEL[c["action"]]
    d = c["direction"].split(" ")[0]
    c["direction_plain"] = DIR_PLAIN.get(d, c["direction"])
    return r


# ======================================================================
# rapportsecties
# ======================================================================

def _lvl(x):
    if not x:
        return "n.b."
    return x[0] if x[0].startswith("rond getal") else f"{x[0]} · {usd(x[1])}"


def _dist(ctx, level):
    if not level or not ctx["price"]:
        return ""
    d = level[1] - ctx["price"]
    a = ctx["atr_h1"]
    return f"{usd(abs(d))}" + (f", {num(abs(d) / a, 1)}× ATR H1" if a else "")


def section_market(ctx):
    rows = [
        ["Prijs (XAU/USD)", usd(ctx["price"])],
        ["Sinds vannacht", pct(ctx["change_today"])],
        ["Afgelopen 24 uur", pct(ctx["change_24h"])],
        ["Afgelopen 5 dagen", pct(ctx["change_5d"])],
        ["Korte termijn (uurgrafiek)", ctx["trend_h1"]],
        ["Lange termijn (daggrafiek)", ctx["trend_d1"]],
        ["Normale beweging per uur / dag", f"{usd(ctx['atr_h1'], 0)} / {usd(ctx['atr_d1'], 0)}"],
    ]
    return {"title": "Marktbeeld", "rows": rows}


def section_technical(ctx):
    e1, e2 = ctx["ema_h1"], ctx["ema_d1"]
    lv = ctx["levels"]
    rows = [
        ["EMA 20 / 50 / 200 (H1)", " / ".join(usd(e1[n]) for n in (20, 50, 200))],
        ["EMA 20 / 50 / 200 (D1)", " / ".join(usd(e2[n]) for n in (20, 50, 200))],
        ["RSI 14 (H1)", num(ctx["rsi_h1"], 0)],
        ["ATR 14 M15 / H1 / D1", " / ".join(usd(ctx[k]) for k in ("atr_m15", "atr_h1", "atr_d1"))],
        ["Dagrange t.o.v. ATR D1", (num(ctx["range_today_atr"], 1) + "×") if ctx["range_today_atr"] else "n.b."],
        ["Beweging laatste 4 uur", (num(ctx["move_4h_atr"], 1, True) + "× ATR H1") if ctx["move_4h_atr"] is not None else "n.b."],
        ["High / low vandaag", f"{usd(lv.get('today_high'))} / {usd(lv.get('today_low'))}"],
        ["High / low gisteren", f"{usd(lv.get('yday_high'))} / {usd(lv.get('yday_low'))}"],
        ["High / low vorige week", f"{usd(lv.get('pweek_high'))} / {usd(lv.get('pweek_low'))}"],
        ["Aziatische sessie", f"{usd(lv.get('asia_high'))} / {usd(lv.get('asia_low'))}"],
    ]
    for i, s in enumerate(ctx["resistances"]):
        rows.append([f"Plafond {i + 1} (weerstand)", f"{_lvl(s)} (+{_dist(ctx, s)})"])
    for i, s in enumerate(ctx["supports"]):
        rows.append([f"Vloer {i + 1} (steun)", f"{_lvl(s)} (−{_dist(ctx, s)})"])
    text = ["ATR = gemiddelde beweging per periode; EMA = voortschrijdend gemiddelde; RSI boven 70 = "
            "snel gestegen, onder 30 = snel gedaald.", f"Bron candles: {ctx['source']}."] + ctx["notes"]
    return {"title": "Technische details", "rows": rows, "text": text, "collapsed": True}


def section_macro(ctx):
    rows = []
    if ctx["eurusd"] is not None:
        rows.append(["EUR/USD", num(ctx["eurusd"], 4)])
        rows.append(["EUR/USD 24 uur / 5 dagen", f"{pct(ctx['eurusd_24h'])} / {pct(ctx['eurusd_5d'])}"])
    for sid, r in ctx["rates"].items():
        ch = f" ({num(r['chg5'], 2, True)} in 5 dagen)" if r["chg5"] is not None else ""
        rows.append([f"Rente {r['name']} ({r['date']})", f"{num(r['value'], 2)}%{ch}"])
    text = []
    if dollar_sentence(ctx):
        text.append(dollar_sentence(ctx) + f" (EUR/USD {pct(ctx['eurusd_24h'])}; als EUR/USD daalt, wordt de "
                    "dollar sterker.)")
    real = ctx["rates"].get("DFII10")
    if real and real["chg5"] is not None:
        d = "gestegen" if real["chg5"] > 0.03 else ("gedaald" if real["chg5"] < -0.03 else "vrijwel gelijk")
        text.append(f"De reële 10-jaarsrente is in 5 dagen {d}. Hogere reële rente maakt goud (dat geen rente "
                    "oplevert) meestal minder aantrekkelijk.")
    text.append("Rentecijfers zijn dagwaarden met één werkdag vertraging.")
    return {"title": "Dollar en rente", "rows": rows, "text": text, "collapsed": True}


def section_news(news, limit=6):
    items = (news or {}).get("items", [])[:limit]
    if not items:
        return {"title": "Relevant nieuws", "text": ["Geen relevant nieuws gevonden in de laatste 48 uur."],
                "collapsed": True}
    return {"title": "Relevant nieuws", "collapsed": True, "links": [{"t": i["t"], "u": i["u"], "s": i["s"], "ts": i["ts"],
                                                    "cat": i["cat"]} for i in items]}


def section_events(cluster, tz, actuals=None):
    rows = []
    text = []
    for e in cluster["events"]:
        info = ev.classify(e["title"])
        a = (actuals or {}).get(e["id"])
        vals = f"verwacht {e['forecast'] or 'n.b.'} · vorig {e['previous'] or 'n.b.'}"
        if actuals is not None:
            vals = (f"werkelijk {ev.fmt_value(a['value'], e['unit']) if a else 'n.b.'} · " + vals)
        rows.append([f"{'🔴' if e['impact'] == 'High' else '🟠'} {e['title']}", vals])
        text.append(f"{e['title']}: {info['explain']}")
    head = f"{fmt_local(parse_iso(cluster['time']), tz)} (Nederlandse tijd)"
    return {"title": "Het event", "rows": [["Tijdstip", head]] + rows, "text": text}


# ======================================================================
# verrassing en scenario's
# ======================================================================

def surprise(cluster, actuals):
    """Gewogen verrassing in 'goudrichting' (+ = gunstig voor goud)."""
    parts = []
    for e in cluster["events"]:
        info = ev.classify(e["title"])
        a = actuals.get(e["id"])
        if not a or e["forecast_v"] is None or not info["threshold"] or not info["polarity"]:
            continue
        z = max(-3.0, min(3.0, (a["value"] - e["forecast_v"]) / info["threshold"]))
        g = -info["polarity"] * z
        if e.get("country") not in (None, "USD"):
            # buitenlands cijfer: sterker buitenland -> zwakkere dollar -> meestal goed voor goud
            g = -g
        parts.append({"id": e["id"], "title": e["title"], "z": z, "gold": g, "w": info["weight"],
                      "actual": a["value"], "forecast": e["forecast_v"], "unit": e["unit"]})
    if not parts:
        return None, parts, False
    s = sum(p["gold"] * p["w"] for p in parts) / sum(p["w"] for p in parts)
    conflict = any(p["gold"] > 0.5 for p in parts) and any(p["gold"] < -0.5 for p in parts)
    return s, parts, conflict


def size_label(s):
    a = abs(s)
    if a < 0.5:
        return "in lijn met de verwachting"
    if a < 1.5:
        return "duidelijke afwijking"
    return "grote verrassing"


def scenarios(cluster, ctx):
    out = []
    p = cluster["primary"]
    info = ev.classify(p["title"])
    sup = ctx["supports"][0] if ctx["supports"] else None
    res = ctx["resistances"][0] if ctx["resistances"] else None
    if info["polarity"] and p["forecast_v"] is not None and info["threshold"]:
        f, t, u = p["forecast_v"], info["threshold"], p["unit"]
        hi_dir = -info["polarity"]  # richting goud bij een hoger cijfer
        for label, val, gdir in ((f"Hoger dan verwacht (≥ {ev.fmt_value(f + t, u)})", f + t, hi_dir),
                                 (f"Lager dan verwacht (≤ {ev.fmt_value(f - t, u)})", f - t, -hi_dir)):
            usd_dir = "sterkere" if gdir < 0 else "zwakkere"
            lvl = sup if gdir < 0 else res
            act = "SELL" if gdir < 0 else "BUY"
            cond = (f"pas overwegen als goud na de publicatie {'daalt en onder' if gdir < 0 else 'stijgt en boven'} "
                    f"{_lvl(lvl)} blijft, en de beweging op T+5/T+30 standhoudt") if lvl else \
                "pas overwegen als de beweging na de publicatie standhoudt"
            out.append({"title": label, "text": f"Meestal {usd_dir} dollar → {DIR_NL[gdir]} voor goud. "
                                                f"{act} {cond}."})
        out.append({"title": f"In lijn ({ev.fmt_value(f - t, u)} – {ev.fmt_value(f + t, u)})",
                    "text": "Weinig verrassing. De reactie hangt dan af van details (revisies, onderliggende "
                            "cijfers) en is vaak kort en grillig → waarschijnlijk NO TRADE."})
        others = []
        for e in cluster["events"][1:]:
            oi = ev.classify(e["title"])
            if oi["polarity"] and e["forecast_v"] is not None and oi["threshold"]:
                hi = DIR_NL[-oi["polarity"]]
                others.append(f"{e['title']} (verwacht {e['forecast']}): hoger → {hi}, "
                              f"lager → {DIR_NL[oi['polarity']]} voor goud.")
        if others:
            out.append({"title": "Overige cijfers tegelijk", "text": " ".join(others) +
                        " Als de cijfers elkaar tegenspreken, is de reactie vaak grillig."})
        if p["previous_v"] is not None:
            d = f - p["previous_v"]
            if abs(d) >= t / 2:
                out.append({"title": "Verwachting t.o.v. vorige keer",
                            "text": f"De markt verwacht {'een stijging' if d > 0 else 'een daling'} ten opzichte "
                                    f"van vorige keer ({p['previous']} → {p['forecast']}). Dat is deels al in de "
                                    "prijs verwerkt; alleen een afwijking van de verwachting telt."})
    elif info["group"] == ev.FED:
        out.append({"title": "Havikachtig (minder of later renteverlagingen)",
                    "text": "Meestal sterkere dollar en hogere rente → bearish voor goud."})
        out.append({"title": "Duifachtig (meer of eerder renteverlagingen)",
                    "text": "Meestal zwakkere dollar en lagere rente → bullish voor goud."})
        out.append({"title": "Geen duidelijke boodschap",
                    "text": "Vaak eerst heen-en-weer bewegingen. Wachten op de bevestiging is dan verstandig."})
    else:
        out.append({"title": "Geen vaste regel",
                    "text": "Voor dit event is geen cijfermatige regel ingesteld. Na publicatie kijkt het systeem "
                            "alleen naar de prijsreactie."})
    return out


def positioning_notes(ctx, plain=False):
    """Waarschuwingen over hoe ver goud al bewogen heeft. plain=True: zonder vaktermen."""
    notes = []
    m4 = ctx.get("move_4h_atr")
    if m4 is not None and abs(m4) >= 1.5:
        d = "gestegen" if m4 > 0 else "gedaald"
        notes.append(f"Goud is de afgelopen 4 uur al flink {d}: een deel van het nieuws kan al in de prijs zitten."
                     + ("" if plain else f" ({num(abs(m4), 1)}× de normale uurbeweging, ATR H1)"))
    r = ctx.get("range_today_atr")
    if r is not None and r >= 1.0:
        notes.append("Goud beweegt vandaag al meer dan op een gemiddelde dag: reacties kunnen grillig zijn."
                     + ("" if plain else f" (dagrange {num(r, 1)}× ATR D1)"))
    rsi = ctx.get("rsi_h1")
    if rsi is not None and (rsi >= 70 or rsi <= 30):
        notes.append(f"Goud is de laatste uren {'snel gestegen' if rsi >= 70 else 'snel gedaald'}; "
                     "een adempauze ligt voor de hand."
                     + ("" if plain else f" (RSI H1 {num(rsi, 0)})"))
    return notes


# ======================================================================
# reactie na publicatie
# ======================================================================

def reaction(market, event_time, now, sym="XAUUSD"):
    """Koersreactie op 1-minuutcandles sinds de publicatie."""
    m1 = ins.candles(market, sym, "1m", 200, start=event_time - timedelta(minutes=30))
    m15 = ins.candles(market, sym, "15m", 120)
    pre15 = [c for c in m15 if parse_ms(c["t"]) + timedelta(minutes=15) <= event_time]
    atr15 = ind.atr(pre15) if pre15 else None
    et_ms = event_time.timestamp() * 1000
    after = [c for c in m1 if c["t"] >= et_ms]
    before = [c for c in m1 if c["t"] < et_ms]
    if not after or not atr15:
        return None
    ref = after[0]["o"] if not before else before[-1]["c"]
    cur = after[-1]["c"]
    hi = max(c["h"] for c in after)
    lo = min(c["l"] for c in after)
    move = cur - ref
    d = 1 if move > 0 else (-1 if move < 0 else 0)
    extent = (hi - ref) if d > 0 else (ref - lo) if d < 0 else 0
    retrace = (extent - abs(move)) / extent if extent > 0 else 0.0
    return {"ref": ref, "price": cur, "high": hi, "low": lo, "move": move, "dir": d,
            "R": move / atr15, "atr15": atr15, "retrace": retrace,
            "spike_up_atr": (hi - ref) / atr15, "spike_down_atr": (ref - lo) / atr15,
            "minutes": len(after)}


RED_MIN_SURPRISE = ev.RED_FACTOR   # terugtest mei-nov 2026: rood nieuws ook bij kleinere verrassingen positief


def decide(cluster, s, parts, conflict, rx, ctx, stage):
    """Geeft (actie, richting, kans, redenen, onzekerheden, verandert-als)."""
    reasons, unc, changes = [], [], []
    if cluster.get("impact") == "Medium":
        d = "neutraal" if s is None or abs(s) < 0.5 else DIR_NL[1 if s > 0 else -1]
        return ("NO TRADE", d, "laag",
                ["Oranje nieuws: in de terugtest (mei–nov 2026, 33 trades) gaf handelen op oranje nieuws verlies, "
                 "bij elke stopgrootte."],
                ["De beweging van goud na oranje nieuws is meestal te klein om de spread terug te verdienen."],
                ["Alleen als de terugtest of de live meting later wel een voordeel laat zien."])
    numeric = s is not None
    min_s = RED_MIN_SURPRISE if cluster.get("impact") == "High" else 0.5
    exp_dir = (1 if s > 0 else -1) if numeric and abs(s) >= min_s else 0
    min_r = 0.3 if stage == "post" else 0.5

    if rx is None:
        unc.append("Geen koersdata rond de publicatie: de reactie kan niet beoordeeld worden.")
        return "NO TRADE", DIR_NL.get(exp_dir, "onzeker") if numeric else "onzeker", "n.v.t.", \
            ["Koersreactie onbekend."], unc, ["Zodra koersdata beschikbaar is, volgt een nieuwe beoordeling."]

    R, d = rx["R"], rx["dir"]
    res = [x for x in ctx["resistances"] if x[1] > rx["price"]]
    sup = [x for x in ctx["supports"] if x[1] < rx["price"]]
    nxt = (res[0] if res else None) if d > 0 else (sup[0] if sup else None)
    room = abs(nxt[1] - rx["price"]) / rx["atr15"] if nxt else None

    if numeric:
        reasons.append(f"Het cijfer: {size_label(s)} (verrassingsscore {num(s, 1, True)}; plus = gunstig voor goud).")
        if conflict:
            unc.append("De cijfers spreken elkaar tegen (bijv. sterke banen maar hogere werkloosheid).")
    else:
        unc.append("Geen werkelijk cijfer beschikbaar: de beoordeling rust alleen op de prijsreactie.")
    reasons.append(f"Reactie: goud {usd(abs(rx['move']))} {'omhoog' if d > 0 else 'omlaag' if d < 0 else 'vlak'} "
                   f"sinds de publicatie, {num(abs(R), 1)}× een normale kwartierbeweging (ATR M15). "
                   f"Van de eerste uitschieter is {rx['retrace'] * 100:.0f}% teruggegeven.")

    def no(reason, change):
        reasons.append(reason)
        changes.append(change)
        direction = DIR_NL[exp_dir] if exp_dir else (DIR_NL[d] if abs(R) >= min_r else "onzeker")
        return "NO TRADE", direction, "laag", reasons, unc, changes

    if numeric:
        if exp_dir == 0:
            return no("Cijfer in lijn met de verwachting: geen duidelijke richting uit het nieuws.",
                      "Alleen bij een duidelijke, standhoudende uitbraak buiten de range zou een kans ontstaan.")
        if conflict and abs(s) < 1.0:
            return no("Gemengde cijfers zonder duidelijke overmaat.", "Wacht tot de markt een kant kiest.")
        if abs(R) < min_r:
            return no("Goud reageert (nog) nauwelijks.",
                      f"Wordt {'BUY' if exp_dir > 0 else 'SELL'} als goud alsnog duidelijk "
                      f"{'stijgt' if exp_dir > 0 else 'daalt'} en dat standhoudt.")
        if d != exp_dir:
            return no("Goud beweegt tegen de richting die het cijfer doet verwachten: de markt kijkt naar iets "
                      "anders (revisies, details, positionering).",
                      "Pas als de reactie draait in de richting van het cijfer kan een kans ontstaan.")
    else:
        if stage == "post":
            return no("Bij een event zonder cijfer wacht het systeem de bevestiging af.",
                      "Op de bevestiging volgt een nieuwe beoordeling.")
        if abs(R) < 1.0 or rx["retrace"] > 0.38:
            return no("Geen duidelijke, standhoudende beweging.",
                      "Een kans ontstaat pas bij een sterke beweging (≥ 1× ATR M15) die standhoudt.")
        exp_dir = d

    if abs(R) > 3.5:
        return no(f"Goud is al ver bewogen ({num(abs(R), 1)}× een normale kwartierbeweging): je stapt dan "
                  "mogelijk in aan het einde van de beweging.",
                  "Een terugval naar een steun/weerstand die houdt, kan later een betere instap geven.")
    if rx["retrace"] > 0.5:
        return no("De eerste spike is grotendeels teruggedraaid.",
                  "Wordt pas weer interessant bij een nieuwe beweging voorbij de spike-extreem.")
    if room is not None and room < 0.5:
        return no(f"Belangrijk niveau vlak voor de prijs: {_lvl(nxt)}.",
                  f"Wordt {'BUY' if d > 0 else 'SELL'} bij een duidelijke doorbraak van {_lvl(nxt)}.")

    action = "BUY" if exp_dir > 0 else "SELL"
    strong = numeric and abs(s) >= 1.5 and abs(R) >= 1.0
    prob = "middel" if strong else "laag"
    reasons.append(f"Cijfer en reactie wijzen dezelfde kant op ({DIR_NL[exp_dir]}) en de beweging houdt stand.")
    if nxt:
        reasons.append(f"Eerstvolgende prijs waar het kan stokken: {_lvl(nxt)} "
                       f"({num(room, 1)}× een normale kwartierbeweging ruimte).")
    changes.append(f"Vervalt als goud terugkeert naar het niveau van vóór de publicatie ({usd(rx['ref'])}).")
    if nxt:
        changes.append(f"Sterker bij doorbraak van {_lvl(nxt)}; zwakker als goud daar keert.")
    unc.append("Spread en slippage bij je broker zijn rond nieuws hoger dan normaal en hier niet meegerekend.")
    unc.append("De beslisregels zijn nog niet getest op historische data: behandel dit als een onderbouwde "
               "inschatting, niet als bewezen voordeel.")
    return action, DIR_NL[exp_dir], prob, reasons, unc, changes


# ======================================================================
# richting en plan (de kop bovenaan elk rapport)
# ======================================================================

_TREND = {"omhoog": 1.0, "zijwaarts, licht omhoog": 0.5, "zijwaarts, licht omlaag": -0.5, "omlaag": -1.0}


def pre_bias(ctx):
    """Voorkeursrichting vóór het nieuws, uit trend, dollar en rente.

    Dit zegt niets over het cijfer zelf; het geeft aan welk scenario de markt
    de wind mee heeft. Niet gekalibreerd: zekerheid is daarom altijd 'laag'.
    """
    score, why = 0.0, []
    for key, name in (("trend_h1", "korte termijn"), ("trend_d1", "lange termijn")):
        v = _TREND.get(ctx.get(key), 0)
        score += v
        if v:
            why.append(f"Trend {name}: {ctx[key]}.")
    e = ctx.get("eurusd_24h")
    if e is not None and abs(e) > 0.15:
        score += 0.5 if e > 0 else -0.5
        why.append("De dollar is zwakker geworden (gunstig voor goud)." if e > 0
                   else "De dollar is sterker geworden (ongunstig voor goud).")
    real = (ctx.get("rates") or {}).get("DFII10")
    if real and real.get("chg5") is not None and abs(real["chg5"]) > 0.05:
        score += 0.5 if real["chg5"] < 0 else -0.5
        why.append("De reële rente daalt (gunstig voor goud)." if real["chg5"] < 0
                   else "De reële rente stijgt (ongunstig voor goud).")
    bias = "bullish" if score >= 1.5 else "bearish" if score <= -1.5 else "neutraal"
    if not why:
        why.append("Trend, dollar en rente geven geen duidelijke richting.")
    return bias, score, why


def _step(side, when, entry, stop, target, text, preferred=False, kind="bevestiging", sz=None, cond=None):
    rr = None
    if entry and stop and target and abs(entry - stop) > 0:
        rr = abs(target - entry) / abs(entry - stop)
    return {"side": side, "when": when, "entry": entry, "stop": stop, "target": target, "rr": rr,
            "text": text, "preferred": preferred, "kind": kind, "size": sz, "cond": cond}


def pick_target(ctx, entry, side, min_dist):
    """Eerste niveau minstens `min_dist` voorbij de instap; anders instap ± min_dist."""
    if entry is None:
        return None, "n.b."
    pool = ctx["resistances"] if side == "BUY" else ctx["supports"]
    for name, price in pool:
        if (price - entry if side == "BUY" else entry - price) >= min_dist:
            return price, f"{name} · {usd(price)}"
    if not min_dist:
        return None, "geen duidelijk niveau"
    tgt = entry + min_dist if side == "BUY" else entry - min_dist
    return tgt, f"{usd(tgt)} (één normale beweging verder)"


def _sized(cfg, ctx, entry, stop, target, news):
    acc = rk.account(cfg)
    sz = rk.size(acc, entry, stop, target, ctx["price"], ctx.get("eurusd"), news=news)
    return sz, rk.describe(sz, acc)


def _conditions(cluster, factor=1.0):
    p = cluster["primary"]
    info = ev.classify(p["title"])
    numeric = bool(info["polarity"] and p["forecast_v"] is not None and info["threshold"])
    if numeric:
        # grenzen afronden naar de nauwkeurigheid waarmee het cijfer gepubliceerd wordt (naar buiten toe),
        # zodat er nooit twee keer hetzelfde getal staat en 'gelijk aan de verwachting' altijd 'niets doen' is
        b = ev.bounds(p["title"], p.get("forecast"), p["forecast_v"], p["unit"], factor)
        lo, hi = b["lo"], b["hi"]
        name = p["title"]   # noem het cijfer bij naam: er kunnen er meer tegelijk uitkomen
        if info["polarity"] > 0:   # hoger = slecht voor goud
            bull, bear = f"{name} ≤ {lo} is", f"{name} ≥ {hi} is"
        else:
            bull, bear = f"{name} ≥ {hi} is", f"{name} ≤ {lo} is"
        between = b["between"]
    elif info["group"] == ev.FED:
        bull, bear, between = "de Fed een milde toon aanslaat", "de Fed een strenge toon aanslaat", None
    else:
        bull, bear, between = "het nieuws goud omhoog duwt", "het nieuws goud omlaag duwt", None
    return info, numeric, bull, bear, between


def event_plan(cluster, ctx, cfg):
    """Plan voor het nieuwsmoment: instappen op het nieuws en/of na bevestiging."""
    tz = cfg["timezone"]
    tac = cfg.get("tactics", {})
    acc = rk.account(cfg)
    t = parse_iso(cluster["time"])
    hhmm = fmt_local(t, tz, False)
    hold = int(tac.get("news_entry_hold_minutes", 15))
    max_hold = int(tac.get("news_entry_max_minutes", 15))
    close_at = fmt_local(t + timedelta(minutes=hold), tz, False)
    max_at = fmt_local(t + timedelta(minutes=max_hold), tz, False)
    info, numeric, bull, bear, between = _conditions(
        cluster, RED_MIN_SURPRISE if cluster["impact"] == "High" else 1.0)
    bias, score, why = pre_bias(ctx)
    a15 = ctx.get("atr_m15") or (ctx.get("atr_h1") or 0) / 2
    price = ctx["price"]
    steps = []

    # 1. instappen op het nieuws (alleen rood): direct na het cijfer, ruime stop, na 15 min sluiten.
    #    Terugtest mei-nov 2026: richting 14/18 goed; krappe stops werden door de eerste uitschieters geraakt.
    if tac.get("news_entry", True) and numeric and price and a15 and cluster["impact"] == "High":
        sd = max(float(tac.get("red_stop_min_usd", 20)), float(tac.get("red_stop_atr15", 3)) * a15)
        for side, cond in (("BUY", bull), ("SELL", bear)):
            sgn = 1 if side == "BUY" else -1
            stop = price - sgn * sd
            sz, money_txt = _sized(cfg, ctx, price, stop, None, news=True)
            steps.append(_step(
                side, hhmm, price, stop, None,
                f"Om {hhmm}, zodra {cond}: binnen 1-2 minuten {side} {rk.lots_str(sz['lots'])} rond de prijs op "
                f"dat moment (nu ±{usd(price, 0)}). Later dan {fmt_local(t + timedelta(minutes=3), tz, False)}: niet "
                f"meer instappen. Stop {usd(sd)} {'onder' if side == 'BUY' else 'boven'} je instap, direct in de order. "
                f"Geen take profit: sluit om {close_at}, met winst of verlies. {money_txt}",
                (bias == "bullish") == (side == "BUY") and bias != "neutraal",
                "nieuws", sz, cond))

    # 1b. dezelfde instap op BTC (terugtest: richting 20/26 goed, +0,31R per trade); jij kiest goud of BTC
    btc = ctx.get("btc") or {}
    if (tac.get("btc", False) and numeric and cluster["impact"] == "High" and btc.get("price")
            and btc.get("atr_m15")):
        bp, bsd = btc["price"], float(tac.get("red_stop_atr15", 3)) * btc["atr_m15"]
        for side, cond in (("BUY", bull), ("SELL", bear)):
            sgn = 1 if side == "BUY" else -1
            sz = ins.size(cfg, "BTCUSD", bp, bp - sgn * bsd, bp, ctx.get("eurusd"),
                          spread=ins.spec(cfg, "BTCUSD")["spread"] * 2)
            st = _step(side, hhmm, bp, bp - sgn * bsd, None,
                       f"Om {hhmm}, zodra {cond}: direct {side} {rk.lots_str(sz['lots'])} BTCUSD rond de prijs op "
                       f"dat moment (nu ±{ins.fmt_price('BTCUSD', bp)}). Stop {ins.fmt_dist('BTCUSD', bsd)} "
                       f"{'onder' if side == 'BUY' else 'boven'} je instap, sluit om {close_at}. "
                       f"{rk.describe(sz, acc)} Kies goud óf BTC: beide tegelijk is dubbel risico.",
                       (bias == "bullish") == (side == "BUY") and bias != "neutraal", "nieuws", sz, cond)
            st["instrument"] = "BTCUSD"
            steps.append(st)

    # 2. wachten op bevestiging: instappen zodra goud een duidelijke stap de goede kant op zet
    if tac.get("after_confirmation", True) and price and a15:
        wait_until = fmt_local(t + timedelta(minutes=3), tz, False)
        step_in = max(2.0, 0.5 * a15)
        for side, cond in (("BUY", bull), ("SELL", bear)):
            sgn = 1 if side == "BUY" else -1
            trigger = price + sgn * step_in
            too_late = price + sgn * 2.5 * a15
            stop, target = trigger - sgn * a15, trigger + sgn * 1.5 * a15
            sz, money_txt = _sized(cfg, ctx, trigger, stop, target, news=True)
            st = _step(
                side, f"{hhmm}–{wait_until}", trigger, stop, target,
                f"Als {cond}: wacht tot XAUUSD {'boven' if side == 'BUY' else 'onder'} {usd(trigger)} "
                f"{'komt' if side == 'BUY' else 'zakt'}, dan {side} {rk.lots_str(sz['lots'])}. Staat hij al "
                f"{'boven' if side == 'BUY' else 'onder'} {usd(too_late)}: te laat, niet meer instappen. "
                f"Gebeurt er tot {wait_until} niets: overslaan. Stop {usd(stop)}, doel {usd(target)}. "
                f"Uitstappen zoals bij optie A. {money_txt} (Prijzen t.o.v. de koers van nu, {usd(price)}; "
                f"wijkt de koers om {hhmm} veel af, verschuif ze evenveel.)",
                (bias == "bullish") == (side == "BUY") and bias != "neutraal", "wachten", sz, cond)
            st["too_late"] = too_late
            st["trigger"] = trigger
            steps.append(st)

    steps.sort(key=lambda x: (not x["preferred"], x["side"], x["kind"] != "nieuws"))
    if cluster["impact"] == "Medium" and not tac.get("orange_trade", False):
        return {"bias": bias, "score": round(score, 1), "bias_reasons": why, "time": hhmm, "steps": [],
                "headline": (f"Om {hhmm}: oranje nieuws, alleen ter info. Advies: niet handelen. In de terugtest "
                             "(mei–nov 2026, 33 trades) gaf oranje nieuws bij elke aanpak verlies."),
                "note": ("Wil je toch meekijken: valt het cijfer duidelijk hoger uit dan verwacht, dan zakt goud "
                         "meestal iets; lager dan verwacht, dan stijgt het meestal iets. De bewegingen zijn vaak te "
                         "klein voor de spread."),
                "risk_notes": rk.warnings(acc), "between": None, "price_ref": price}
    side = {"bullish": "BUY", "bearish": "SELL"}.get(bias)
    if not numeric and tac.get("news_entry", True):
        head = (f"Om {hhmm}: {info['plain']}. Geen cijfer om direct op in te springen; "
                f"handel alleen na een duidelijke reactie.")
    elif side:
        head = (f"Om {hhmm}: voorkeur {side}. Valt het cijfer {('mee voor goud' if side == 'BUY' else 'tegen voor goud')}"
                f", dan direct {side}; anders de andere kant of niets.")
    else:
        head = f"Om {hhmm}: geen voorkeur. Volg de kant die het cijfer kiest."
    note = ("Vooraf instappen is gokken op de uitkomst. Wacht tot het cijfer er is (Forex Factory of de nieuwsfeed in "
            "MT5) en volg dan het spiekbriefje. Rond het nieuws is de spread wijder en kan je order verder weg "
            "uitgevoerd worden dan je wilt (slippage).")
    if numeric and between:
        note = f"Is het cijfer {between}: niet instappen. " + note
    return {"bias": bias, "score": round(score, 1), "bias_reasons": why, "headline": head,
            "time": hhmm, "steps": steps, "note": note, "risk_notes": rk.warnings(acc),
            "between": (f"Valt het cijfer {between}: niets doen. Dan is er geen duidelijke verrassing en "
                        "beweegt goud vaak alle kanten op.") if numeric and between else None,
            "price_ref": price}


def fx_plan(cluster, ctx, cfg):
    """Plan voor rood nieuws uit een ander land, op het eigen valutapaar.

    Terugtest (7 paren, mei-nov 2026): richting 38 van 46 goed; na kosten positief zolang de
    spread rond het nieuws laag blijft (±3 pips +0,25R, ±6 pips rond nul). Daarom een spreadgrens.
    """
    tz = cfg["timezone"]
    tac = cfg.get("tactics", {})
    acc = rk.account(cfg)
    cur = cluster["currency"]
    sym, _, flip = ins.PAIRS[cur]
    t = parse_iso(cluster["time"])
    hhmm = fmt_local(t, tz, False)
    close_at = fmt_local(t + timedelta(minutes=int(tac.get("news_entry_hold_minutes", 15))), tz, False)
    info, numeric, bull, bear, between = _conditions(cluster, RED_MIN_SURPRISE)
    max_sp = float(tac.get("fx_max_spread_pips", 4))
    price, a15 = ctx.get("price"), ctx.get("atr_m15")
    steps = []
    if numeric and price and a15:
        sd = float(tac.get("red_stop_atr15", 3)) * a15
        # 'bear' = cijfer dat het buitenland sterker maakt (zie _conditions), 'bull' = zwakker
        for strong, cond in ((True, bear), (False, bull)):
            up = (flip > 0) == strong
            side = "BUY" if up else "SELL"
            sgn = 1 if up else -1
            sz = ins.size(cfg, sym, price, price - sgn * sd, price, ctx.get("eurusd"), spread=max_sp * ins.pip(sym))
            st = _step(side, hhmm, price, price - sgn * sd, None,
                       f"Om {hhmm}, zodra {cond}: direct {side} {rk.lots_str(sz['lots'])} {sym}, maar alleen als "
                       f"de spread in MT5 op dat moment ≤ {max_sp:.0f} pips is. Stop "
                       f"{ins.fmt_dist(sym, sd)} {'onder' if up else 'boven'} je instap, sluit om {close_at}. "
                       f"{rk.describe(sz, acc)}", False, "nieuws", sz,
                       f"{cond} en de spread ≤ {max_sp:.0f} pips")
            st["instrument"] = sym
            steps.append(st)
    if steps:
        head = (f"Om {hhmm}: nieuws uit {ins.LAND[cur]} → handel op {sym}. Alleen instappen als de spread ≤ "
                f"{max_sp:.0f} pips is.")
    elif numeric:
        head = (f"Om {hhmm}: nieuws uit {ins.LAND[cur]}, maar de koers van {sym} was niet beschikbaar; geen plan "
                "te maken. Zie de volgende melding.")
    else:
        head = f"Om {hhmm}: nieuws uit {ins.LAND[cur]} zonder cijfer om op te handelen. Alleen ter info."
    return {"bias": "neutraal", "score": 0, "bias_reasons": [], "headline": head, "time": hhmm,
            "steps": steps, "risk_notes": rk.warnings(acc),
            "between": (f"Valt het cijfer {between}: niets doen.") if numeric and between else None,
            "note": (f"Terugtest: de richting klopte 38 van de 46 keer. Na kosten alleen positief bij een lage "
                     f"spread; boven ±6 pips bleef er niets over. Controleer de spread vlak vóór je instapt."),
            "price_ref": price, "instrument": sym}


def day_plan(ctx, cfg, todays):
    """Dagtrade-idee op basis van trend en niveaus (ook zonder nieuws)."""
    acc = rk.account(cfg)
    bias, score, why = pre_bias(ctx)
    steps = []
    a1 = ctx.get("atr_h1")
    side = {"bullish": "BUY", "bearish": "SELL"}.get(bias)
    if cfg.get("tactics", {}).get("day_trade", True) and side and a1:
        sgn = 1 if side == "BUY" else -1
        lvl = (ctx["resistances"] if side == "BUY" else ctx["supports"])
        lvl = lvl[0] if lvl else None
        entry = lvl[1] if lvl else ctx["price"]
        stop = entry - sgn * a1
        target, t_txt = pick_target(ctx, entry, side, 1.5 * a1)
        sz, money_txt = _sized(cfg, ctx, entry, stop, target, news=False)
        steps.append(_step(side, "vandaag", entry, stop, target,
                           f"{side} {rk.lots_str(sz['lots'])} als goud {'boven' if side == 'BUY' else 'onder'} "
                           f"{_lvl(lvl)} {'breekt' if side == 'BUY' else 'zakt'}. Stop {usd(stop)} (één normale "
                           f"uurbeweging terug), doel {t_txt}. Vóór {acc.get('close_before', '22:45')} sluiten, ook "
                           f"zonder doel. {money_txt}", True, "dagtrade", sz))
    news_txt = ""
    if todays:
        news_txt = " Rond " + ", ".join(fmt_local(parse_iso(c["time"]), cfg["timezone"], False) for c in todays[:3]) + \
                   " nieuws: geen dagtrade openen vlak ervoor; volg dan het nieuwsplan."
    if steps:
        head = f"Dagtrade: voorkeur {side}, alleen bij een doorbraak." + news_txt
    else:
        head = ("Geen duidelijke dagtrade: de korte en lange termijn wijzen niet dezelfde kant op." + news_txt
                if not todays else "Vandaag draait het om het nieuws; geen aparte dagtrade." + news_txt)
    return {"bias": bias, "score": round(score, 1), "bias_reasons": why, "headline": head, "steps": steps,
            "note": "Dagtrades zijn gebaseerd op trend en prijsniveaus, niet op nieuws. Ook deze regels zijn nog niet "
                    "getest op historische data.", "risk_notes": rk.warnings(acc)}


def trade_plan(action, rx, ctx, reasons, changes, cfg):
    """Plan na publicatie: concreet voorstel of 'geen trade'."""
    acc = rk.account(cfg)
    if action == "NO TRADE" or not rx:
        bias = "neutraal"
        if rx and abs(rx["R"]) >= 0.5:
            bias = "bullish" if rx["move"] > 0 else "bearish"
        return {"bias": bias, "headline": "Nu geen trade. " + (changes[0] if changes else ""),
                "bias_reasons": reasons[-1:], "steps": [], "risk_notes": rk.warnings(acc)}
    side = action
    entry = rx["price"]
    # stop voorbij de prijs van vlak vóór het nieuws, met een halve kwartierbeweging marge
    stop = rx["ref"] + (-0.5 if side == "BUY" else 0.5) * rx["atr15"]
    target, t_txt = pick_target(ctx, entry, side, rx["atr15"])
    sz, money_txt = _sized(cfg, ctx, entry, stop, target, news=True)
    step = _step(side, "nu", entry, stop, target,
                 f"{side} {rk.lots_str(sz['lots'])} rond {usd(entry)}. Stop: {usd(stop)} (net "
                 f"{'onder' if side == 'BUY' else 'boven'} de prijs van vlak vóór het nieuws, {usd(rx['ref'])}). "
                 f"Doel: {t_txt}. Vóór {acc.get('close_before', '22:45')} sluiten. {money_txt}", True,
                 "bevestiging", sz)
    head = f"{side} nu: {rk.lots_str(sz['lots'])} rond {usd(entry)}"
    if step["rr"] is not None:
        head += f", risico/opbrengst 1 : {num(step['rr'], 1)}"
        if step["rr"] < 1:
            head += " (opbrengst kleiner dan risico: alleen met kleinere stop of niet)"
    return {"bias": "bullish" if side == "BUY" else "bearish", "headline": head + ".",
            "bias_reasons": reasons[-2:], "steps": [step], "risk_notes": rk.warnings(acc)}


# ======================================================================
# rapporten
# ======================================================================

def hourly_report(moment, now, h, cfg, next_event=None):
    """Rapport voor een uuranalyse (BUY/SELL-keuze, niet getest)."""
    sym = moment["symbol"]
    r = {"id": moment["id"].replace(":", "_"), "kind": "hourly", "moment": moment["id"], "created": iso(now),
         "cluster": None, "title": f"Uuranalyse {sym}", "event_time": None, "impact": None}
    if not h:
        r["conclusion"] = {"action": "NO TRADE", "direction": "neutraal", "probability": "n.v.t.",
                           "headline": f"Geen koersdata voor {sym}: geen keuze."}
        r.update(summary=[r["conclusion"]["headline"]], watch=[], reasons=[], uncertainties=[], changes_if=[],
                 sections=[], missing=[f"Koersdata {sym} niet beschikbaar."], price=None)
        return finalize(r)
    fp, fd = (lambda v: ins.fmt_price(sym, v)), (lambda v: ins.fmt_dist(sym, abs(v)) if v is not None else "n.b.")
    sgn = lambda v: "" if v is None else ("+" if v > 0 else "−")
    side = h["side"]
    head = f"{side} {sym} · {h['strength']}"
    r["conclusion"] = {"action": side, "direction": "bullish" if side == "BUY" else "bearish",
                       "probability": "laag", "headline": head}
    r["advice"] = [h]
    summ = [f"Keuze: {side} {sym} ({h['strength']}). Koers {fp(h['price'])}.", advice_line(h),
            f"Trend uur: {h['h1']}. Trend dag: {h['d1']}.",
            f"Laatste uur {sgn(h['chg_1h'])}{fd(h['chg_1h'])}, laatste 4 uur {sgn(h['chg_4h'])}{fd(h['chg_4h'])}."]
    if h["against"]:
        summ.append("Let op: " + " ".join(h["against"]))
    if next_event:
        summ.append(next_event)
    r["summary"] = summ
    r["watch"] = []
    r["reasons"] = [f"Trend uur ({h['h1']}) en dag ({h['d1']}) geven samen score {h['score']:+.1f}"
                    + (" ; gelijkspel, de laatste 4 uur beslissen." if h["strength"] == "gelijkspel" else ".")]
    r["uncertainties"] = ["Niet getest: deze keuze komt uit de trend, niet uit een terugtest. "
                          "Het geteste plan blijft: instappen ná het cijfer."] + h["against"]
    r["changes_if"] = ["Draait de uurtrend om, dan draait de keuze bij de volgende uuranalyse mee."]
    r["sections"] = [{"title": f"Cijfers {sym}", "rows": [
        ["Koers", fp(h["price"])], ["Trend uur / dag", f"{h['h1']} / {h['d1']}"],
        ["RSI (uur)", f"{h['rsi']:.0f}" if h["rsi"] is not None else "n.b."],
        ["Verandering 1u / 4u / 24u", " / ".join(f"{sgn(v)}{fd(v)}" for v in (h["chg_1h"], h["chg_4h"], h["chg_24h"]))],
        ["Hoog / laag 24 uur", f"{fp(h['day_high'])} / {fp(h['day_low'])}"],
        ["Normale beweging per uur", fd(h["atr_h1"])]]}]
    r["missing"] = []
    r["price"] = h["price"]
    return finalize(r)


def set_close(hs, event_time, cfg):
    """Sluittijd = 15 min na het nieuws (de geteste regel); nooit open laten staan na het cijfer."""
    hold = int(cfg.get("tactics", {}).get("news_entry_hold_minutes", 15))
    end = parse_iso(event_time) + timedelta(minutes=hold) if event_time else None
    at = fmt_local(end, cfg["timezone"], False) if end else None
    for h in hs:
        if h is not None:
            h["close_at"] = at or cfg["account"].get("close_before", "22:45")
            if end:
                h["close_iso"] = iso(end)
    return hs


def pick_market(hs):
    """Eén markt per event: de eerste die binnen het risico past (volgorde = voorkeur)."""
    for h in hs:
        if h and h.get("sl") and not h.get("too_small") and h.get("lots"):
            h["pick"] = True
            return h
    return None


def rules_line(cfg):
    r = cfg.get("rules", {})
    return (f"Regels: 1 markt per event · max {r.get('max_trades_per_day', 2)} trades per dag · "
            f"stop na {r.get('stop_after_losses', 2)} verliezen op een dag · SL en TP direct in de order.")


def advice_line(h):
    """'BUY USDCHF 0,04 lot · instap 0,80123 · SL 0,79950 · TP 0,80380 · risico €8,70'"""
    sym = h["symbol"]
    nm = ins.INST_NAME.get(sym, sym)
    if not h.get("sl"):
        return f"{h['side']} {nm}"
    fp = lambda v: ins.fmt_price(sym, v)
    eur = lambda v: f"€{v:.2f}".replace(".", ",")
    if h.get("lots") is None:
        return f"{h['side']} {nm} · instap {fp(h['entry'])} · SL {fp(h['sl'])} · TP {fp(h['tp'])}" + \
            (f" · sluiten {h['close_at']}" if h.get("close_at") else "")
    if h.get("too_small"):
        return (f"{h['side']} {nm} · SL {fp(h['sl'])} · TP {fp(h['tp'])} · kleinste positie (0,01 lot) "
                f"riskeert {eur(h['loss'])}: boven je maximum")
    return (f"{h['side']} {nm} {h['lots']:.2f}".replace(".", ",") + f" lot · instap {fp(h['entry'])} · "
            f"SL {fp(h['sl'])} · TP {fp(h['tp'])} · risico {eur(h['loss'])}"
            + (f" · SLUITEN {h['close_at']}" if h.get("close_at") else "")
            + (" · alleen bij spread ≤ 4 pips" if ins.is_fx(sym) else ""))


def lean_report(moment, now, cluster, hs, cfg):
    """Advies vooraf (24/8/3/2/1 uur): per markt een BUY/SELL-keuze uit trend en momentum. Niet getest."""
    tz = cfg["timezone"]
    t = parse_iso(cluster["time"])
    hrs = moment.get("hours")
    hs = [h for h in hs if h]
    r = {"id": moment["id"].replace(":", "_"), "kind": "lean", "moment": moment["id"], "created": iso(now),
         "cluster": cluster["id"], "title": cluster["title"], "event_time": cluster["time"],
         "impact": cluster["impact"], "hours": hrs}
    when = f"{hrs} uur" if hrs else "kort"
    if not hs:
        r["conclusion"] = {"action": "NO TRADE", "direction": "neutraal", "probability": "n.v.t.",
                           "headline": "Geen koersdata: geen advies."}
        r.update(summary=[r["conclusion"]["headline"]], watch=[], reasons=[], uncertainties=[], changes_if=[],
                 sections=[], missing=["Koersdata niet beschikbaar."], price=None)
        return finalize(r)
    set_close(hs, cluster["time"], cfg)
    pick_market(hs)
    main = next((h for h in hs if h.get("pick")), hs[0])
    head = " · ".join(f"{h['side']} {ins.INST_NAME.get(h['symbol'], h['symbol'])} ({h['strength']})" for h in hs)
    r["conclusion"] = {"action": main["side"], "direction": "bullish" if main["side"] == "BUY" else "bearish",
                       "probability": "laag", "headline": head}
    sgn = lambda v: "" if v is None else ("+" if v > 0 else "−")
    summ = [f"Advies {when} voor {cluster['title']} ({fmt_local(t, tz)}): {head}."]
    summ += [advice_line(h) for h in hs]
    r["advice"] = hs
    secs = []
    for h in hs:
        sym = h["symbol"]
        fp, fd = (lambda v, s=sym: ins.fmt_price(s, v)), (lambda v, s=sym: ins.fmt_dist(s, abs(v)) if v is not None else "n.b.")
        summ.append(f"{ins.INST_NAME.get(sym, sym)}: trend uur {h['h1']}, dag {h['d1']}; laatste 4 uur "
                    f"{sgn(h['chg_4h'])}{fd(h['chg_4h'])}." + (" Let op: " + " ".join(h["against"]) if h["against"] else ""))
        secs.append({"title": f"Cijfers {sym}", "rows": [
            ["Keuze", f"{h['side']} ({h['strength']})"], ["Koers", fp(h["price"])],
            ["Stop loss / take profit", f"{fp(h.get('sl'))} / {fp(h.get('tp'))}" if h.get("sl") else "n.b."],
            ["Lotsize / risico", f"{h['lots']:.2f} lot / €{h['loss']:.2f}" if h.get("lots") else "n.b."],
            ["Trend uur / dag", f"{h['h1']} / {h['d1']}"],
            ["RSI (uur)", f"{h['rsi']:.0f}" if h["rsi"] is not None else "n.b."],
            ["Verandering 1u / 4u / 24u", " / ".join(f"{sgn(v)}{fd(v)}" for v in (h["chg_1h"], h["chg_4h"], h["chg_24h"]))],
            ["Hoog / laag 24 uur", f"{fp(h['day_high'])} / {fp(h['day_low'])}"],
            ["Normale beweging per uur", fd(h["atr_h1"])]]})
    r["summary"] = summ
    r["watch"] = []
    r["reasons"] = ["Keuze = richting van de trend op de uur- en daggrafiek; bij gelijkspel beslissen de laatste 4 uur."]
    r["uncertainties"] = ["Niet getest: deze keuze komt uit de trend, niet uit een terugtest. "
                          "Het geteste plan blijft: instappen ná het cijfer (zie het spiekbriefje)."]
    r["changes_if"] = ["Draait de trend, dan draait de keuze mee bij het volgende advies."]
    r["sections"] = secs
    r["missing"] = []
    r["price"] = main["price"]
    return finalize(r)


def _base(kind, moment, now, cluster=None):
    return {"id": f"{moment['id'].replace(':', '_')}", "kind": kind, "moment": moment["id"],
            "created": iso(now), "cluster": cluster["id"] if cluster else None,
            "title": cluster["title"] if cluster else "Dagelijkse analyse",
            "event_time": cluster["time"] if cluster else None,
            "impact": cluster["impact"] if cluster else None}


def daily_report(moment, now, ctx, today_clusters, context_events, news, cfg):
    tz = cfg["timezone"]
    r = _base("daily", moment, now)
    bias = 1 if ctx["trend_h1"] == "omhoog" and ctx["trend_d1"] == "omhoog" else \
        -1 if ctx["trend_h1"] == "omlaag" and ctx["trend_d1"] == "omlaag" else 0
    if today_clusters:
        names = [f"{ev.classify(c['primary']['title'])['plain']} om {fmt_local(parse_iso(c['time']), tz, False)}"
                 f" ({'rood' if c['impact'] == 'High' else 'oranje'})" for c in today_clusters[:4]]
        head = "Nog niets doen: wacht op het nieuws van vandaag."
        ev_line = "Vandaag belangrijk: " + "; ".join(names) + ". Vooraf krijg je een voorbeschouwing."
    else:
        head = "Vandaag geen belangrijk Amerikaans nieuws: geen moment om op te handelen."
        ev_line = "Er staan vandaag geen rode of oranje USD-cijfers op de agenda."
    r["conclusion"] = {"action": "NO TRADE", "direction": DIR_NL[bias] + " (technisch)",
                       "probability": "laag",
                       "opportunity": "De analist zoekt alleen kansen rond nieuws. Dit overzicht is de achtergrond.",
                       "headline": head}
    r["summary"] = market_sentences(ctx)[:3] + [ev_line]
    r["watch"] = watch_list(ctx)
    r["plan"] = day_plan(ctx, cfg, today_clusters)
    r["reasons"] = [f"Korte termijn (uurgrafiek): {ctx['trend_h1']}; lange termijn (daggrafiek): {ctx['trend_d1']}.",
                    f"Dichtstbijzijnde plafond: {_lvl(ctx['resistances'][0] if ctx['resistances'] else None)}; "
                    f"vloer: {_lvl(ctx['supports'][0] if ctx['supports'] else None)}."] + positioning_notes(ctx)
    r["uncertainties"] = ["De richting op de grafiek zegt weinig over hoe goud op nieuws reageert."]
    r["changes_if"] = ["Rond elk event volgt een eigen beoordeling met de cijfers en de koersreactie."]
    rows = []
    for c in today_clusters:
        rows.append([f"{fmt_local(parse_iso(c['time']), tz, False)} {'🔴' if c['impact'] == 'High' else '🟠'}",
                     c["title"]])
    for e in context_events:
        rows.append([f"{fmt_local(parse_iso(e['time']), tz, False)} · context ({e['country']})", e["title"]])
    r["sections"] = [{"title": "Agenda vandaag", "rows": rows or [["—", "Geen relevante events"]]},
                     section_market(ctx), section_macro(ctx), section_technical(ctx), section_news(news)]
    r["missing"] = ctx["missing"] + ctx["errors"]
    r["price"] = ctx["price"]
    return finalize(r)


def fx_warning_report(moment, now, ctx, cluster, cfg, kind):
    tz = cfg["timezone"]
    r = _base(kind, moment, now, cluster)
    cur = cluster["currency"]
    sym, _, flip = ins.PAIRS[cur]
    t = parse_iso(cluster["time"])
    mins = max(0, round((t - now).total_seconds() / 60))
    p = cluster["primary"]
    info = ev.classify(p["title"])
    when = f"over {mins} minuten ({fmt_local(t, tz, False)})" if mins <= 90 else f"op {fmt_local(t, tz)}"
    summ = [f"{when[0].upper() + when[1:]} komt {info['plain']} uit {ins.LAND[cur]} ({p['title']})."]
    if p["forecast"]:
        summ.append(f"Verwacht: {p['forecast']}. Vorige keer: {p['previous'] or 'n.b.'}.")
    if info["polarity"]:
        strong = "hoger" if info["polarity"] > 0 else "lager"
        summ.append(f"Valt het cijfer {strong} uit dan verwacht, dan wordt de {ins.MUNT[cur]} meestal sterker: "
                    f"{sym} {'stijgt' if flip > 0 else 'daalt'} dan meestal.")
    summ.append("Advies: niets doen vóór het cijfer. Daarna alleen instappen volgens het plan, en alleen bij een "
                "lage spread.")
    r["conclusion"] = {"action": "NO TRADE", "direction": "afhankelijk van het cijfer", "probability": "n.v.t.",
                       "opportunity": "Vóór de publicatie geen positie.",
                       "headline": f"Wacht het cijfer af; handel daarna op {sym}."}
    r["summary"] = summ
    r["watch"] = []
    r["plan"] = fx_plan(cluster, ctx, cfg)
    r["reasons"] = ["Een positie vóór het cijfer is een gok op de uitkomst."]
    r["uncertainties"] = ["Bij je Standard-account is de spread op valutaparen relatief hoog; rond nieuws wordt "
                          "hij vaak breder.", "Het werkelijke cijfer van buiten de VS haalt het systeem niet zelf "
                          "op: lees het af op Forex Factory."]
    r["changes_if"] = ["Is de spread op het moment zelf hoger dan de grens: niet instappen."]
    a15 = ctx.get("atr_m15")
    r["sections"] = [section_events(cluster, tz),
                     {"title": f"Markt: {sym}", "rows": [
                         ["Koers nu", ins.fmt_price(sym, ctx.get("price"))],
                         ["Normale beweging per kwartier", ins.fmt_dist(sym, a15)],
                         ["Stop (3× normale kwartierbeweging)", ins.fmt_dist(sym, 3 * a15 if a15 else None)],
                         ["Spreadgrens", f"{cfg.get('tactics', {}).get('fx_max_spread_pips', 4)} pips"],
                         ["Jouw normale spread", ins.fmt_dist(sym, ins.spec(cfg, sym)['spread'])]]}]
    r["missing"] = ctx.get("missing", []) + ctx.get("errors", [])
    r["price"] = ctx.get("price")
    return finalize(r)


def warning_report(moment, now, ctx, cluster, news, cfg, kind="warning"):
    r = _warning_report(moment, now, ctx, cluster, news, cfg, kind)
    if ctx.get("lean"):
        set_close(ctx["lean"], cluster["time"], cfg)
        pick_market(ctx["lean"])
        r["lean"] = ctx["lean"]
        r["advice"] = ctx["lean"]
    return r


def _warning_report(moment, now, ctx, cluster, news, cfg, kind="warning"):
    if cluster.get("currency", "USD") != "USD":
        return fx_warning_report(moment, now, ctx, cluster, cfg, kind)
    tz = cfg["timezone"]
    r = _base(kind, moment, now, cluster)
    t = parse_iso(cluster["time"])
    mins = max(0, round((t - now).total_seconds() / 60))
    p = cluster["primary"]
    r["conclusion"] = {
        "action": "NO TRADE", "direction": "afhankelijk van het cijfer", "probability": "n.v.t.",
        "opportunity": "Vóór de publicatie geen positie: de richting hangt af van de uitkomst en spreads zijn "
                       "rond de publicatie het hoogst.",
        "headline": "Wacht de cijfers af. Daarna volgt een beoordeling."}
    info = ev.classify(p["title"])
    when = f"over {mins} minuten ({fmt_local(t, tz, False)})" if mins <= 90 else f"op {fmt_local(t, tz)}"
    summ = [f"{when[0].upper() + when[1:]} komt {info['plain']} ({p['title']})."]
    if p["forecast"]:
        summ.append(f"Verwacht: {p['forecast']}. Vorige keer: {p['previous'] or 'n.b.'}.")
    if info["polarity"]:
        good, bad = ("lager", "hoger") if info["polarity"] > 0 else ("hoger", "lager")
        summ.append(f"Valt het cijfer {bad} uit dan verwacht, dan is dat meestal slecht voor goud; "
                    f"{good} dan verwacht is meestal goed voor goud.")
    elif info["group"] == ev.FED:
        summ.append("Een strenge toon (rente langer hoog) is meestal slecht voor goud, een milde toon meestal goed.")
    summ += [n for n in positioning_notes(ctx, plain=True)][:1]
    summ.append(f"Advies: nog niet handelen. Vlak na de cijfers is de koers grillig en de spread hoog. "
                f"De beoordeling volgt om {fmt_local(t + timedelta(minutes=5), tz, False)}.")
    r["summary"] = summ
    r["watch"] = watch_list(ctx)
    r["plan"] = event_plan(cluster, ctx, cfg)
    r["reasons"] = ["Een positie vóór het cijfer is een gok op de uitkomst."] + positioning_notes(ctx)
    r["uncertainties"] = ["Revisies van eerdere cijfers en onderliggende details kunnen de reactie bepalen.",
                          "Rond de publicatie kunnen spreads sterk oplopen en kan slippage optreden."]
    r["changes_if"] = ["Na de publicatie: zie de scenario's hieronder; de beoordeling op T+5 vergelijkt het "
                       "werkelijke cijfer met de verwachting en kijkt of goud de verwachte kant op beweegt."]
    r["sections"] = [section_events(cluster, tz),
                     {"title": "Scenario's", "cards": scenarios(cluster, ctx)},
                     section_market(ctx), section_macro(ctx), section_technical(ctx), section_news(news, 4)]
    r["missing"] = ctx["missing"] + ctx["errors"]
    r["price"] = ctx["price"]
    return finalize(r)


def fx_post_report(moment, now, ctx, cluster, rx, stage, cfg):
    tz = cfg["timezone"]
    r = _base(stage, moment, now, cluster)
    sym = ins.PAIRS[cluster["currency"]][0]
    t = parse_iso(cluster["time"])
    close_at = fmt_local(t + timedelta(minutes=int(cfg.get("tactics", {}).get("news_entry_hold_minutes", 15))),
                         tz, False)
    head = (f"Instap volgens plan was om {fmt_local(t, tz, False)}, als het cijfer buiten de grens viel en de "
            f"spread laag was. Heb je die genomen: houd je stop aan en sluit om {close_at}. Nu nog instappen: "
            "niet doen.")
    r["conclusion"] = {"action": "NO TRADE", "direction": DIR_NL[rx["dir"]] if rx else "onzeker",
                       "probability": "n.v.t.", "opportunity": head, "headline": head}
    summ = ["Het werkelijke cijfer van buiten de VS haalt het systeem niet zelf op: kijk op Forex Factory."]
    if rx:
        summ.append(f"{sym} bewoog sinds de publicatie {ins.fmt_dist(sym, rx['move'])} "
                    f"{'omhoog' if rx['move'] > 0 else 'omlaag'} (±{num(abs(rx['R']), 1)}× een normale "
                    f"kwartierbeweging).")
    r["summary"] = summ + [head]
    r["watch"] = []
    r["plan"] = {"bias": "bullish" if rx and rx["dir"] > 0 else "bearish" if rx and rx["dir"] < 0 else "neutraal",
                 "headline": head, "steps": [], "risk_notes": rk.warnings(rk.account(cfg)), "bias_reasons": [],
                 "note": "Later instappen gaf in de terugtest verlies."}
    r["reasons"], r["uncertainties"], r["changes_if"] = [head], [], []
    rows = []
    if rx:
        rows = [["Koers vlak vóór publicatie", ins.fmt_price(sym, rx["ref"])], ["Nu", ins.fmt_price(sym, rx["price"])],
                ["Beweging", ins.fmt_dist(sym, rx["move"]) + (" omhoog" if rx["move"] > 0 else " omlaag")],
                ["High / low sinds publicatie", f"{ins.fmt_price(sym, rx['high'])} / {ins.fmt_price(sym, rx['low'])}"]]
    r["sections"] = [{"title": f"Koersreactie {sym}", "rows": rows or [["—", "Geen koersdata"]]},
                     section_events(cluster, tz)]
    r["missing"] = ctx.get("missing", []) + ctx.get("errors", [])
    r["price"] = rx["price"] if rx else ctx.get("price")
    r["signal"] = None
    return finalize(r)


def post_report(moment, now, ctx, cluster, actuals, actual_errors, rx, stage, cfg, previous=None):
    if cluster.get("currency", "USD") != "USD":
        return fx_post_report(moment, now, ctx, cluster, rx, stage, cfg)
    tz = cfg["timezone"]
    r = _base(stage, moment, now, cluster)
    s, parts, conflict = surprise(cluster, actuals)
    action, direction, prob, reasons, unc, changes = decide(cluster, s, parts, conflict, rx, ctx, stage)
    p = cluster["primary"]
    a = actuals.get(p["id"])
    if a:
        lead = f"{p['title']}: {ev.fmt_value(a['value'], p['unit'])} (verwacht {p['forecast'] or 'n.b.'})."
    else:
        lead = f"{p['title']}: werkelijk cijfer niet automatisch beschikbaar."
    r["conclusion"] = {"action": action, "direction": direction, "probability": prob,
                       "opportunity": reasons[-1] if reasons else "",
                       "headline": f"{lead} {LABEL[action]}."}
    r["summary"] = post_sentences(cluster, actuals, s, rx, action, reasons, ctx)
    r["watch"] = watch_list(ctx)
    r["plan"] = trade_plan(action, rx, ctx, reasons, changes, cfg)
    if cluster.get("impact") == "High":
        # rood nieuws: de geteste aanpak is instappen op het nieuws zelf; later instappen werkte niet
        hold = int(cfg.get("tactics", {}).get("news_entry_hold_minutes", 15))
        t_ev = parse_iso(cluster["time"])
        close_at = fmt_local(t_ev + timedelta(minutes=hold), tz, False)
        if s is not None and abs(s) >= RED_MIN_SURPRISE:
            side = "BUY" if s > 0 else "SELL"
            head = (f"Instap volgens plan was om {fmt_local(t_ev, tz, False)}: {side}. Heb je die genomen: houd je "
                    f"stop aan en sluit om {close_at}. Nu nog instappen: niet doen.")
            bias = "bullish" if s > 0 else "bearish"
        else:
            head = ("Het cijfer lag dicht bij de verwachting: volgens het plan geen trade. Nu instappen: niet doen.")
            bias = "neutraal"
        r["plan"] = {"bias": bias, "headline": head, "steps": [], "risk_notes": r["plan"].get("risk_notes", []),
                     "bias_reasons": [f"Verrassing {num(s, 2, True) if s is not None else 'n.b.'} "
                                      f"(drempel ±{RED_MIN_SURPRISE})."],
                     "note": "Later instappen (na bevestiging, of een tweede trade) gaf in de terugtest verlies."}
        r["conclusion"]["action"] = "NO TRADE"
        r["conclusion"]["opportunity"] = head
    if previous and previous.get("conclusion", {}).get("action") != action:
        unc.insert(0, f"Conclusie gewijzigd t.o.v. T+5 ({previous['conclusion']['action']} → {action}).")
    r["reasons"], r["uncertainties"], r["changes_if"] = reasons, unc, changes

    rows = []
    for pt in parts:
        rows.append([pt["title"], f"{ev.fmt_value(pt['actual'], pt['unit'])} vs {ev.fmt_value(pt['forecast'], pt['unit'])}"
                                  f" → afwijking {num(pt['z'], 1, True)}× drempel, "
                                  f"{'gunstig' if pt['gold'] > 0 else 'ongunstig' if pt['gold'] < 0 else 'neutraal'} voor goud"])
    if s is not None:
        rows.append(["Gewogen verrassing", f"{num(s, 2, True)} ({size_label(s)})"])
    sec_surprise = {"title": "Cijfers vs verwachting", "rows": rows or [["—", "Geen vergelijkbare cijfers"]],
                    "text": ["Drempels zijn vuistregels per type cijfer (bijv. 0,1 procentpunt bij CPI, 50K bij "
                             "NFP), nog niet gekalibreerd."] + ([f"Bron: {x['source']}, periode {x['period']}."
                                                                 for x in list(actuals.values())[:1]])}
    if rx:
        sec_rx = {"title": "Koersreactie", "rows": [
            ["Prijs vlak vóór publicatie", usd(rx["ref"])], ["Nu", usd(rx["price"])],
            ["Beweging", f"{usd(rx['move'])} ({num(rx['R'], 2, True)}× ATR M15)"],
            ["High / low sinds publicatie", f"{usd(rx['high'])} / {usd(rx['low'])}"],
            ["Teruggedraaid van de spike", f"{rx['retrace'] * 100:.0f}%"],
            ["ATR M15 (vóór publicatie)", usd(rx["atr15"])], ["Minuten data", str(rx["minutes"])]]}
    else:
        sec_rx = {"title": "Koersreactie", "text": ["Geen 1-minuutdata rond de publicatie beschikbaar."]}
    r["sections"] = [sec_surprise, sec_rx, section_events(cluster, tz, actuals), section_market(ctx),
                     section_macro(ctx), section_technical(ctx)]
    r["missing"] = ctx["missing"] + ctx["errors"] + actual_errors
    r["price"] = rx["price"] if rx else ctx["price"]
    r["signal"] = {"action": action, "price": r["price"], "ref": rx["ref"] if rx else None} \
        if r["conclusion"]["action"] != "NO TRADE" else None
    return finalize(r)


def post_sentences(cluster, actuals, s, rx, action, reasons, ctx):
    p = cluster["primary"]
    info = ev.classify(p["title"])
    a = actuals.get(p["id"])
    out = []
    if a and p["forecast_v"] is not None:
        diff = a["value"] - p["forecast_v"]
        how = ("precies zoals verwacht" if diff == 0 else
               f"{'hoger' if diff > 0 else 'lager'} dan verwacht" if s is None or abs(s) < 1.5 else
               f"veel {'hoger' if diff > 0 else 'lager'} dan verwacht")
        out.append(f"{info['plain'][0].upper() + info['plain'][1:]} kwam uit op {ev.fmt_value(a['value'], p['unit'])}"
                   f" (verwacht {p['forecast']}): {how}.")
    else:
        out.append(f"Het werkelijke cijfer van {info['plain']} kwam niet automatisch binnen; "
                   "de beoordeling kijkt alleen naar de koers.")
    if s is not None:
        if abs(s) < 0.5:
            out.append("Per saldo zit het nieuws dicht bij de verwachting: geen duidelijke richting voor goud.")
        else:
            out.append(f"Per saldo is dit meestal {'goed' if s > 0 else 'slecht'} nieuws voor goud.")
    if rx:
        d = "gestegen" if rx["move"] > 0 else "gedaald"
        line = (f"Goud is sinds de publicatie {usd(abs(rx['move']))} {d} "
                f"(ongeveer {num(abs(rx['R']), 1)}× een normale kwartierbeweging)")
        if rx["retrace"] > 0.5:
            line += ", maar heeft het grootste deel van de eerste uitschieter alweer teruggegeven"
        out.append(line + ".")
    if action == "NO TRADE":
        out.append("Advies: niet handelen. " + (reasons[-1] if reasons else ""))
    else:
        side = "boven" if action == "BUY" else "onder"
        out.append(f"Advies: {LABEL[action].lower()}, zolang goud {side} {usd(rx['ref'])} blijft "
                   "(de prijs van vlak vóór de cijfers). Let op: de spread bij je broker is nu hoger dan normaal.")
    return out


def notification(report, cfg):
    """Titel en tekst voor de ntfy-melding."""
    c = report["conclusion"]
    tz = cfg["timezone"]
    dot = "🔴" if report.get("impact") == "High" else ("🟠" if report.get("impact") else "📊")
    if report["kind"] == "lean":
        t = parse_iso(report["event_time"])
        return (f"🧭 {report['hours']}u vooraf: {report['conclusion']['headline']}",
                f"{report['title'].split(' + ')[0]} om {fmt_local(t, tz, False)}\n"
                + "\n".join(("👉 " if h.get("pick") else "") + advice_line(h) for h in report.get("advice") or [])
                + "\nTP of SL niet geraakt? Sluit op de sluittijd, ook bij verlies.\n" + rules_line(cfg))
    if report["kind"] == "hourly":
        return f"🕐 {report['conclusion']['headline']} ({fmt_local(parse_iso(report['created']), tz, False)})", \
            "\n".join(advice_line(h) for h in report.get("advice") or []) + "\n" + "\n".join(report["summary"][2:]) \
            + "\nNiet getest als signaal."
    if report["kind"] == "daily":
        title = "📊 Dagelijkse analyse XAU/USD"
    elif report["kind"] == "ready":
        t = parse_iso(report["event_time"])
        fin = " · ".join(f"{ln['side'] or 'GEEN'} {ins.INST_NAME.get(ln['symbol'], ln['symbol'])}"
                         for ln in report.get("lean") or [])
        title = (f"⏱ Final advies: {fin} · {report['title'].split(' + ')[0]} om {fmt_local(t, tz, False)}" if fin else
                 f"⏱ Klaarzetten: {report['title'].split(' + ')[0]} om {fmt_local(t, tz, False)}")
    elif report["kind"] == "warning":
        t = parse_iso(report["event_time"])
        mins = max(0, round((t - parse_iso(report["created"])).total_seconds() / 60))
        when = f"over {mins} min ({fmt_local(t, tz, False)})" if mins <= 90 else fmt_local(t, tz)
        title = f"{dot} {report['title']} {when}"
    else:
        stage = "T+5" if report["kind"] == "post" else "Bevestiging"
        title = f"{dot} {stage}: {c['label']} · {report['title']}"
    lines = report.get("summary") or [c["headline"]]
    plan = report.get("plan") or {}
    head = plan.get("headline") or f"{c['label']} ({c['action']})."
    msg = f"{plan.get('bias', '').upper()} · {head}\n" + " ".join(lines[:2])
    quick = [st for st in plan.get("steps", []) if st.get("kind") == "nieuws"]
    if quick:
        msg = f"{plan.get('bias', '').upper()} · {head}\n" + "\n".join(
            f"{'▲' if st['side'] == 'BUY' else '▼'} Als {st['cond']}: direct {st['side']} "
            f"{rk.lots_str(st['size']['lots'])} {st.get('instrument', 'XAUUSD')}, sluiten na "
            f"{cfg.get('tactics', {}).get('news_entry_hold_minutes', 2)} min" for st in quick)
        if plan.get("note", "").startswith("Is "):
            msg += "\n" + plan["note"].split(". ")[0] + "."
    if c["action"] != "NO TRADE":
        msg += f"\nRichting {c['direction_plain']} · zekerheid {c['probability']}"
    if report.get("lean"):
        msg = "\n".join(("👉 FINAL: " if h.get("pick") else "FINAL: ") + advice_line(h) for h in report["lean"]) \
            + "\n" + rules_line(cfg) + "\n\n" + msg
    return title, msg
