"""Terugtest van de beslisregels op rode en oranje USD-events uit het verleden.

Zonder vooruit te kijken:
- Verwachting (forecast): uit een gearchiveerde Forex Factory-weekfeed
  (Internet Archive), zoals die tijdens die week bekend was.
- Werkelijk cijfer: de 'previous' bij de eerstvolgende publicatie van hetzelfde
  event. Bij sommige cijfers (NFP, JOLTS, retail) is dat al een eerste herziening.
- Voorspelling: alleen uit cijfer vs verwachting (dezelfde regels als live):
  omhoog, omlaag of niet handelen. Geen koersdata.
- Daarna pas de koers (XAU/USD 1 minuut, Twelve Data; anders PAXG): klopte de
  richting na 5, 15, 30 en 60 minuten, en wat hadden de opties opgeleverd na
  spread?

  Optie A  direct instappen na het cijfer (instap = eerste koers + spread)
  Optie B  wachten op bevestiging: instappen zodra goud binnen 3 minuten
           0,5x de normale kwartierbeweging de goede kant op is, maar niet als
           het al verder dan 2,5x is gegaan
  Optie C  meegaan met de eerste beweging: na 1 minuut instappen in de richting
           waarin goud al 0,3x de normale kwartierbeweging bewoog (ook zonder cijfer)
  Optie D  tegen de eerste piek in: schoot goud in de eerste 2 minuten meer dan
           1x de normale kwartierbeweging één kant op, dan na 2 minuten de andere kant op
  Alle opties met dezelfde uitstapregels als live: stop 1x ATR(M15), doel 1,5x;
  na 5 min niet in de plus = sluiten; wel 1x in de plus = stop naar instap,
  uiterlijk na 15 min sluiten. Raakt een minuut zowel stop als doel, dan telt
  de stop (voorzichtig).
"""
import json
import time
from datetime import datetime, timedelta

from . import analysis
from . import calendar as cal
from . import events as ev
from .util import UTC, FetchError, http, http_json, iso, parse_iso

CDX = "https://web.archive.org/cdx/search/cdx"
FF = "nfs.faireconomy.media/ff_calendar_thisweek.json"
HORIZONS = (5, 15, 30, 60)


# ---------------------------------------------------------------- kalender uit het archief

def snapshots(start, end):
    """Gearchiveerde weekfeeds tussen start en end (YYYYMMDD): [(tijdstempel, mimetype)]."""
    url = (f"{CDX}?url={FF}&from={start}&to={end}&output=json&filter=statuscode:200"
           f"&fl=timestamp,mimetype,digest&collapse=digest")
    rows = http_json(url, timeout=60, retries=2)
    return [(r[0], r[1]) for r in rows[1:]] if rows else []


def _decode(raw):
    if raw[:2] == b"\x1f\x8b":   # gecomprimeerd opgeslagen
        import gzip
        raw = gzip.decompress(raw)
    return raw.decode("utf-8", "replace").lstrip("\ufeff \r\n\t")


def fetch_snapshot(ts):
    raw = http(f"https://web.archive.org/web/{ts}id_/https://{FF}", timeout=60, retries=2)
    text = _decode(raw)
    if not text.startswith("["):
        raise FetchError(f"archief {ts}: geen JSON (begint met {text[:40]!r})")
    return json.loads(text)


def week_key(dt):
    """Forex Factory-week: zondag t/m zaterdag (New Yorkse tijd ~ UTC-5)."""
    d = (dt - timedelta(hours=5)).date()
    return (d - timedelta(days=(d.weekday() + 1) % 7)).isoformat()


def pick_weekly(stamps):
    """Per week de snapshots, laatste eerst (de laatste bevat de hele week met verwachtingen)."""
    by = {}
    for item in stamps:
        ts = item[0] if isinstance(item, (tuple, list)) else item
        dt = datetime.strptime(ts, "%Y%m%d%H%M%S").replace(tzinfo=UTC)
        by.setdefault(week_key(dt), []).append(item)
    return [sorted(by[k], key=lambda x: x[0] if isinstance(x, (tuple, list)) else x, reverse=True)
            for k in sorted(by)]


