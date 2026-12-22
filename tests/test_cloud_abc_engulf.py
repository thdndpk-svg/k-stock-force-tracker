"""Synthetic paper-only fixtures. No broker, auth, push or external calls."""
import base64
import json
from datetime import date, timedelta
from unittest import TestCase, IsolatedAsyncioTestCase
from unittest.mock import patch
import zlib

from abc_engulf import Daily, Minute, engulf, daily_rows, daily_signal, flow_on, entry
from cloud_abc import Engine, DAYS, window
from abc_momentum import Desk
from kis_client import KisAccessError

CODE = '005930'
DAY = '2026-12-23'
FUND = dict(amount=100000, since=DAY)
FLOW = (112, 200, 300, 50, 100)


def candle(i, day='20261222'):
    d = date.fromisoformat(day)-timedelta(days=i)
    o,c = [(9900,10100),(10000,9900)][i] if i<2 else (9400,9500)
    return dict(stck_bsop_date=d.strftime('%Y%m%d'),stck_oprc=str(o),stck_clpr=str(c),
                stck_hgpr=str(max(o,c)+100),stck_lwpr=str(min(o,c)-100),
                acml_tr_pbmn=str(100000 if i else 200000))


def fixture(day=DAY):
    start,end=window(day,'am')
    e=Engine(start,end)
    t=e.budget
    t.part='am'
    t.fund=FUND
    d=t.desk=Desk(start,end,'am',{CODE:'시험종목'},None,FUND['amount'])
    d.kfund=FUND
    return e,d


def run_daily(d, day=DAY, flow=100, valid=True, stale=False):
    prior=DAYS[DAYS.index(day)-1].replace('-','')
    rows=[candle(i,prior) for i in range(200)]
    if day!=DAY:
        rows[0].update(stck_clpr='10300',stck_hgpr='10400')
    daily=d.engulf.daily
    gen=daily.jobs(d,DAYS,day)
    with patch('abc_engulf.time.time',side_effect=[d.start+65]*3+[d.start+67]*10 if day!=DAY else [d.start+65]+[d.start+67]*10):
        try:
            job=next(gen)
            while True:
                if job[0]=='daily_chart':
                    data=dict(output2=[r for r in rows if r['stck_bsop_date']<=job[-1]][:100])
                elif job[0]=='inquire_investor':
                    data=dict(output=[dict(stck_bsop_date=prior,frgn_ntby_qty=flow,orgn_ntby_qty='-5')]) if valid else {}
                else:
                    data=dict(output1=dict(aspr_acpt_hour='090100' if stale else '090107',
                                          askp1=10100,bidp1=10090,askp_rsqn1=50,bidp_rsqn1=50))
                job=gen.send(data)
        except StopIteration:pass
    return daily


def feed(e,d,last=182):
    for i in range(last+1):
        t=d.start+i
        p=10000 if i<30 else 9900 if i<90 else 10100 if i<120 else 10090 if i<130 else 10300
        e.trade(CODE,t,p,i+1,t+.1,flow=FLOW,info=(10000,9900,p+5,p-5,(i+1)*10000,1,1))
        e.sample(t)
    return e.budget.frame(t,e.latest)


