import json
import unittest
from pathlib import Path

from analyst import actuals, analysis, calendar
from analyst.util import iso
from tests.helpers import FakeMarket, dt

ROOT = Path(__file__).resolve().parent.parent
CFG = json.loads((ROOT / "config.json").read_text())
T = dt("2026-12-04T13:30:00")


def nfp_cluster(forecast="92K", ur="4.1%", impact=None):
    raw = [{"title": "Non-Farm Employment Change", "country": "USD", "date": "2026-12-04T08:30:00-05:00",
            "impact": "High", "forecast": forecast, "previous": "165K"},
           {"title": "Unemployment Rate", "country": "USD", "date": "2026-12-04T08:30:00-05:00",
            "impact": "High", "forecast": ur, "previous": "4.1%"}]
    rel, _ = calendar.select(calendar.normalize(raw), CFG)
    c = calendar.clusters(rel)[0]
    if impact:   # beslislogica los van de regels voor rood/oranje testen
        c["impact"] = impact
    return c


def post(cluster, values, path, stage="post", minutes=5):
    acts = {e["id"]: {"value": values[e["title"]], "period": "2026-11", "source": "test"}
            for e in cluster["events"] if e["title"] in values}
    mk = FakeMarket(T, path)
    from datetime import timedelta
    now = T + timedelta(minutes=minutes)
    ctx = analysis.build_context(mk, now, CFG)
    rx = analysis.reaction(mk, T, now)
    m = {"id": f"{cluster['id']}:{stage}", "kind": stage}
    return analysis.post_report(m, now, ctx, cluster, acts, [], rx, stage, CFG)


class TestDecisions(unittest.TestCase):
    """ATR(M15) van de nep-markt is ±2 dollar; de paden zijn in dollars per minuut."""

    def test_red_post_points_to_plan_entry_not_new_trade(self):
        r = post(nfp_cluster(), {"Non-Farm Employment Change": 250, "Unemployment Rate": 4.0},
                 [-1.0, -1.0, -0.5, 0.2, -0.3])
        self.assertEqual(r["conclusion"]["action"], "NO TRADE")
        self.assertEqual(r["plan"]["bias"], "bearish")
        self.assertIn("SELL", r["plan"]["headline"])
        self.assertIn("14:45", r["plan"]["headline"])   # 15 minuten na 14:30
        self.assertIsNone(r["signal"])

    def test_orange_is_always_no_trade(self):
        r = post(nfp_cluster(impact="Medium"), {"Non-Farm Employment Change": 250, "Unemployment Rate": 4.0},
                 [-1.0, -1.0, -0.5, 0.2, -0.3])
        self.assertEqual(r["conclusion"]["action"], "NO TRADE")
        self.assertIn("terugtest", r["reasons"][0])

    def test_strong_nfp_and_falling_gold_gives_sell(self):
        r = post(nfp_cluster(impact="Low"), {"Non-Farm Employment Change": 250, "Unemployment Rate": 4.0},
                 [-1.0, -1.0, -0.5, 0.2, -0.3])
        self.assertEqual(r["conclusion"]["action"], "SELL")
        self.assertEqual(r["conclusion"]["direction"], "bearish")
        self.assertIsNotNone(r["signal"])
        step = r["plan"]["steps"][0]
        self.assertEqual((r["plan"]["bias"], step["side"]), ("bearish", "SELL"))
        self.assertGreater(step["stop"], 3000.0)  # net boven de prijs vlak vóór het nieuws
        self.assertLess(step["target"], step["entry"])
        self.assertTrue(r["summary"] and r["conclusion"]["label"] == "Verkopen overwegen")

    def test_reaction_against_the_number_is_no_trade(self):
        r = post(nfp_cluster(), {"Non-Farm Employment Change": 250, "Unemployment Rate": 4.0},
                 [1.0, 1.0, 0.5, 0.3, 0.2])
        self.assertEqual(r["conclusion"]["action"], "NO TRADE")

    def test_in_line_is_no_trade(self):
        r = post(nfp_cluster(), {"Non-Farm Employment Change": 100, "Unemployment Rate": 4.1},
                 [-1.0, -1.0, -0.5, 0.0, 0.0])
        self.assertEqual(r["conclusion"]["action"], "NO TRADE")

    def test_overextended_is_no_trade(self):
        r = post(nfp_cluster(), {"Non-Farm Employment Change": 250, "Unemployment Rate": 4.0},
                 [-5.0, -4.0, -3.0, -2.0, -1.0])
        self.assertEqual(r["conclusion"]["action"], "NO TRADE")
        self.assertTrue(any("ver bewogen" in x for x in r["reasons"]))

    def test_retraced_spike_is_no_trade(self):
        r = post(nfp_cluster(), {"Non-Farm Employment Change": 250, "Unemployment Rate": 4.0},
                 [-2.0, -1.0, 1.0, 1.0, 0.5])
        self.assertEqual(r["conclusion"]["action"], "NO TRADE")

    def test_weak_nfp_rising_gold_gives_buy(self):
        r = post(nfp_cluster(impact="Low"), {"Non-Farm Employment Change": -20, "Unemployment Rate": 4.3},
                 [1.0, 0.8, 0.6, -0.2, 0.3])
        self.assertEqual(r["conclusion"]["action"], "BUY")

    def test_missing_actual_post_waits(self):
        r = post(nfp_cluster(), {}, [-1.0, -1.0, -0.5, 0.0, 0.0])
        self.assertEqual(r["conclusion"]["action"], "NO TRADE")

    def test_confirm_without_number_strong_move(self):
        r = post(nfp_cluster(impact="Low"), {}, [-0.4] * 30, stage="confirm", minutes=30)
        self.assertEqual(r["conclusion"]["action"], "NO TRADE")  # > 3,5× ATR = doorgeschoten
        r = post(nfp_cluster(impact="Low"), {}, [-0.15] * 25, stage="confirm", minutes=30)
        self.assertEqual(r["conclusion"]["action"], "SELL")
        self.assertEqual(r["conclusion"]["probability"], "laag")

    def test_warning_is_always_no_trade(self):
        c = nfp_cluster()
        from datetime import timedelta
        now = T - timedelta(minutes=30)
        mk = FakeMarket(T, [])
        ctx = analysis.build_context(mk, now, CFG)
        r = analysis.warning_report({"id": f"{c['id']}:warning"}, now, ctx, c, {}, CFG)
        self.assertEqual(r["conclusion"]["action"], "NO TRADE")
        titles = [x["title"] for x in r["sections"][1]["cards"]]
        self.assertTrue(any("Hoger" in t for t in titles) and any("Lager" in t for t in titles))
        title, msg = analysis.notification(r, CFG)
        self.assertIn("over 30 min", title)
        self.assertEqual({x["side"] for x in r["plan"]["steps"]}, {"BUY", "SELL"})
        self.assertIn("14:30", r["plan"]["headline"])


