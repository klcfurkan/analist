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
