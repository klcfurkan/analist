"""Marktdata: live goudprijs, candles, dollar en rente.

Bronnen (zonder betaalde abonnementen):
- Live XAU/USD: gold-api.com (zelfde bron als de goudprijswebsite).
- Candles: Twelve Data XAU/USD als TWELVEDATA_API_KEY is ingesteld, anders
  Binance PAXG/USDT. PAXG (1 token = 1 troy ounce goud) volgt goud nauw maar
  noteert iets anders; de candles worden geschaald naar de spotprijs.
- Dollar: EUR/USD (Twelve Data of Binance EUR/USDT als benadering).
- Rente: FRED (dagcijfers, één werkdag vertraging).
"""
import csv
import io
import os
from datetime import datetime, timedelta

from .util import UTC, FetchError, http, http_json, now_utc

GOLD_API = "https://api.gold-api.com/price/XAU"
BINANCE = "https://data-api.binance.vision/api/v3/klines"
TWELVE = "https://api.twelvedata.com/time_series"
FRED = "https://fred.stlouisfed.org/graph/fredgraph.csv"
TREASURY = "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/daily-treasury-rates.csv"

_BIN_IV = {"1m": "1m", "5m": "5m", "15m": "15m", "1h": "1h", "1d": "1d"}
_TD_IV = {"1m": "1min", "5m": "5min", "15m": "15min", "1h": "1h", "1d": "1day"}


def spot():
    d = http_json(GOLD_API, timeout=15)
    return {"price": float(d["price"]), "updated": d.get("updatedAt"), "source": "gold-api.com"}


def _binance(symbol, interval, limit, start_ms=None):
    url = f"{BINANCE}?symbol={symbol}&interval={_BIN_IV[interval]}&limit={limit}"
    if start_ms:
        url += f"&startTime={int(start_ms)}"
    rows = http_json(url, timeout=20)
    return [{"t": int(r[0]), "o": float(r[1]), "h": float(r[2]), "l": float(r[3]), "c": float(r[4])}
            for r in rows]


def _twelve(symbol, interval, limit, key, start=None):
    url = (f"{TWELVE}?symbol={symbol}&interval={_TD_IV[interval]}&outputsize={limit}"
           f"&timezone=UTC&order=ASC&apikey={key}")
    if start:
        url += "&start_date=" + start.strftime("%Y-%m-%d%%20%H:%M:%S")
    d = http_json(url, timeout=20)
    if d.get("status") == "error":
        raise FetchError(f"Twelve Data: {d.get('message', 'fout')[:80]}")
    out = []
    for v in d.get("values", []):
        t = datetime.strptime(v["datetime"][:19], "%Y-%m-%d %H:%M:%S" if " " in v["datetime"]
                              else "%Y-%m-%d").replace(tzinfo=UTC)
        out.append({"t": int(t.timestamp() * 1000), "o": float(v["open"]), "h": float(v["high"]),
                    "l": float(v["low"]), "c": float(v["close"])})
    out.sort(key=lambda c: c["t"])
    return out


