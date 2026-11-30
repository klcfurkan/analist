"""Marktdata: live goudprijs, candles, dollar en rente.

Bronnen (zonder betaalde abonnementen):
- XAU/USD (prijs en candles): Twelve Data als TWELVEDATA_API_KEY is ingesteld.
  Anders Binance PAXG/USDT plus een vaste correctie (`market.paxg_offset_usd`):
  PAXG (1 token = 1 troy ounce goud) beweegt mee met goud maar noteert een paar
  dollar anders. De correctie is afgestemd op de koers van de broker.
  (gold-api.com wordt niet meer gebruikt: die lag ±$27 boven de brokerkoers.)
- Dollar: EUR/USD (Twelve Data of Binance EUR/USDT als benadering).
- Rente: FRED (dagcijfers, één werkdag vertraging).
"""
import csv
import io
import os
from datetime import datetime, timedelta

from .util import UTC, FetchError, http, http_json, now_utc

BINANCE = "https://data-api.binance.vision/api/v3/klines"
BINANCE_PRICE = "https://data-api.binance.vision/api/v3/ticker/price"
TWELVE = "https://api.twelvedata.com/time_series"
TWELVE_PRICE = "https://api.twelvedata.com/price"
FRED = "https://fred.stlouisfed.org/graph/fredgraph.csv"
TREASURY = "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/daily-treasury-rates.csv"

_BIN_IV = {"1m": "1m", "5m": "5m", "15m": "15m", "1h": "1h", "1d": "1d"}
_TD_IV = {"1m": "1min", "5m": "5min", "15m": "15min", "1h": "1h", "1d": "1day"}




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
        # met een begintijd ook een eindtijd meegeven, anders levert Twelve Data de laatste candles van nu
        step = {"1m": 1, "5m": 5, "15m": 15, "1h": 60, "1d": 1440}[interval]
        end = start + timedelta(minutes=step * limit)
        url += ("&start_date=" + start.strftime("%Y-%m-%d%%20%H:%M:%S")
                + "&end_date=" + end.strftime("%Y-%m-%d%%20%H:%M:%S"))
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

    def __init__(self, paxg_offset=0.0):
        self.td_key = os.environ.get("TWELVEDATA_API_KEY") or None
        self.offset = float(paxg_offset or 0.0)
        self.errors = []
        self.notes = []
        self._spot = None
        self._cache = {}
        if not self.td_key:
            self.notes.append(f"Koers via PAXG/USDT {'+' if self.offset >= 0 else '−'} ${abs(self.offset):.2f} "
                              "(correctie afgestemd op de brokerkoers).")

    @classmethod
    def from_cfg(cls, cfg):
        return cls((cfg.get("market") or {}).get("paxg_offset_usd", 0.0))

    @property
    def source(self):
        return "Twelve Data XAU/USD" if self.td_key else f"Binance PAXG/USDT + correctie ${self.offset:.2f}"

    def spot(self):
        if self._spot is None:
            try:
                if self.td_key:
                    try:
                        d = http_json(f"{TWELVE_PRICE}?symbol=XAU/USD&apikey={self.td_key}", timeout=15)
                        if "price" not in d:
                            raise FetchError(f"Twelve Data: {str(d.get('message', 'geen prijs'))[:80]}")
                        self._spot = float(d["price"])
                    except FetchError as e:
                        self.errors.append(f"Twelve Data-prijs niet beschikbaar ({e}); PAXG gebruikt.")
                        d = http_json(f"{BINANCE_PRICE}?symbol=PAXGUSDT", timeout=15)
                        self._spot = float(d["price"]) + self.offset
                else:
                    d = http_json(f"{BINANCE_PRICE}?symbol=PAXGUSDT", timeout=15)
                    self._spot = float(d["price"]) + self.offset
            except (FetchError, KeyError, ValueError) as e:
                self.errors.append(f"Live goudprijs niet beschikbaar ({e})")
                self._spot = 0.0
        return self._spot or None

    def gold(self, interval, limit, start=None):
        key = ("gold", interval, limit, start)
        if key in self._cache:
            return self._cache[key]
        cs = []
        if self.td_key:
            try:
                cs = _twelve("XAU/USD", interval, limit, self.td_key, start)
            except FetchError as e:
                self.errors.append(f"Twelve Data {interval} niet beschikbaar ({e}); PAXG gebruikt.")
        if not cs:
            try:
                cs = self._shifted(_binance("PAXGUSDT", interval, limit,
                                            start.timestamp() * 1000 if start else None))
            except FetchError as e:
                self.errors.append(f"Candles {interval} niet beschikbaar ({e})")
        self._cache[key] = cs
        return cs

    def paxg_offset(self):
        """Actuele correctie PAXG -> XAU/USD (alleen met Twelve Data), voor het dashboard."""
        if not self.td_key:
            return self.offset
        sp = self.spot()
        try:
            px = float(http_json(f"{BINANCE_PRICE}?symbol=PAXGUSDT", timeout=15)["price"])
        except (FetchError, KeyError, ValueError):
            return self.offset
        return round(sp - px, 2) if sp else self.offset

    def _shifted(self, cs):
        """PAXG-candles plus de vaste correctie naar de brokerkoers."""
        o = self.offset
        return [{"t": c["t"], "o": c["o"] + o, "h": c["h"] + o, "l": c["l"] + o, "c": c["c"] + o} for c in cs]

    def eurusd(self, interval="1h", limit=150):
        key = ("eurusd", interval, limit)
        if key in self._cache:
            return self._cache[key]
        cs = []
        try:
            # altijd Binance: spaart Twelve Data-credits (8 per minuut, 800 per dag)
            cs = _binance("EURUSDT", interval, limit)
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
