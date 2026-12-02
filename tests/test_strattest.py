import unittest

from analyst import strattest


def m1(prices, t0=0):
    return [{"t": t0 + i * 60000, "o": p, "h": p + 0.1, "l": p - 0.1, "c": p} for i, p in enumerate(prices)]


class TestTrade(unittest.TestCase):
    def test_delay_entry_and_time_exit(self):
        pre = [100 + (i % 2) for i in range(240)]          # ATR15 ±2
        post = [100, 103, 104, 105, 106, 107] + [107] * 40
        cs = m1(pre + post)
        t = 240 * 60000
        r0 = strattest.trade(cs, t, 1, True, 0, 3, 5, None, 0, 0)
        r2 = strattest.trade(cs, t, 1, True, 2, 3, 5, None, 0, 0)
        self.assertGreater(r0, r2)                          # later instappen = minder winst
        self.assertIsNone(strattest.trade(cs, t, 1, False, 0, 3, 5, None, 0, 0))

    def test_stop(self):
        pre = [100 + (i % 2) for i in range(240)]
        cs = m1(pre + [100, 80] + [80] * 40)
        r = strattest.trade(cs, 240 * 60000, 1, True, 0, 3, 15, None, 0, 1)
        self.assertLess(r, -0.99)
