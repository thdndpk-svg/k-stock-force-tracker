"""Deterministic test quotes, never published as market records."""
import asyncio
import base64
from copy import deepcopy
from datetime import datetime,date
import json
from unittest import TestCase
from unittest.mock import patch
import zlib

import abc_catalyst as m
import abc_daily
import abc_edge as edge
import abc_events as events
import abc_momentum as momentum
import abc_radar
from cloud_abc import Engine,window,DAYS

DAY='2026-12-28'
PREV='2026-12-24'
FUND=dict(amount=100000,since='2026-12-23')
BEGIN,END=window(DAY,'am')
CODE='042510'


def fixture(part='am',proof=True,lag=0):
    t,end=window(DAY,part)
    e=Engine(t,end)
    e.budget.fund=FUND.copy()
    e.budget.part=part
    radar=abc_radar.Radar(dict(picks=[]),FUND['amount'])
    d=e.budget.desk=momentum.Desk(t,end,part,{CODE:'라온시큐어'},radar,FUND['amount'])
    d.kfund=e.budget.fund
    if proof:
        now=datetime.fromtimestamp(t-10,events.KST)
        d.refresh_events(now,DAYS,{'KIS':[events.event('KIS','사이버 보안 투자 확대',t-100,codes=[])]})
    if part=='am':d.edge.start(DAY,FUND,t-5,{},[])
    return e,d,d.edge


def push(e,i,p,depth=100,lag=0,buy=7):
    t=e.begin+i
    q=(9900,9900,p+5,p-5,1000000+i*2000000,1,2)
    e.trade(CODE,t,p,i+1,t+.2,flow=(116,100+i*3,200+i*buy,depth,depth),info=q)
    e.sample(t+lag)


def start(e,lag=0):
    for i in range(60):push(e,i,10000,lag=lag)
    for i in range(60,63):push(e,i,10050,lag=lag)


def complete(e):
    start(e)
    push(e,63,10050)
    push(e,64,10200)
    push(e,65,10110)
    push(e,66,10100)


def closed(e):
    e.sample(e.end-1)
    return dict(e.budget.result(),closed=True,asof=e.end-1)


