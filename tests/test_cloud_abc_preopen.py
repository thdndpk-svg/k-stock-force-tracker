import base64
from datetime import datetime
import json
import unittest
from unittest.mock import patch
import zlib

import abc_events as events
import abc_momentum as m
import abc_preopen as pre
from abc_radar import Radar
import cloud_abc as cloud


START, END = cloud.window('2026-12-22','am')
CODE = '005930'


def plan():
    return dict(stamp=START-600, picks=[
        dict(code=c,name=c,sector='반도체',price=10000,value=1e10,change=1,score=55,
             veto='',foreign=1 if i<5 else -1,institution=3,us=1)
        for i,c in enumerate([CODE,'000660','373220','006400','207940','068270'])])


class PreopenTest(unittest.TestCase):
    def setUp(self):
        self.p = plan()
        e = self.e = cloud.Engine(START,END)
        self.d = e.budget.desk = m.Desk(START,END,'am',cloud.NAMES,Radar(self.p))
        self.refresh(START-10)
        self.volume = 0

    def refresh(self,t):
        with patch.object(m.time,'time',return_value=t):
            self.d.refresh_events(datetime.fromtimestamp(t,events.KST),cloud.DAYS,{})

    def tick(self,i,p=10000,c=CODE,lag=.1):
        self.volume += 2000
        v=self.volume
        t=START+i
        self.e.trade(c,t,p,v,t+lag,flow=(120,v//5,v-v//5,10000,20000),
                     info=(9990,9900,p+5,p-5,v*10000,v//4,2))
        self.e.sample(t)
        self.assertEqual(self.d.errors,0)
        self.assertFalse(self.d.trial.invalid)

    def feed(self,c=CODE):
        for i in range(306):
            self.tick(i,10000 if i<300 else 10020,c)

    def test_freeze_is_immutable(self):
        before=json.dumps(self.d.forecast,sort_keys=True)
        self.d.radar.plan['picks'][0]['foreign']=-500
        self.refresh(START+20)
        self.assertEqual(before,json.dumps(self.d.forecast,sort_keys=True))
        self.assertNotIn('068270',self.d.trial.top)

    def test_late_stale_and_future(self):
        for stamp,now in [(START-60,START),(START-90000,START-10),(START-1,START-10)]:
            p=dict(plan(),stamp=stamp)
            self.assertIn('reason',pre.freeze(p,cloud.NAMES,START,now,cloud.DAYS))

    def test_future_event_and_hold_excluded(self):
        p=plan()
        p['picks'][0]['context']={'reasons':[dict(ts=START-60,seen=START)]}
        p['picks'][1]['context']={'hold':True}
        snap=pre.freeze(p,cloud.NAMES,START,START-10,cloud.DAYS)
        self.assertEqual(len(snap['rows']),4)

    def test_live_and_saved_net(self):
        self.feed()
        h=self.d.trial.books['top']
        self.assertNotIn('qty',h.position)
        self.tick(306,10020)
        self.assertEqual(h.position['qty'],9)
        self.tick(307,10250)
        self.tick(308,10250)
        self.assertEqual(h.cash,101709)
        self.assertEqual(self.d.books['E100000'].cash,h.cash)
        self.assertFalse(self.e.budget.rows)
        frame=self.e.budget.frame(START+308,self.e.latest)
        live=json.loads(zlib.decompress(base64.b64decode(frame['deskZ'])))['preopen']
        saved=self.e.budget.result()['desk']['preopen']
        for item in (live,saved):
            self.assertEqual(item['top'],5)
            self.assertEqual(item['topAccount']['real'],1709)
            self.assertEqual(item['all']['count'],1)

    def test_control_only(self):
        self.feed('068270')
        self.assertTrue(self.d.trial.books['all'].position)
        self.assertIsNone(self.d.trial.books['top'].position)
        self.assertTrue(self.d.books['E100000'].position)
        self.d.reset()
        self.assertIsNone(self.d.trial.books['all'].position)

    def test_hour_mark_and_lag(self):
        self.tick(0,lag=4)
        self.assertFalse(self.d.trial.coverage)
        self.tick(1)
        self.tick(3600,10250)
        rows=self.d.view(START+3600)['preopen']['rows']
        self.assertEqual(next(x['hour'] for x in rows if x['code']==CODE),round(100*(10245/10005-1)-.3,4))
        self.assertEqual(sum(x['hour'] is None for x in rows),5)

    def test_isolation(self):
        with patch.object(self.d.trial,'step',side_effect=ValueError()):
            self.e.sample(START)
        self.assertIn('reason',self.d.view(START)['preopen'])
        self.assertEqual(self.d.errors,0)
        self.assertEqual(self.d.books['E100000'].cash,100000)
