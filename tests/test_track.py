import json
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from analyst import track
from analyst.store import Store
from analyst.util import UTC, iso

CFG = json.loads((Path(__file__).resolve().parent.parent / "config.json").read_text())
T0 = datetime(2026, 12, 2, 0, 25, tzinfo=UTC)


def cs(prices, start=T0):
    out = []
    for i, (h, l, c) in enumerate(prices):
        out.append({"t": int((start + timedelta(minutes=5 * i)).timestamp() * 1000), "o": c, "h": h, "l": l, "c": c})
    return out


class FakeMk:
    def __init__(self, candles):
        self._cache, self.errors, self.td_key, self.c = {}, [], "x", candles

    def gold(self, *a, **k):
        return self.c


class TestSimulate(unittest.TestCase):
    def test_tp_sl_time(self):
        end = T0 + timedelta(minutes=20)
        self.assertEqual(track.simulate(cs([(1.0, 0.99, 1.0), (1.0, 0.95, 0.96)]), "SELL", 1.0, 1.05, 0.96, T0, end)[0], "TP")
        self.assertEqual(track.simulate(cs([(1.06, 0.99, 1.0)]), "SELL", 1.0, 1.05, 0.96, T0, end)[0], "SL")
        self.assertEqual(track.simulate(cs([(1.06, 0.95, 1.0)]), "SELL", 1.0, 1.05, 0.96, T0, end)[0], "SL")  # beide: SL
        self.assertEqual(track.simulate(cs([(1.01, 0.99, 0.98)] * 4), "SELL", 1.0, 1.05, 0.96, T0, end), ("tijd", 0.98))

    def test_update_writes_tracker(self):
        import tempfile
        st = Store(tempfile.mkdtemp())
        rep = {"id": "x_ready", "kind": "ready", "created": iso(T0), "event_time": iso(T0 + timedelta(minutes=5)),
               "cluster": "c", "title": "t",
               "lean": [{"symbol": "XAUUSD", "side": "SELL", "entry": 3600.0, "sl": 3620.0, "tp": 3570.0,
                         "loss": 18.0, "too_small": False, "strength": "duidelijk"}]}
        st.write("reports/x_ready.json", rep)
        st.write("index.json", {"reports": [{"id": "x_ready", "kind": "ready", "created": rep["created"]}]})
        mk = FakeMk(cs([(3601, 3590, 3592), (3595, 3565, 3570)]))
        n = track.update(st, mk, CFG, T0 + timedelta(hours=1))
        self.assertEqual(n, 1)
        tr = st.read("tracker.json")
        it = tr["items"]["x_ready:XAUUSD"]
        self.assertEqual(it["result"], "TP")
        self.assertAlmostEqual(it["r"], (30 - CFG["instruments"]["XAUUSD"]["spread"]) / 20, places=2)
        self.assertEqual(tr["summary"]["all"]["n"], 1)
