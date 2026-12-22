"""Synthetic L scenarios. No external requests, notifications or orders."""
import base64
import json
import zlib
from datetime import date, timedelta
from unittest import TestCase, IsolatedAsyncioTestCase
from unittest.mock import patch, Mock

from abc_breakout import Breakout, Bars, size_for, setup, prepare
from abc_momentum import Desk
from cloud_abc import DAYS, window, Engine
from kis_client import KisAccessError

CODE='005930'
DAY='2026-12-23'
FUND=dict(amount=1000000,since=DAY)
FLOW=(120,200,300,50,100)


def fixture(part='am',day=DAY):
    start,end=window(day,part)
    e=Engine(start,end)
    t=e.budget
    t.part,t.fund=part,FUND
    d=t.desk=Desk(start,end,part,{CODE:'테스트'},None,FUND['amount'])
    d.kfund=FUND
    b=d.breakout=Breakout(start,end,part,FUND['amount'])
    b.day=day
    b.ready=True
    b.state='검증 중'
    return e,d,b


def history():
    bars={}
    for i in range(127):
        day=(date(2026,12,22)-timedelta(days=i)).strftime('%Y%m%d')
        p,h,l=((9980,9990,9900) if i<5 else (9800,10000,9600) if i<10 else
               (9900,10050,9700) if i<12 else (7000,7200,6800))
        bars[day]=[day,p,h,l,p,5000000]
    return bars


def push(e,i,p,flow=FLOW):
    t=e.begin+i
    e.trade(CODE,t,p,i+1,t+.1,flow=flow,info=(9900,9900,p+5,p-5,(i+1)*10000,1,1))
    e.sample(t)


def series(e,w=60,begin=0):
    for i in range(5*w):
        p=10000 if i<10 else 9800 if i<2*w else 9900 if i<3*w else 9940 if i<4*w else 9990
        push(e,begin+i,p)


def frame(e):
    x=e.budget.frame(e.budget.desk.last,e.latest)
    return json.loads(zlib.decompress(base64.b64decode(x['deskZ'])))['breakout']


def daily(e,b,flow=(20,-10)):
    b.screen[CODE]=dict(setup(history(),'20261222'),name='테스트',code=CODE,flow=flow)
    b.freeze(DAYS,b.start-200)
    series(e)
    push(e,300,10005)
    push(e,301,10005)


