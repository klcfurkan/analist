import json
import unittest
from pathlib import Path

from analyst import analysis, actuals, calendar

CFG = json.loads((Path(__file__).resolve().parent.parent / "config.json").read_text())


def cluster(title, cur, fc, pv="0.0%"):
    raw = [{"title": title, "country": cur, "date": "2026-12-02T02:30:00-05:00", "impact": "High",
            "forecast": fc, "previous": pv}]
    rel, _ = calendar.select(calendar.normalize(raw), CFG)
    return calendar.clusters(rel)[0]


class TestConditions(unittest.TestCase):
    def test_small_threshold_uses_one_step(self):
        info, numeric, bull, bear, between = analysis._conditions(cluster("CPI m/m", "CHF", "-0.2%"), 0.25)
        self.assertIn("≥ -0,1%", bear)
        self.assertIn("≤ -0,3%", bull)
        self.assertEqual(between, "precies -0,2%")

    def test_rounds_outward(self):
        info, numeric, bull, bear, between = analysis._conditions(cluster("ISM Manufacturing PMI", "USD", "55.2", "55.5"), 0.25)
        self.assertIn("≥ 55,5", bear)    # 55,45 naar boven afgerond
        self.assertIn("≤ 54,9", bull)    # 54,95 naar beneden afgerond
        self.assertEqual(between, "tussen 55,0 en 55,4")

    def test_nfp_thousands(self):
        info, numeric, bull, bear, between = analysis._conditions(
            cluster("Non-Farm Employment Change", "USD", "94K", "165K"), 0.25)
        self.assertIn("≥ 107K", bear)
        self.assertIn("≤ 81K", bull)

    def test_bls_only_for_us(self):
        c = cluster("CPI m/m", "CHF", "-0.2%")
        got, errs = actuals.actuals_for(c["events"], None, fetch=lambda *a: self.fail("BLS gevraagd"))
        self.assertEqual((got, errs), ({}, []))


class TestCalendarBoundsMatchPlan(unittest.TestCase):
    """Het spiekbriefje (calendar.json 'bounds') moet dezelfde grenzen tonen als het plan."""

    def test_same_bounds(self):
        for title, cur, fc in [("Non-Farm Employment Change", "USD", "94K"), ("CPI m/m", "CHF", "-0.2%"),
                               ("Unemployment Rate", "USD", "4.1%"), ("GDP q/q", "AUD", "0.5%")]:
            c = cluster(title, cur, fc)
            b = c["events"][0]["bounds"]
            info, numeric, bull, bear, between = analysis._conditions(c, analysis.RED_MIN_SURPRISE)
            self.assertTrue(numeric, title)
            self.assertIn(b["hi"], bull + bear, title)
            self.assertIn(b["lo"], bull + bear, title)
            self.assertEqual(b["between"], between, title)
