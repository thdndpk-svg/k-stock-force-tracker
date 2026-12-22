"""Deterministic exchange samples only. Does not fetch data or submit orders."""
import base64
import json
import unittest
import zlib

from abc_momentum import Desk
from cloud_abc import Engine

C='005930'
D='000660'


class WaveTest(unittest.TestCase):
    def setUp(self):
        self.e=Engine(1000,3000)
        self.e.budget.part='pm'
        self.d=self.e.budget.desk=Desk(1000,3000,'pm',{C:'시험가',D:'시험나'},None)
        self.a=self.d.wave
        self.i=-1

    def tick(self,p,code=C,ask=None,change=2,qty=100,volume=1000,gap=1,other=False,weak=False):
        self.i+=gap
        t=1000+self.i
        v=(self.i+1)*volume
        def emit(c,px,offer):
            q=(9980,9900,offer,px-5,v*10000,200000,change)
            flow=(110,v*2//3,v//3,100,qty) if weak else (110,v//3,v*2//3,100,qty)
            self.e.trade(c,t,px,v,t+.1,flow=flow,info=q)
        if other:emit(D,p+400,p+405)
        emit(code,p,ask or p+5)
        self.e.sample(t)
        self.assertEqual(self.d.errors,0)

    def detect(self,**kw):
        for _ in range(30):self.tick(10000,**kw)
        self.tick(10100,**kw)

    def dip(self):
        for p in (10070,10035,10000,10010,10025):self.tick(p)

    def cycle(self):
        self.dip()
        self.assertEqual(self.a.position['signal'],self.i+1000)
        self.assertNotIn('qty',self.a.position)
        self.tick(10025)
        previous=100000+sum(x.get('pnl',0) for x in self.a.trades)
        qty=previous*1000//(10030*1003)
        self.assertEqual(self.a.position['qty'],qty)
        self.assertEqual(self.a.cash,previous-(qty*10030*1003+999)//1000)
        self.tick(10245)
        self.assertEqual(self.a.position['why'],'목표가 도달')
        self.tick(10240,qty=1)
        self.assertTrue(self.a.position)
        self.tick(10240)
        self.assertIsNone(self.a.position)

    def test_two_cycles_same_symbol(self):
        self.detect()
        self.assertEqual(self.a.code,C)
        self.cycle()
        self.cycle()
        self.assertEqual(self.a.period(),9)
        self.assertEqual(self.a.cash,103323)
        self.assertEqual([x['pnl'] for x in self.a.trades],[1574,1749])
        self.assertFalse(self.e.budget.rows)
        self.assertFalse(self.d.discovery.trades)
        self.assertTrue(all(x.cash is None for x in self.d.books.values()))
        self.assertEqual(self.e.budget.result()['desk']['wave']['real'],3323)
        f=self.e.budget.frame(self.a.last,self.e.latest)
        v=json.loads(zlib.decompress(base64.b64decode(f['deskZ'])))['wave']
        self.assertEqual((v['count'],v['buys'],v['signals']),(2,2,2))
        self.assertEqual(v['trades'][1]['code'],C)
        self.assertLess(v['trades'][1]['decision'],v['trades'][1]['exit'])

    def test_no_averaging_while_falling(self):
        self.detect()
        for i in range(60):self.tick(10100-i*10,other=True)
        self.assertEqual(self.a.code,C)
        self.assertFalse(self.a.trades)

    def test_no_selection(self):
        for kw in (dict(change=17),dict(ask=120000),dict(volume=10),dict(change=-1)):
            self.setUp()
            self.detect(**kw)
            self.assertIsNone(self.a.code)

    def test_recheck_entry(self):
        self.detect()
        self.dip()
        self.d.factors[C]={'hold':True,'points':0}
        self.tick(10030)
        self.assertFalse(self.a.position)
        self.assertEqual(self.a.trades[0]['reason'],'공시·구독 제한')
        self.assertEqual(self.a.cash,100000)

    def test_adaptive_timing(self):
        self.detect()
        self.cycle()
        for _ in range(37):self.tick(10240)
        self.dip()
        self.assertEqual(self.a.position['period'],46)
        self.assertEqual(self.a.period(),46)
        self.tick(10025)
        for _ in range(46):self.tick(10035)
        self.assertNotIn('decision',self.a.position)

    def test_reconnect_keeps_shares_not_old_quote(self):
        self.detect()
        self.dip()
        self.tick(10025)
        self.d.reset()
        self.assertFalse(self.a.mark)
        self.assertEqual(self.a.position['qty'],9)
        self.tick(9920)
        self.assertIn('저점 이탈',self.a.position['why'])
        self.tick(9910)
        self.assertEqual(self.a.cash,100000-90541+9*9905)
        self.assertEqual(self.a.losses,1)

    def test_two_losses_stop(self):
        self.detect()
        for i in range(2):
            self.dip()
            self.tick(10025)
            self.tick(9920)
            self.tick(9910)
            self.tick(10100)
        self.assertEqual(self.a.losses,2)
        self.dip()
        self.assertEqual(len(self.a.trades),2)
        self.assertIn('손실 제한',self.a.wait)

    def test_quote_timeout_and_stale(self):
        self.detect()
        self.dip()
        self.tick(10025,gap=6)
        self.assertEqual(self.a.cash,100000)
        self.assertNotIn('qty',self.a.trades[0])
        self.assertIsNone(self.a.position)

    def test_price_thresholds_costs_and_slippage(self):
        for sign,just_inside,trigger,fill in [('목표가',10095,10100,10080),('눌림 저점',9995,9990,9975)]:
            self.setUp()
            self.detect()
            self.dip()
            self.tick(10025)
            a=self.a.position
            self.assertEqual((a['buy'],a['target'],a['stop']),(10030,10100,9990))
            for bid in [10055,10005,just_inside]:
                self.tick(bid+5)
                self.assertNotIn('decision',a)
            self.tick(trigger+5)
            self.assertTrue(a['why'].startswith(sign))
            self.assertEqual(a['decisionBid'],trigger)
            self.assertNotIn('exit',a)
            self.tick(fill+5)
            self.assertEqual(a['pnl'],9*fill-90541)
            self.assertEqual(self.a.cash,100000+a['pnl'])

    def test_close_needs_next_bid(self):
        self.detect()
        self.dip()
        self.tick(10025)
        self.a.end=1000+self.i+16
        self.tick(10050)
        self.assertEqual(self.a.position['why'],'구간 종료')
        self.tick(10060)
        self.assertIsNone(self.a.position)

    def test_floating_profit_floor_only_tightens(self):
        self.detect()
        self.dip()
        self.tick(10025)
        self.tick(10090)
        a=self.a.position
        self.assertEqual(a['floor'],10075)
        self.tick(10085)
        self.assertEqual(a['floor'],10075)
        self.tick(10080)
        self.assertEqual(a['why'],'반등 고점 이탈')
        self.tick(10070)
        self.assertEqual(a['pnl'],10065*9-90541)

    def test_noisy_range_uses_wider_buffer(self):
        self.detect()
        quiet=self.a.thresholds(self.d,1030,10100,10000)
        for i in range(24):self.tick(10000+(i%2)*30)
        noisy=self.a.thresholds(self.d,self.i+1000,10100,10000)
        self.assertEqual(quiet['buffer'],10)
        self.assertEqual(noisy['buffer'],30)
        self.assertGreater(noisy['bounce'],quiet['bounce'])
        self.assertLess(noisy['stop'],quiet['stop'])
        self.assertFalse(self.a.trades)

    def test_continuation_without_dip(self):
        self.detect()
        for p in (10110,10120,10130):self.tick(p)
        self.assertEqual(self.a.position['mode'],'상승 지속')
        self.tick(10140)
        first=self.a.position
        self.assertEqual(first['buy'],10145)
        self.assertEqual(first['target'],10247)
        self.tick(10255)
        self.assertEqual(first['why'],'목표가 도달')
        self.tick(10265)
        self.assertFalse(self.a.position)
        for p in (10275,10285):self.tick(p)
        self.assertFalse(self.a.position)
        self.tick(10295)
        self.assertEqual(self.a.position['mode'],'추세 재진입')
        self.tick(10305)
        second=self.a.position
        self.assertEqual(second['buy'],10310)
        self.assertEqual(second['target'],10414)
        self.assertLess(first['exit'],second['signal'])
        self.tick(10420)
        self.tick(10430)
        self.assertEqual(self.a.view(self.a.last,True)['count'],2)

    def test_sellers_dominate_no_reentry(self):
        self.detect()
        self.cycle()
        for p in (10250,10260,10270,10280,10290,10300):self.tick(p,weak=True)
        self.assertFalse(self.a.position)
        self.assertEqual(len(self.a.trades),1)

    def test_example_rate_rebases_after_each_sale(self):
        from abc_wave import Wave
        self.d.wave=self.a=Wave(1000,3000,'pm',target_bps=300)
        self.detect()
        for p in (10110,10120,10130,10140):self.tick(p)
        a=self.a.position
        self.assertEqual(a['target'],10450)
        self.tick(10450)
        self.assertNotIn('decision',a)
        self.tick(10455)
        self.tick(10465)
        for p in (10475,10485,10495,10505):self.tick(p)
        b=self.a.position
        self.assertEqual(b['mode'],'추세 재진입')
        self.assertEqual(b['target'],10826)
        self.assertEqual(b['buy'],10510)
        self.tick(10835)
        self.tick(10840)
        self.assertEqual(len(self.a.trades),2)
        self.assertTrue(all(x.get('reason')=='목표가 도달' for x in self.a.trades))
