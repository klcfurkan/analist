import json
import unittest
from pathlib import Path

from analyst import calendar, events
from analyst.util import iso
from tests.helpers import dt

ROOT = Path(__file__).resolve().parent.parent
CFG = json.loads((ROOT / "config.json").read_text())
FIX = json.loads((ROOT / "tests/fixtures/ff_week.json").read_text())


def cal_from(raw, cfg=CFG):
    rel, ctx = calendar.select(calendar.normalize(raw), cfg)
    return {"relevant": rel, "context": ctx}


class TestEvents(unittest.TestCase):
    def test_classify(self):
        self.assertEqual(events.classify("Core CPI m/m")["key"], "core_cpi_mm")
        self.assertEqual(events.classify("CPI m/m")["key"], "cpi_mm")
        self.assertEqual(events.classify("Non-Farm Employment Change")["key"], "nfp")
        self.assertEqual(events.classify("ADP Non-Farm Employment Change")["key"], "adp")
        self.assertEqual(events.classify("Fed Chair Warsh Speaks")["key"], "fed_chair")
        self.assertEqual(events.classify("FOMC Member Waller Speaks")["key"], "fed_speaker")
        self.assertEqual(events.classify("Unemployment Rate")["polarity"], -1)
        self.assertEqual(events.classify("Something New")["key"], "other")

    def test_parse_value(self):
        self.assertEqual(events.parse_value("0.3%"), (0.3, "%"))
        self.assertEqual(events.parse_value("92K"), (92.0, "K"))
        self.assertEqual(events.parse_value("-0.1%"), (-0.1, "%"))
        self.assertEqual(events.parse_value("7.49M"), (7.49, "M"))
        self.assertEqual(events.parse_value("55.2"), (55.2, ""))
        self.assertEqual(events.parse_value(""), (None, ""))


class TestCalendar(unittest.TestCase):
    def test_select_real_week(self):
        cal = cal_from(FIX)
        titles = [e["title"] for e in cal["relevant"]]
        self.assertIn("Non-Farm Employment Change", titles)
        self.assertTrue(all((e["country"] == "USD" and e["impact"] in ("High", "Medium"))
                            or (e["country"] in CFG["calendar"]["fx_currencies"] and e["impact"] == "High")
                            for e in cal["relevant"]))
        self.assertTrue(any(e["title"] == "OPEC Meetings" for e in cal["context"]))

    def test_nfp_schedule(self):
        cal = cal_from(FIX)
        sched, cls = calendar.build_schedule(cal, CFG, dt("2026-11-29T12:00:00"))
        nfp = [m for m in sched if m["cluster"] == "20261204T1330Z" and m["kind"] != "lean"]
        self.assertEqual({m["kind"]: m["at"] for m in nfp}, {
            "warning": "2026-12-04T13:00:00Z", "ready": "2026-12-04T13:25:00Z", "post": "2026-12-04T13:35:00Z",
            "confirm": "2026-12-04T14:00:00Z", "eval": "2026-12-04T14:30:00Z"})
        c = next(c for c in cls if c["id"] == "20261204T1330Z")
        self.assertEqual(c["primary"]["title"], "Non-Farm Employment Change")
        self.assertEqual(c["impact"], "High")

    def test_medium_has_no_confirm(self):
        cal = cal_from(FIX)
        sched, _ = calendar.build_schedule(cal, CFG, dt("2026-11-29T12:00:00"))
        kinds = {m["kind"] for m in sched if m["cluster"] == "20261201T1500Z"}
        self.assertEqual(kinds, {"warning", "ready", "post", "eval"})

    def test_warning_minutes_setting(self):
        cfg = json.loads(json.dumps(CFG))
        cfg["warning_minutes"]["High"] = 60
        sched, _ = calendar.build_schedule(cal_from(FIX, cfg), cfg, dt("2026-11-29T12:00:00"))
        w = next(m for m in sched if m["id"] == "20261204T1330Z:warning")
        self.assertEqual(w["at"], "2026-12-04T12:30:00Z")

    def test_daily_0800_amsterdam_weekdays(self):
        sched, _ = calendar.build_schedule({"relevant": []}, CFG, dt("2026-11-29T12:00:00"))
        daily = [m for m in sched if m["kind"] == "daily"]
        self.assertEqual(daily[0]["at"], "2026-11-30T07:00:00Z")  # maandag 08:00 CET
        self.assertNotIn("daily:2026-12-05", [m["id"] for m in daily])  # zaterdag

    def test_same_time_other_country_gets_own_cluster(self):
        sched, cls = calendar.build_schedule(cal_from(FIX), CFG, dt("2026-11-29T12:00:00"))
        ids = {c["id"]: c for c in cls}
        self.assertIn("20261204T1330Z", ids)            # NFP
        self.assertIn("20261204T1330Z-CAD", ids)        # Canadese banen, eigen plan
        self.assertEqual(ids["20261204T1330Z-CAD"]["currency"], "CAD")
        self.assertTrue(ids["20261204T1330Z-CAD"]["title"].startswith("🇨🇦 CAD"))

    def test_fomc_and_speech(self):
        raw = [
            {"title": "Federal Funds Rate", "country": "USD", "date": "2026-12-16T14:00:00-05:00",
             "impact": "High", "forecast": "3.50%", "previous": "3.75%"},
            {"title": "FOMC Statement", "country": "USD", "date": "2026-12-16T14:00:00-05:00",
             "impact": "High", "forecast": "", "previous": ""},
            {"title": "FOMC Press Conference", "country": "USD", "date": "2026-12-16T14:30:00-05:00",
             "impact": "High", "forecast": "", "previous": ""},
            {"title": "Fed Chair Warsh Speaks", "country": "USD", "date": "2026-12-17T12:00:00-05:00",
             "impact": "High", "forecast": "", "previous": ""},
        ]
        sched, _ = calendar.build_schedule(cal_from(raw), CFG, dt("2026-12-15T12:00:00"))
        ids = {m["id"]: m["at"] for m in sched}
        self.assertEqual(ids["20261216T1900Z:confirm"], "2026-12-16T19:45:00Z")
        self.assertFalse(any(k.startswith("20261216T1930Z") for k in ids))  # persconferentie
        self.assertIn("20261217T1700Z:confirm", ids)
        self.assertNotIn("20261217T1700Z:post", ids)  # speech: geen T+5

    def test_due_and_grace(self):
        sched, _ = calendar.build_schedule(cal_from(FIX), CFG, dt("2026-12-04T13:00:30"))
        due = calendar.due(sched, {}, dt("2026-12-04T13:00:30"))
        self.assertIn("20261204T1330Z:warning", [m["id"] for m in due])
        rest = calendar.due(sched, {"20261204T1330Z:warning": {}}, dt("2026-12-04T13:00:30"))
        self.assertEqual([m["id"] for m in rest], ["20261204T1330Z-CAD:warning"])   # Canada op hetzelfde moment
        # te laat: na de marge niet meer uitvoeren
        late = calendar.due(sched, {}, dt("2026-12-04T13:40:00"))
        self.assertNotIn("20261204T1330Z:warning", [m["id"] for m in late])


if __name__ == "__main__":
    unittest.main()
