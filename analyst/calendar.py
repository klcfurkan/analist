"""Economische kalender (Forex Factory) ophalen, filteren en omzetten in een
analyseplanning.

De weekfeed van Forex Factory is onofficieel en heeft een limiet. Daarom:
- maximaal één keer per `refresh_minutes` ophalen;
- een HTML-pagina ('Request Denied') wordt herkend als weigering;
- bij een fout blijft de laatste goede kalender in gebruik (de feed bevat de hele week).
"""
import hashlib
import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from . import events as ev
from .util import FetchError, UTC, http, iso, local, parse_iso

FF_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"


def fetch_ff():
    raw = http(FF_URL, timeout=25, retries=1)
    text = raw.decode("utf-8", "replace").lstrip()
    if not text.startswith("["):
        raise FetchError("Forex Factory weigerde het verzoek (limiet bereikt of geblokkeerd)")
    return json.loads(text)


def normalize(raw_events):
    out = []
    for e in raw_events:
        try:
            t = parse_iso(e["date"])
        except (KeyError, ValueError):
            continue
        title = e.get("title", "").strip()
        country = e.get("country", "")
        info = ev.classify(title)
        fval, unit = ev.parse_value(e.get("forecast", ""))
        pval, punit = ev.parse_value(e.get("previous", ""))
        eid = hashlib.sha1(f"{title}|{country}|{e['date']}".encode()).hexdigest()[:10]
        out.append({
            "id": eid, "title": title, "country": country, "impact": e.get("impact", ""),
            "time": iso(t), "forecast": e.get("forecast", ""), "previous": e.get("previous", ""),
            "forecast_v": fval, "previous_v": pval, "unit": unit or punit,
            "key": info["key"], "group": info["group"], "rank": info["rank"],
            "plain": info["plain"] if info["key"] != "other" else "", "polarity": info["polarity"],
            # grenzen zoals in het plan: rood = kleinere afwijking telt al
            "bounds": ev.bounds(title, e.get("forecast", ""), fval, unit or punit,
                                ev.RED_FACTOR if e.get("impact") == "High" else 1.0),
        })
    out.sort(key=lambda x: (x["time"], -x["rank"]))
    return out


def select(events, cfg):
    """Splitst in relevante events (krijgen analyses) en context-events (alleen tonen)."""
    c = cfg["calendar"]
    fx_on = cfg.get("tactics", {}).get("fx", False)
    relevant, context = [], []
    for e in events:
        if e["country"] in c["currencies"] and e["impact"] in c["impacts"]:
            relevant.append(e)
        elif fx_on and e["country"] in c.get("fx_currencies", []) and e["impact"] in c.get("fx_impacts", ["High"]):
            relevant.append(e)   # rood nieuws van een ander land: plan op het eigen valutapaar
        elif e["impact"] in c.get("context", {}).get(e["country"], []):
            context.append(e)
    return relevant, context


def clusters(relevant):
    """Events op hetzelfde tijdstip en uit hetzelfde land vormen één cluster met één analysereeks.

    Amerikaanse clusters houden hun id (tijdstip); andere landen krijgen '-<valuta>' erachter,
    zodat bijvoorbeeld Canadese banen en NFP op hetzelfde moment elk een eigen plan krijgen.
    """
    from .instruments import VLAG
    by_key = {}
    for e in relevant:
        by_key.setdefault((e["time"], e.get("country", "USD")), []).append(e)
    out = []
    for (t, cur), evs in sorted(by_key.items()):
        evs.sort(key=lambda x: (x["impact"] != "High", x["forecast_v"] is None, -x["rank"]))
        impact = "High" if any(x["impact"] == "High" for x in evs) else "Medium"
        cid = parse_iso(t).strftime("%Y%m%dT%H%MZ") + ("" if cur == "USD" else f"-{cur}")
        title = " + ".join(x["title"] for x in evs[:3]) + (f" (+{len(evs) - 3})" if len(evs) > 3 else "")
        if cur != "USD":
            title = f"{VLAG.get(cur, cur)} {cur}: {title}"
        out.append({"id": cid, "time": t, "impact": impact, "events": evs, "currency": cur,
                    "primary": evs[0], "title": title})
    return out


# ---------- planning ----------

# hoe lang na het geplande moment een analyse nog zinvol is (minuten)
LEAN_HOURS = (24, 8, 3, 2, 1)   # advies vooraf: zoveel uur voor elk rood event met een trade

GRACE = {"lean": 20, "hourly": 20, "daily": 120, "warning": 25, "ready": 4, "post": 20, "confirm": 30, "eval": 90}


