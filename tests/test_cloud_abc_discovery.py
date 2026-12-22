"""Offline exchange ticks for the isolated discovery account. No network or orders."""
import base64
import json
import unittest
import zlib
from types import SimpleNamespace

from abc_momentum import Desk, PRICE
from abc_radar import Radar
from cloud_abc import Engine


class DiscoveryTest(unittest.TestCase):
    def setUp(self):
        e=self.e=Engine(1000,3000)
        e.budget.part='pm'
        d=self.d=e.budget.desk=Desk(1000,3000,'pm',{'005930':'후보가','000660':'후보나'},None)
        self.a=d.discovery
        self.x=dict(code='005930',name='후보가',score=72)
        self.y=dict(code='000660',name='후보나',score=86)
        d.movers=[self.x,self.y]
        d.refresh=1000
        self.v=0

    def tick(self,i,p=10000,c='005930',bidqty=100,change=2,ask=None,sample=True):
        t=1000+i
        self.v+=1000
        flow=(120,self.v//4,self.v*3//4,100,bidqty)
        q=(9990,9900,ask or p+5,p-5,self.v*p,200000,change)
        self.e.trade(c,t,p,self.v,t+.1,flow=flow,info=q)
        if sample:self.e.sample(t)
        self.assertEqual(self.d.errors,0)

    def test_unavailable_morning_roundtrip(self):
        self.tick(0,120000,'000660',sample=False)
        self.tick(0)
        self.assertEqual(self.a.position['code'],'005930')
        self.assertEqual(self.a.candidates[1]['why'],'예산 초과')
        self.tick(0,sample=False)
        self.assertNotIn('qty',self.a.position)
        self.tick(1)
        self.assertEqual(self.a.position['qty'],9)
        self.assertEqual(self.a.cash,100000-90316)
        self.tick(2,10250)
        self.assertEqual(self.a.position['decision'],1002)
        self.tick(3,10250,bidqty=1)
        self.assertTrue(self.a.position)
        self.tick(4,10250)
        self.assertIsNone(self.a.position)
        v=self.e.budget.result()['desk']['discovery']
        self.assertEqual((v['count'],v['cash'],v['real'],v['buys']),(1,101889,1889,1))
        self.assertEqual(v['trades'][0]['reason'],'목표 도달')
        self.assertTrue(all(a.cash is None for a in self.d.books.values()))
        self.assertFalse(self.e.budget.rows)
        self.tick(305)
        self.assertEqual(len(self.a.trades),1)

    def test_recheck_risk_after_signal(self):
        self.tick(0)
        self.d.factors['005930']={'hold':True,'points':0}
        self.tick(1)
        self.assertEqual(self.a.cash,100000)
        self.assertEqual(self.a.trades[0]['reason'],'위험 공시 제외')

    def test_no_fill_on_late_wide_or_chased_ask(self):
        for i,p,ask in [(6,10000,None),(1,10000,10050),(1,10100,None)]:
            self.setUp()
            self.tick(0)
            self.tick(i,p,ask=ask)
            self.assertFalse(self.a.position)
            self.assertEqual(self.a.cash,100000)
            self.assertTrue(self.a.trades[0]['reason'])

    def test_wait_on_bad_input(self):
        self.tick(0,change=16)
        self.tick(1,change=-1)
        self.tick(2,ask=10055)
        self.tick(3,9900)
        self.tick(4,bidqty=0)
        self.tick(302)
        self.assertFalse(self.a.trades)

    def test_h_first_then_live_loss_and_stream(self):
        d=self.d
        d.part='am'
        d.trial=SimpleNamespace(invalid='',snap=dict(rows=[self.x],top=1,frozen=998),
            trade=lambda *args:None,step=lambda *args:None,view=lambda *args:{})
        self.tick(0,c='000660',sample=False)
        self.tick(0)
        self.assertEqual(self.a.position['source'],'장전 H')
        self.tick(1)
        self.tick(2,9800)
        frame=self.e.budget.frame(1002,self.e.latest)
        v=json.loads(zlib.decompress(base64.b64decode(frame['deskZ'])))['discovery']
        self.assertEqual(v['position']['why'],'손절')
        self.assertTrue(v['held'])
        self.assertEqual(v['mark'][2],9*9795-90316)
        self.tick(3,9750)
        self.assertEqual(self.a.cash,100000-90316+9*9745)
        self.assertEqual(self.a.trades[0]['exit'],1003)

    def test_independent_screen_without_morning_or_movers(self):
        self.d.movers=[]
        r=self.d.radar=Radar(dict(picks=[dict(self.x,sector='기타')],stamp=900))
        r.cash=r.base=None
        self.tick(0)
        self.assertEqual(self.a.position['source'],'발굴')
        self.tick(1)
        self.assertTrue(self.a.position['qty'])
        self.assertIsNone(r.cash)

    def test_reset_and_pin(self):
        self.tick(0)
        self.d.reset()
        self.assertFalse(self.a.position)
        self.assertEqual(self.a.trades[0]['reason'],'시세 재연결')
        self.setUp()
        self.tick(0)
        self.tick(1)
        self.d.core.remove('005930')
        self.d.channel[PRICE]=self.d.dynamic='005930'
        self.d.ranking=[dict(code='111111')]
        self.assertIsNone(self.d.change(PRICE,1400))
        self.d.reset()
        self.assertIsNone(self.a.mark)
        self.assertEqual(self.d.change(PRICE,1401)[0],'005930')
        self.assertEqual(self.a.position['qty'],9)

    def test_wait_tally_close_and_no_double_buy(self):
        self.tick(0,change=-1)
        self.assertEqual(sum(self.a.wait_seconds.values()),1)
        self.tick(1)
        self.tick(2)
        self.tick(3,c='000660')
        self.assertEqual(len(self.a.trades),1)
        self.assertEqual(self.a.position['code'],'005930')
        self.setUp()
        self.d.refresh=2935
        self.tick(1935)
        self.assertFalse(self.a.trades)
        self.assertEqual(self.a.wait,'구간 마감 준비')