def build_events(raw_weeks, cfg):
    """Alle relevante USD-events met verwachting en (afgeleid) werkelijk cijfer."""
    seen, allev = set(), []
    for raw in raw_weeks:
        for e in cal.normalize(raw):
            k = (e["title"], e["country"], e["time"])
            if k in seen:
                continue
            seen.add(k)
            allev.append(e)
    allev.sort(key=lambda e: e["time"])
    # werkelijk = 'previous' bij de volgende publicatie van hetzelfde event
    for i, e in enumerate(allev):
        e["actual_v"] = None
        for nxt in allev[i + 1:]:
            if nxt["title"] == e["title"] and nxt["country"] == e["country"] and nxt["time"] > e["time"]:
                e["actual_v"] = nxt["previous_v"]
                e["actual_src"] = f"previous bij {nxt['time'][:10]}"
                break
    rel, _ = cal.select(allev, cfg)
    return rel


# ---------------------------------------------------------------- koersen

# valutapaar per land; flip = -1 als de dollar voorop staat (USD/JPY daalt als de yen sterker wordt)
FX = {"EUR": ("EUR/USD", 1), "GBP": ("GBP/USD", 1), "AUD": ("AUD/USD", 1), "NZD": ("NZD/USD", 1),
      "JPY": ("USD/JPY", -1), "CAD": ("USD/CAD", -1), "CHF": ("USD/CHF", -1)}


def fetch_minutes(market, t, before_min=240, after_min=65, instrument="XAU", currency="USD"):
    """1-minuutcandles rond tijdstip t.

    XAU: XAU/USD via Twelve Data (anders PAXG). BTC: Binance BTC/USDT.
    FX: het valutapaar van het land van het nieuws, via Twelve Data.
    """
    from .market import _binance, _twelve
    start = t - timedelta(minutes=before_min)
    n = before_min + after_min
    if instrument == "BTC":
        cs = _binance("BTCUSDT", "1m", n, start.timestamp() * 1000)
    elif instrument == "FX":
        sym = FX.get(currency, (None, 1))[0]
        if not sym or not market.td_key:
            return []
        cs = _twelve(sym, "1m", n, market.td_key, start)
    else:
        cs = market.gold("1m", n, start=start)
    end_ms = (t + timedelta(minutes=after_min)).timestamp() * 1000
    return [c for c in cs if c["t"] <= end_ms]