class BreakoutTest(TestCase):
    def test_prior_bars(self):
        rows=history()
        rows['20261223']=['20261223',1,1000000,1,1,1000000]
        r=setup(rows,'20261222')
        self.assertEqual((r['line'],r['length']),(10000,10))
        self.assertTrue(all(r['moves']))
        with self.assertRaises(ValueError):setup(rows,'20261224')
        self.assertEqual(size_for(100000,10010,9940,80),1)
        self.assertEqual(size_for(100000,10010,9000,80),0)
        self.assertEqual(size_for(1000000,10010,9940,2),2)

    def test_split_and_reentry(self):
        e,d,b=fixture()
        series(e)
        a=b.accounts['L4']
        push(e,300,10005)
        self.assertIsNone(a.held)
        self.assertEqual(frame(e)['accounts']['L4']['pending']['signal'],d.start+300)
        push(e,301,10005)
        self.assertEqual((a.held['qty'],a.held['price'],a.held['cost']),(19,10010,190761))
        push(e,302,10160)
        self.assertEqual(a.held['sellQty'],9)
        push(e,303,10160)
        self.assertEqual(a.held['qty'],10)
        push(e,304,10080)
        push(e,305,10080)
        self.assertEqual(a.n,1)
        self.assertEqual(a.balance,1000000+10155*9+10075*10-190761)
        self.assertEqual(a.wins,1)
        self.assertEqual(a.regimes['표본 부족'],[1,1,1384])
        self.assertEqual(frame(e)['accounts']['L4']['events'][-1]['total'],1384)
        push(e,306,9990)
        push(e,307,10005)
        self.assertIsNone(a.pending)
        series(e,begin=360)
        push(e,660,10005)
        push(e,661,10005)
        self.assertEqual(a.events[-1]['kind'],'재매수')
        self.assertEqual(a.after[:2],[1,0])
        self.assertFalse(b.error)

    def test_wait_and_break(self):
        e,d,b=fixture()
        series(e)
        push(e,300,10005)
        push(e,301,9995)
        a=b.accounts['L4']
        self.assertFalse(a.held or a.pending)
        self.assertIn('돌파 이탈',a.last)
        push(e,302,10005)
        b.sample(b.start+308)
        self.assertIsNone(a.pending)
        d.reset()
        self.assertFalse(b.bars)
        self.assertTrue(b.opening[CODE]['gap'])

    def test_daily_carry(self):
        e,d,b=fixture()
        daily(e,b)
        for k in ('L1','L2'):self.assertEqual(b.accounts[k].held['qty'],19)
        saved=dict(e.budget.result(),closed=True)
        ee,dd,p=fixture('pm')
        with self.assertRaises(ValueError):p.restore(dict(saved,closed=False),FUND,DAY,'am')
        with self.assertRaises(ValueError):p.restore(saved,dict(FUND,amount=10),DAY,'am')
        p.restore(saved,FUND,DAY,'am')
        self.assertEqual(p.accounts['L1'].held,b.accounts['L1'].held)
        push(ee,0,10100)
        nxt=dict(ee.budget.result(),closed=True)
        ne,nd,m=fixture(day='2026-12-24')
        m.restore(nxt,FUND,DAY,'pm')
        m.screen[CODE]=dict(b.screen[CODE],close=9800,ma10=9900)
        m.freeze(DAYS,nd.start-100)
        push(ne,0,9900)
        push(ne,1,9890)
        self.assertEqual(m.accounts['L2'].events[-1]['why'],'10일선 하향 마감')
        self.assertLess(m.accounts['L2'].dd,0)
        nxt['desk']['breakout']['accounts']['L1']['balance']-=1
        with self.assertRaises(ValueError):m.restore(nxt,FUND,DAY,'pm')

    def test_flow_and_sell_depth(self):
        e,d,b=fixture()
        daily(e,b,None)
        self.assertEqual(b.accounts['L2'].last,'수급 미수신')
        a=b.accounts['L1']
        push(e,302,9800)
        push(e,303,9780,FLOW[:4]+(1,))
        self.assertTrue(a.held)
        push(e,304,9710)
        self.assertFalse(a.held)
        self.assertEqual(a.failed,1)
        self.assertEqual(a.balance,1000000+9705*19-190761)

    def test_multiframe_gap_and_end(self):
        for w in (60,180,300):
            e,d,b=fixture()
            series(e,w)
            for i in (5*w,5*w+1):push(e,i,10005)
            a=b.accounts['L3m'+str(w//60)]
            self.assertIsNotNone(a.held)
            b.sample(d.end-15)
            self.assertTrue(a.held)
            push(e,d.end-d.start-14,10010)
            self.assertEqual(a.events[-1]['why'],'구간 종료')
        bars=Bars(60)
        for i in (0,59,120):bars.tick(i,100,1)
        self.assertEqual(len(bars.data),1)


class PreparationTest(IsolatedAsyncioTestCase):
    async def test_scan(self):
        e,d,b=fixture()
        client=Mock()
        rows=history()
        keys='stck_bsop_date stck_oprc stck_hgpr stck_lwpr stck_clpr acml_tr_pbmn'.split()
        client.daily_chart.side_effect=lambda c,start,end:dict(rt_cd='0',output2=[
            dict(zip(keys,r)) for day,r in rows.items() if day<=end][:100])
        client.inquire_investor.return_value=dict(rt_cd='0',output=[dict(stck_bsop_date='20261222',frgn_ntby_qty='5',orgn_ntby_qty='-1')])
        with patch('abc_radar.read_plan',return_value={}),patch('abc_breakout.time.time',return_value=d.start-400),patch('abc_breakout.asyncio.sleep'):
            await prepare(b,client,DAY,DAYS,FUND,d.names)
            self.assertEqual(client.daily_chart.call_count,2)
            self.assertEqual(b.screen[CODE]['ranks'],[1,1,1])
            self.assertEqual(b.screen[CODE]['flow'],[5,-1])
            client.daily_chart.side_effect=KisAccessError('rejected')
            _,_,other=fixture()
            await prepare(other,client,DAY,DAYS,FUND,d.names)
            self.assertTrue(client.access_denied)
            self.assertEqual(client.daily_chart.call_count,3)
            self.assertFalse(other.screen)

    async def test_missing_carry_and_late(self):
        e,d,b=fixture('pm')
        b.ready=False
        with patch('abc_breakout.read_session',return_value={}):
            await b.load(DAY,DAYS,FUND)
            self.assertFalse(b.ready)
        e,d,b=fixture()
        with patch('abc_breakout.time.time',return_value=d.start-100):
            await prepare(b,Mock(),DAY,DAYS,FUND,d.names)
        self.assertEqual(b.frozen,0)
        self.assertFalse(b.screen)