class TestForeign(unittest.TestCase):
    def test_foreign_number_flips_gold_direction(self):
        raw = [{"title": "Unemployment Rate", "country": "EUR", "date": "2026-12-04T05:00:00-05:00",
                "impact": "High", "forecast": "6.0%", "previous": "6.0%"}]
        cfg = json.loads(json.dumps(CFG))
        cfg["calendar"]["currencies"] = ["EUR"]
        rel, _ = calendar.select(calendar.normalize(raw), cfg)
        c = calendar.clusters(rel)[0]
        e = c["events"][0]
        s, _, _ = analysis.surprise(c, {e["id"]: {"value": 6.3}})
        # hogere werkloosheid in de eurozone -> zwakkere euro -> sterkere dollar -> slecht voor goud
        self.assertLess(s, 0)


class TestActuals(unittest.TestCase):
    def test_compute(self):
        obs = {(2026, 10): 100.0, (2026, 11): 100.3, (2025, 11): 97.0}
        self.assertEqual(actuals.compute(obs, "pct_mm", (2026, 11)), 0.3)
        self.assertEqual(actuals.compute(obs, "pct_yy", (2026, 11)), 3.4)
        self.assertEqual(actuals.compute({(2026, 10): 159000, (2026, 11): 159092}, "diff", (2026, 11)), 92)
        self.assertIsNone(actuals.compute(obs, "pct_mm", (2026, 12)))

    def test_only_new_month_counts(self):
        c = nfp_cluster()

        def fake_fetch(series, year):  # BLS heeft nog alleen oktober
            return {"CES0000000001": {(2026, 9): 159000, (2026, 10): 159165},
                    "LNS14000000": {(2026, 10): 4.1}}
        got, errs = actuals.actuals_for(c["events"], T, fetch=fake_fetch)
        self.assertEqual(got, {})
        self.assertEqual(len(errs), 2)

        def fake_fetch2(series, year):
            return {"CES0000000001": {(2026, 10): 159165, (2026, 11): 159257},
                    "LNS14000000": {(2026, 11): 4.2}}
        got, _ = actuals.actuals_for(c["events"], T, fetch=fake_fetch2)
        self.assertEqual(sorted(v["value"] for v in got.values()), [4.2, 92.0])


class TestNoTrading(unittest.TestCase):
    def test_no_broker_or_order_code(self):
        src = " ".join(p.read_text() for p in (ROOT / "analyst").glob("*.py")).lower()
        for forbidden in ("metatrader", "order_send", "place_order", "oanda", "vantage"):
            self.assertNotIn(forbidden, src)


if __name__ == "__main__":
    unittest.main()


class TestTreasury(unittest.TestCase):
    def test_parse_treasury_csv(self):
        from unittest import mock
        from analyst import market as mk
        nominal = ('Date,"1 Mo","2 Yr","10 Yr","30 Yr"\n'
                   + "".join(f"11/{d:02d}/2026,4.0,{3.5 + d / 100:.2f},{4.2 + d / 100:.2f},4.8\n"
                             for d in range(27, 16, -1)))
        real = 'Date,"5 YR","10 YR"\n' + "".join(f"11/{d:02d}/2026,1.5,{1.9 + d / 100:.2f}\n"
                                                for d in range(27, 16, -1))

        def fake_http(url, **kw):
            return (real if "real_yield" in url else nominal).encode()
        with mock.patch.object(mk, "http", fake_http):
            r = mk.Market().rates()
        self.assertEqual(r["DGS10"][-1], ("2026-11-27", 4.47))
        self.assertEqual(r["DGS2"][0][0], "2026-11-17")
        self.assertEqual(r["DFII10"][-1], ("2026-11-27", 2.17))

    def test_treasury_down_falls_back_to_fred(self):
        from unittest import mock
        from analyst import market as mk
        from analyst.util import FetchError

        def fake_http(url, **kw):
            if "treasury" in url:
                raise FetchError("down")
            return b"observation_date,X\n2026-11-26,4.1\n2026-11-27,4.2\n"
        with mock.patch.object(mk, "http", fake_http):
            r = mk.Market().rates()
        self.assertEqual(r["DGS10"][-1], ("2026-11-27", 4.2))
