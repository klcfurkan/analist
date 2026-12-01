import json
import unittest
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from analyst.notify import quiet

CFG = json.loads((Path(__file__).resolve().parent.parent / "config.json").read_text())
AMS = ZoneInfo("Europe/Amsterdam")


def q(y, m, d, h, mi=0):
    return quiet(datetime(y, m, d, h, mi, tzinfo=AMS), CFG)


class TestQuietHours(unittest.TestCase):
    def test_weeknights(self):
        self.assertTrue(q(2026, 12, 2, 1, 30))     # wo 01:30 (nacht na dinsdag)
        self.assertTrue(q(2026, 12, 1, 23, 0))     # di 23:00
        self.assertFalse(q(2026, 12, 1, 22, 59))   # di 22:59
        self.assertFalse(q(2026, 12, 2, 7, 0))     # wo 07:00
        self.assertTrue(q(2026, 12, 6, 23, 30))    # zo 23:30
        self.assertTrue(q(2026, 12, 4, 6, 59))     # vr 06:59 (nacht na donderdag)

    def test_weekend_nights(self):
        self.assertFalse(q(2026, 12, 4, 23, 30))   # vr 23:30: nog niet stil
        self.assertTrue(q(2026, 12, 5, 1, 0))      # za 01:00
        self.assertTrue(q(2026, 12, 5, 9, 59))     # za 09:59
        self.assertFalse(q(2026, 12, 5, 10, 0))    # za 10:00
        self.assertTrue(q(2026, 12, 6, 2, 0))      # zo 02:00 (nacht na zaterdag)
        self.assertFalse(q(2026, 12, 5, 23, 30))   # za 23:30

    def test_daytime_free(self):
        self.assertFalse(q(2026, 12, 4, 14, 30))   # vr 14:30 (NFP)
        self.assertFalse(q(2026, 12, 2, 8, 30))    # wo 08:30 (Zwitserse CPI)
