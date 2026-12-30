"""Offline regression scenarios. No live data, orders or notifications."""
import json
import re
import shutil
import subprocess
from datetime import date, timedelta
from pathlib import Path
from unittest import IsolatedAsyncioTestCase, TestCase, skipUnless
from unittest.mock import patch, Mock

import abc_breakout as L
import abc_sector as S
from cloud_abc import DAYS, window
from tests.test_cloud_abc_breakout import fixture, FUND, CODE, push, series, history
from tests.test_cloud_abc_sector import setup, inject, prepare

DAY='2027-01-04'


def candles():
    bars,vols={},{}
    for i in range(127):
        day=(date(2026,12,30)-timedelta(days=126-i)).strftime('%Y%m%d')
        p=8740+10*i
        if i==125:p=9900
        bars[day]=[day,p-10,p+20,p-30,p,100000]
        vols[day]=200 if i==126 else 100
    return bars,vols


class NextSession(IsolatedAsyncioTestCase):
    async def test_load_clock_and_missing_carry(self):
        _,_,b=fixture(day=DAY)
        b.ready=False
        with patch('abc_breakout.read_session') as read:
            await b.load(DAY,DAYS,FUND)
            read.assert_not_called()
        self.assertTrue(b.ready)
        self.assertIn('T',b.accounts)
        self.assertEqual(b.start,S.opening(DAY))
        for day,part in [('2026-12-30','am'),(DAY,'pm'),('2027-01-05','am')]:
            a=L.Breakout(*window(day,part),part,FUND['amount'])
            with patch('abc_breakout.read_session',return_value={}):
                await a.load(day,DAYS,FUND)
            self.assertFalse(a.ready)
        a=L.Breakout(*window(DAY,'am'),'am',FUND['amount'])
        await a.load(DAY,DAYS,dict(FUND,fallback=True))
        self.assertFalse(a.ready)

    async def test_daily_candidate_and_3r_later_fill(self):
        e,d,b=fixture(day=DAY)
        bars,vols=candles()
        self.assertFalse(L.triple(bars,{}))
        self.assertFalse(L.triple(bars,dict.fromkeys(bars,100)))
        client=Mock()
        keys='stck_bsop_date stck_oprc stck_hgpr stck_lwpr stck_clpr acml_tr_pbmn'.split()
        client.daily_chart.side_effect=lambda c,start,end:dict(rt_cd='0',output2=[
            dict(zip(keys,bars[x]),acml_vol=str(vols[x])) for x in sorted(bars,reverse=True) if x<=end][:100])
        with patch('abc_radar.read_plan',return_value={}),patch('abc_breakout.time.time',return_value=b.start-400),patch('abc_breakout.asyncio.sleep'):
            await L.prepare(b,client,DAY,DAYS,FUND,d.names)
        self.assertEqual(b.triples[CODE]['stop'],9870)
        t=b.accounts['T']
        push(e,0,10000)
        self.assertTrue(t.pending)
        self.assertIsNone(t.held)
        push(e,1,10010)
        self.assertEqual(t.held['price'],10015)
        self.assertEqual(t.held['buy'],b.start+1)
        self.assertFalse(b.accounts['L1'].held)
        saved=dict(e.budget.result(),closed=True,asof=b.end-1)
        saved['desk']['sec']=b.end-1
        a=L.Breakout(*window(DAY,'pm'),'pm',FUND['amount'])
        with patch('abc_breakout.read_session',return_value=saved):
            await a.load(DAY,DAYS,FUND)
        self.assertTrue(a.ready)
        self.assertEqual(a.accounts['T'].held,t.held)
        self.assertEqual(a.triple_count,1)
        with self.assertRaises(ValueError):
            a.restore(dict(saved,asof=b.end-50),FUND,DAY,'am')
        push(e,2,10455)
        self.assertEqual(t.held['why'],'위험폭 3배 도달')
        self.assertEqual(t.n,0)
        push(e,3,10445)
        self.assertEqual(t.n,1)
        self.assertEqual(t.balance,1000000+19*(10440*1000-10015*1003)//1000)
        push(e,4,10000)
        self.assertIsNone(t.pending)

    async def test_rank_and_volume_gate(self):
        for avg,expected in [(None,False),(1000000,False),(1000,True)]:
            e,d,b=fixture(day=DAY)
            await b.load(DAY,DAYS,FUND)
            b.screen[CODE]=dict(L.setup(history(),'20261222'),name='테스트',code=CODE,flow=[10,1],avgVol=avg)
            b.screen['123456']=dict(b.screen[CODE],moves=[0,0,None],code='123456')
            b.freeze(DAYS,b.start-10)
            self.assertEqual(b.screen['123456']['line'],0)
            series(e)
            push(e,300,10005)
            push(e,301,10005)
            self.assertEqual(bool(b.accounts['L1'].held),expected)
            self.assertFalse(b.error)


def sector_case():
    e,d,_=setup()
    t=window(DAY,'am')[0]+1800
    d.sector=s=S.Sector(*window(DAY,'am'),'am',d.capital)
    s.configure(DAYS,d.kfund)
    s.highs={CODE:10000}
    d.core.discard(CODE)
    prepare(d,t,True)
    return e,d,s,t


class SectorRevision(TestCase):
    def test_extra_tape_and_exit(self):
        _,d,s,t=sector_case()
        s.sample(d,t)
        self.assertTrue(s.accounts['C']['position'])
        self.assertTrue(s.accounts['A']['position'])
        self.assertEqual(s.view(t,True)['extra'],1)
        self.assertEqual(s.view(t,True)['version'],'D6-2')
        inject(d,t+1,v=101000)
        inject(d,t+2,p=10000,v=102000)
        self.assertEqual(s.accounts['B']['position']['why'],'20일 고가 재이탈')
        self.assertEqual(s.accounts['C']['position']['why'],'눌림 지지 이탈')
        self.assertNotIn('decision',s.accounts['A']['position'])
        inject(d,t+3,p=9990,v=103000)
        self.assertEqual(s.accounts['C']['n'],1)
        self.assertEqual(s.accounts['A']['n'],0)
        self.assertFalse(s.error)
        for a in s.accounts.values():a['position']=None
        s.accounts['B']['position']={'code':'111111'}
        self.assertTrue(d.pinned('111111'))
        self.assertFalse(d.pinned('222222'))

    def test_missing_evidence_or_paused(self):
        for state in ('old','unknown','paused','high'):
            _,d,s,t=sector_case()
            if state=='old':s.flow_time=t-181
            if state=='unknown':s.joint.clear()
            if state=='paused':d.paused.add(CODE)
            if state=='high':s.highs[CODE]=10200
            s.sample(d,t)
            self.assertIsNone(s.accounts['C']['position'])
            self.assertEqual(bool(s.accounts['A']['position']),state!='paused')
        self.assertEqual(S.version('2026-12-30'),'D6-1')

    def test_check_again_at_entry(self):
        _,d,s,t=sector_case()
        s.sample(d,t)
        s.joint.clear()
        inject(d,t+1,v=101000)
        for key in 'CD':
            self.assertIsNone(s.accounts[key]['position'])
            self.assertEqual(s.accounts[key]['cancelled'],1)
        self.assertTrue(s.accounts['B']['position']['qty'])


@skipUnless(shutil.which('node'),'Node.js unavailable')
class Mobile(TestCase):
    def test_scripts_and_reentry(self):
        src=Path('docs/index.html').read_text()
        for script in re.findall(r'<script>(.*?)</script>',src,re.S):
            subprocess.run(['node','--check'],input=script,text=True,check=True)
        script=src[src.index('function firstFillD('):src.index('function dailyD(')]
        subprocess.run(['node','-e',script+"""
const assert=require('assert'),wonQ=String,profitQ=String;
const part=(end,base,cash,qty)=>({end,day:'2026-12-30',closed:true,asof:end-1,desk:{errors:0,sec:end-1},fund:{amount:100000,since:'2026-12-23'},
 fast:{base,cash,open:false,trades:[{code:'005930',buy:10000,sell:10000,signal:end-8,entry:end-7,decision:end-6,exit:end-5,qty,before:base,pnl:-30*qty,balance:cash}]}});
const r=[part(10000,100000,99730,9),part(24700,99730,99460,9)];
const show=()=>firstFillD(r,true,100000);
assert(show().includes('재매수 1건')&&show().includes('차이 270'));
r[1].fast.cash++;
assert(!show().includes('차이'));
"""],check=True)

    def test_new_and_legacy_tabs(self):
        src=Path('docs/index.html').read_text()
        script=src[src.index('let lChoice='):src.index('let kChoice=')]
        e,d,b=fixture(day=DAY)
        b.accounts['T']=L.Paper('T',b.capital)
        b.freeze(DAYS,b.start-1)
        part=dict(day=DAY,desk=dict(breakout=b.view(d,b.start,True)),fund=FUND)
        js="""
const assert=require('assert'),els={},$=k=>els[k]??={value:'',append(){},setAttribute(){}};
const document={createElement:()=>({})},escQ=String,tm=String,wonQ=String,profitQ=String,pc=String;
"""
        subprocess.run(['node','-e',js+script+"""
let row=JSON.parse(require('fs').readFileSync(0,'utf8'));
lChoice='T';
paintBreakout([row],row.day,false);
assert($('lContent').innerHTML.includes('장전 자료 부족')&&!$('lTabT').hidden);
row.day=row.desk.breakout.day='2026-12-30';
row.desk.breakout.version=1;
delete row.desk.breakout.accounts.T;
paintBreakout([row],row.day,false);
assert($('lTabT').hidden&&lChoice==='L4');
"""],input=json.dumps(part),text=True,check=True)
