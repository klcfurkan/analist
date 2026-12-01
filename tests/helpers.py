"""Testhulpmiddelen: een nep-markt met zelfgemaakte (synthetische) koersen.

Deze koersen zijn GEEN echte marktdata; ze dienen alleen om de beslisregels
te testen.
"""
from datetime import datetime, timedelta

from analyst.util import UTC

STEP = {"1m": 1, "5m": 5, "15m": 15, "1h": 60, "1d": 1440}


def flat_series(end, interval, n, price=3000.0, rng=2.0):
    """Zijwaartse reeks met vaste range per candle."""
    out = []
    step = timedelta(minutes=STEP[interval])
    t = end - step * n
    for i in range(n):
        o = price + (0.5 if i % 2 else -0.5)
        c = price + (-0.5 if i % 2 else 0.5)
        out.append({"t": int(t.timestamp() * 1000), "o": o, "h": max(o, c) + rng / 2,
                    "l": min(o, c) - rng / 2, "c": c})
        t += step
    return out


class FakeMarket:
    source = "synthetisch"

    def __init__(self, event_time, path, base=3000.0):
        """path: lijst met prijsveranderingen per minuut na de publicatie."""
        self.errors, self.notes = [], []
        self._cache = {}
        self.td_key = None
        self.event_time = event_time
        self.base = base
        self.path = path

    def spot(self):
        return self.base + (sum(self.path) if self.path else 0)

    def _m1(self):
        out = []
        t = self.event_time - timedelta(minutes=30)
        p = self.base
        while t < self.event_time:
            out.append({"t": int(t.timestamp() * 1000), "o": p, "h": p + 0.3, "l": p - 0.3, "c": p})
            t += timedelta(minutes=1)
        for d in self.path:
            o, c = p, p + d
            out.append({"t": int(t.timestamp() * 1000), "o": o, "h": max(o, c) + 0.2,
                        "l": min(o, c) - 0.2, "c": c})
            p = c
            t += timedelta(minutes=1)
        return out

    def gold(self, interval, limit, start=None):
        if interval == "1m":
            return self._m1()
        end = self.event_time if interval == "15m" else self.event_time + timedelta(minutes=60)
        rng = {"15m": 2.0, "1h": 4.0, "1d": 40.0}.get(interval, 2.0)
        return flat_series(end, interval, min(limit, 300), self.base, rng)

    def eurusd(self, interval="1h", limit=150):
        return flat_series(self.event_time, "1h", 150, 1.10, 0.002)

    def rates(self):
        return {s: self.fred(s) for s in ("DGS2", "DGS10", "DFII10")}

    def fred(self, series, days=40):
        return [("2026-11-20", 4.0), ("2026-11-21", 4.0), ("2026-11-24", 4.0), ("2026-11-25", 4.0),
                ("2026-11-26", 4.0), ("2026-11-27", 4.0)]


def dt(s):
    return datetime.fromisoformat(s).replace(tzinfo=UTC)
