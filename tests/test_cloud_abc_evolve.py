"""Synthetic market feeds only. Never contacts external services."""
import asyncio
import base64
import copy
import json
import random
import unittest
from unittest.mock import patch
import zlib

import abc_evolve as ev
import abc_momentum as m
from abc_radar import Radar
import cloud_abc as cloud

DAY='2026-12-28'
PRIOR=['2026-12-23','2026-12-24']
START,END=cloud.window(DAY,'am')
C,D='005930','000660'


def benchmark():
    table=[{k:[0,0,0,0] for k in ev.lab.KEYS} for _ in range(3)]
    for key in ev.lab.KEYS:
        table[1][key]=[3,300,-50,0]
    table[1]['B2']=[3,600,-50,0]
    return table


def saved(day):
    start,end=cloud.window(day,'am')
    pre=dict(stamp=start-300,frozen=start-10,rows=[])
    for i,c in enumerate(list(cloud.NAMES)[:10]):
        pre['rows'].append(dict(code=c,flow=0,us=1 if i<5 else -1,issue=0,
                            quotes=[start,10000,start+3600,9800 if i<5 else 10300]))
    evo=dict(bench=benchmark(),error=None,version=ev.VERSION,part='am',ticks=20000,
             duration=end-start,scans=end-start,ready=3000)
    return dict(closed=True,end=end,asof=end-1,desk=dict(sec=end-1,errors=0,
                preopen=pre,evolution=evo))


def fixture(train=True):
    e=cloud.Engine(START,END)
    picks=[dict(code=c,name=cloud.NAMES[c],sector='반도체',price=10000,value=1e10,change=1,
                score=70,foreign=0,institution=0,us=.1 if i<5 else -.1,veto='')
           for i,c in enumerate(list(cloud.NAMES)[:6])]
    d=e.budget.desk=m.Desk(START,END,'am',cloud.NAMES,Radar(dict(stamp=START-200,picks=picks)))
    with patch('time.time',return_value=START-10):
        d.freeze_once(cloud.DAYS)
        with patch('abc_learning.read_session',side_effect=lambda day,part:saved(day)) as read:
            asyncio.run(d.learning.load(DAY,cloud.DAYS if train else [DAY],d,m.Account))
            assert read.call_count==(2 if train else 0)
    return e,d


