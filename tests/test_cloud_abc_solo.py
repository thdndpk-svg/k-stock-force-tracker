"""Synthetic paper feed only. No credentials, network or notifications."""
import base64
import json
from pathlib import Path
import shutil
import subprocess
from unittest import TestCase, skipUnless
import zlib

import abc_events
from abc_momentum import Desk
from abc_solo import RULES
from cloud_abc import Engine, window

DAY = '2026-12-29'
START, END = window(DAY,'am')
CODE = '005930'
FUND = dict(amount=100000,since='2026-12-23')
FLOW = (100,200,800,1000,1000)


def setup(part='am'):
    a,b = window(DAY,part)
    e = Engine(a,b)
    r = e.budget
    r.fund = dict(FUND)
    r.part = part
    d = r.desk = Desk(a,b,part,{CODE:'삼성전자'},None,FUND['amount'])
    d.kfund = r.fund
    d.archive = dict(feeds={k:dict(ok=True) for k in ('DART','KIS')},items=[])
    return e,d,d.solo.books


def freeze(d):
    stamp = START-60
    row = dict(src='MU',date='2026-12-28',n=10,ts=stamp,label='미국 관측')
    d.solo.call('freeze',d,'2026-12-28',stamp+1,dict(stamp=stamp,rows={CODE:[row]},missing=[]))


def news(t):
    return dict(src='KIS',key='news',codes=[CODE],ts=t-10,seen=t,tags=['실적'],catalyst='실적 개선')


def filing(t):
    return dict(src='DART',key='filing',id='filing',name='삼성전자',ts=t-100,seen=t,tags=['계약·수주'])


def emit(d,t,p=10000,v=1,flow=FLOW):
    d.trade(CODE,t,p,v,flow,(p,p,p,p-10,v*p,100,8))


def session():
    e,d,a = setup()
    freeze(d)
    t=START
    d.archive['items'] = [filing(t),news(t)]
    emit(d,t)
    e.sample(t)
    emit(d,t+1,10000,2)
    e.sample(t+1)
    emit(d,t+181,10050,3)
    e.sample(t+181)
    emit(d,t+182,10100,4)
    e.sample(t+182)
    emit(d,END-20,10000,5)
    e.sample(END-20)
    emit(d,END-19,10000,6)
    e.sample(END-19)
    e.sample(END-1)
    return dict(e.budget.result(),day=DAY,closed=True,asof=END-1)


