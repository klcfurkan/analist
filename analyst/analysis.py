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
    named = [("high vandaag", lv.get("today_high")), ("low vandaag", lv.get("today_low")),
             ("high gisteren", lv.get("yday_high")), ("low gisteren", lv.get("yday_low")),
             ("high vorige week", lv.get("pweek_high")), ("low vorige week", lv.get("pweek_low")),
             ("high Aziatische sessie", lv.get("asia_high")), ("low Aziatische sessie", lv.get("asia_low"))]
    named += [("swing-high H1", p) for p in sw_hi[-4:]] + [("swing-low H1", p) for p in sw_lo[-4:]]
    step = cfg.get("market", {}).get("round_level_step", 25)
    ctx["supports"], ctx["resistances"] = ind.nearest_levels(price, named, step) if price else ([], [])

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
        "eurusd_24h": ctx["eurusd_24h"], "missing": ctx["missing"], "errors": ctx["errors"],
    }


# ======================================================================
# rapportsecties
# ======================================================================

def _lvl(x):
    return f"{x[0]} · {usd(x[1])}" if x else "n.b."


def _dist(ctx, level):
    if not level or not ctx["price"]:
        return ""
    d = level[1] - ctx["price"]
    a = ctx["atr_h1"]
    return f"{usd(abs(d))}" + (f", {num(abs(d) / a, 1)}× ATR H1" if a else "")


