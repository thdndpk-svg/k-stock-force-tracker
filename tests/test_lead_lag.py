import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from lead_lag import KST, observe, replay


def series():
    a = b = 10000
    moves = [.006 if i%3 == 2 else -.002 for i in range(70)]
    for i in range(70):
        a *= 1 + moves[i]
        b *= 1 + moves[i-2]
        yield (30*i, a, i+1, b, i+1)


class LagTest(unittest.TestCase):
    def test_execution_delay_and_cost(self):
        rows = list(series())
        self.assertEqual(replay(rows[:62])["signals"], 0)
        self.assertEqual(replay(rows[:63])["status"], "다음 시세 대기")
        self.assertEqual(replay(rows[:64])["completed"], 0)
        self.assertAlmostEqual(replay(rows[:65])["meanPct"], .3)
        self.assertEqual(replay(rows[:65], True)["signals"], 0)

    def test_gap_or_stale_volume(self):
        rows = list(series())
        for row in [rows[64], (1890, 10000, 63, 10000, 64)]:
            result = replay(rows[:63]+[row])
            self.assertEqual(result["skipped"], 1)
            self.assertIsNone(result["rho"])

    def test_constant(self):
        self.assertEqual(replay([(30*i,10,i,10,i) for i in range(80)])["signals"], 0)

    def test_storage(self):
        t = datetime(2026,12,18,10,tzinfo=KST).timestamp()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/"db"
            def tick(ts, delay=1):
                return observe(path, {"005930":(ts,10,ts), "000660":(ts+delay,12,ts)})
            self.assertIn("지연", tick(t, 3))
            self.assertIn("평일", tick(t+86400))
            self.assertFalse(path.exists())
            self.assertIn("연속 1회", tick(t))
            self.assertIn("연속 1회", tick(t+2))
            self.assertIn("연속 2회", tick(t+30))
            self.assertIn("연속 1회", tick(t+3*86400))
