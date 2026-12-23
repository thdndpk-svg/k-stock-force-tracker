"""M forward only. Synthetic feeds, no subscriptions or broker."""
import base64
import io
import json
import unittest
import zlib
from unittest.mock import patch

import abc_catalyst as m
import abc_events as ev
from abc_momentum import Desk, PRICE
from cloud_abc import Engine, window

DAY='2026-12-24'
PREV='2026-12-23'
START,END=window(DAY,'am')
CODE='005930'
NAME='테스트'
FUND=dict(amount=1000000,since=PREV)


def notice():
    return dict(ev.filing('전일공시',NAME,'단일판매ㆍ공급계약체결','20261223000123',START-48000),seen=START-100)


def frozen(*items,us=None):
    return m.freeze(DAY,PREV,START,START-10,dict(items=items),us)


def fixture(proof=True,part='am'):
    start,end=window(DAY,part)
    e=Engine(start,end)
    e.budget.fund=FUND
    e.budget.part=part
    d=e.budget.desk=Desk(start,end,part,{CODE:NAME},None,FUND['amount'])
    d.kfund=FUND
    d.catalyst=m.Catalyst(DAY,part,START,end,d.capital,
                          (frozen(notice()) if proof else dict(frozen(),feeds=['KIS'])) if part=='am' else None)
    return e,d,d.catalyst


def push(e,i,p,depth=200,buy=7):
    t=e.begin+i
    flow=(118,100+3*i,200+buy*i,200,depth)
    turnover=1000000+500000*i+max(0,i-30)*1500000
    e.trade(CODE,t,p,i+1,t+.1,flow=flow,info=(9900,9900,p+5,p-5,turnover,1,2))
    e.sample(t)


def series(e):
    for i in range(60):push(e,i,10000)
    for i in range(60,64):push(e,i,10050)


