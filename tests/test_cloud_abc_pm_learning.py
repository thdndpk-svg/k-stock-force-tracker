"""No broker or network. Simulate a PM runner starting after 11:15."""
import asyncio
import unittest
from unittest.mock import patch

import abc_learning as learn
import abc_momentum as m
import cloud_abc as cloud

DAY, PRIOR = "2026-12-28", "2026-12-24"
C, D = "005930", "000660"
START, END = cloud.window(DAY, "pm")
T = START + 23
FUND = dict(amount=100000, since="2026-12-23")


def previous():
    start, end = cloud.window(PRIOR, "pm")
    table = [{k: [0,0,0,0] for k in cloud.lab15.KEYS} for _ in range(3)]
    ev = dict(version="pairs-v1", part="pm", error=None, duration=end-start,
              ticks=500, scans=end-start, ready=800, bench=table)
    log = dict(version=learn.VERSION, part="pm", error=None, resolved=120,
               stats={"101":[60,51,3600], "001":[60,10,-3600]})
    return dict(closed=True, fund=FUND.copy(), end=end, asof=end-1,
                desk=dict(errors=0, sec=end-1, learning=log, evolution=ev))


class Afternoon(unittest.TestCase):
    def setUp(self):
        self.e = cloud.Engine(START, END)
        self.e.budget.fund = FUND.copy()
        self.d = self.e.budget.desk = m.Desk(START, END, "pm", cloud.NAMES, None, FUND["amount"])
        self.a = self.d.learning
        self.e.sample(T)

    def load(self, now=T+2, record=None):
        with patch("time.time", return_value=now), patch.object(
                learn, "read_session", return_value=record or previous()) as read:
            asyncio.run(self.a.load(DAY, [PRIOR,DAY,"2026-12-29"], self.d, m.Account))
            read.assert_called_once_with(PRIOR, "pm")

    def test_empty_first_scan_permits_prior_only_once(self):
        self.load()
        self.assertEqual(self.a.used,[PRIOR])
        self.assertEqual(self.a.total,120)
        self.assertFalse(self.a.late)
        self.assertEqual(self.d.evolution.used,[PRIOR])
        self.assertEqual(self.d.evolution.frozen,T+2)
        self.assertEqual(self.a.view(True)["frozen"],T+2)
        asyncio.run(self.a.load(DAY, [], self.d, m.Account))
        self.assertEqual(self.a.total,120)
        self.assertEqual(self.a.frozen,T+2)

    def test_expired_window_is_not_reopened_on_reset(self):
        self.d.reset()
        self.e.sample(T+8)
        self.load(T+9)
        self.assertTrue(self.a.late)
        self.assertTrue(self.d.evolution.late)
        self.assertEqual(self.a.total,0)

    def test_first_decision_locks_before_history_returns(self):
        self.assertEqual(self.a.order(self.d,T+1,"I",[C]),[C])
        self.load()
        self.assertTrue(self.a.late)
        self.assertEqual(self.a.used,[])

    def test_no_retroactive_pairs_choice(self):
        self.d.evolution.ready=1
        self.load()
        self.assertTrue(self.d.evolution.late)
        self.assertIsNone(self.d.evolution.frozen)

    def test_same_amount_different_period_not_used(self):
        record=previous()
        record["fund"]["since"]=PRIOR
        self.load(record=record)
        self.assertEqual(self.a.used,[])
        self.assertEqual(self.d.evolution.used,[])
        self.assertEqual(self.a.skipped,[PRIOR])

    def test_fallback_cannot_train(self):
        self.d.kfund["fallback"]=True
        self.load()
        self.assertEqual(self.a.total,0)
        self.assertFalse(self.d.evolution.used)

    def test_model_changes_shadow_only(self):
        self.load()
        for i in range(1,78):
            if i==77:
                self.d.refresh=T+i
                self.d.movers=[dict(code=c,name=self.d.names[c],score=s)
                               for c,s in [(D,89),(C,71)]]
            for c in (C,D):
                v=i*1000
                buy=v*3//4 if c==C else v//4
                self.d.trade(c,T+i,10000,v,[125,v-buy,buy,100,100],
                             [9990,9900,10005,9995,v*10000,200000,2])
            self.e.sample(T+i)
        self.assertEqual(self.d.discovery.position['code'],D)
        self.assertEqual(self.a.pick.position['code'],C)
        self.assertEqual(self.a.changed["I"],1)
        self.assertFalse(self.a.error)

    def test_partial_coverage_not_trained(self):
        record=previous()
        record["desk"]["evolution"]["scans"]=13722
        self.load(record=record)
        self.assertFalse(self.a.used)
        self.assertFalse(self.d.evolution.used)

    def test_observation_locks_before_training(self):
        self.a.next_scan=T+1
        for i in range(1,3):
            v=i*1000
            self.d.trade(C,T+i,10000,v,[125,v//4,3*v//4,100,100],
                         [9990,9900,10005,9995,v*10000,200000,2])
        self.d.state[C]={"share":75}
        self.a.sample(self.d,T+2)
        self.assertIn(C,self.a.pending)
        self.load(T+3)
        self.assertTrue(self.a.late)
        self.assertEqual(self.a.total,0)

    def test_no_change_after_benchmark_trade(self):
        self.d.evolution.base.rows.append([T,T,C,'B',10030000,[None]*5])
        self.load()
        self.assertTrue(self.d.evolution.late)
        self.assertFalse(self.d.evolution.used)

    def test_no_change_after_challenger_signal(self):
        self.d.evolution.trials[1]=1
        self.load()
        self.assertTrue(self.d.evolution.late)
        self.assertFalse(self.d.evolution.used)