def section_market(ctx):
    rows = [
        ["Prijs (XAU/USD)", usd(ctx["price"])],
        ["Vandaag", pct(ctx["change_today"])],
        ["24 uur", pct(ctx["change_24h"])],
        ["5 dagen", pct(ctx["change_5d"])],
        ["Trend H1", ctx["trend_h1"]],
        ["Trend D1", ctx["trend_d1"]],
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
        rows.append([f"Weerstand {i + 1}", f"{_lvl(s)} (+{_dist(ctx, s)})"])
    for i, s in enumerate(ctx["supports"]):
        rows.append([f"Steun {i + 1}", f"{_lvl(s)} (−{_dist(ctx, s)})"])
    text = [f"Bron candles: {ctx['source']}."] + ctx["notes"]
    return {"title": "Technische details", "rows": rows, "text": text}


def section_macro(ctx):
    rows = []
    if ctx["eurusd"] is not None:
        rows.append(["EUR/USD", num(ctx["eurusd"], 4)])
        rows.append(["EUR/USD 24 uur / 5 dagen", f"{pct(ctx['eurusd_24h'])} / {pct(ctx['eurusd_5d'])}"])
    for sid, r in ctx["rates"].items():
        ch = f" ({num(r['chg5'], 2, True)} in 5 dagen)" if r["chg5"] is not None else ""
        rows.append([f"Rente {r['name']} ({r['date']})", f"{num(r['value'], 2)}%{ch}"])
    text = []
    if ctx["eurusd_24h"] is not None:
        usd_dir = "sterker" if ctx["eurusd_24h"] < -0.1 else ("zwakker" if ctx["eurusd_24h"] > 0.1 else "stabiel")
        text.append(f"De dollar is de afgelopen 24 uur {usd_dir} (EUR/USD {pct(ctx['eurusd_24h'])}). "
                    "Een sterkere dollar drukt meestal op goud.")
    real = ctx["rates"].get("DFII10")
    if real and real["chg5"] is not None:
        d = "gestegen" if real["chg5"] > 0.03 else ("gedaald" if real["chg5"] < -0.03 else "vrijwel gelijk")
        text.append(f"De reële 10-jaarsrente is in 5 dagen {d}. Hogere reële rente maakt goud (dat geen rente "
                    "oplevert) meestal minder aantrekkelijk.")
    text.append("Rentecijfers zijn dagwaarden met één werkdag vertraging.")
    return {"title": "Dollar en rente", "rows": rows, "text": text}


def section_news(news, limit=6):
    items = (news or {}).get("items", [])[:limit]
    if not items:
        return {"title": "Relevant nieuws", "text": ["Geen relevant nieuws gevonden in de laatste 48 uur."]}
    return {"title": "Relevant nieuws", "links": [{"t": i["t"], "u": i["u"], "s": i["s"], "ts": i["ts"],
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


def positioning_notes(ctx):
    notes = []
    m4 = ctx.get("move_4h_atr")
    if m4 is not None and abs(m4) >= 1.5:
        notes.append(f"Goud is de afgelopen 4 uur al {num(abs(m4), 1)}× ATR(H1) "
                     f"{'gestegen' if m4 > 0 else 'gedaald'}: mogelijk deels ingeprijsd, met risico op een "
                     "tegenbeweging bij een cijfer in lijn.")
    r = ctx.get("range_today_atr")
    if r is not None and r >= 1.0:
        notes.append(f"De dagrange is al {num(r, 1)}× de gemiddelde dagrange: extra volatiliteit, "
                     "meer kans op grillige reacties.")
    rsi = ctx.get("rsi_h1")
    if rsi is not None and (rsi >= 70 or rsi <= 30):
        notes.append(f"RSI(H1) staat op {num(rsi, 0)}: {'overbought' if rsi >= 70 else 'oversold'}.")
    return notes


# ======================================================================
# reactie na publicatie
# ======================================================================

def reaction(market, event_time, now):
    """Koersreactie op 1-minuutcandles sinds de publicatie."""
    m1 = market.gold("1m", 200, start=event_time - timedelta(minutes=30))
    m15 = market.gold("15m", 120)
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


def decide(cluster, s, parts, conflict, rx, ctx, stage):
    """Geeft (actie, richting, kans, redenen, onzekerheden, verandert-als)."""
    reasons, unc, changes = [], [], []
    numeric = s is not None
    exp_dir = (1 if s > 0 else -1) if numeric and abs(s) >= 0.5 else 0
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
        reasons.append(f"Verrassing: {size_label(s)} (score {num(s, 2, True)}; + = gunstig voor goud).")
        if conflict:
            unc.append("De cijfers spreken elkaar tegen (bijv. sterke banen maar hogere werkloosheid).")
    else:
        unc.append("Geen werkelijk cijfer beschikbaar: de beoordeling rust alleen op de prijsreactie.")
    reasons.append(f"Reactie: {usd(abs(rx['move']))} {'omhoog' if d > 0 else 'omlaag' if d < 0 else 'vlak'} "
                   f"sinds publicatie ({num(R, 1, True)}× ATR M15), spike {num(rx['spike_up_atr'], 1)}× omhoog / "
                   f"{num(rx['spike_down_atr'], 1)}× omlaag, teruggedraaid {rx['retrace'] * 100:.0f}%.")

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
        return no(f"Beweging al groot ({num(abs(R), 1)}× ATR M15): risico op instappen aan het einde.",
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
        reasons.append(f"Eerstvolgend niveau in die richting: {_lvl(nxt)} ({num(room, 1)}× ATR M15 ruimte).")
    changes.append(f"Vervalt als goud terugkeert naar het niveau van vóór de publicatie ({usd(rx['ref'])}).")
    if nxt:
        changes.append(f"Sterker bij doorbraak van {_lvl(nxt)}; zwakker als goud daar keert.")
    unc.append("Spread en slippage bij je broker zijn rond nieuws hoger dan normaal en hier niet meegerekend.")
    unc.append("De beslisregels zijn nog niet getest op historische data: behandel dit als een onderbouwde "
               "inschatting, niet als bewezen voordeel.")
    return action, DIR_NL[exp_dir], prob, reasons, unc, changes


# ======================================================================
# rapporten
# ======================================================================

def _base(kind, moment, now, cluster=None):
    return {"id": f"{moment['id'].replace(':', '_')}", "kind": kind, "moment": moment["id"],
            "created": iso(now), "cluster": cluster["id"] if cluster else None,
            "title": cluster["title"] if cluster else "Dagelijkse analyse",
            "event_time": cluster["time"] if cluster else None,
            "impact": cluster["impact"] if cluster else None}


def daily_report(moment, now, ctx, today_clusters, context_events, news, cfg):
    tz = cfg["timezone"]
    r = _base("daily", moment, now)
    bias = 1 if "stijgend" in ctx["trend_h1"] and "stijgend" in ctx["trend_d1"] else \
        -1 if "dalend" in ctx["trend_h1"] and "dalend" in ctx["trend_d1"] else 0
    if today_clusters:
        nxt = ", ".join(f"{c['title']} om {fmt_local(parse_iso(c['time']), tz, False)}" for c in today_clusters[:4])
        head = f"Geen positie op voorhand. Kansen ontstaan rond de events van vandaag: {nxt}."
    else:
        head = "Geen relevante USD-events vandaag: geen nieuwsgedreven kans."
    r["conclusion"] = {"action": "NO TRADE", "direction": DIR_NL[bias] + " (technisch)",
                       "probability": "laag",
                       "opportunity": "Het systeem handelt alleen rond nieuws; de dagelijkse analyse is context.",
                       "headline": head}
    r["reasons"] = [f"Trend H1: {ctx['trend_h1']}; trend D1: {ctx['trend_d1']}.",
                    f"Dichtstbijzijnde weerstand: {_lvl(ctx['resistances'][0] if ctx['resistances'] else None)}; "
                    f"steun: {_lvl(ctx['supports'][0] if ctx['supports'] else None)}."] + positioning_notes(ctx)
    r["uncertainties"] = ["De technische richting zegt weinig over de reactie op nieuws."]
    r["changes_if"] = ["Na elk event volgt een eigen beoordeling met cijfers en prijsreactie."]
    rows = []
    for c in today_clusters:
        rows.append([f"{fmt_local(parse_iso(c['time']), tz, False)} {'🔴' if c['impact'] == 'High' else '🟠'}",
                     c["title"]])
    for e in context_events:
        rows.append([f"{fmt_local(parse_iso(e['time']), tz, False)} · context ({e['country']})", e["title"]])
    r["sections"] = [{"title": "Events vandaag", "rows": rows or [["—", "Geen relevante events"]]},
                     section_market(ctx), section_macro(ctx), section_technical(ctx), section_news(news)]
    r["missing"] = ctx["missing"] + ctx["errors"]
    r["price"] = ctx["price"]
    return r


def warning_report(moment, now, ctx, cluster, news, cfg):
    tz = cfg["timezone"]
    r = _base("warning", moment, now, cluster)
    t = parse_iso(cluster["time"])
    mins = max(0, round((t - now).total_seconds() / 60))
    p = cluster["primary"]
    r["conclusion"] = {
        "action": "NO TRADE", "direction": "afhankelijk van het cijfer", "probability": "n.v.t.",
        "opportunity": "Vóór de publicatie geen positie: de richting hangt af van de uitkomst en spreads zijn "
                       "rond de publicatie het hoogst.",
        "headline": f"{p['title']} " + (f"over {mins} min ({fmt_local(t, tz, False)})" if mins <= 90
                                         else f"op {fmt_local(t, tz)}") +
                    f". Verwachting {p['forecast'] or 'n.b.'}"
                    f", vorige {p['previous'] or 'n.b.'}. Zie de scenario's; beoordeling volgt op T+5."}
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
    return r


def post_report(moment, now, ctx, cluster, actuals, actual_errors, rx, stage, cfg, previous=None):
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
    verb = {"BUY": "BUY overwegen", "SELL": "SELL overwegen", "NO TRADE": "NO TRADE"}[action]
    r["conclusion"] = {"action": action, "direction": direction, "probability": prob,
                       "opportunity": reasons[-1] if reasons else "",
                       "headline": f"{lead} {verb}."}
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
        if action != "NO TRADE" else None
    return r


def notification(report, cfg):
    """Titel en tekst voor de ntfy-melding."""
    c = report["conclusion"]
    tz = cfg["timezone"]
    dot = "🔴" if report.get("impact") == "High" else ("🟠" if report.get("impact") else "📊")
    if report["kind"] == "daily":
        title = "📊 Dagelijkse analyse XAU/USD"
    elif report["kind"] == "warning":
        t = parse_iso(report["event_time"])
        mins = max(0, round((t - parse_iso(report["created"])).total_seconds() / 60))
        title = f"{dot} {report['title']} over {mins} min ({fmt_local(t, tz, False)})"
    else:
        stage = "T+5" if report["kind"] == "post" else "Bevestiging"
        title = f"{dot} {stage}: {c['action']} · {report['title']}"
    msg = c["headline"]
    if c["action"] != "NO TRADE":
        msg += f"\nRichting {c['direction']} · kans {c['probability']}"
    return title, msg
