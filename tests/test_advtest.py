import json
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from analyst import advtest
from analyst.util import UTC

CFG = json.loads((Path(__file__).resolve().parent.parent / "config.json").read_text())
T = datetime(2026, 11, 20, 13, 30, tzinfo=UTC)


def series(step_min, n, end, start_price, drift):
    out, p = [], start_price
    for i in range(n):
        t = end - timedelta(minutes=step_min * (n - i))
        out.append({"t": int(t.timestamp() * 1000), "o": p, "h": p + 0.5, "l": p - 0.5, "c": p + drift})
        p += drift
    return out


class TestAdvtest(unittest.TestCase):
    def test_uses_only_closed_candles_and_follows_trend(self):
        h1 = series(60, 400, T, 3000, 1.0)    # stijgend
        d1 = series(1440, 300, T, 2500, 2.0)
        a_ms = (T - timedelta(hours=3)).timestamp() * 1000
        adv = advtest.advice_at(CFG, "XAUUSD", a_ms, h1, d1, h1[-4]["c"])
        self.assertEqual(adv["side"], "BUY")
        self.assertGreaterEqual(adv["entry"] - adv["sl"], CFG["tactics"]["red_stop_min_usd"])
        # geen toekomstige candles gebruikt: dezelfde uitkomst als de reeks na a wordt afgekapt
        cut = [c for c in h1 if c["t"] + 3600_000 <= a_ms]
        self.assertEqual(advtest.advice_at(CFG, "XAUUSD", a_ms, cut, d1, h1[-4]["c"])["sl"], adv["sl"])

    def test_outcome_and_opposite(self):
        a = T - timedelta(minutes=5)
        path = [{"t": int((a + timedelta(minutes=5 * i)).timestamp() * 1000), "o": 100, "h": 101, "l": 99, "c": 100}
                for i in range(5)]
        path[2].update(h=120)  # TP voor BUY (tp 115) geraakt
        r = advtest.outcome(CFG, "XAUUSD", "BUY", 100, 90, 115, path, a, T + timedelta(minutes=15))
        self.assertEqual(r["result"], "TP")
