import json
import random
import tempfile
import unittest
from datetime import datetime
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock, patch

import stock_web_app as app
from sector_lag import KST, SECTORS, compare, discover, scan, watchlist
from theme_engine import THEME_RULES

START = datetime(2026, 12, 18, 10, tzinfo=KST).timestamp()
NAMES = {"005930": "삼성전자", "000660": "SK하이닉스", "042700": "한미반도체"}
ROWS = [dict(code=k, name=v, trading_value=1000) for k, v in NAMES.items()]


def frames():
    rng = random.Random(31)
    changes = [rng.uniform(-.008, .008) for _ in range(70)]
    changes[62], changes[60] = .005, -.002
    price = [10000.0]*3
    for i in range(65):
        frame = {}
        for j, code in enumerate(NAMES):
            price[j] *= 1 + changes[i if j == 0 else i-2]
            frame[code] = (START + 30*i, price[j], 100+i)
        yield frame


class SectorTest(unittest.TestCase):
    def test_roster_and_cap(self):
        rows = [dict(code=str(100000+i*10+j), name=r.keywords[0]+str(j), trading_value=j+1)
                for i,r in enumerate(THEME_RULES) for j in range(7)]
        auto = watchlist(rows, reserved=("005930", "000660"))
        self.assertEqual(sum(map(len, auto.values())), 16)
        self.assertTrue(all(len(group)>=2 for group in auto.values()))
        for sector in SECTORS:
            self.assertEqual(len(watchlist(rows, sector)[sector]), 6)

    def test_exclusions_and_pinning(self):
        rows = ROWS + [dict(code=str(i+1), name=n, trading_value=99999)
                       for i,n in enumerate(["삼성전자우","KODEX 삼성전자","기아","미분류"])]
        self.assertEqual(watchlist(rows), {"반도체": NAMES})
        self.assertEqual(list(watchlist(rows,pinned=list(NAMES)[:2])["반도체"]),list(NAMES)[:2])

    def test_direction_sync_and_gap(self):
        f = list(frames())[:63]
        count, picks = discover(f, list(reversed(NAMES)))
        self.assertEqual((count,len(picks)), (63,2))
        self.assertTrue(all(p["leader"]=="005930" for p in picks))
        self.assertIsNone(compare(f, "000660", "042700")[1])
        f[30].pop("005930")
        self.assertEqual(compare(f, "005930","000660"),(32,None))

    def test_forward_only_and_cost(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root)/"test.db"
            f = list(frames())
            def tick(i):
                return scan(path, {"반도체":NAMES}, f[i], START+30*i)
            for i in range(62):
                self.assertFalse(tick(i)["rows"][0]["candidates"])
            r = tick(62)["rows"][0]
            self.assertEqual((r["total"],r["done"]),(1,0))
            self.assertIn("중복",tick(62)["message"])
            self.assertIsNone(tick(63)["rows"][0]["mean"])
            final = tick(64)["rows"][0]
            self.assertEqual(final["done"],1)
            self.assertAlmostEqual(final["mean"], .002)
            self.assertIn("평일",scan(path,{}, {}, START+86400)["message"])

    def test_live_route(self):
        with tempfile.TemporaryDirectory() as root, patch.object(app, "DATA_DIR", Path(root)), \
                patch.object(app, "get_kis_config", return_value=True), patch.object(app, "KisClient") as client, \
                patch.object(app.time, "sleep"), patch.object(app.time, "time", return_value=START):
            client.return_value.volume_rank.return_value = {"output":[]}
            client.return_value.inquire_price.return_value = {"output":{"stck_prpr":"70000","acml_vol":"100"}}
            app.save_market_csv(Path(root)/"kis_market.csv", ROWS)
            def request(query):
                h = object.__new__(app.Handler)
                h.path = "/api/live-refresh?codes=005930"+query
                h.send_response = h.send_header = h.end_headers = Mock()
                h.wfile = BytesIO()
                h.do_GET()
                return json.loads(h.wfile.getvalue())
            self.assertNotIn("sectorLag", request(""))
            data = request("&scan=auto&lag=1")
            self.assertIn("연속 1회", data["leadLag"])
            self.assertEqual(data["sectorLag"]["rows"][0]["members"], NAMES)
            self.assertEqual(data["priceRows"],3)

    def test_skip_if_follower_disappears(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root)/"day.db"
            for i, frame in enumerate(frames()):
                if i==63:
                    frame = {}
                report = scan(path, {"반도체":NAMES}, frame, START+30*i)
            row = report["rows"][0]
            self.assertEqual((row["skips"], row["done"]), (1,0))
            self.assertIsNone(row["mean"])

    def test_delayed_quote_never_forms_pair(self):
        f = list(frames())[:63]
        t, price, vol = f[-1]["000660"]
        f[-1]["000660"] = (t+3, price, vol)
        self.assertEqual(compare(f,"005930","000660"), (0,None))


class AlertTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name)/"sector.db"

    def tick(self, i, lead=.001, follow=0):
        t = START + 30*i
        quote = {k: (t, 70000, 1000+i) for k in NAMES}
        pair = dict(leader="005930", follower="000660", move=lead, following=follow, rho=.7)
        with patch("sector_lag.discover", return_value=(63,[pair])):
            return scan(self.path, {"반도체":NAMES}, quote, t)

    def test_alerts_for_multiple_followers_after_warmup(self):
        for i, frame in enumerate(frames()):
            report = scan(self.path, {"반도체":NAMES}, frame, START+30*i)
            if i < 62:
                self.assertEqual(report["alerts"], [])
            if i == 62:
                self.assertEqual({x["follower"] for x in report["alerts"]}, {"000660","042700"})
                self.assertEqual(report["rows"][0]["total"],1)
                self.assertEqual(report["alerts"][0]["leaderName"], "삼성전자")
                self.assertEqual(report["alerts"][0]["time"], "10:31:00")

    def test_strict_filter_independent_of_paper(self):
        self.assertEqual(self.tick(0, .005, .00001)["alerts"], [])
        self.assertEqual(self.tick(1, .00099, -.001)["alerts"], [])
        self.assertEqual(len(self.tick(2, 1001/1000-1, 0)["alerts"]),1)
        self.assertNotIn("alerts",self.tick(2))

    def test_rearm_after_five_minutes(self):
        self.assertEqual(len(self.tick(0)["alerts"]),1)
        self.assertFalse(self.tick(1,0)["alerts"])
        self.assertFalse(self.tick(2)["alerts"])
        for i in range(3,10):
            self.assertFalse(self.tick(i,0)["alerts"])
        report = self.tick(10,follow=-.005)
        self.assertEqual(len(report["alerts"]),1)
        self.assertEqual(len(report["recentAlerts"]),2)

    def test_continuous_signal_is_not_repeated(self):
        self.assertTrue(self.tick(0)["alerts"])
        for i in range(1,13):
            self.assertFalse(self.tick(i)["alerts"])
        self.assertEqual(len(self.tick(13)["recentAlerts"]),1)

    def test_history_limit_and_next_session(self):
        for i in range(21):
            self.tick(i*11)
            r = self.tick(i*11+1,0)
        self.assertEqual(len(r["recentAlerts"]),20)
        self.assertGreater(r["recentAlerts"][0]["stamp"],r["recentAlerts"][-1]["stamp"])
        self.assertFalse(self.tick(2880*3,0)["recentAlerts"])