class EdgeTest(TestCase):
    def test_quotes_spread_trailing_and_wire(self):
        e,d,x=fixture()
        start(e)
        self.assertEqual(x.position['group'],'업종')
        self.assertEqual(x.position['signal'],BEGIN+62)
        self.assertNotIn('qty',x.position)
        push(e,63,10050)
        self.assertEqual((x.position['qty'],x.position['buy']),(9,10055))
        push(e,64,10200)
        push(e,65,10110)
        self.assertEqual(x.position['why'],'수익 추적')
        self.assertFalse(x.trades)
        push(e,66,10100)
        self.assertEqual(x.balance,100000+9*(10095*1000-10055*1003)//1000)
        self.assertEqual(x.balance,x.pairedBalance)
        frame=e.budget.frame(BEGIN+66,e.latest)
        live=json.loads(zlib.decompress(base64.b64decode(frame['deskZ'])))
        self.assertEqual(live['edge']['balance'],x.balance)
        self.assertEqual(live['edge']['n'],1)
        self.assertEqual(d.errors,0)

    def test_distinct_exchange_seconds_and_lag(self):
        e,d,x=fixture()
        start(e,1)
        self.assertEqual(x.position['signal'],BEGIN+63)
        push(e,63,10050,lag=1)
        self.assertNotIn('qty',x.position)
        push(e,64,10050,lag=1)
        self.assertEqual(x.position['entry'],BEGIN+64)

    def test_missing_and_direct_and_risk(self):
        e,d,x=fixture(proof=False)
        start(e)
        self.assertIsNone(x.position)
        self.assertGreater(x.counts['연관 근거 미확인'],0)
        event=events.event('KIS','보안주 동향',BEGIN+40,codes=[CODE])
        d.archive={'items':[dict(event,seen=BEGIN+60)]}
        self.assertEqual(edge.reason(d,CODE,BEGIN+59),(None,None))
        self.assertEqual(edge.reason(d,CODE,BEGIN+60)[0],'직접')
        self.assertFalse(events.index(d.archive)[1])
        d.m_flags.add(CODE)
        self.assertEqual(edge.reason(d,CODE,BEGIN+60)[0],'제외')

    def test_cancel_and_reconnect(self):
        e,d,x=fixture()
        start(e)
        push(e,63,10050,depth=1)
        self.assertIsNone(x.position)
        self.assertEqual(x.balance,100000)
        e,d,x=fixture()
        start(e)
        e.reset()
        self.assertIsNone(x.position)
        e,d,x=fixture()
        start(e)
        push(e,63,10050)
        e.reset()
        self.assertTrue(x.position['qty'])
        self.assertEqual(x.gaps,1)
        with self.assertRaises(ValueError):
            edge.verify(closed(e),DAY,'am',FUND,100000,100000)

    def test_weak_must_persist(self):
        e,d,x=fixture()
        start(e)
        push(e,63,10050)
        for i in (64,65,66):
            t=BEGIN+i
            x.mark=[t,9999,-1]
            d.state={CODE:dict(share=25)}
            x.sample(d,t)
            self.assertEqual('decision' in x.position,i==66)
        push(e,67,10000)
        self.assertLess(x.balance,100000)
        self.assertEqual(len(x.trades),1)
        for i in range(68,400):push(e,i,10000)
        for i in range(400,403):push(e,i,10050)
        self.assertIsNone(x.position)

    def test_audit_carry_no_replay(self):
        e,d,x=fixture()
        complete(e)
        rec=closed(e)
        pm,desk,y=fixture('pm')
        desk.carry(rec)
        self.assertEqual(y.seed,x.balance)
        self.assertEqual(len(y.prior),1)
        b=closed(pm)
        self.assertEqual(len(edge.audit(DAY,rec,b,FUND)),1)
        mutated=deepcopy(rec)
        mutated['desk']['edge']['trades'][0]['pnl']+=1
        for bad in (mutated,dict(rec,closed=False),dict(rec,asof=END-60),dict(rec,fund=dict(FUND,fallback=True))):
            with self.assertRaises(ValueError):edge.audit(DAY,bad,b,FUND)
        nxt='2026-12-29'
        day2=fixture()[1]
        day2.edge=edge.Edge('am',100000,window(nxt,'am')[1])
        with patch('abc_daily.read_session',side_effect=lambda k,p: (rec if p=='am' else b) if k==DAY else {}),patch('abc_daily.time.time',return_value=window(nxt,'am')[0]-10):
            asyncio.run(abc_daily.prepare(day2,nxt,DAYS))
        self.assertEqual(day2.edge.plan['used'],[DAY])

    def test_group_control_and_skip(self):
        g=dict(group='업종',qty=1,buy=10000,pnl=-40)
        history={'2026-12-28':[g]*3,'2026-12-29':[g]*2}
        self.assertEqual(edge.learn(history)[1],['업종'])
        self.assertFalse(edge.learn({'2026-12-28':[g]*20})[1])
        _,_,x=fixture('pm')
        x=edge.Edge('am',100000,END)
        with self.assertRaises(ValueError):x.start(DAY,FUND,BEGIN,history,[])
        e,d,x=fixture()
        x.plan['blocked']=['업종']
        complete(e)
        self.assertEqual(x.pairedBalance,100000)
        self.assertNotEqual(x.balance,100000)
        self.assertEqual(x.trades[0]['pairedQty'],0)

    def test_daily_stop(self):
        for vals in ([-10,-10],[1]*6,[-2000]):
            e,d,x=fixture()
            x.trades=[dict(exit=BEGIN-301,pnl=v,code='000001',pairedQty=1,fee=1) for v in vals]
            x.balance+=sum(vals)
            start(e)
            self.assertIsNone(x.position)
            self.assertEqual(x.wait,'당일 신규 진입 중지')

    def test_us_closed_only(self):
        stale=dict(updated='2026-12-24T17:01+09:00',end=PREV,drivers={'NVDA':{'latest':'2026-12-23','threshold':2,'top':[[],[]]}})
        now=datetime.fromtimestamp(BEGIN-100,events.KST)
        bars={date(2026,12,23):(100,100),date(2026,12,24):(100,104)}
        with patch('us_reaction.yahoo',return_value=bars):
            new=m.overnight(stale,DAY,PREV,now)
            self.assertEqual(new['drivers']['NVDA']['pending'],(PREV,4.0,1))
            self.assertEqual(new['rebuilt'],['NVDA'])
            self.assertNotIn('pending',stale['drivers']['NVDA'])
            self.assertIs(m.overnight(stale,DAY,PREV,now.replace(hour=10)),stale)
        with patch('us_reaction.yahoo',side_effect=TimeoutError):
            self.assertIs(m.overnight(stale,DAY,PREV,now),stale)

    def test_depth_cannot_change_control(self):
        e,d,x=fixture()
        x.pairedBalance=200000
        start(e)
        push(e,63,10050,depth=10)
        self.assertEqual(x.position['qty'],9)
        self.assertEqual(x.position['pairedQty'],0)
        self.assertIn('pairedMiss',x.position)
        push(e,64,9950)
        push(e,65,9920)
        self.assertEqual(x.view(BEGIN+65,True)['pairedMiss'],1)
        self.assertLess(x.balance,100000)

    def test_missing_history_fallback_and_incident(self):
        x=edge.Edge('am',100000,END)
        with self.assertRaises(ValueError):x.start(DAY,dict(FUND,fallback=True),BEGIN,{},[])
        e,d,x=fixture(proof=False)
        item=events.event('KIS','해킹 사고 발생',BEGIN,codes=[CODE])
        d.archive={'items':[dict(item,seen=BEGIN)]}
        self.assertEqual(edge.reason(d,CODE,BEGIN+1),(None,None))
        d.kfund=dict(FUND,fallback=True)
        x.call('sample',d,BEGIN+2)
        self.assertEqual(x.error,'sample')
        self.assertEqual(d.errors,0)