def _is_speech(cluster):
    """Alleen toespraken of events zonder cijfer: geen T+5, wel een bevestiging op T+30."""
    return all(e["key"] in ("fed_chair", "fed_speaker") or (e["key"] == "other" and e["forecast_v"] is None)
               for e in cluster["events"])


def build_schedule(calendar, cfg, now):
    """Alle analysemomenten van vandaag tot het einde van de kalenderweek."""
    tz = cfg["timezone"]
    relevant = calendar.get("relevant", [])
    cls = clusters(relevant)
    moments = []

    # FOMC: de persconferentie volgt ±30 min na het statement; die valt onder de
    # bevestiging (T+45) van het statement-cluster en krijgt geen eigen reeks.
    fomc_times = [parse_iso(c["time"]) for c in cls
                  if any(e["key"] in ("fomc_statement", "fed_rate") for e in c["events"])]

    for c in cls:
        t = parse_iso(c["time"])
        keys = {e["key"] for e in c["events"]}
        if keys <= {"fomc_press"} and any(timedelta(0) < t - f <= timedelta(minutes=60) for f in fomc_times):
            continue
        high = c["impact"] == "High"
        warn = int(cfg["warning_minutes"].get(c["impact"], 30))
        is_fomc = bool(keys & {"fomc_statement", "fed_rate"})
        speech = _is_speech(c)

        def add(kind, at):
            moments.append({"id": f"{c['id']}:{kind}", "kind": kind, "cluster": c["id"],
                            "at": iso(at), "impact": c["impact"], "title": c["title"]})

        add("warning", t - timedelta(minutes=warn))
        ready = int(cfg["warning_minutes"].get("ready_minutes", 0) or 0)
        if ready and ready < warn and not speech:
            add("ready", t - timedelta(minutes=ready))
        if not speech:
            add("post", t + timedelta(minutes=5))
        if high or speech:
            add("confirm", t + timedelta(minutes=45 if is_fomc else 30))
        add("eval", t + timedelta(minutes=60 if not is_fomc else 90))
        if high and not speech and cfg.get("tactics", {}).get("lean_advice", False):
            for hrs in LEAN_HOURS:
                add(f"lean{hrs}", t - timedelta(hours=hrs))
                moments[-1]["kind"] = "lean"
                moments[-1]["hours"] = hrs

    # dagelijkse analyse
    d = cfg.get("daily_report", {})
    if d.get("enabled", True):
        hh, mm = (int(x) for x in d.get("time", "08:00").split(":"))
        start = local(now, tz).date()
        for i in range(8):
            day = start + timedelta(days=i)
            if d.get("weekdays_only", True) and day.weekday() >= 5:
                continue
            at = datetime(day.year, day.month, day.day, hh, mm, tzinfo=ZoneInfo(tz)).astimezone(UTC)
            moments.append({"id": f"daily:{day.isoformat()}", "kind": "daily", "cluster": None,
                            "at": iso(at), "impact": None, "title": "Dagelijkse analyse"})

    # uuranalyses op verzoek (config 'hourly')
    for h in cfg.get("hourly", []):
        try:
            day = datetime.fromisoformat(h["date"]).date()
            h0, h1 = (int(x.split(":")[0]) for x in (h["from"], h["until"]))
        except (KeyError, ValueError):
            continue
        for hh in range(h0, h1 + 1):
            at = datetime(day.year, day.month, day.day, hh, 0, tzinfo=ZoneInfo(tz)).astimezone(UTC)
            moments.append({"id": f"hourly:{h['symbol']}:{day.isoformat()}T{hh:02d}", "kind": "hourly",
                            "cluster": None, "symbol": h["symbol"], "ignore_quiet": h.get("ignore_quiet", False),
                            "at": iso(at), "impact": None, "title": f"Uuranalyse {h['symbol']}"})

    # alleen momenten die nog kunnen komen (of binnen hun marge vallen)
    keep = []
    for m in moments:
        at = parse_iso(m["at"])
        if at + timedelta(minutes=GRACE[m["kind"]]) >= now:
            keep.append(m)
    keep.sort(key=lambda m: m["at"])
    return keep, cls


def due(schedule, done, now):
    """Momenten die nu uitgevoerd moeten worden."""
    out = []
    for m in schedule:
        at = parse_iso(m["at"])
        if m["id"] in done:
            continue
        if at <= now <= at + timedelta(minutes=GRACE[m["kind"]]):
            out.append(m)
    return out


def upcoming(schedule, done, now, horizon_min):
    return [m for m in schedule if m["id"] not in done
            and now < parse_iso(m["at"]) <= now + timedelta(minutes=horizon_min)]
