"""Reproducible D6 paper fixtures. Never contact a live market."""
import asyncio
import base64
import json
import shutil
import subprocess
import zlib
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase, skipUnless
from unittest.mock import patch, AsyncMock

import abc_sector as sector
from tests.test_cloud_abc_leaders import make, CODE, DAY, DAYS, START, END, FUND, window


def setup(part='am'):
    e,d,_=make(part)
    s=d.sector
    s.configure(DAYS,FUND)
    s.highs={CODE:10000}
    return e,d,s


def inject(d,t,p=10010,depth=100,v=100000):
    q=(9800,9800,p+5,p-5,10**9+v*10000,1,16)
    d.trade(CODE,t,p,v,(180,v//4,3*v//4,depth,depth),q)


def prepare(d,t,dip=False,offset=0):
    for i in range(61):
        price=10010 if i==60 else 9990
        if dip and i==25:price=10060
        if dip and i==37:price=9950
        inject(d,t-60+i,price,v=offset+10000+500*i+max(0,i-50)*800)
    d.sector.rank_time=d.sector.flow_time=t
    d.sector.top={CODE:dict(name='삼성전자',sector='반도체',count=3,value=10**10)}
    d.sector.joint={CODE:[101,202]}


def seal(e,d):
    t=d.end-1
    d.last=t
    d.sector.sample(d,t)
    return dict(e.budget.result(),closed=True,asof=t)


class D6(TestCase):
    def test_leader_definitions(self):
        rows=[dict(name=n,code=c,change_rate=5,trading_value=v)
              for n,c,v in [('삼성전자',CODE,100),('한미반도체','042700',45),('SK하이닉스','000660',90)]]
        self.assertFalse(sector.leaders(rows[:2]+rows[:1]))
        self.assertEqual(list(sector.leaders(rows)),[CODE])
        rows[1]['change_rate']=4.99
        self.assertFalse(sector.leaders(rows))

    def test_seven_and_fill_order(self):
        e,d,s=setup()
        t=START+1800
        prepare(d,t,True)
        s.sample(d,t)
        self.assertEqual(''.join(k for k,a in s.accounts.items() if a['position']),'ABCDEF')
        a=s.accounts['B']
        inject(d,t,10010)
        self.assertNotIn('entry',a['position'])
        inject(d,t+1,v=101000)
        self.assertEqual(a['position']['qty'],9)
        inject(d,t+2,10300,v=102000)
        self.assertEqual(a['n'],0)
        inject(d,t+3,10200,depth=1,v=103000)
        self.assertEqual(a['n'],0)
        inject(d,t+4,10200,v=104000)
        pnl=9*(10195*1000-10015*1003)//1000
        self.assertEqual((a['n'],a['wins'],a['balance']),(1,1,100000+pnl))
        self.assertEqual(a['fees'],9*(10195-10015)-pnl)
        r=a['trades'][0]
        self.assertEqual([r[i]-t for i in ('signal','entry','decision','exit')],[0,1,2,4])
        wire=e.budget.frame(t+4,e.latest)['deskZ']
        v=json.loads(zlib.decompress(base64.b64decode(wire)))['sector']
        self.assertEqual(v['accounts']['B']['balance'],a['balance'])
        self.assertFalse(s.error)
        am=seal(e,d)
        _,pm,w=setup('pm')
        pm.carry(am)
        self.assertTrue(w.ready)
        self.assertEqual(w.accounts['B']['seed'],a['balance'])
        self.assertEqual(w.highs[CODE],10000)
        self.assertEqual(w.accounts['F']['focus'],CODE)
        am['desk']['sector']['accounts']['B']['trades'][0]['pnl']+=1
        bad=setup('pm')[2]
        bad.restore(am,FUND)
        self.assertTrue(bad.accounts['B']['blocked'])
        self.assertFalse(bad.accounts['C']['blocked'])

    def test_stale_future_risk_and_no_substitution(self):
        e,d,s=setup()
        t=START+1799
        prepare(d,t)
        d.catalyst.screen['codes'][CODE][0]['ts']=t+10
        s.flow_time=t-181
        s.sample(d,t)
        for k in 'ACDEFG':self.assertFalse(s.accounts[k]['position'])
        self.assertTrue(s.accounts['B']['position'])
        s.top={'123456':{}}
        s.sample(d,t+1)
        self.assertIn('수집 밖',s.accounts['A']['wait'])
        d.paused.add(CODE)
        inject(d,t+2)
        self.assertEqual(s.accounts['B']['cancelled'],1)
        self.assertFalse(s.accounts['B']['position'])
        self.assertFalse(s.error)

    def test_failure_isolation(self):
        e,d,s=setup()
        t=START+2000
        prepare(d,t,True)
        s.sample(d,t)
        s.reset()
        self.assertFalse(any(a['position'] for a in s.accounts.values()))
        _,pm,w=setup('pm')
        am=seal(e,d)
        w.restore(dict(am,closed=False),FUND)
        self.assertFalse(w.ready)
        w.restore(am,dict(FUND,since=DAY))
        self.assertFalse(w.ready)
        w.restore(am,dict(FUND,fallback=True))
        self.assertFalse(w.ready)
        w.restore(am,FUND)
        self.assertTrue(w.ready)

    def test_new_wave_same_stock_and_stop(self):
        e,d,s=setup()
        t=START+2200
        prepare(d,t,True)
        e.sample(t)
        a=s.accounts['F']
        inject(d,t+1)
        inject(d,t+2,9900,v=100100)
        inject(d,t+3,9890,v=100200)
        self.assertLess(a['balance'],s.amount)
        self.assertEqual(a['trades'][0]['why'],'손절')
        prepare(d,t+80,True,120000)
        e.sample(t+80)
        self.assertEqual(a['signals'],2)
        self.assertEqual(a['position']['code'],CODE)
        self.assertEqual(s.accounts['C']['signals'],1)
        self.assertFalse(s.error)
        self.assertFalse(d.errors)

    def test_day_cap_and_expiry(self):
        e,d,s=setup()
        t=START+2200
        prepare(d,t,True)
        s.accounts['F']['balance']=97000
        s.accounts['D']['n']=sector.MAX_SALES
        s.sample(d,t)
        for k in 'DF':self.assertIsNone(s.accounts[k]['position'])
        inject(d,t+4)
        self.assertEqual(s.accounts['A']['cancelled'],1)
        self.assertIsNone(s.accounts['A']['position'])
        s.sample(d,t+7)
        self.assertFalse(s.eligible)

    def test_g_carry_actual_next_session(self):
        e,d,s=setup()
        ep,dp,pm=setup('pm')
        pm.restore(seal(e,d),FUND)
        t=pm.end-500
        prepare(dp,t)
        pm.sample(dp,t)
        inject(dp,t+1)
        inject(dp,t+2,9500,v=101000)
        g=pm.accounts['G']
        self.assertTrue(g['position']['qty'])
        self.assertNotIn('decision',g['position'])
        self.assertEqual(g['n'],0)
        record=seal(ep,dp)
        day=DAYS[DAYS.index(DAY)+1]
        start,end=window(day,'am')
        a=sector.Sector(start,end,'am',100000)
        prior=a.configure(DAYS,FUND)
        with patch('abc_sector.read_session',return_value=record) as read:
            asyncio.run(a.overnight(prior,FUND))
            read.assert_called_once_with(DAY,'pm')
        self.assertTrue(a.accounts['G']['position'])
        a.sample(d,start+300)
        for ts,n in [(300,0),(301,1)]:
            a.tick(d,CODE,start+ts,10200,(1,1,1,300,300),(9900,9900,10205,10195,1,1,4))
            self.assertEqual(a.accounts['G']['n'],n)
        self.assertEqual(a.accounts['G']['balance'],100000+9*(10195000-10015*1003)//1000)
        self.assertEqual(g['n'],0)
        record['desk']['sector']['accounts']['G']['position']['qty']+=1
        b=sector.Sector(start,end,'am',100000)
        b.configure(DAYS,FUND)
        with patch('abc_sector.read_session',return_value=record),patch('abc_sector.asyncio.sleep',new=AsyncMock()):
            asyncio.run(b.overnight(prior,FUND))
        self.assertTrue(b.accounts['G']['blocked'])
        self.assertFalse(b.accounts['A']['blocked'])

    def test_market_lists_are_separate_and_read_only(self):
        e,d,s=setup()
        calls=[]
        def flow(investor):
            calls.append(investor)
            return dict(rt_cd='0',output=[dict(stck_shrn_iscd=CODE,frgn_ntby_qty='123',orgn_ntby_qty='7')])
        def rank(**kwargs):
            return dict(rt_cd='0',output=[dict(mksc_shrn_iscd=CODE,hts_kor_isnm='삼성전자',prdy_ctrt='6')])
        client=SimpleNamespace(volume_rank=rank,foreign_institution_total=flow)
        with patch('abc_sector.time.time',return_value=START+40),patch('abc_sector.asyncio.sleep',new=AsyncMock()):
            asyncio.run(sector.poll(d,client,START+100))
            self.assertEqual(s.joint,{CODE:[123,7]})
            self.assertEqual(s.flow_time,START+40)
            client.access_denied=True
            asyncio.run(sector.poll(d,client,START+100))
            self.assertEqual(calls,['1','2'])

    @skipUnless(shutil.which('node'),'Node.js unavailable')
    def test_mobile_comparison(self):
        e,d,s=setup()
        t=START+1800
        prepare(d,t,True)
        d.last=t
        s.sample(d,t)
        inject(d,t+1)
        part=dict(e.budget.result(),day=DAY,sec=t)
        source=Path('docs/index.html').read_text()
        script=source[source.index('function paintSector('):source.index('function paintForeign(')]
        js="""
const assert=require('assert'),escQ=s=>String(s).replaceAll('<','&lt;'),tm=String,wonQ=String,profitQ=String;
const r=JSON.parse(require('fs').readFileSync(0,'utf8'));
const a=r.desk.sector.accounts;
const show=(sort='net',all=false)=>paintSector([r],r.day,true,100000,false,all,sort);
assert(show().includes('삼성전자 9주'));
assert(!show().includes('1위'));
for(const k of 'ABCDEF')a[k].position=null;
Object.assign(a.A,{n:3,wins:1,balance:101000,wait:'<unsafe>'});
Object.assign(a.B,{n:1,wins:1,balance:100500});
Object.assign(a.C,{n:2,wins:1,balance:101000});
Object.assign(a.F,{n:1,wins:0,balance:99000});
assert(show().includes('1위 D6-A')&&show().includes('1위 D6-C')&&show().includes('3위 D6-B'));
assert(show('win').includes('1위 D6-B'));
assert(!show().includes('<unsafe>'));
assert(!show('net',true).includes('1위'));
a.A.gaps=1;
assert(!show().includes('1위 D6-A'));
"""
        subprocess.run(['node','-e',script+js],input=json.dumps(part),text=True,check=True)