class Market:
    """Haalt marktdata op en onthoudt fouten, zodat rapporten eerlijk kunnen
    melden wat ontbreekt."""

    def __init__(self):
        self.td_key = os.environ.get("TWELVEDATA_API_KEY") or None
        self.errors = []
        self.notes = []
        self._spot = None
        self._scale = None
        self._cache = {}

    @property
    def source(self):
        return "Twelve Data XAU/USD" if self.td_key else "Binance PAXG/USDT (geschaald naar spot)"

    def spot(self):
        if self._spot is None:
            try:
                self._spot = spot()
            except FetchError as e:
                self.errors.append(f"Live goudprijs niet beschikbaar ({e})")
                self._spot = {}
        return self._spot.get("price")

    def gold(self, interval, limit, start=None):
        key = ("gold", interval, limit, start)
        if key in self._cache:
            return self._cache[key]
        cs = []
        try:
            if self.td_key:
                cs = _twelve("XAU/USD", interval, limit, self.td_key, start)
            else:
                cs = _binance("PAXGUSDT", interval, limit,
                              start.timestamp() * 1000 if start else None)
                cs = self._scaled(cs)
        except FetchError as e:
            self.errors.append(f"Candles {interval} niet beschikbaar ({e})")
        self._cache[key] = cs
        return cs

    def _scaled(self, cs):
        """Schaal PAXG naar de spotprijs, zoals op de goudprijswebsite."""
        if self._scale is None:
            sp = self.spot()
            try:
                last = _binance("PAXGUSDT", "1m", 1)[-1]["c"]
            except (FetchError, IndexError):
                last = None
            if sp and last:
                self._scale = sp / last
                self.notes.append(f"PAXG-candles geschaald met factor {self._scale:.4f} "
                                  f"(PAXG {last:.2f} vs spot {sp:.2f}).")
            else:
                self._scale = 1.0
                self.notes.append("PAXG-candles niet geschaald: spotprijs ontbrak.")
        s = self._scale
        return [{"t": c["t"], "o": c["o"] * s, "h": c["h"] * s, "l": c["l"] * s, "c": c["c"] * s} for c in cs]

    def eurusd(self, interval="1h", limit=150):
        key = ("eurusd", interval, limit)
        if key in self._cache:
            return self._cache[key]
        cs = []
        try:
            cs = (_twelve("EUR/USD", interval, limit, self.td_key) if self.td_key
                  else _binance("EURUSDT", interval, limit))
        except FetchError as e:
            self.errors.append(f"EUR/USD niet beschikbaar ({e})")
        self._cache[key] = cs
        return cs

    def fred(self, series, days=40):
        """Reservebron. FRED reageert soms niet vanaf cloudservers: korte
        time-out en na één fout niet opnieuw proberen in dezelfde run."""
        key = ("fred", series)
        if key in self._cache:
            return self._cache[key]
        out = []
        if self._cache.get("fred_down"):
            return out
        start = (now_utc() - timedelta(days=days)).strftime("%Y-%m-%d")
        try:
            raw = http(f"{FRED}?id={series}&cosd={start}", timeout=8, retries=0).decode()
            for row in list(csv.reader(io.StringIO(raw)))[1:]:
                if len(row) == 2 and row[1] not in ("", "."):
                    out.append((row[0], float(row[1])))
        except (FetchError, ValueError) as e:
            self._cache["fred_down"] = True
            self.errors.append(f"FRED niet beschikbaar ({e})")
        self._cache[key] = out
        return out

    def _treasury(self, kind, year):
        url = (f"{TREASURY}/{year}/all?type={kind}&field_tdr_date_value={year}&page&_format=csv")
        raw = http(url, timeout=15, retries=1).decode("utf-8-sig")
        rows = list(csv.reader(io.StringIO(raw)))
        head = [h.strip().lower() for h in rows[0]]
        out = []
        for r in rows[1:]:
            if not r or not r[0]:
                continue
            m, d, y = r[0].split("/")
            row = {h: r[i] for i, h in enumerate(head) if i < len(r)}
            row["date"] = f"{y}-{int(m):02d}-{int(d):02d}"
            out.append(row)
        out.sort(key=lambda x: x["date"])
        return out

    def rates(self):
        """2- en 10-jaarsrente en reële 10-jaarsrente: {id: [(datum, waarde), ...]}.

        Eerst de officiële US Treasury-cijfers, anders FRED.
        """
        if "rates" in self._cache:
            return self._cache["rates"]
        year = now_utc().year
        res = {}
        try:
            for kind, cols in (("daily_treasury_yield_curve", {"DGS2": "2 yr", "DGS10": "10 yr"}),
                               ("daily_treasury_real_yield_curve", {"DFII10": "10 yr"})):
                rows = self._treasury(kind, year)
                if len(rows) < 6:
                    rows = self._treasury(kind, year - 1) + rows
                for sid, col in cols.items():
                    vals = [(r["date"], float(r[col])) for r in rows if r.get(col) not in (None, "", "N/A")]
                    if vals:
                        res[sid] = vals[-30:]
        except (FetchError, ValueError, KeyError, IndexError) as e:
            self.errors.append(f"US Treasury-rente niet beschikbaar ({e.__class__.__name__}); FRED geprobeerd.")
            res = {}
        if not res:
            res = {sid: self.fred(sid) for sid in ("DGS2", "DGS10", "DFII10")}
            res = {k: v for k, v in res.items() if v}
        self._cache["rates"] = res
        return res
