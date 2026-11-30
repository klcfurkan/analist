import unittest

from analyst import risk


ACC = {"balance": 100, "risk_pct": 15, "leverage": 500, "contract_oz": 100, "currency": "EUR",
       "spread_normal_usd": 0.30, "spread_news_usd": 1.50}


class TestRisk(unittest.TestCase):
    def test_lots_fit_risk_budget(self):
        acc = risk.account({"account": ACC})
        # stop $8 + spread $0,30 = $8,30 per ounce; €15 bij EUR/USD 1,10 = $16,50 -> 0,0198 lot -> 0,01
        sz = risk.size(acc, 3000, 2992, 3012, 3000, 1.10)
        self.assertEqual(sz["lots"], 0.01)
        self.assertLessEqual(sz["loss"], acc["balance"] * 0.15)
        self.assertAlmostEqual(sz["loss"], 8.30 / 1.10, places=2)
        self.assertAlmostEqual(sz["margin"], 0.01 * 100 * 3000 / 500 / 1.10, places=2)

    def test_never_rounds_up_and_flags_too_small(self):
        acc = risk.account({"account": dict(ACC, risk_pct=1)})   # €1 risico
        sz = risk.size(acc, 3000, 2990, 3020, 3000, 1.10, news=True)
        self.assertEqual(sz["lots"], 0.01)
        self.assertTrue(sz["too_small"])
        self.assertIn("kleinste positie", risk.describe(sz, acc))

    def test_point_one_lot_reference(self):
        acc = risk.account({"account": ACC})
        sz = risk.size(acc, 3000, 2990, 3020, 3000, 1.10, news=True)
        # 0,1 lot bij $10 stop + $1,50 spread = $115 = ±€104,5: meer dan het hele account
        self.assertGreater(sz["loss_01"], acc["balance"])

    def test_streak_warning(self):
        acc = risk.account({"account": ACC})
        self.assertAlmostEqual(risk.streak(acc, 4), 100 * 0.85 ** 4)
        self.assertTrue(risk.warnings(acc))
        self.assertFalse(risk.warnings(risk.account({"account": dict(ACC, risk_pct=1)})))


class TestFixedRisk(unittest.TestCase):
    def test_fixed_amount_budget_and_warning(self):
        acc = risk.account({"account": dict(ACC, balance=25.63, risk_eur=15)})
        self.assertEqual(risk.budget(acc), 15.0)
        sz = risk.size(acc, 3000, 2992, 3012, 3000, 1.10)
        self.assertLessEqual(sz["loss"], 15.0)
        w = risk.warnings(acc)[0]
        self.assertIn("59%", w)
        self.assertIn("Na 1 verlies", w)


class TestNewsEntryMeasurement(unittest.TestCase):
    def test_measures_hold_times_in_direction_of_number(self):
        from unittest import mock
        import json
        from pathlib import Path
        from analyst import __main__ as cli
        from tests.helpers import FakeMarket
        from tests.test_analysis import T, nfp_cluster
        cfg = json.loads((Path(__file__).resolve().parent.parent / "config.json").read_text())
        c = nfp_cluster()
        acts = {e["id"]: {"value": v, "period": "2026-11", "source": "test"}
                for e, v in zip(c["events"], (250, 4.0))}
        mk = FakeMarket(T, [-1.0] * 30)   # synthetisch: goud zakt $1 per minuut
        with mock.patch.object(cli, "actuals_for", lambda evs, t: (acts, [])), \
                mock.patch.object(cli, "load_cfg", lambda: cfg):
            res = cli.news_entry_test(c, mk, cfg)
        self.assertEqual(res["side"], "SELL")
        # na 5 minuten: $5 gezakt min $1,50 spread = $3,50 winst per ounce
        self.assertAlmostEqual(res["by_min"]["5"]["usd"], 5.0 - cfg["account"]["spread_news_usd"], places=2)
        self.assertGreater(res["by_min"]["30"]["usd"], res["by_min"]["5"]["usd"])
