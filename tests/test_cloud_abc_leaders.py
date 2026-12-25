"""Generated exchange seconds only. No broker, workflow, or notifications."""
import base64
import json
import zlib
from copy import deepcopy
from datetime import date,timedelta
from unittest import TestCase
from types import SimpleNamespace

import abc_events as ev
import abc_leaders as l
import abc_momentum as momentum
import abc_radar
import abc_catalyst as m
from cloud_abc import Engine, DAYS, window

DAY='2026-12-28'
PREV='2026-12-24'
FUND=dict(amount=100000,since='2026-12-23')
START,END=window(DAY,'am')
CODE='005930'
NAMES={CODE:'삼성전자','000660':'SK하이닉스','005380':'현대차','000270':'기아','105560':'KB금융',
       '055550':'신한지주','042660':'한화오션'}


def make(part='am',frozen=START-3):
    start,end=window(DAY,part)
    e=Engine(start,end)
    b=e.budget
    b.part,b.fund=part,FUND.copy()
    radar=abc_radar.Radar(dict(picks=[]),FUND['amount'])
    b.radar=radar
    d=b.desk=momentum.Desk(start,end,part,NAMES,radar,FUND['amount'])
    d.kfund=b.fund
    screen=dict(since=ev.at(PREV,'153000'),day=DAY,frozen=frozen,feeds=['KIS'],missing=[],
                names={},codes={},veto=[])
    for c in (CODE,'000660','042660'):
        screen['codes'][c]=[dict(src='MU',ts=START-500,**{'date':PREV},label='미국 반응')]
    for c in ('105560','055550'):
        screen['codes'][c]=[dict(src='KIS',ts=START-500,seen=START-450,label='계약·수주')]
    d.catalyst=m.Catalyst(DAY,part,START,end,FUND['amount'],screen)
    news=ev.event('KIS','자동차 관련 투자 확대',START-800,codes=[])
    d.archive=dict(items=[dict(news,seen=START-300)])
    d.breakout=SimpleNamespace(leader_levels={
        c:dict(date='20261224',value=500000000,move=2 if c==CODE else 1,bars=200,
               levels={'전일 고가':10200,'전일 종가':10000,'20일 고가':10500}) for c in NAMES})
    a=d.leaders
    if part=='am':
        a.freeze(d,DAY,START-2,DAYS)
    d.breakout=None
    return e,d,a


def push(e,i,p=10000,depth=100,change=2,lag=0):
    t=e.begin+i
    for c in NAMES:
        px=p if c==CODE else 9900
        q=(9900,9900,px+5,px-5,1000000+i*(4000000 if c==CODE else 3000000),1,2 if c==CODE else change)
        e.trade(c,t,px,i+1,t+.1,flow=(116,100+i*3,200+i*7,depth,depth),info=q)
    e.sample(t+lag)


def signal(e,change=2,lag=0):
    for i in range(60):
        push(e,i,change=change,lag=lag)
    for i in range(60,63):
        push(e,i,10020,change=change,lag=lag)


def fill(e):
    signal(e)
    for i,p in enumerate([10020,10220,10210,10110,10100],63):
        push(e,i,p)


def seal(e):
    e.sample(e.end-1)
    return dict(e.budget.result(),closed=True,asof=e.end-1)


