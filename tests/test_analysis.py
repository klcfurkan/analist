import json
import unittest
from pathlib import Path

from analyst import actuals, analysis, calendar
from analyst.util import iso
from tests.helpers import FakeMarket, dt

ROOT = Path(__file__).resolve().parent.parent
CFG = json.loads((ROOT / "config.json").read_text())
T = dt("2026-12-04T13:30:00")


def nfp_cluster(forecast="92K", ur="4.1%"):
    raw = [{"title": "Non-Farm Employment Change", "country": "USD", "date": "2026-12-04T08:30:00-05:00",
            "impact": "High", "forecast": forecast, "previous": "165K"},
           {"title": "Unemployment Rate", "country": "USD", "date": "2026-12-04T08:30:00-05:00",
            "impact": "High", "forecast": ur, "previous": "4.1%"}]
    rel, _ = calendar.select(calendar.normalize(raw), CFG)
    return calendar.clusters(rel)[0]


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

    def test_strong_nfp_and_falling_gold_gives_sell(self):
        r = post(nfp_cluster(), {"Non-Farm Employment Change": 250, "Unemployment Rate": 4.0},
                 [-1.0, -1.0, -0.5, 0.2, -0.3])
        self.assertEqual(r["conclusion"]["action"], "SELL")
        self.assertEqual(r["conclusion"]["direction"], "bearish")
        self.assertIsNotNone(r["signal"])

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
        self.assertTrue(any("groot" in x for x in r["reasons"]))

    def test_retraced_spike_is_no_trade(self):
        r = post(nfp_cluster(), {"Non-Farm Employment Change": 250, "Unemployment Rate": 4.0},
                 [-2.0, -1.0, 1.0, 1.0, 0.5])
        self.assertEqual(r["conclusion"]["action"], "NO TRADE")

    def test_weak_nfp_rising_gold_gives_buy(self):
        r = post(nfp_cluster(), {"Non-Farm Employment Change": -20, "Unemployment Rate": 4.3},
                 [1.0, 0.8, 0.6, -0.2, 0.3])
        self.assertEqual(r["conclusion"]["action"], "BUY")

    def test_missing_actual_post_waits(self):
        r = post(nfp_cluster(), {}, [-1.0, -1.0, -0.5, 0.0, 0.0])
        self.assertEqual(r["conclusion"]["action"], "NO TRADE")

    def test_confirm_without_number_strong_move(self):
        r = post(nfp_cluster(), {}, [-0.4] * 30, stage="confirm", minutes=30)
        self.assertEqual(r["conclusion"]["action"], "NO TRADE")  # > 3,5× ATR = doorgeschoten
        r = post(nfp_cluster(), {}, [-0.15] * 25, stage="confirm", minutes=30)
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