def emit(e,i,c,p):
    v=(i+1)*2000
    e.trade(c,START+i,p,v,START+i+.1,flow=(110,v//5,4*v//5,100,100),
            info=(9980,9900,p+5,p-5,v*10000,v//4,2))


def trade_case():
    e,d=fixture()
    with patch('abc_evolve.variants',return_value=[(1,0,'ABC')]):
        for i in range(65):
            emit(e,i,C,10000)
            emit(e,i,D,10000 if i<2 else 10300)
            e.sample(START+i)
    return e,d


class EvolveTests(unittest.TestCase):
    def test_prior_only_and_frozen(self):
        e,d=fixture()
        a=d.evolution
        self.assertEqual(a.used,PRIOR)
        self.assertEqual(a.hdays,PRIOR)
        self.assertEqual(a.exits['B']['key'],'B2')
        self.assertEqual(sum(v['changed'] for v in a.rules.values()),15)
        before=copy.deepcopy(a.hrows)
        a.prepare(d,[],START+10,m.Account)
        self.assertEqual(a.hrows,before)
        self.assertEqual(a.hrows[0]['code'],list(cloud.NAMES)[5])
        self.assertNotIn(a.hrows[0]['code'],d.trial.top)
        self.assertFalse(d.learning.used) # absent quote log does not block ABC
        self.assertFalse(a.error)

    def test_no_leakage_late_or_partial(self):
        e,d=fixture(False)
        for fault in ['closed','future','incomplete','error','badtable','partial']:
            a=ev.Evolution(START,END,'am')
            record=saved(PRIOR[0])
            if fault=='closed':record['closed']=False
            if fault=='future':record=saved(DAY)
            if fault=='incomplete':record['asof']-=80
            if fault=='error':record['desk']['errors']=1
            if fault=='badtable':record['desk']['evolution']['bench'][1]['A1']=[-1,0,0,0]
            if fault=='partial':record['desk']['evolution']['scans']=20
            a.prepare(d,[(PRIOR[0],record['end'],record)],START-1,m.Account)
            self.assertEqual(a.skipped,PRIOR[:1])
            self.assertEqual(a.used,[])
        a=ev.Evolution(START,END,'am')
        a.prepare(d,[],START,m.Account)
        self.assertTrue(a.late)
        self.assertIsNone(a.h)

    def test_minimums_and_no_bad_trades(self):
        for v in ([2,500,0,0],[3,500,0,1],[3,-50,-50,0],[3,500,-1200,0],[3,99,0,0]):
            t=benchmark()
            t[1]['A1']=list(v)
            self.assertFalse(ev.plan([t,t])[0]['A1']['changed'])
        self.assertFalse(ev.plan([benchmark()])[0]['C4']['changed'])
        self.assertFalse(ev.plan([])[1]['B']['changed'])

    def test_all_fifteen_separate_and_no_alert_contamination(self):
        e,d=trade_case()
        self.assertFalse(d.evolution.error)
        self.assertEqual(d.errors,0)
        self.assertFalse(e.budget.rows or e.lab.rows or e.recent)
        saved=e.budget.result()['desk']['evolution']
        raw=e.budget.frame(START+64,e.latest)
        live=json.loads(zlib.decompress(base64.b64decode(raw['deskZ'])))['evolution']
        self.assertEqual(saved['accounts'],live['accounts'])
        self.assertNotIn('fills',live)
        self.assertEqual(saved['signals'][1],dict(A=1,B=1,C=1))
        self.assertEqual(set(live['accounts']),set(ev.lab.KEYS))
        for k in 'ABC':
            for j in '12':
                key=k+j
                self.assertEqual(live['accounts'][key]['balance'],102430)
                self.assertEqual(live['lastSales'][key][:5],[START,D,START+1,10030000,9])
            self.assertEqual(live['lastSales'][k+'1'][5],START+61)
            self.assertEqual(live['lastSales'][k+'2'][5],START+3)
            self.assertEqual(live['accounts'][k+'3']['held'],[D,9,START+1])
        self.assertEqual(live['chosen']['B']['n'],1)

    def test_reset_and_expiration(self):
        e,d=fixture()
        with patch('abc_evolve.variants',return_value=[(1,0,'B')]):
            emit(e,0,C,10000)
            emit(e,0,D,10000)
            e.sample(START)
        e.reset()
        emit(e,2,D,10000)
        self.assertEqual(d.evolution.missed,[0,1,0])
        self.assertFalse(d.evolution.labs[0].rows)

    def test_baseline_mirrored_when_untrained(self):
        e,d=fixture(False)
        e.sample(START)
        e.budget.signal(START,D,'ABC')
        emit(e,1,D,120000)
        emit(e,61,D,125000)
        e.sample(START+61)
        data=e.budget.result()['desk']['evolution']
        self.assertEqual(data['accounts'],ev.lab.accounts(e.lab.rows,ev.SEED))
        self.assertEqual(data['accounts']['A1']['blocked'],1)
        self.assertEqual(data['accounts']['A1']['n'],0)
        self.assertEqual(data['hrows'][0]['adjustment'],0)

    def test_h_trade_only_from_learned_top(self):
        e,d=fixture()
        c=d.evolution.hrows[0]['code']
        for i in range(309):
            emit(e,i,c,10000 if i<300 else 10020 if i<307 else 10250)
            e.sample(START+i)
        self.assertEqual(d.evolution.h.cash,101709)
        self.assertEqual(d.trial.books['top'].cash,100000)
        self.assertEqual(d.evolution.h.trades[0]['entry'],START+306)
        self.assertTrue(d.evolution.h.trades[0]['exit']>d.evolution.h.trades[0]['decision'])

    def test_actual_lags_and_flat(self):
        for lag,index in [(2,1),(6,2)]:
            r=random.Random(5)
            moves=[r.uniform(-.002,.002) for _ in range(121)]
            moves[-1]=.002
            moves[-1-lag]=-.002
            a=b=10000
            h=[]
            for i,v in enumerate(moves):
                a*=1+v
                b*=1+(moves[i-lag] if i>=lag else 0)
                h.append((a,b))
            self.assertTrue(any(i==index and side==0 and 'A' in mask for i,side,mask in ev.variants(h,True)))
            self.assertFalse(any(side==1 for i,side,mask in ev.variants(h,False)))
        self.assertEqual(ev.variants([(1,1)]*121,True),[])

    def test_error_does_not_disable_existing(self):
        e,d=fixture()
        with patch.object(d.evolution,'sample',side_effect=RuntimeError):
            e.sample(START)
        self.assertFalse(d.errors)
        self.assertEqual(d.view(START)['evolution']['error'],'RuntimeError')
        self.assertFalse(d.learning.error)
