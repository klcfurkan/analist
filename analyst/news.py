"""Goud- en dollarnieuws uit RSS-feeds.

Overgenomen uit de goudprijswebsite (scripts/news.py), beperkt tot de
internationale bronnen en de categorieën die voor XAU/USD tellen.
"""
import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime
from email.utils import parsedate_to_datetime

from .util import http

SOURCES = [
    # (naam, url, officieel)
    ("Federal Reserve", "https://www.federalreserve.gov/feeds/press_monetary.xml", True),
    ("Federal Reserve", "https://www.federalreserve.gov/feeds/speeches.xml", True),
    ("ECB", "https://www.ecb.europa.eu/rss/press.html", True),
    ("BBC", "https://feeds.bbci.co.uk/news/business/rss.xml", False),
    ("BBC", "https://feeds.bbci.co.uk/news/world/rss.xml", False),
    ("NOS", "https://feeds.nos.nl/nosnieuwseconomie", False),
    ("NOS", "https://feeds.nos.nl/nosnieuwsbuitenland", False),
]

CATS = {
    "goud": (5, ["gold", "goud", "goudprijs", "precious metals", "edelmetaal", "bullion"]),
    "rente": (3, ["fed", "federal reserve", "fomc", "ecb", "central bank", "interest rate", "interest rates",
                  "rate cut", "rate hike", "rate cuts", "monetary policy", "treasury yields", "bond yields",
                  "centrale bank", "rente", "renteverlaging", "renteverhoging"]),
    "economie": (2, ["inflation", "recession", "gdp", "unemployment", "jobs report", "payrolls", "tariff",
                     "tariffs", "trade war", "sanctions", "oil price", "oil prices", "debt ceiling",
                     "shutdown", "inflatie", "recessie", "werkloosheid", "handelsoorlog", "sancties",
                     "olieprijs", "importheffing", "importheffingen"]),
    "dollar": (3, ["dollar", "currency", "currencies", "exchange rate", "wisselkoers", "yuan"]),
}
WAR_STRONG = ["war", "airstrike", "airstrikes", "missile", "missiles", "invasion", "nuclear", "ceasefire",
              "oorlog", "raket", "raketten", "kernwapen", "bombardement", "invasie", "luchtaanval"]
WAR_WEAK = ["attack", "attacks", "military", "troops", "strike", "strikes", "blockade", "aanval", "leger",
            "blokkade"]
GEO = ["iran", "israel", "israël", "gaza", "ukraine", "russia", "rusland", "oekraïne", "china", "taiwan",
       "nato", "north korea", "noord-korea", "venezuela", "hormuz", "middle east", "midden-oosten"]
PRIORITY = ["goud", "conflict", "rente", "economie", "dollar"]


def _pats(words):
    return [re.compile(r"(?<![\w])" + re.escape(x) + r"(?![\w])") for x in words]


PATS = {c: (w, _pats(words)) for c, (w, words) in CATS.items()}
P_STRONG, P_WEAK, P_GEO = _pats(WAR_STRONG), _pats(WAR_WEAK), _pats(GEO)
NOISE = [re.compile(r"\$?\d[\d.,]*\s*(billion|million|trillion|bn|m|miljard|miljoen)?\s+dollars?")]


def classify(title, official):
    t = title.lower()
    for p in NOISE:
        t = p.sub(" ", t)
    hit = lambda pats: any(p.search(t) for p in pats)
    hits = {c: w for c, (w, pats) in PATS.items() if hit(pats)}
    geo = hit(P_GEO)
    # conflictnieuws telt alleen met een geopolitieke context (land, regio, NAVO)
    if geo and (hit(P_STRONG) or hit(P_WEAK)):
        hits["conflict"] = 3
    if not hits:
        return None, 0
    score = sum(hits.values()) + (1 if geo else 0) + (2 if official else 0)
    return next(c for c in PRIORITY if c in hits), score


def _local(tag):
    return tag.rsplit("}", 1)[-1]


def _date(s):
    if not s:
        return None
    s = s.strip()
    try:
        return parsedate_to_datetime(s).timestamp()
    except (TypeError, ValueError):
        pass
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def parse(xml_bytes):
    root = ET.fromstring(xml_bytes)
    items = []
    for el in root.iter():
        if _local(el.tag) not in ("item", "entry"):
            continue
        title = link = date = None
        for c in el:
            n = _local(c.tag)
            if n == "title":
                title = (c.text or "").strip()
            elif n == "link":
                link = (c.text or "").strip() or c.get("href")
            elif n in ("pubDate", "date", "updated", "published") and not date:
                date = c.text
        if title and link:
            items.append((title, link, _date(date)))
    return items


def fetch_news(max_items=30, max_age_h=48):
    now = time.time()
    seen, items, errors = set(), [], []
    for name, url, official in SOURCES:
        try:
            for title, link, ts in parse(http(url, timeout=20, retries=1)):
                if not ts or now - ts > max_age_h * 3600 or ts - now > 3600:
                    continue
                cat, score = classify(title, official)
                if not cat or score < 3:
                    continue
                key = re.sub(r"\W+", "", title.lower())[:70]
                if key in seen:
                    continue
                seen.add(key)
                items.append({"t": title, "u": link, "s": name, "ts": int(ts), "cat": cat, "score": score})
        except Exception as e:  # een kapotte bron mag de rest niet tegenhouden
            errors.append(f"{name}: {e.__class__.__name__}")
    items.sort(key=lambda i: (i["score"] >= 6, i["ts"]), reverse=True)
    items = sorted(items[:max_items], key=lambda i: i["ts"], reverse=True)
    return {"updated": int(now), "errors": errors, "items": items}
