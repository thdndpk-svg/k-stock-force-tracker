import base64
import json
import unittest
import zlib

import abc_momentum as m
import cloud_abc as c
from abc_radar import Radar

CODE='005930'


class MomentumTest(unittest.TestCase):
    def setUp(self):
        self.e=c.Engine(1000,5000)
        self.d=self.e.budget.desk=m.Desk(1000,5000,'am',{CODE:'테스트'},None)
        self.small=self.d.books['E100000']
        self.large=self.d.books['E5000000']
        self.v=0

    def tick(self,i,p,vol=2000,aq=10000,bq=20000,avg=9990,rv=4):
        self.v+=vol
        flow=(120,self.v//5,self.v-self.v//5,aq,bq)
        info=(avg,9900,p+5,p-5,self.v*10000,self.v//rv,2)
        self.e.trade(CODE,1000+i,p,self.v,1000+i+.1,flow=flow,info=info)
        self.e.sample(1000+i)
        self.assertEqual(self.d.errors,0)

    def opening(self):
        for i in range(306):self.tick(i,10000 if i<300 else 10020)

    def test_next_quote_and_net_once(self):
        self.opening()
        self.assertEqual(self.small.position['signal'],1305)
        self.assertNotIn('qty',self.small.position)
        self.tick(306,10020)
        self.assertEqual(self.small.position['qty'],9)
        self.assertEqual(self.large.position['qty'],497)
        self.assertEqual(self.small.cash,100000-90496)
        self.assertEqual(self.small.mark,[1306,10015,9*10015-90496])
        self.tick(307,10250)
        self.assertEqual(self.small.position['why'],'목표 도달')
        self.tick(308,10250,bq=10)
        self.assertIsNone(self.small.position)
        self.assertIsNotNone(self.large.position)
        self.assertEqual(self.small.cash,100000-90496+9*10245)
        self.tick(309,10210)
        self.assertEqual(self.large.trades[0]['exit'],1309)
        self.assertEqual(self.large.cash,5000000-(497*10025*1003+999)//1000+497*10205)
        self.assertFalse(self.e.budget.rows)

    def test_declined_and_late(self):
        self.opening()
        self.tick(306,9990)
        self.assertEqual(self.small.trades[-1]['reason'],'돌파·호가 이탈')
        self.assertEqual(self.small.cash,100000)
        self.assertIsNone(self.small.position)
        self.assertFalse(self.d.view(1306)['accounts']['E100000']['count'])

    def test_missing_reference_no_synthetic_entry(self):
        for i in range(306):self.tick(i,10000 if i<300 else 10020,rv=2)
        self.assertFalse(self.small.trades)
        self.assertEqual(self.small.wait,'상대량 3배 미만')
        self.assertEqual(m.relative([]),(None,0))
        self.assertEqual(m.relative([1]*13+[4]),(4,14))
        self.assertEqual(m.relative([3]),(3,1))

    def test_trace_and_compressed_refresh_same_revision(self):
        self.opening()
        def frame(i):
            r=self.e.budget.frame(1000+i,self.e.latest)
            view=json.loads(zlib.decompress(base64.b64decode(r['deskZ'])))
            return view['accounts']['E100000'],r['rev']
        a,rev=frame(305)
        self.assertFalse(a['held'])
        self.tick(306,10020,aq=3)
        b,after=frame(306)
        self.assertEqual(after,rev)
        self.assertTrue(b['held'])
        self.assertEqual(b['position']['qty'],3)
        self.assertIsNone(frame(310)[0]['mark'])
        self.e.reset()
        self.assertIsNone(frame(306)[0]['mark'])
        self.assertEqual(self.small.position['qty'],3)

    def test_pm_requires_cash_and_no_opening_reset(self):
        self.opening()
        self.tick(306,10020)
        pm=m.Desk(5000,10000,'pm',{CODE:'테스트'},None)
        r=self.e.budget.result()
        self.assertFalse(pm.carry(r))
        r['closed']=True
        self.assertTrue(pm.carry(r))
        self.assertIsNone(pm.books['E100000'].cash)
        self.assertEqual(pm.books['F100000'].cash,100000)
        self.tick(307,10250)
        self.tick(308,10250)
        pm.carry(dict(self.e.budget.result(),closed=True))
        self.assertEqual(pm.books['E100000'].cash,self.small.cash)
        pm.sample(5000,self.e.budget)
        self.assertEqual(pm.books['E100000'].wait,'개장 1시간 종료')

    def test_pullback_requires_recovery(self):
        for i in range(181):
            p=10100 if 25<i<90 else 10000
            self.tick(i,p,2500 if i<120 else 500,avg=10000)
        for i in range(181,188):
            self.tick(i,10030,3500,avg=10000)
        self.assertEqual(self.d.books['F100000'].position['qty'],9)
        self.assertFalse(self.d.books['G100000'].trades)

    def test_book_and_expiry(self):
        self.d.channel[m.BOOK]=CODE
        for i in range(80):
            p=10000 if i<70 else 10030
            self.d.tapes[CODE].book.add(1000+i,p+5,p-5,1000,1000+max(0,i-60)*800)
            self.tick(i,p)
        self.assertEqual(self.d.books['G100000'].position['qty'],9)
        self.assertIsNone(self.d.tapes[CODE].book.pressure(1083))

    def test_subscription_isolation_and_lock(self):
        d=self.d
        code='111111'
        d.ranking=[dict(code=code,name='종목')]
        self.assertEqual(d.change(m.PRICE,1000),(code,'1'))
        self.assertNotIn(code,d.tapes)
        d.ack(m.PRICE,code,True,1001)
        d.ranking=[dict(code='222222',name='다음')]
        self.small.position=dict(code=code,signal=1300)
        self.assertIsNone(d.change(m.PRICE,1301))
        self.small.position=None
        self.assertEqual(d.change(m.PRICE,1302),(code,'2'))
        d.ack(m.PRICE,code,True,1303)
        self.assertNotIn(code,d.tapes)
        self.assertEqual(d.change(m.PRICE,1304),('222222','1'))
        d.ack(m.PRICE,'222222',False,1305)
        self.assertIsNone(d.change(m.PRICE,1500))
        self.assertIn(CODE,d.tapes)
        self.assertIn(m.PRICE,d.failed)

    def test_fields_and_book_batch(self):
        a=['0']*46
        for i,v in {0:CODE,1:'090000',2:10000,6:9990,7:9800,10:10005,11:9995,13:100,
                    14:1000000,33:'20261221',41:25}.items():a[i]=str(v)
        tick=next(c.ticks('0|H0STCNT0|001|'+'^'.join(a),c.DAYS[0],with_details=True))
        self.assertEqual(tick[-1][:6],(9990,9800,10005,9995,1000000,25))
        b=['0']*59
        for i,v in {0:CODE,1:'090000',3:10005,13:9995,23:200,33:300}.items():b[i]=str(v)
        self.d.channel[m.BOOK]=CODE
        self.d.depth('0|H0STASP0|002|'+'^'.join(b+b),tick[1])
        self.assertEqual(self.d.tapes[CODE].book.last,(tick[1],10005,9995,200,300))

    def test_D_capital_independent(self):
        r=Radar(dict(picks=[],stamp=1))
        d=m.Desk(1000,5000,'am',{CODE:'테스트'},r)
        self.assertEqual(d.large.cash,5000000)
        self.assertEqual(r.cash,100000)
        self.assertEqual(len(d.view(1000)['accounts']),7)
        d.sample(1000,self.e.budget)
        self.assertEqual(d.large.cash,5000000)
