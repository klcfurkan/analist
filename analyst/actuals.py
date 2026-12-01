"""Werkelijke cijfers na publicatie, rechtstreeks bij de bron (BLS).

De Forex Factory-feed bevat geen werkelijke cijfers. Voor CPI, PPI, NFP,
werkloosheid en lonen haalt het systeem ze bij de BLS-API op en berekent het
de maand- of jaarmutatie uit de indexcijfers, zoals de BLS dat doet.

Zonder BLS_API_KEY deelt het systeem een daglimiet met andere gebruikers van
hetzelfde IP-adres; met een (gratis) key is die limiet ruim voldoende.

Controle op versheid: een cijfer telt alleen als het over de maand vóór de
publicatiemaand gaat. Zo wordt nooit per ongeluk het cijfer van vorige maand
als 'nieuw' gezien.
"""
import os

from .util import FetchError, http_json

BLS_URL = "https://api.bls.gov/publicAPI/v2/timeseries/data/"


def _prev_month(year, month):
    return (year - 1, 12) if month == 1 else (year, month - 1)


def fetch_bls(series_ids, year):
    payload = {"seriesid": sorted(set(series_ids)), "startyear": str(year - 1), "endyear": str(year)}
    key = os.environ.get("BLS_API_KEY")
    if key:
        payload["registrationkey"] = key
    d = http_json(BLS_URL, payload=payload, timeout=25, retries=1)
    if d.get("status") != "REQUEST_SUCCEEDED":
        msg = " ".join(d.get("message") or []) or d.get("status", "onbekend")
        raise FetchError(f"BLS: {msg[:120]}")
    out = {}
    for s in d["Results"]["series"]:
        obs = {}
        for o in s["data"]:
            if not o["period"].startswith("M") or o["period"] == "M13":
                continue
            try:
                obs[(int(o["year"]), int(o["period"][1:]))] = float(o["value"])
            except ValueError:
                continue
        out[s["seriesID"]] = obs
    return out


def compute(obs, how, ref):
    """Berekent het cijfer voor referentiemaand `ref` (jaar, maand)."""
    cur = obs.get(ref)
    if cur is None:
        return None
    if how == "level":
        return round(cur, 1)
    prev = obs.get(_prev_month(*ref))
    if how == "diff":
        return None if prev is None else round(cur - prev)
    if how == "pct_mm":
        return None if not prev else round((cur / prev - 1) * 100, 1)
    if how == "pct_yy":
        prev_y = obs.get((ref[0] - 1, ref[1]))
        return None if not prev_y else round((cur / prev_y - 1) * 100, 1)
    return None


def actuals_for(events, release_time, fetch=fetch_bls):
    """Geeft ({event_id: {...}}, fouten) voor events met een BLS-bron."""
    from . import events as ev

    specs = {}
    for e in events:
        if e.get("country", "USD") != "USD":
            continue   # BLS levert alleen Amerikaanse cijfers (Zwitserse CPI heet ook 'CPI m/m')
        info = ev.classify(e["title"])
        if info["bls"]:
            specs[e["id"]] = info["bls"]
    if not specs:
        return {}, []
    ref = _prev_month(release_time.year, release_time.month)
    try:
        data = fetch([s for s, _ in specs.values()], release_time.year)
    except FetchError as e:
        return {}, [str(e)]
    out, errors = {}, []
    for eid, (series, how) in specs.items():
        v = compute(data.get(series, {}), how, ref)
        if v is None:
            errors.append(f"{series}: nog geen cijfer voor {ref[0]}-{ref[1]:02d}")
            continue
        out[eid] = {"value": float(v), "period": f"{ref[0]}-{ref[1]:02d}", "source": f"BLS {series}"}
    return out, errors