class LeadersTest(TestCase):
    def test_freeze_and_no_backfill(self):
        e,d,a=make()
        rows=a.plan['rows']
        self.assertEqual(len({r['code'] for r in rows}),6)
        for k in l.GROUPS:
            self.assertEqual(sum(r['group']==k for r in rows),2)
        d.archive['items'][0]['seen']=START+1
        d.catalyst.screen['missing']=['MU']
        d.catalyst.screen['codes']['055550'][0]['seen']=START
        d.breakout=SimpleNamespace(leader_levels={r['code']:r for r in rows})
        only=l.shortlist(d,DAY,START-1,PREV)['rows']
        self.assertEqual([r['code'] for r in only],['105560'])
        with self.assertRaises(ValueError):
            l.shortlist(d,DAY,START,PREV)
        self.assertEqual(len(a.plan['rows']),6)

    def test_prior250_no_future(self):
        bars={}
        for i in range(-1,251):
            k=(date.fromisoformat(PREV)-timedelta(days=i)).strftime('%Y%m%d')
            bars[k]=[k,100,500 if i in (-1,250) else 150 if i==249 else 110,90,100,1000]
        levels=l.daily_levels(bars,'20261224')['levels']
        self.assertEqual(levels['250일 고가'],150)
        self.assertEqual(levels['20일 고가'],110)
        self.assertNotIn('250일 고가',l.daily_levels(dict(list(bars.items())[:150]),'20261224')['levels'])
        self.assertIsNone(l.daily_levels(bars,'20270101'))

    def test_independent_exit_trial_and_wire(self):
        e,d,a=make()
        signal(e)
        self.assertFalse(a.error)
        self.assertEqual(a.position['signal'],START+62)
        self.assertNotIn('qty',a.position)
        push(e,63,10020)
        self.assertEqual(a.position['qty'],9)
        push(e,64,10220)
        self.assertEqual(a.position['why'],'다음 저항선')
        push(e,65,10210)
        self.assertEqual(a.balance,100000+l.profit(9,10025,10205))
        self.assertNotIn('exit',a.trades[0]['shadow'])
        push(e,66,10110)
        push(e,67,10100)
        r=a.trades[0]
        self.assertEqual(r['shadow']['pnl'],l.profit(9,10025,10095))
        self.assertEqual(a.balance,100000+r['pnl'])
        self.assertEqual(r['fee'],271)
        live=json.loads(zlib.decompress(base64.b64decode(e.budget.frame(START+67,e.latest)['deskZ'])))
        self.assertEqual(live['leaders']['n'],1)
        self.assertEqual(live['leaders']['balance'],a.balance)
        self.assertEqual(d.errors,0)

    def test_partial_fill_and_crash_guard(self):
        e,d,a=make()
        signal(e)
        push(e,63,10020,depth=1)
        self.assertFalse(a.position)
        self.assertEqual(a.balance,100000)
        e,d,a=make()
        signal(e,-3)
        self.assertEqual(a.mode,'급락')
        self.assertFalse(a.position)
        self.assertFalse(a.trades)

    def test_delayed_ticks_reconnect_and_risk(self):
        e,d,a=make()
        signal(e,lag=1)
        self.assertEqual(a.position['signal'],START+63)
        e.reset()
        self.assertFalse(a.position)
        e,d,a=make()
        signal(e)
        d.pick_risks.add(NAMES[CODE])
        push(e,63,10020)
        self.assertFalse(a.position)
        self.assertEqual(a.balance,100000)

    def test_break_failure_and_cash_guard(self):
        e,d,a=make()
        signal(e)
        push(e,63,10020)
        for i in range(64,67):
            push(e,i,9990)
        self.assertEqual(a.position['why'],'돌파 실패')
        self.assertFalse(a.position['shadow'].get('decision'))
        push(e,67,9980)
        self.assertLess(a.trades[0]['pnl'],0)
        self.assertEqual(a.status[CODE],'재진입 제한')
        e.budget.fund['fallback']=True
        push(e,68)
        self.assertEqual(a.error,'tick')
        self.assertEqual(d.errors,0)

    def test_carry_and_replay(self):
        e,d,a=make()
        fill(e)
        rec=seal(e)
        _,nextdesk,pm=make('pm')
        nextdesk.carry(rec)
        self.assertFalse(pm.error)
        self.assertEqual(pm.balance,a.balance)
        self.assertEqual(pm.plan,a.plan)
        self.assertEqual(pm.view(END,True)['trades'],[])
        self.assertEqual(pm.view(END,False)['n'],1)
        for key in ['pnl','qty','fee']:
            bad=deepcopy(rec)
            bad['desk']['leaders']['trades'][0][key]+=1
            with self.assertRaises(ValueError):
                l.replay(bad,DAY,FUND)
        for bad in [dict(rec,closed=False),dict(rec,asof=END-21),dict(rec,rejected=[CODE])]:
            with self.assertRaises(ValueError):
                l.replay(bad,DAY,FUND)

    def test_active_group_limit_and_failed_break(self):
        e,d,a=make()
        signal(e,change=-1)
        self.assertEqual((a.mode,a.focus),('하락',[CODE]))
        push(e,63,9995,change=-1)
        self.assertFalse(a.position)
        self.assertTrue(a.counts['후속 호가·위험 재검사 탈락'])
        self.assertFalse(l.room(10000,10050))
        self.assertTrue(l.room(10000,None))

    def test_no_signal_without_chart_or_full_three_seconds(self):
        e,d,a=make()
        for i in range(60):
            push(e,i)
        push(e,60,10020)
        push(e,61,10020)
        push(e,62,9990)
        self.assertFalse(a.position)
        d.breakout=SimpleNamespace(leader_levels={})
        result=l.shortlist(d,DAY,START-1,PREV)
        self.assertEqual(result['rows'],[])
        self.assertEqual(result['missing'],7)

    def test_shadow_gap_and_live_position(self):
        e,d,a=make()
        signal(e)
        for i,p in enumerate([10020,10220,10210],63):
            push(e,i,p)
        cash=a.balance
        push(e,72,10110)
        self.assertTrue(a.trades[0]['shadow']['gap'])
        self.assertEqual(a.balance,cash)
        self.assertEqual(a.gaps,0)
        e,d,a=make()
        signal(e)
        push(e,63,10020)
        self.assertEqual(a.view(START+63,False)['mark'][1],10015)
        self.assertIsNone(a.view(START+66,False)['mark'])
        with self.assertRaises(ValueError):
            l.replay(seal(e),DAY,FUND)

    def test_browser_account_review(self):
        from pathlib import Path
        import shutil
        import subprocess
        if not shutil.which('node'):
            self.skipTest('needs node')
        html=(Path(__file__).resolve().parents[1]/'docs/index.html').read_text()
        helper='\n'.join(s for s in html.splitlines() if s.startswith(('const tm=', 'const escQ=', 'const wonQ=', 'const profitQ=')))
        js=helper+'\n'+html[html.index('function leaderReview('):html.index('function paintEdge(')]
        e,d,a=make()
        fill(e)
        am=seal(e)
        e,d,a=make('pm')
        d.carry(am)
        push(e,1)
        pm=seal(e)
        sessions=[dict(r,day=DAY) for r in [am,pm]]
        for s in sessions:
            x=s['desk']['leaders']
            self.assertTrue(x['scans'])
            s['desk']={'leaders':x,'errors':s['desk']['errors'],'sec':s['desk']['sec']}
        code=js+'\nconst rows='+json.dumps(sessions,ensure_ascii=False)+""";
const assert=require('node:assert/strict');
const verdict=(values)=>leaderVerdict(values.map((v,i)=>[Math.floor(i/2)+1,v,v]),10).result;
assert.equal(verdict(Array(10).fill(4)),'유지 후보');
assert.equal(verdict(Array(10).fill(-4)),'제외 후보');
assert.equal(verdict(Array(9).fill(4)),'표본 부족');
assert.equal(verdict([1,1,1,1,1000,-3,-3,-3,-3,-3]),'추가 검증');
assert.equal(verdict([1,1,1,1,-1,-1,-1,-1,-1,-1]),'추가 검증');
const view=()=>paintLeaders(rows,rows[0].day,false,100000,false);
const check=()=>leaderReview(rows,rows[0].day,100000,'2026-12-23');
assert.equal(check().complete,1);
assert.equal(check().tests[1][1].n,1);
assert.equal(check().tests[1][1].delta,990);
assert.equal(check().tests[1][1].result,'표본 부족');
assert(view().includes('다음 저항선'));
assert(view().includes('시황 주도주'));
assert(view().includes('<svg'));
rows[0].desk.leaders.trades[0].shadow.gap=true;
assert.equal(check().unmatched,1);
rows[1].desk.leaders.seed++;
assert.equal(check().skipped,1);
assert(view().includes('검증 보류'));
rows[1].desk.leaders.seed--;
rows[0].desk.leaders.trades[0].pnl++;
assert.equal(check().complete,0);
"""
        subprocess.run(['node'],input=code,text=True,check=True)