class SeparateMethods(TestCase):
    def test_same_stock_independent_sources_and_exit(self):
        e,d,a=setup()
        freeze(d)
        d.archive['items']=[filing(START+2),news(START)]
        emit(d,START)
        e.sample(START)
        self.assertEqual([k for k in a if a[k].position],['P1','N1'])
        self.assertNotIn('buy',a['N1'].position)
        emit(d,START+1,10000,2)
        e.sample(START+1)
        emit(d,START+2,10000,3)
        e.sample(START+2)
        self.assertEqual(a['F1'].position['seen'],START+2)
        emit(d,START+3,10000,4)
        e.sample(START+3)
        self.assertEqual([a[k].position['qty'] for k in ['P1','F1','N1']],[9,9,9])
        emit(d,START+4,9900,5)
        e.sample(START+4)
        self.assertIn('decision',a['N1'].position)
        self.assertFalse(a['N1'].trades)
        emit(d,START+5,9900,6)
        e.sample(START+5)
        self.assertEqual(a['N1'].balance,100000-9*140)
        self.assertEqual(a['N1'].trades[0]['fee'],270)
        self.assertTrue(all(a[k].balance==100000 and a[k].position for k in ['P1','F1']))
        self.assertIsNone(a['N1'].position)
        self.assertFalse(e.budget.rows)
        snap=json.loads(zlib.decompress(base64.b64decode(e.budget.frame(START+5,{})['deskZ'])))
        self.assertEqual(snap['solo']['accounts']['N1']['n'],1)

    def test_solo_hold_survives_rotation_and_reconnect(self):
        from abc_momentum import PRICE
        for key in RULES:
            with self.subTest(key=key):
                _,d,books=setup()
                code='450080'
                d.ranking=[dict(code=code,name='가상종목')]
                self.assertEqual(d.change(PRICE,START),(code,'1'))
                d.ack(PRICE,code,True,START)
                d.ranking=[dict(code='111111',name='후속종목')]
                a=books[key]
                a.position=dict(code=code,signal=START+239)
                self.assertIsNone(d.change(PRICE,START+240))
                a.position.update(qty=1,entry=START+241,buy=10000,high=9990)
                self.assertIsNone(d.change(PRICE,START+242))
                d.reset()
                self.assertEqual(d.change(PRICE,START+243),(code,'1'))
                d.ack(PRICE,code,True,START+243)
                a.position.update(decision=START+500,why='구간 종료')
                self.assertIsNone(d.change(PRICE,START+501))
                a.tick(START+502,(10000,10000,10000,9990),FLOW,False)
                self.assertIsNone(a.position)
                self.assertEqual(d.change(PRICE,START+503),(code,'2'))

    def test_deadlines_without_quotes_never_fabricate_exit(self):
        for key,seconds in [('R1',300),('P1',1800),('F1',600),('N1',180),('S1',30)]:
            with self.subTest(key=key):
                _,d,books=setup()
                a=books[key]
                a.position=dict(code=CODE,signal=START,qty=1,entry=START+1,buy=10000,high=9990)
                due=START+1+seconds
                a.step(d,due-1,{},set())
                self.assertNotIn('decision',a.position)
                a.step(d,due,{},set())
                self.assertEqual(a.position.get('decision'),due)
                self.assertEqual(a.gaps,2)
                self.assertFalse(a.trades)
                self.assertEqual(a.balance,100000)
                quote=(10000,10000,10000,9990)
                a.tick(due,quote,FLOW,False)
                a.tick(due+1,quote,(*FLOW[:4],0),False)
                self.assertFalse(a.trades)
                a.tick(due+2,quote,FLOW,False)
                self.assertEqual(a.trades[0]['exit'],due+2)
                self.assertEqual(a.balance,99960)
                self.assertIsNone(a.position)

    def test_price_and_flow_do_not_need_events_or_each_other(self):
        e,d,a=setup()
        for i in range(60):
            emit(d,START+i,10000,100*i+1)
        emit(d,START+60,10100,15001)
        e.sample(START+60)
        self.assertEqual([k for k in a if a[k].position],['R1'])
        emit(d,START+61,10100,15002)
        e.sample(START+61)
        emit(d,START+62,10000,15003)
        e.sample(START+62)
        emit(d,START+63,9990,15004)
        e.sample(START+63)
        self.assertEqual(a['R1'].trades[0]['why'],'돌파 실패')
        emit(d,START+68,10020,15200,(100,202,825,100,100))
        e.sample(START+68)
        self.assertEqual([k for k in a if a[k].position],['S1'])
        d.reset()
        self.assertIsNone(a['S1'].position)
        self.assertEqual(len(a['R1'].trades),1)

    def test_no_inference_from_sector_late_or_ambiguous_item(self):
        e,d,a=setup()
        d.archive['items']=[dict(news(START),codes=[]),dict(filing(START),dateOnly=True),
                            dict(news(START),codes=[CODE,'000660']),dict(filing(START),caution=True)]
        d.solo.call('freeze',d,'2026-12-28',START,None)
        emit(d,START)
        e.sample(START)
        self.assertFalse(any(x.position for x in a.values()))
        self.assertTrue(a['P1'].rule.partial)
        d.archive=dict(d.archive,items=[news(START+30)])
        emit(d,START+1,10000,2)
        e.sample(START+1)
        self.assertFalse(a['N1'].position)

    def test_carry_and_single_failure(self):
        r=session()
        row=r['desk']['solo']['accounts']
        self.assertEqual(row['N1']['balance'],100540)
        row['F1']['balance']+=1
        e,d,a=setup('pm')
        d.carry(r)
        self.assertTrue(a['F1'].error)
        self.assertEqual(a['N1'].seed,100540)
        self.assertEqual(a['P1'].seed,row['P1']['balance'])
        d.archive['items']=[news(END)]
        emit(d,END)
        e.sample(END)
        self.assertIsNone(a['N1'].position)
        self.assertFalse(d.solo.error)

    def test_fund_and_missing_morning(self):
        e,d,a=setup('pm')
        d.archive['items']=[news(END)]
        emit(d,END)
        e.sample(END)
        self.assertTrue(all(b.seed is None and not b.position for b in a.values()))
        e,d,a=setup()
        e.budget.fund['fallback']=True
        emit(d,START)
        e.sample(START)
        self.assertTrue(d.solo.error)
        self.assertFalse(d.errors)

    def test_malformed_rule_does_not_block_other_methods(self):
        e,d,a=setup()
        d.archive['items']=[dict(filing(START),tags=None),news(START)]
        emit(d,START)
        e.sample(START)
        self.assertTrue(a['F1'].error)
        self.assertIsNotNone(a['N1'].position)
        self.assertFalse(d.errors)

    @skipUnless(shutil.which('node'),'requires Node')
    def test_screen(self):
        r=session()
        e,d,a=setup('pm')
        d.carry(r)
        emit(d,END+1)
        e.sample(END+1)
        emit(d,e.end-1,v=2)
        e.sample(e.end-1)
        second=dict(e.budget.result(),day=DAY,closed=True,asof=e.end-1)
        html=Path('docs/index.html').read_text()
        script=html[html.index('const soloRules='):html.index('let soloKey=')]
        js="""
const assert=require('assert'),escQ=String,tm=String,profitQ=String,wonQ=String;
const r=JSON.parse(require('fs').readFileSync(0,'utf8'));
function render(k){return soloRender(r,r[0].day,false,100000,true,k)}
for(const k of Object.keys(soloRules))assert(render(k).body.includes(k+' · '));
assert(render('N1').body.includes('540'));
assert(render('N1').body.includes('완료 1일'));
assert(render('S1').body.includes('승률 —'));
r[1].desk.solo.accounts.N1.seed++;
assert(render('N1').buttons.includes('확인 보류'));
assert(render('F1').body.includes('완료 1일'));
"""
        subprocess.run(['node','-e',script+js],input=json.dumps([r,second]),text=True,check=True)
