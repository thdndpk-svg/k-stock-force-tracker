import json
import sqlite3
import tempfile
import unittest
from datetime import datetime
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock, patch

import stock_web_app as app
from lead_lag import KST
from sector_lag import scan
from lag_outcomes import saved_report, MINUTES, pending_followers

START = datetime(2026,12,18,10,tzinfo=KST).timestamp()
GROUP = {"반도체":{"005930":"삼성전자","000660":"SK하이닉스"}}


class OutcomeTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name)/"sector_lag.sqlite3"

    def tick(self, second, price=10000, signal=False, volume=None, offset=0, groups=GROUP):
        t = START+second
        q = {code:(t-offset,price,volume if volume is not None else 100+second)
             for group in groups.values() for code in group}
        def picks(frames, members):
            leader, follower = members
            return 63, [dict(leader=leader,follower=follower,move=.005,following=0,rho=.6)] if signal else []
        with patch("sector_lag.discover",side_effect=picks):
            return scan(self.path,groups,q,t)

    def test_returns_and_history(self):
        r = self.tick(0, signal=True)
        self.assertEqual(r["outcomes"]["stats"]["반도체"][1]["pending"],1)
        for t,price in [(60,10100),(180,10000),(300,9800),(600,10500)]:
            r = self.tick(t,price)
        stats = r["outcomes"]["stats"]["반도체"]
        for m,change in zip(MINUTES,[.01,0,-.02,.05]):
            self.assertAlmostEqual(stats[m]["mean"],change)
            self.assertEqual(stats[m]["hit"],int(change>0))
            self.assertEqual(stats[m]["done"],1)
            self.assertEqual(r["outcomes"]["history"][0]["values"][m]["time"],f"10:{m:02}:00")
        self.assertEqual(saved_report(self.path,START+610)["stats"],r["outcomes"]["stats"])

    def test_expired_or_stale_does_not_count(self):
        self.tick(0,signal=True)
        self.tick(60,15000,volume=100)
        self.tick(100,15000)
        r = self.tick(180,11000)["outcomes"]["stats"]["반도체"]
        self.assertEqual(r[1]["missing"],1)
        self.assertIsNone(r[1]["hit"])
        self.assertEqual(r[3]["hit"],1)

    def test_uses_quote_receipt_not_batch_clock(self):
        self.tick(0,signal=True,offset=10)
        self.tick(66,13000)
        r = self.tick(180,9900,offset=10)["outcomes"]
        self.assertEqual(r["stats"]["반도체"][1]["missing"],1)
        self.assertEqual(r["history"][0]["values"][3]["time"],"10:02:50")

    def test_rollover_misses_and_multiple_sectors(self):
        groups = {**GROUP,"자동차":{"005380":"현대차","000270":"기아"}}
        self.tick(0,signal=True,groups=groups)
        self.tick(60,10100,groups=groups)
        self.tick(3*86400,signal=True)
        self.tick(3*86400+60,9700)
        r = saved_report(self.path,START+3*86400+61)["stats"]
        self.assertEqual(r["자동차"][1]["hit"],1)
        self.assertEqual(r["반도체"][1]["hit"],.5)
        self.assertAlmostEqual(r["반도체"][1]["mean"],-.01)
        self.assertEqual(r["반도체"][10]["missing"],1)
        self.assertEqual(r["반도체"][10]["pending"],1)

    def test_migrate_and_read_offline(self):
        self.tick(0,signal=True)
        self.tick(60,10200)
        db=sqlite3.connect(self.path)
        with db:
            db.execute("DROP TABLE lag_outcomes")
        db.close()
        with patch.object(app,"DATA_DIR",self.path.parent),patch.object(app,"KisClient") as broker:
            for i in range(2):
                h=object.__new__(app.Handler)
                h.path="/api/lag-outcomes"
                h.send_response=h.send_header=h.end_headers=Mock()
                h.wfile=BytesIO()
                h.do_GET()
                data=json.loads(h.wfile.getvalue())
                self.assertEqual(data["stats"]["반도체"]["1"]["done"],1)
                self.assertAlmostEqual(data["stats"]["반도체"]["1"]["mean"],.02)
                broker.assert_not_called()

    def test_blank(self):
        self.assertFalse(saved_report(self.path)["stats"])
        self.assertFalse(self.path.exists())

    def test_pending_follows_after_focus_change(self):
        self.tick(0,signal=True)
        self.assertEqual(pending_followers(self.path,START+30),["000660"])
        r = scan(self.path,{},{"000660":(START+60,10200,300)},START+60)
        self.assertEqual(r["outcomes"]["stats"]["반도체"][1]["wins"],1)
        self.assertFalse(pending_followers(self.path,START+630))
