import asyncio
import unittest
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import patch
import abc_daily as daily
import abc_radar

DAY='2026-12-23'
NEXT='2026-12-24'
DAYS=[DAY, NEXT, '2026-12-28']
FUND=dict(amount=100000,since=DAY)


def session(day,part,start=100000):
    end=daily.session_end(day,part)
    return dict(end=end,closed=True,asof=end-1,fund=dict(FUND),desk=dict(errors=0,sec=end-1),
                fast=dict(base=start,cash=start,open=False,trades=[]))


def trade(rec,event=True,profit=True):
    f=rec['fast']
    t=rec['end']-90
    n=f['cash']*1000//10030000
    pnl=n*(70 if profit else -130)
    r=dict(signal=t,checked=t-1,code='111111',entry=t+1,decision=t+4,exit=t+5,qty=n,
           buy=10000,sell=10100 if profit else 9900,before=f['cash'],pnl=pnl,balance=f['cash']+pnl,
           evidence=dict(points=2 if event else 0,reasons=[dict(points=2,ts=t-4,seen=t-2)]))
    f['trades'].append(r)
    f['cash']+=pnl
    return r


def prepare(day=NEXT,reader=session,fund=FUND):
    radar=abc_radar.Radar({'picks':[]},100000)
    d=SimpleNamespace(part='am',radar=radar,kfund=fund,end=daily.session_end(day,'am'))
    with patch('abc_daily.read_session',side_effect=reader),patch('abc_daily.time.time',return_value=d.end-8110):
        asyncio.run(daily.prepare(d,day,DAYS))
    return radar.daily


def close(rec,day,part,plan):
    for r in rec['fast']['trades']:
        daily.decide(plan,r)
    rec['fast']['daily']=daily.snapshot(plan,rec['fast']['trades'])
    return daily.close(day,part,rec)


class DailyTest(unittest.TestCase):
    def test_freeze_and_rollover(self):
        plan=prepare()
        self.assertEqual([x['day'] for x in plan['history']],[DAY])
        am=session(NEXT,'am')
        trade(am,False,False)
        a=close(am,NEXT,'am',plan)
        self.assertNotIn('groups',am['fast']['daily'])
        self.assertEqual(a['fast']['daily']['result']['skipped'],1)
        self.assertNotIn('next',a['fast']['daily'])
        radar=abc_radar.Radar({'picks':[]},100000)
        self.assertTrue(radar.carry(a))
        self.assertEqual(radar.daily['seed'],100000)
        self.assertEqual(radar.base,98830)
        pm=session(NEXT,'pm',radar.base)
        trade(pm)
        z=close(pm,NEXT,'pm',radar.daily)['fast']['daily']
        self.assertEqual(z['result']['cash'],100630)
        self.assertEqual(z['result']['fees'],270)
        self.assertEqual(z['next'],'event')
        self.assertEqual(z['rule'],a['fast']['daily']['rule'])

    def test_no_future_evidence(self):
        rec=session(DAY,'am')
        r=trade(rec)
        self.assertIsNone(daily.match(r,'prev'))
        r.update(review={'prev':2,'burst':.5})
        self.assertTrue(daily.match(r,'prev'))
        self.assertFalse(daily.match(r,'burst'))
        r['evidence']['reasons'][0]['seen']=r['entry']
        self.assertIsNone(daily.event(r))
        r['checked']=r['entry']
        self.assertIsNone(daily.match(r,'burst'))

    def test_validation(self):
        am=session(DAY,'am')
        trade(am)
        pm=session(DAY,'pm',am['fast']['cash'])
        self.assertEqual(daily.audit(DAY,am,pm,FUND)['groups']['event'][0],1)
        for field in ['asof','end','closed']:
            with self.assertRaises(ValueError):
                daily.audit(DAY,dict(am,**{field:0}),pm,FUND)
        for field in ['open','cash','base']:
            bad=deepcopy(pm)
            bad['fast'][field]=1
            with self.assertRaises(ValueError):
                daily.audit(DAY,am,bad,FUND)
        am['fast']['trades'][0]['pnl']+=1
        with self.assertRaises(ValueError):
            daily.audit(DAY,am,pm,FUND)

    def test_source_failure_and_reset(self):
        self.assertEqual(prepare(reader=lambda *_:None)['error'],'history')
        self.assertEqual(prepare(fund=dict(FUND,fallback=True))['error'],'history')
        self.assertEqual(prepare(fund=dict(FUND,since=NEXT))['history'],[])
        self.assertEqual(daily.previous_days(DAYS[-1],DAYS,FUND),[DAY,NEXT])
        self.assertEqual(daily.carry({},100000)['error'],'morning')

    def test_sample_and_direction(self):
        g=daily.stats([])
        g['prev']=[10,100,10,-50,5]
        row={'groups':g}
        self.assertEqual(daily.recommend([row]),'event')
        self.assertEqual(daily.recommend([row,row]),'prev')
        g['prev'][1]=-10
        self.assertEqual(daily.recommend([row,row]),'event')

    def test_pending_and_missing(self):
        plan=prepare()
        rec=session(NEXT,'am')
        r=trade(rec)
        r.pop('exit')
        daily.decide(plan,r)
        s=daily.snapshot(plan,[r])['result']
        self.assertEqual(s['held'][1],9)
        self.assertEqual(s['count'],0)
        r['accepted']=None
        self.assertEqual(daily.snapshot(plan,[r])['result']['unknown'],1)
        plan['frozen']=r['signal']+1
        daily.decide(plan,r)
        self.assertEqual(plan['error'],'decision')
