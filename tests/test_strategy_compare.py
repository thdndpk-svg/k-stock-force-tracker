import random
import sqlite3
import tempfile
import unittest
from datetime import datetime
from math import exp
from pathlib import Path
from unittest.mock import patch

from lead_lag import KST
from lag_outcomes import saved_report, pending_followers
from sector_lag import scan
from strategy_compare import band, update, single_position, setup

START = datetime(2026,12,18,10,tzinfo=KST).timestamp()
DAY = "2026-12-18"
A,B = "005930","000660"
GROUPS = {"반도체":{A:"삼성전자",B:"SK하이닉스"}}
ALERT = dict(sector="반도체",leader=A,follower=B)


def tick(i, price=10000):
    return {A:(START+30*i,10000,100+i), B:(START+30*i,price,100+i)}


def sample():
    rng = random.Random(12)
    spread = 0
    frames = []
    for i in range(62):
        spread = .7*spread+rng.uniform(-.002,.002)
        frames.append(tick(i,10000*exp(spread)))
    return frames+[tick(62,9800)]


class StrategyTest(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)

    def run_frame(self, i, frames, alerts=()):
        result=update(self.db,DAY,START+30*i,frames[-1],GROUPS,frames,alerts)
        self.assertNotIn("error",result)
        return result

    def test_all_three_entry_cost_and_time(self):
        frames=sample()
        self.assertEqual(band(frames,A,B)[:2],(A,B))
        self.assertEqual(band(frames,B,A)[:2],(A,B))
        r=self.run_frame(62,frames,[ALERT])
        for k in "ABC":
            self.assertEqual(r[k][1]["pending"],1)
            self.assertIsNone(r[k][1]["mean"])
        for i,price in [(63,10000),(65,10020),(69,10000),(73,10200),(83,9900)]:
            r=self.run_frame(i,[tick(i,price)])
        for k in "ABC":
            self.assertEqual(r[k][1]["hits"],1)
            self.assertEqual(r[k][1]["wins"],0)
            self.assertEqual(r[k][3]["hits"],0)
            for m,net in [(1,-.001),(3,-.003),(5,.017),(10,-.013)]:
                self.assertAlmostEqual(r[k][m]["mean"],net)
                self.assertAlmostEqual(r[k][m]["cumulative"],net)
                self.assertEqual(r[k][m]["done"],1)

    def test_b_independent_and_not_repeated(self):
        r=self.run_frame(62,sample())
        self.assertFalse(r["A"] or r["C"])
        r=self.run_frame(63,sample()+[tick(63,9780)],[ALERT])
        self.assertEqual(r["B"][1]["total"],1)
        self.assertEqual(r["C"][1]["total"],1)

    def test_missing_entry_and_a_only(self):
        frames=[tick(i) for i in range(63)]
        r=self.run_frame(62,frames,[ALERT])
        self.assertFalse(r["B"] or r["C"])
        r=self.run_frame(64,[tick(64)])
        self.assertEqual(r["A"][1]["missing"],1)
        self.assertIsNone(r["A"][1]["cumulative"])

    def test_invalid_quotes_and_constant_ratio(self):
        self.assertIsNone(band(sample()[:-1],A,B))
        self.assertIsNone(band([tick(i) for i in range(63)],A,B))
        frames=sample()
        frames[4].pop(B)
        self.assertIsNone(band(frames,A,B))

    def test_skip_overlap_drawdown(self):
        setup(self.db)
        self.db.executemany("""INSERT INTO abc_trials(kind,horizon,stamp,leader,follower,entry_t,exit_t,net,state)
            VALUES('A',1,?,'x',?,?,?,?,'done')""",
            [(0,'a',30,90,.1),(1,'b',35,95,.99),(70,'a',100,160,-.2),(160,'a',190,250,.05)])
        r=single_position(self.db,'A',1)
        self.assertEqual(r["trades"],3)
        self.assertAlmostEqual(r["cumulative"],1.1*.8*1.05-1)
        self.assertAlmostEqual(r["drawdown"],-.2)

    def test_persist_and_resume(self):
        with tempfile.TemporaryDirectory() as root:
            path=Path(root)/"test.db"
            for i,frame in enumerate(sample()):
                r=scan(path,GROUPS,frame,START+i*30)
            self.assertTrue(r["outcomes"]["comparison"]["B"])
            self.assertIn(B,pending_followers(path,START+63*30))
            for i in range(63,66):
                r=scan(path,GROUPS,tick(i),START+i*30)
            self.assertEqual(saved_report(path,START+65*30)["comparison"],r["outcomes"]["comparison"])
            self.assertEqual(r["outcomes"]["comparison"]["B"][1]["done"],1)

    def test_isolate_comparison_errors(self):
        with tempfile.TemporaryDirectory() as root, patch("strategy_compare.mark",side_effect=ValueError):
            path=Path(root)/"test.db"
            r=scan(path,GROUPS,tick(0),START)
            self.assertEqual(r["outcomes"]["comparison"]["error"],"ValueError")
            with sqlite3.connect(path) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM polls").fetchone()[0],1)

    def test_full_scanner_to_all_three_without_stubs(self):
        rng = random.Random(0)
        moves = [rng.uniform(-.003,.003) for _ in range(63)]
        moves[60:] = [-.001,.006,.006]
        x = y = 10000
        with tempfile.TemporaryDirectory() as root:
            path = Path(root)/"test.db"
            for i,v in enumerate(moves):
                x *= 1+v
                y *= 1+(moves[i-2] if i>=2 else 0)
                stamp = START+30*i
                q = {A:(stamp,x,100+i), B:(stamp,y,100+i)}
                report = scan(path,GROUPS,q,stamp)
                if i < 62:
                    self.assertFalse(any(report["outcomes"]["comparison"].values()))
            self.assertEqual(len(report["alerts"]),1)
            for k in "ABC":
                self.assertEqual(report["outcomes"]["comparison"][k][1]["total"],1)
            for j in range(1,22):
                stamp += 30
                q = {A:(stamp,x,200+j), B:(stamp,y*(1+.001*j),200+j)}
                report = scan(path,GROUPS,q,stamp)
            for k in "ABC":
                outcome = report["outcomes"]["comparison"][k][10]
                self.assertEqual(outcome["done"],1)
                self.assertAlmostEqual(outcome["mean"],1.021/1.001-1-.003)