class KTest(TestCase):
    def test_body_and_ma(self):
        self.assertTrue(engulf([0,5,12,1,4],[1,4,6,3,5]))
        self.assertFalse(engulf([0,5,12,1,4],[1,5,14,2,8]))
        self.assertFalse(engulf([0,5,12,1,5],[1,4,6,3,5]))
        rows=daily_rows(dict(output2=[candle(i) for i in range(-1,200)]),'20261222')
        self.assertEqual(len(rows),200)
        a=daily_signal(rows,'20261222')
        self.assertTrue(a['pattern'] and a['strong'])
        self.assertIsNone(flow_on({'output':[{'stck_bsop_date':'20261223'}]},'20261222'))
        for v in sorted(rows.values())[:-2]:v[4]=12000
        self.assertFalse(daily_signal(rows,'20261222')['pattern'])
        rows.pop(min(rows))
        with self.assertRaises(ValueError):daily_signal(rows,'20261222')

    def test_daily_and_carry(self):
        e,d=fixture()
        a=run_daily(d)
        self.assertTrue(a.complete)
        for x in a.accounts.values():
            self.assertEqual(x.held['qty'],9)
            self.assertEqual(x.held['cost'],91173)
            self.assertGreater(x.held['buy'],x.held['signal'])
        old=dict(e.budget.result(),closed=True)
        _,dd=fixture('2026-12-24')
        with self.assertRaises(ValueError):dd.engulf.daily.restore(dict(old,closed=False),FUND)
        dd.engulf.daily.restore(old,FUND)
        b=run_daily(dd,'2026-12-24')
        for x in b.accounts.values():
            self.assertIsNone(x.held)
            self.assertEqual(x.balance,100000-91173+9*10090)
            self.assertEqual(x.n,1)
            self.assertEqual(x.sales[0]['why'],'고가 돌파')

    def test_negative_missing_and_stale(self):
        for kwargs in ({'flow':-10},{'valid':False}):
            _,d=fixture()
            a=run_daily(d,**kwargs)
            self.assertIsNotNone(a.accounts['K1'].held)
            self.assertIsNone(a.accounts['K2'].held)
            self.assertEqual(a.flow_missing,int('valid' in kwargs))
        _,d=fixture()
        a=run_daily(d,stale=True)
        self.assertEqual(a.no_quote,1)
        self.assertTrue(all(not x.held for x in a.accounts.values()))

    def test_round_trip_frame_and_close(self):
        e,d=fixture()
        frame=feed(e,d)
        view=json.loads(zlib.decompress(base64.b64decode(frame['deskZ'])))['engulf']
        one=view['minute']['1']
        self.assertEqual(one['n'],1)
        sale=one['sales'][0]
        self.assertEqual([sale[x]-d.start for x in ('signal','buy','decision','sell')],[120,121,180,181])
        self.assertEqual(sale['qty'],9)
        self.assertEqual(one['balance'],100000+9*10295-entry(10095,9))
        self.assertEqual(one['wins'],1)
        self.assertEqual(view['minute']['3']['signals'],0)
        self.assertEqual(view,e.budget.result()['desk']['engulf'])
        self.assertEqual(d.errors,0)

    def test_expired_partial_reset_and_budget(self):
        for width in (60,180,300):
            a=Minute(100000,width,10000)
            def tick(t,p):
                a.tick(CODE,'A',t,p,FLOW,(p,p,p+5,p-5),lambda:False)
            for secs,p in [(0,10100),(width-1,9900),(width,9900),(2*width-1,10100),(2*width,10000)]:
                tick(secs,p)
            self.assertFalse(a.held)
            self.assertIsNotNone(a.pending)
            a.sample(2*width+6)
            self.assertIsNone(a.pending)
            a.reset()
            self.assertFalse(a.bars)
            self.assertFalse(a.buy(dict(signal=2),3,100000,30))
            self.assertEqual(a.blocked,1)
            a.buy(dict(signal=4),5,10000,100)
            a.sample(5+20*width)
            a.quote(6+20*width,9000,1)
            self.assertIsNotNone(a.held)
            a.quote(7+20*width,9000,100)
            self.assertEqual(a.balance,90730)
            self.assertFalse(a.wins)


class IdleTest(IsolatedAsyncioTestCase):
    async def test_stop_on_access_denied(self):
        _,d=fixture()
        class Reject:
            calls=0
            def daily_chart(self,*args):
                self.calls+=1
                raise KisAccessError('denied')
        client=Reject()
        with patch('abc_engulf.asyncio.sleep'),patch('abc_engulf.time.time',return_value=d.start+1):
            for _ in range(2):
                await d.engulf.daily.idle(d,client,DAYS,d.start+90)
        self.assertEqual(client.calls,1)
        self.assertTrue(client.access_denied)