def atr15_before(m1, t_ms):
    """ATR(14) op kwartiercandles opgebouwd uit 1-minuutdata vóór t."""
    from .indicators import atr
    pre = [c for c in m1 if c["t"] < t_ms]
    buckets = {}
    for c in pre:
        buckets.setdefault(int(c["t"] // 900000), []).append(c)
    q = [{"o": v[0]["o"], "h": max(x["h"] for x in v), "l": min(x["l"] for x in v), "c": v[-1]["c"]}
         for _, v in sorted(buckets.items()) if len(v) >= 10]
    return atr(q) if len(q) >= 15 else None


def simulate(after, side, entry, atr15, spread, start_idx=0):
    """Uitstapregels toepassen vanaf after[start_idx]. Geeft netto $ per ounce en reden."""
    sl = entry - side * atr15
    tp = entry + side * 1.5 * atr15
    be = False
    for i in range(start_idx, len(after)):
        c = after[i]
        mins = i - start_idx + 1
        lo_hit = (c["l"] <= sl) if side > 0 else (c["h"] >= sl)
        hi_hit = (c["h"] >= tp) if side > 0 else (c["l"] <= tp)
        if lo_hit:
            return side * (sl - entry) - spread, "stop" if not be else "stop op instap"
        if hi_hit:
            return side * (tp - entry) - spread, "doel"
        pnl = side * (c["c"] - entry)
        if not be and pnl >= atr15:
            be, sl = True, entry
        if mins >= 5 and not be and pnl <= 0:
            return pnl - spread, "5 min niet in de plus"
        if mins >= 15:
            return pnl - spread, "15 min"
    last = after[-1]["c"] if after else entry
    return side * (last - entry) - spread, "einde data"


def evaluate_cluster(cluster, m1, spread, flip=1):
    """Voorspelling uit het nieuws + uitkomst uit de koers voor één cluster.

    flip=-1 draait de richting om (bijv. USD/JPY: sterkere yen = lagere koers).
    """
    acts = {e["id"]: {"value": e["actual_v"], "period": "", "source": e.get("actual_src", "")}
            for e in cluster["events"] if e.get("actual_v") is not None}
    s, parts, conflict = analysis.surprise(cluster, acts)
    p = cluster["primary"]
    row = {"time": cluster["time"], "title": cluster["title"], "impact": cluster["impact"],
           "primary": p["title"], "group": ev.classify(p["title"])["group"], "forecast": p["forecast"],
           "actual": (ev.fmt_value(acts[p["id"]]["value"], p["unit"]) if p["id"] in acts else None),
           "surprise": round(s, 2) if s is not None else None, "conflict": conflict}
    side = 0 if s is None or abs(s) < 0.5 else (1 if s > 0 else -1)
    side *= flip
    if s is not None:
        row["surprise_dir"] = round(s * flip, 2)   # + = koers omhoog verwacht
    row["call"] = "geen cijfer" if s is None else {1: "omhoog", -1: "omlaag", 0: "niet handelen"}[side]
    t_ms = parse_iso(cluster["time"]).timestamp() * 1000
    after = [c for c in m1 if c["t"] >= t_ms]
    a15 = atr15_before(m1, t_ms)
    if len(after) < 20 or not a15:
        row["data"] = "onvoldoende koersdata"
        return row
    ref = after[0]["o"]
    nd = 2 if abs(ref) >= 50 else 6     # valutaparen (±1,08) hebben meer decimalen nodig dan goud
    rnd = lambda x: round(x, nd)
    row["atr15"] = rnd(a15)
    row["moves"] = {str(h): rnd(after[min(h, len(after)) - 1]["c"] - ref) for h in HORIZONS}
    row["max_up"] = rnd(max(c["h"] for c in after[:15]) - ref)
    row["max_down"] = rnd(ref - min(c["l"] for c in after[:15]))
    row["ref"] = rnd(ref)
    # optie C: meegaan met de eerste minuut
    first = after[0]["c"] - ref
    row["C"] = {"usd": None, "exit": "eerste minuut te klein"}
    if abs(first) >= 0.3 * a15:
        cs = 1 if first > 0 else -1
        pnl, why = simulate(after, cs, after[0]["c"], a15, spread, start_idx=1)
        row["C"] = {"usd": rnd(pnl), "exit": why, "side": "BUY" if cs > 0 else "SELL"}
    # optie D: tegen een grote eerste piek in
    up2 = max(c["h"] for c in after[:2]) - ref
    dn2 = ref - min(c["l"] for c in after[:2])
    row["D"] = {"usd": None, "exit": "geen grote piek"}
    if max(up2, dn2) >= a15:
        ds = -1 if up2 >= dn2 else 1
        pnl, why = simulate(after, ds, after[1]["c"], a15, spread, start_idx=2)
        row["D"] = {"usd": rnd(pnl), "exit": why, "side": "BUY" if ds > 0 else "SELL"}
    if side == 0:
        return row
    row["hits"] = {h: (v * side > 0) for h, v in row["moves"].items()}
    # optie A: direct
    pnl, why = simulate(after, side, ref, a15, spread)
    row["A"] = {"usd": rnd(pnl), "exit": why}
    # optie B: wachten op bevestiging (binnen 3 minuten)
    row["B"] = {"usd": None, "exit": "geen bevestiging binnen 3 min"}
    for i, c in enumerate(after[:3]):
        moved = side * (c["c"] - ref)
        if moved > 2.5 * a15:
            row["B"]["exit"] = "te ver bewogen, overgeslagen"
            break
        if moved >= 0.5 * a15:
            pnl, why = simulate(after, side, c["c"], a15, spread, start_idx=i + 1)
            row["B"] = {"usd": rnd(pnl), "exit": why, "entry_min": i + 1}
            break
    return row


def summarize(rows, eurusd=1.09):
    traded = [r for r in rows if r.get("hits")]
    out = {"events": len(rows), "met_cijfer": sum(1 for r in rows if r.get("surprise") is not None),
           "voorspeld_richting": len(traded),
           "niet_handelen": sum(1 for r in rows if r.get("call") == "niet handelen")}
    out["richting_klopt"] = {str(h): (sum(1 for r in traded if r["hits"][str(h)]), len(traded)) for h in HORIZONS}
    big = [r for r in traded if abs(r["surprise"]) >= 1.5]
    out["grote_verrassing"] = {str(h): (sum(1 for r in big if r["hits"][str(h)]), len(big)) for h in HORIZONS}
    for opt in ("A", "B"):
        xs = [r[opt]["usd"] for r in traded if r.get(opt) and r[opt]["usd"] is not None]
        out[opt] = {"trades": len(xs), "winst": sum(1 for x in xs if x > 0),
                    "totaal_eur_001": round(sum(xs) / eurusd, 2) if xs else 0.0,
                    "gemiddeld_eur_001": round(sum(xs) / len(xs) / eurusd, 2) if xs else 0.0}
    nt = [r for r in rows if r.get("call") == "niet handelen" and r.get("moves")]
    out["niet_handelen_gem_beweging_15m"] = round(sum(abs(r["moves"]["15"]) for r in nt) / len(nt), 2) if nt else None

    def opt_stats(rs, opt):
        xs = [r[opt]["usd"] for r in rs if r.get(opt) and r[opt].get("usd") is not None]
        return {"trades": len(xs), "winst": sum(1 for x in xs if x > 0),
                "totaal_eur_001": round(sum(xs) / eurusd, 2) if xs else 0.0}
    for opt in ("C", "D"):
        out[opt] = opt_stats(rows, opt)
        xs = [r[opt]["usd"] for r in rows if r.get(opt) and r[opt].get("usd") is not None]
        out[opt]["gemiddeld_eur_001"] = round(sum(xs) / len(xs) / eurusd, 2) if xs else 0.0
    # eerste en tweede helft van de periode (een echte voorsprong moet in beide zichtbaar zijn)
    srt = sorted(rows, key=lambda r: r["time"])
    half = len(srt) // 2
    out["helften"] = {name: {opt: opt_stats(part, opt) for opt in ("A", "B", "C", "D")}
                      for name, part in (("eerste", srt[:half]), ("tweede", srt[half:]))}
    # per soort nieuws en per impact
    out["per_soort"] = {}
    for g in sorted({r.get("group") or "overig" for r in rows}):
        part = [r for r in rows if (r.get("group") or "overig") == g]
        out["per_soort"][g] = {opt: opt_stats(part, opt) for opt in ("A", "C", "D")}
    out["per_impact"] = {imp: {opt: opt_stats([r for r in rows if r.get("impact") == imp], opt)
                               for opt in ("A", "C", "D")} for imp in ("High", "Medium")}
    return out


def run(cfg, market, start, end, log=print, instrument="XAU"):
    stamps = snapshots(start, end)
    weeks = pick_weekly(stamps)
    log(f"{len(stamps)} archiefversies, {len(weeks)} weken; soorten: "
        f"{sorted({m for _, m in stamps})}")
    raws = []
    for cands in weeks:
        # JSON-versies eerst, dan de rest; per week maximaal 6 pogingen
        cands = sorted(cands, key=lambda x: "json" not in x[1])[:6]
        for ts, mime in cands:
            try:
                raws.append(fetch_snapshot(ts))
                log(f"  week van {ts[:8]}: ok ({mime})")
                break
            except (FetchError, ValueError) as e:
                log(f"  {ts} ({mime}) overgeslagen: {e}")
            finally:
                time.sleep(1.5)
    try:  # de huidige week levert 'previous' (= werkelijk) voor de laatste publicaties
        raws.append(cal.fetch_ff())
    except (FetchError, ValueError) as e:
        log(f"  huidige week niet beschikbaar: {e}")
    rel = build_events(raws, cfg)
    s_dt = datetime.strptime(start, "%Y%m%d").replace(tzinfo=UTC)
    e_dt = datetime.strptime(end, "%Y%m%d").replace(tzinfo=UTC) + timedelta(days=1)
    rel = [e for e in rel if s_dt <= parse_iso(e["time"]) < e_dt]
    if instrument == "FX":   # per land een eigen cluster: elk land raakt zijn eigen munt
        clusters = []
        for cur in sorted({e["country"] for e in rel}):
            for c in cal.clusters([e for e in rel if e["country"] == cur]):
                c["currency"] = cur
                clusters.append(c)
        clusters.sort(key=lambda c: c["time"])
    else:
        clusters = cal.clusters(rel)
    log(f"{len(rel)} events in {len(clusters)} momenten ({instrument})")
    spread = cfg.get("account", {}).get("spread_news_usd", 1.5)
    rows = []
    for c in clusters:
        t = parse_iso(c["time"])
        if t > datetime.now(UTC) - timedelta(minutes=70):
            continue
        cur = c.get("currency", "USD")
        if instrument == "FX" and cur not in FX:
            continue
        try:
            m1 = fetch_minutes(market, t, instrument=instrument, currency=cur)
        except FetchError as e:
            log(f"  koersdata {c['time']} {cur}: {e}")
            m1 = []
        row = evaluate_cluster(c, m1, spread, flip=FX.get(cur, (None, 1))[1] if instrument == "FX" else 1)
        row["instrument"] = FX[cur][0] if instrument == "FX" else ("BTC/USD" if instrument == "BTC" else "XAU/USD")
        row["currency"] = cur
        rows.append(row)
        if market.td_key and instrument != "BTC":
            time.sleep(8)   # Twelve Data: max 8 verzoeken per minuut
    return {"generated": iso(datetime.now(UTC)), "period": [start, end], "source": market.source,
            "spread_news_usd": spread, "summary": summarize(rows), "rows": rows}