class TestCatalyst(unittest.TestCase):
    def test_clock_and_veto(self):
        x=notice()
        self.assertIn(NAME,frozen(x)['names'])
        for bad in (dict(x,seen=START),dict(x,ts=START-70000),dict(x,dateOnly=True)):
            self.assertFalse(frozen(bad)['names'])
        self.assertIsNone(m.freeze(DAY,PREV,START,START,dict(items=[x]),None))
        self.assertIn(NAME,frozen(x,dict(x,caution=True))['veto'])

    def test_explicit_single_stock(self):
        def headline(title,other=''):
            raw=dict(data_dt='20261223',data_tm='175900',iscd1=CODE,iscd2=other,hts_pbnt_titl_cntt=title)
            return dict(ev.korean([raw])[0],seen=START-500)
        self.assertIn(CODE,frozen(headline('목표주가 상향'))['codes'])
        self.assertIn(CODE,frozen(headline('영업이익 21% 증가'))['codes'])
        self.assertFalse(frozen(headline('목표주가 상향','000660'))['codes'])
        for title in ('실적 발표','목표주가 상향 가능성','수주 계약 해지','영업이익 감소'):
            self.assertFalse(frozen(headline(title))['codes'])

    def test_us(self):
        group=dict(latest=PREV,pending=[PREV,3,1],threshold=2,top=[[],[dict(code=CODE,vn=6,va=.1,ve=.2)]])
        raw=dict(updated=DAY+'T07:00+09:00',end=PREV,drivers={'MU':group,'^IXIC':group})
        def read():
            with patch('abc_catalyst.urlopen',return_value=io.BytesIO(json.dumps(raw).encode())):
                return frozen(us=m.reaction(DAY,PREV))
        self.assertEqual([x['src'] for x in read()['codes'][CODE]],['MU'])
        for k,v in [('vn',4),('ve',0),('va',-1)]:
            row=group['top'][1][0]
            with patch.dict(row,{k:v}):self.assertFalse(read()['codes'])
        raw['updated']=DAY+'T09:03+09:00'
        self.assertFalse(read()['codes'])

    def test_entry_settlement_and_wire(self):
        e,d,x=fixture()
        a=x.book
        series(e)
        self.assertIsNotNone(a.pending)
        self.assertIsNone(a.held)
        push(e,64,10050)
        self.assertEqual((a.held['price'],a.held['qty']),(10055,19))
        self.assertEqual(a.held['stop'],9960)
        self.assertGreater(a.held['target'],10055*1.003)
        push(e,65,10400)
        self.assertEqual(a.held['why'],'비용 후 목표 도달')
        push(e,66,10390,1)
        self.assertIsNotNone(a.held)
        push(e,67,10380)
        self.assertIsNone(a.held)
        self.assertEqual(a.balance,1000000+(10375*1000-10055*1003)*19//1000)
        self.assertEqual((a.n,a.wins),(1,1))
        raw=e.budget.frame(d.last,e.latest)
        frame=json.loads(zlib.decompress(base64.b64decode(raw['deskZ'])))['catalyst']
        self.assertNotIn('names',frame.get('screen') or {})
        self.assertEqual(frame['account']['balance'],a.balance)
        self.assertEqual(e.budget.result()['desk']['catalyst']['screen']['day'],DAY)

    def test_no_evidence_only_shadow(self):
        e,d,x=fixture(False)
        series(e)
        self.assertEqual(x.rows[0]['why'],'장전 근거 없음')
        push(e,64,10050)
        push(e,124,10200)
        self.assertFalse(x.signals)
        self.assertFalse(x.book.events)
        self.assertEqual(x.follow['excluded'][:2],[1,1])

    def test_brief_spike_and_fallback(self):
        e,d,x=fixture()
        for i in range(60):push(e,i,10000)
        push(e,60,10050)
        push(e,61,9995)
        for i in range(62,67):push(e,i,10050)
        self.assertFalse(x.signals)
        e,d,x=fixture()
        e.budget.fund=dict(FUND,fallback=True)
        series(e)
        self.assertFalse(x.signals)

    def test_fall_expiry_reset_and_stop(self):
        for action in ('fall','expire','reset','risk','budget'):
            e,d,x=fixture()
            series(e)
            if action=='expire':e.sample(START+69)
            elif action=='reset':d.reset()
            elif action=='risk':
                d.m_flags.add(CODE)
                push(e,64,10050)
            elif action=='budget':
                x.book.balance=10000
                push(e,64,10050)
            else:push(e,64,9990)
            self.assertFalse(x.book.held or x.book.pending)
        e,d,x=fixture()
        series(e)
        push(e,64,10050)
        push(e,65,9930)
        push(e,66,9920)
        self.assertEqual(x.book.events[-1]['why'],'돌파 실패')
        self.assertLess(x.book.balance,x.book.capital)

    def test_rotation_and_pm(self):
        e,d,x=fixture()
        e.sample(START)
        extra='888888'
        row=dict(code=extra,name='관찰',change=3,veto='')
        x.screen['codes'][extra]=[dict(src='KIS',label='전망 상향')]
        x.prioritize(d,[row],START)
        d.ranking=[dict(code='333333',name='상위')]
        self.assertEqual(d.change(PRICE,START+3),(extra,'1'))
        d.ack(PRICE,extra,True,START+4)
        x.book.pending=dict(code=extra)
        self.assertIsNone(d.change(PRICE,START+301))
        x.book.pending=None
        record=e.budget.result()
        _,pm,y=fixture(part='pm')
        pm.carry(record)
        self.assertFalse(y.screen)
        record.update(closed=True)
        pm.carry(dict(record,fund=dict(FUND,since=DAY)))
        self.assertFalse(y.screen)
        pm.carry(record)
        self.assertEqual(y.screen,x.screen)
        self.assertEqual(y.book.balance,FUND['amount'])

    def test_preopen_seed_and_new_warning(self):
        e,d,x=fixture()
        x.screen['names']['예비']=[dict(src='DART',label='자사주 소각')]
        x.seed({'111111':'예비','222222':'주도주'})
        self.assertEqual([r['code'] for r in x.priority(d,START)],['111111'])
        self.assertFalse(x.priority(d,START+100))
        d.m_flags.add('111111')
        self.assertFalse(x.priority(d,START))
        e,d,x=fixture(False)
        x.screen=frozen()
        e.sample(START)
        self.assertIn('미수신',x.status)

    def test_limits_and_hold(self):
        for case in ['loss','count','cool']:
            e,d,x=fixture()
            if case=='loss':x.book.balance=990000
            elif case=='count':x.book.n=6
            else:x.book.cool[CODE]=START
            series(e)
            self.assertFalse(x.signals)
        e,d,x=fixture()
        series(e)
        push(e,64,10050)
        e.sample(END-20)
        self.assertEqual(x.book.held['why'],'구간 종료')
        self.assertEqual(x.book.n,0)
        self.assertEqual(x.book.balance,FUND['amount'])
