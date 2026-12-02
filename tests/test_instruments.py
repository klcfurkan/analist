import json
import unittest
from pathlib import Path

from analyst import analysis, calendar, instruments as ins
from tests.helpers import dt

ROOT = Path(__file__).resolve().parent.parent
CFG = json.loads((ROOT / "config.json").read_text())


class TestSizing(unittest.TestCase):
    def test_eurusd_pip_value(self):
        # 15 pips stop + 4 pips spread = 19 pips; 0,01 lot = $0,10 per pip -> $1,90 per 0,01 lot
        sz = ins.size(CFG, "EURUSD", 1.1000, 1.0985, 1.1000, 1.10, spread=0.0004)
        self.assertAlmostEqual(sz["loss"] / sz["lots"] * 0.01, 1.90 / 1.10, places=3)
        self.assertLessEqual(sz["loss"], CFG["account"]["risk_eur"] + 1e-9)

    def test_usdjpy_converts_yen(self):
        # 20 pips (0,20 yen) stop, geen spread: 0,01 lot = 1000 * 0,20 = 200 yen = $1,25 bij 160
        sz = ins.size(CFG, "USDJPY", 160.0, 159.8, 160.0, 1.0, spread=0.0)
        self.assertAlmostEqual(sz["loss"] / sz["lots"] * 0.01, 1.25, places=3)

    def test_btc_fine_sizing(self):
        cfg = json.loads(json.dumps(CFG)); cfg["account"].update(risk_eur=15, risk_max_eur=20)
        sz = ins.size(cfg, "BTCUSD", 60000, 59400, 60000, 1.10, spread=34)
        self.assertGreaterEqual(sz["lots"], 0.02)      # €15 risico past bij ±$634 stop
        self.assertLessEqual(sz["loss"], 15.0 + 1e-9)


class TestFxPlan(unittest.TestCase):
    def _cluster(self, cur, title, fc, pv):
        raw = [{"title": title, "country": cur, "date": "2026-12-04T08:30:00-05:00", "impact": "High",
                "forecast": fc, "previous": pv}]
        rel, _ = calendar.select(calendar.normalize(raw), CFG)
        return calendar.clusters(rel)[0]

    def test_usdcad_direction_flips(self):
        c = self._cluster("CAD", "Employment Change", "10.0K", "5.0K")
        ctx = {"price": 1.40, "atr_m15": 0.0005, "eurusd": 1.1}
        p = analysis.fx_plan(c, ctx, CFG)
        by_cond = {s["side"]: s["cond"] for s in p["steps"]}
        # meer banen dan verwacht -> sterkere CAD -> USD/CAD omlaag -> SELL
        self.assertIn("≥", by_cond["SELL"])
        self.assertIn("spread", by_cond["SELL"])
        self.assertTrue(all(s["instrument"] == "USDCAD" for s in p["steps"]))

    def test_eurusd_direction(self):
        c = self._cluster("EUR", "CPI Flash Estimate y/y", "2.0%", "2.1%")
        p = analysis.fx_plan(c, {"price": 1.10, "atr_m15": 0.0005, "eurusd": 1.1}, CFG)
        by_cond = {s["side"]: s["cond"] for s in p["steps"]}
        self.assertIn("≥", by_cond["BUY"])    # hogere inflatie -> sterkere euro -> EUR/USD omhoog


class TestLean(unittest.TestCase):
    def test_forced_choice(self):
        self.assertEqual(ins.lean(None, "XAUUSD", "omlaag", "omlaag")["side"], "SELL")
        self.assertEqual(ins.lean(None, "XAUUSD", "omlaag", "omlaag")["strength"], "duidelijk")
        self.assertEqual(ins.lean(None, "USDCHF", "zijwaarts, licht omhoog", "omlaag")["side"], "SELL")
        self.assertEqual(ins.lean(None, "USDCHF", "zijwaarts, licht omhoog", "omlaag")["strength"], "zwak")
        self.assertIsNone(ins.lean(None, "BTCUSD", "omhoog", "omlaag")["side"])


class TestHourly(unittest.TestCase):
    def test_schedule_and_report(self):
        from datetime import timedelta
        from analyst.util import UTC
        from datetime import datetime
        from tests.helpers import FakeMarket
        now = datetime(2026, 12, 2, 2, 30, tzinfo=UTC)
        cfg = json.loads(json.dumps(CFG))
        cfg["hourly"] = [{"symbol": "USDCHF", "date": "2026-12-02", "from": "04:00", "until": "08:00"}]
        sched, _ = calendar.build_schedule({"relevant": []}, cfg, now)
        hs = [m for m in sched if m["kind"] == "hourly"]
        self.assertEqual([m["at"][11:16] for m in hs], ["03:00", "04:00", "05:00", "06:00", "07:00"])  # 04-08 NL
        mk = FakeMarket(now, [])
        h = ins.hourly(mk, "XAUUSD")
        self.assertIn(h["side"], ("BUY", "SELL"))
        r = analysis.hourly_report(hs[0] | {"symbol": "XAUUSD"}, now, h, CFG)
        self.assertEqual(r["conclusion"]["action"], h["side"])
        title, msg = analysis.notification(r, CFG)
        self.assertIn(h["side"], title)


class TestLeanMoments(unittest.TestCase):
    def test_lean_schedule_and_report(self):
        from datetime import datetime, timedelta
        from analyst.util import UTC, parse_iso
        from tests.helpers import FakeMarket
        raw = [{"title": "Non-Farm Employment Change", "country": "USD", "date": "2026-12-04T08:30:00-05:00",
                "impact": "High", "forecast": "94K", "previous": "165K"}]
        rel, _ = calendar.select(calendar.normalize(raw), CFG)
        now = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
        off, _ = calendar.build_schedule({"relevant": rel}, CFG, now)
        self.assertFalse([m for m in off if m["kind"] == "lean"])     # uit na de adviestest
        cfg = json.loads(json.dumps(CFG)); cfg["tactics"]["lean_advice"] = True
        sched, cls = calendar.build_schedule({"relevant": rel}, cfg, now)
        lean = [m for m in sched if m["kind"] == "lean"]
        self.assertEqual(sorted(m["hours"] for m in lean), [1, 2, 3, 8, 24])
        t = parse_iso(cls[0]["time"])
        self.assertEqual(parse_iso(lean[0]["at"]), t - timedelta(hours=24))
        mk = FakeMarket(now, [])
        h = ins.hourly(mk, "XAUUSD", CFG, 1.10)
        d = 1 if h["side"] == "BUY" else -1
        self.assertGreater(d * (h["tp"] - h["entry"]), 0)
        self.assertGreater(d * (h["entry"] - h["sl"]), 0)
        self.assertAlmostEqual(abs(h["tp"] - h["entry"]), 1.5 * abs(h["entry"] - h["sl"]))
        self.assertGreaterEqual(abs(h["entry"] - h["sl"]), CFG["tactics"]["red_stop_min_usd"])
        r = analysis.lean_report(lean[0], now, cls[0], [h], CFG)
        self.assertIn("SL", "\n".join(r["summary"]))
        title, msg = analysis.notification(r, CFG)
        self.assertTrue(title.startswith("🧭 24u vooraf"))
        self.assertEqual(r["cluster"], cls[0]["id"])
