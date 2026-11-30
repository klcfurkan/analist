import json
import unittest
from datetime import timedelta
from pathlib import Path

from analyst import backtest, calendar
from tests.helpers import dt

CFG = json.loads((Path(__file__).resolve().parent.parent / "config.json").read_text())


def ff(title, date, forecast, previous, impact="High"):
    return {"title": title, "country": "USD", "date": date, "impact": impact,
            "forecast": forecast, "previous": previous}


def candles(t, pre, path, base=3000.0):
    """Synthetische 1-minuutcandles: `pre` vlakke minuten vóór t, daarna het pad."""
    out, p = [], base
    start = t - timedelta(minutes=pre)
    for i in range(pre):
        ts = start + timedelta(minutes=i)
        o = base + (0.5 if i % 2 else -0.5)
        out.append({"t": int(ts.timestamp() * 1000), "o": o, "h": o + 1.0, "l": o - 1.0, "c": base})
    for i, d in enumerate(path):
        ts = t + timedelta(minutes=i)
        out.append({"t": int(ts.timestamp() * 1000), "o": p, "h": max(p, p + d) + 0.1,
                    "l": min(p, p + d) - 0.1, "c": p + d})
        p += d
    return out


class TestBacktest(unittest.TestCase):
    def test_actual_comes_from_next_previous(self):
        weeks = [[ff("Non-Farm Employment Change", "2026-10-02T08:30:00-04:00", "100K", "80K")],
                 [ff("Non-Farm Employment Change", "2026-11-06T08:30:00-05:00", "120K", "180K")]]
        rel = backtest.build_events(weeks, CFG)
        first = [e for e in rel if e["time"].startswith("2026-10-02")][0]
        self.assertEqual(first["actual_v"], 180.0)
        self.assertIsNone([e for e in rel if e["time"].startswith("2026-11-06")][0]["actual_v"])

    def test_pick_weekly_takes_last_snapshot_per_week(self):
        got = backtest.pick_weekly([("20261019120000", "application/json"), ("20261022120000", "text/html"),
                                    ("20261027120000", "application/json")])
        self.assertEqual([w[0][0] for w in got], ["20261022120000", "20261027120000"])
        self.assertEqual(len(got[0]), 2)

    def test_decode_gzip(self):
        import gzip
        self.assertEqual(backtest._decode(gzip.compress(b'[{"a": 1}]')), '[{"a": 1}]')

    def test_strong_number_and_falling_gold(self):
        weeks = [[ff("Non-Farm Employment Change", "2026-10-02T08:30:00-04:00", "100K", "80K")],
                 [ff("Non-Farm Employment Change", "2026-11-06T08:30:00-05:00", "120K", "250K")]]
        rel = backtest.build_events(weeks, CFG)
        c = [x for x in calendar.clusters(rel) if x["time"].startswith("2026-10-02")][0]
        t = dt("2026-10-02T12:30:00")
        m1 = candles(t, 240, [-1.5] + [-0.8] * 69)   # synthetisch: goud zakt gestaag
        row = backtest.evaluate_cluster(c, m1, 1.5)
        self.assertEqual(row["call"], "omlaag")
        self.assertTrue(row["hits"]["5"] and row["hits"]["60"])
        self.assertGreater(row["A"]["usd"], 0)
        self.assertEqual(row["A"]["exit"], "doel")
        self.assertIsNotNone(row["B"]["usd"])
        self.assertEqual(row["C"]["side"], "SELL")   # eerste minuut omlaag -> meegaan = SELL
        s = backtest.summarize([row])
        self.assertEqual(s["C"]["trades"], 1)
        self.assertIn("helften", s)

    def test_flip_for_usd_first_pairs(self):
        weeks = [[ff("Non-Farm Employment Change", "2026-10-02T08:30:00-04:00", "100K", "80K")],
                 [ff("Non-Farm Employment Change", "2026-11-06T08:30:00-05:00", "120K", "250K")]]
        rel = backtest.build_events(weeks, CFG)
        c = [x for x in calendar.clusters(rel) if x["time"].startswith("2026-10-02")][0]
        t = dt("2026-10-02T12:30:00")
        row = backtest.evaluate_cluster(c, candles(t, 240, [1.5] + [0.8] * 69), 1.5, flip=-1)
        self.assertEqual(row["call"], "omhoog")      # omgedraaid: koers omhoog verwacht
        self.assertTrue(row["hits"]["5"])

    def test_fx_prices_keep_precision(self):
        weeks = [[ff("Non-Farm Employment Change", "2026-10-02T08:30:00-04:00", "100K", "80K")],
                 [ff("Non-Farm Employment Change", "2026-11-06T08:30:00-05:00", "120K", "250K")]]
        rel = backtest.build_events(weeks, CFG)
        c = [x for x in calendar.clusters(rel) if x["time"].startswith("2026-10-02")][0]
        t = dt("2026-10-02T12:30:00")
        m1 = candles(t, 240, [-0.0004] + [-0.0002] * 69, base=1.0850)
        for x in m1:   # kleinere ranges zoals bij EUR/USD
            mid = (x["o"] + x["c"]) / 2
            x["h"], x["l"] = max(x["h"], mid + 0.0001) if x["h"] - mid < 0.5 else mid + 0.0001, \
                min(x["l"], mid - 0.0001) if mid - x["l"] < 0.5 else mid - 0.0001
        row = backtest.evaluate_cluster(c, m1, 0.0001)
        self.assertGreater(row["atr15"], 0)
        self.assertNotEqual(row["moves"]["15"], 0)

    def test_foreign_titles_are_recognised(self):
        from analyst import events
        self.assertEqual(events.classify("Claimant Count Change")["polarity"], -1)
        self.assertEqual(events.classify("Main Refinancing Rate")["key"], "cb_rate")
        self.assertEqual(events.classify("German Prelim CPI m/m")["key"], "f_cpi")
        self.assertEqual(events.classify("GDP m/m")["key"], "f_gdp")
        self.assertEqual(events.classify("Core CPI m/m")["key"], "core_cpi_mm")   # US blijft specifiek

    def test_in_line_number_is_no_trade(self):
        weeks = [[ff("Non-Farm Employment Change", "2026-10-02T08:30:00-04:00", "100K", "80K")],
                 [ff("Non-Farm Employment Change", "2026-11-06T08:30:00-05:00", "120K", "110K")]]
        rel = backtest.build_events(weeks, CFG)
        c = [x for x in calendar.clusters(rel) if x["time"].startswith("2026-10-02")][0]
        row = backtest.evaluate_cluster(c, candles(dt("2026-10-02T12:30:00"), 240, [1.0] * 70), 1.5)
        self.assertEqual(row["call"], "niet handelen")
        self.assertNotIn("A", row)

    def test_stop_wins_when_both_hit_in_same_minute(self):
        after = [{"t": 0, "o": 100, "h": 120, "l": 80, "c": 100}]
        pnl, why = backtest.simulate(after, 1, 100, 10, 1.0)
        self.assertEqual(why, "stop")
        self.assertAlmostEqual(pnl, -11.0)
