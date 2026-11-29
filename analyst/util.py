"""Kleine hulpfuncties: HTTP, tijd en opmaak. Alleen de standaardbibliotheek."""
import json
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

UA = "Mozilla/5.0 (compatible; XAU-Analist/1.0)"
UTC = timezone.utc


class FetchError(Exception):
    pass


def http(url, data=None, headers=None, timeout=20, retries=2):
    """GET (of POST als data is gezet). Geeft bytes terug of gooit FetchError."""
    h = {"User-Agent": UA}
    h.update(headers or {})
    last = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, data=data, headers=h)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            last = f"HTTP {e.code}"
            if e.code < 500 and e.code != 429:
                break
        except Exception as e:  # netwerkfout, time-out
            last = e.__class__.__name__
        if attempt < retries:
            time.sleep(2 * (attempt + 1))
    raise FetchError(f"{url.split('?')[0]}: {last}")


def http_json(url, payload=None, headers=None, timeout=20, retries=2):
    data = None
    h = dict(headers or {})
    if payload is not None:
        data = json.dumps(payload).encode()
        h["Content-Type"] = "application/json"
    return json.loads(http(url, data=data, headers=h, timeout=timeout, retries=retries))


# ---------- tijd ----------

def now_utc():
    return datetime.now(UTC)


def parse_iso(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(UTC)


def iso(dt):
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


DAYS = ["ma", "di", "wo", "do", "vr", "za", "zo"]
MONTHS = ["jan", "feb", "mrt", "apr", "mei", "jun", "jul", "aug", "sep", "okt", "nov", "dec"]


def local(dt, tz="Europe/Amsterdam"):
    return dt.astimezone(ZoneInfo(tz))


def fmt_local(dt, tz="Europe/Amsterdam", with_day=True):
    d = local(dt, tz)
    t = d.strftime("%H:%M")
    if not with_day:
        return t
    return f"{DAYS[d.weekday()]} {d.day} {MONTHS[d.month - 1]} {t}"


# ---------- opmaak ----------

def usd(x, dec=2):
    if x is None:
        return "n.b."
    s = f"{x:,.{dec}f}"  # 3,668.50
    return "$" + s.replace(",", "X").replace(".", ",").replace("X", ".")


def num(x, dec=2, sign=False):
    if x is None:
        return "n.b."
    s = f"{x:+,.{dec}f}" if sign else f"{x:,.{dec}f}"
    return s.replace(",", "X").replace(".", ",").replace("X", ".")


def pct(x, dec=2, sign=True):
    return "n.b." if x is None else num(x, dec, sign) + "%"