class PreopenTest(TestCase):
    def test_bounded_extension(self):
        import asyncio
        from unittest.mock import patch, Mock, AsyncMock
        from abc_breakout import Breakout, prepare
        b=Breakout(START,END,'am',FUND['amount'])
        b.ready=True
        client=Mock(access_denied=False)
        data=[]
        for i in range(280):
            day=(date.fromisoformat(PREV)-timedelta(days=i)).strftime('%Y%m%d')
            data.append(dict(stck_bsop_date=day,stck_oprc=100,stck_hgpr=120 if i==240 else 110,
                             stck_lwpr=90,stck_clpr=100,acml_tr_pbmn=100000))
        def daily(c,start,end):
            return dict(rt_cd='0',output2=[v for v in data if start<=v['stck_bsop_date']<=end][:100])
        client.daily_chart.side_effect=daily
        with patch.object(b,'load',AsyncMock()),patch('abc_radar.read_plan',return_value={}), \
             patch('abc_breakout.asyncio.sleep'),patch('abc_breakout.time.time',return_value=START-360):
            asyncio.run(prepare(b,client,DAY,DAYS,FUND,{CODE:'삼성전자'}))
        self.assertEqual(client.daily_chart.call_count,3)
        self.assertEqual(b.leader_levels[CODE]['levels']['250일 고가'],120)
        self.assertEqual(b.screen[CODE]['close'],100)
