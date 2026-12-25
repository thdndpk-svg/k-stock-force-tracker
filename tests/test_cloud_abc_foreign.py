"""No network or orders. Deterministic quotes and public filing fixtures."""
import asyncio
import base64
from copy import deepcopy
import json
from pathlib import Path
import re
import shutil
import subprocess
from unittest import TestCase
from unittest.mock import patch, AsyncMock
import zlib

import abc_foreign as f
import abc_global_flow as g
import abc_events
from tests.test_cloud_abc_leaders import CODE, START, DAY, DAYS, make, signal, fill, push, seal


def broker(i=50,buy=500,sell=100):
    return f.member(dict(output=dict(glob_total_shnu_qty=str(buy),glob_total_seln_qty=str(sell),
        glob_ntby_qty=str(buy-sell),shnu_mbcr_glob_yn_1='Y',shnu_mbcr_name1='테스트 창구',total_shnu_qty1=100,
        shnu_mbcr_name2='기타',shnu_mbcr_glob_yn_2='N')),START+i)


def start():
    e,d,_=make()
    a=d.foreign
    d.global_data={'sec13':dict(seen=START-30,delta={'MU':120}),
                   'congress':dict(seen=START-40,counts={'MU':[2,1]})}
    a.freeze(d,DAY,START-2,DAYS)
    for c in d.names:a.samples[c]=[broker(20,300),broker()]
    return e,d,a


def portfolio(day,units=10000,shares=100):
    return dict(date=day,units=units,seen=START-100,rows={CODE:[shares,5,'기업']})


class ForeignTests(TestCase):
    def test_share_normalization(self):
        old=portfolio('2026-12-22')
        now=portfolio('2026-12-23',12000,120)
        self.assertFalse(g.changes(old,now)[CODE]['up'])
        now['rows'][CODE][0]=128
        self.assertTrue(g.changes(old,now)[CODE]['up'])
        self.assertFalse(g.changes(old,old))
        now['rows'][CODE][0]=256
        self.assertFalse(g.changes(old,now))
        self.assertFalse(g.changes(None,now))
        self.assertFalse(g.freeze({'ewy':now},START-101))

    def test_csv(self):
        raw=('iShares MSCI South Korea ETF\nFund Holdings as of,"Dec 23, 2026"\nShares Outstanding,"150,000.00"\n'
             'Ticker,Asset Class,Location,Quantity,Weight (%),Name\n'+
             ''.join(f'{n:06d},Equity,Korea (South),"1,100.00",5,SAMPLE\n' for n in range(20))).encode()
        self.assertEqual(g.ewy(raw,DAY)['rows']['000001'][0],1100)
        with self.assertRaises(ValueError):g.ewy(raw,'2026-12-23')
        with self.assertRaises(ValueError):g.ewy(raw[:150],DAY)

    def test_filing_timestamps(self):
        row=dict(eventId='a',ticker='MU',action='purchase',assetTypeCode='ST',supersededAt=None,
                 availableAt='2026-12-20T04:59:59')
        rows=[row,row,dict(row,eventId='b',supersededAt='2026-12-21T01:00:00Z'),
              dict(row,eventId='c',assetDescription='call option')]
        feed=json.dumps(dict(rows=[dict(row=x) for x in rows],num_rows_total=len(rows)))
        self.assertEqual(g.political(feed,START)['counts']['MU'],[1,0])
        with self.assertRaises(ValueError):g.political(feed,START-15*86400)

    def test_13f_excludes_options(self):
        item='<infoTable><cusip>{}</cusip><sshPrnamt>13</sshPrnamt><sshPrnamtType>SH</sshPrnamtType>{}</infoTable>'
        body=''.join(item.format(k,'') for k in g.US)+item.format('595112103','<putCall>Put</putCall>')
        self.assertEqual(g.parse13(('<root>'+body+'</root>').encode())['MU'],13)
        with self.assertRaises(ValueError):g.parse13(b'<root/>')

    def test_dart_institution_only(self):
        raw="""<tr><td>16:09</td><td>기업</td><td><a href="?rcpNo=20261224000001">주식등의 대량보유상황보고서</a></td><td>BlackRock Fund Advisors</td></tr>"""
        self.assertEqual(abc_events.dated(raw.encode(),'2026-12-24')[0]['manager'],'BlackRock')
        self.assertNotIn('manager',abc_events.dated(raw.replace('BlackRock Fund Advisors','개인').encode(),'2026-12-24')[0])

    def test_past_not_today(self):
        x=f.history(dict(output=[dict(stck_bsop_date='202612'+str(n),frgn_ntby_qty=5) for n in [22,23,24,28]]),'20261224')
        self.assertEqual(x['sums'],[15,None,None])
        self.assertRaises(ValueError,f.history,{'output':[]},'20261224')

    def test_stale_or_incomplete(self):
        self.assertEqual(broker()['bids'],[['테스트 창구',100]])
        for pair in ([],[broker()],[broker(10),broker(200)],[broker(50),broker(52)],[broker(4),broker(12,200)]):
            self.assertIsNone(f.trend(pair,START+200))
        self.assertIsNone(f.trend([broker(10),broker(20)],START+19))
        self.assertFalse(f.eligible(f.trend([broker(10),broker(20,500,150)],START+21)))

    def test_no_lookahead(self):
        e,d,a=start()
        a.samples[CODE]=[broker(10,200),broker(63)]
        fill(e)
        self.assertEqual(len(d.leaders.trades),1)
        self.assertFalse(a.trades)
        self.assertIsNone(a.log[0]['flow'])
        self.assertEqual(a.balance,100000)

    def test_settle_wire_and_carry(self):
        e,d,a=start()
        fill(e)
        self.assertFalse(a.error)
        x=a.trades[0]
        self.assertEqual(x['labels'],dict(sec13=True,congress=True,ewy=None))
        self.assertEqual(x['pnl'],(9*(10205*1000-10025*1003))//1000)
        self.assertEqual(a.balance,d.leaders.balance)
        wire=e.budget.frame(a.sec,e.latest)['deskZ']
        self.assertEqual(json.loads(zlib.decompress(base64.b64decode(wire)))['foreign']['balance'],a.balance)
        am=seal(e)
        _,pm,_=make('pm')
        pm.carry(am)
        self.assertEqual(pm.foreign.seed,a.balance)
        _,bad,_=make('pm')
        am['desk']['foreign']['trades'][0]['pnl']+=1
        bad.carry(am)
        self.assertTrue(bad.foreign.error)
        self.assertFalse(bad.leaders.error)

    def test_reversal_does_not_change_original(self):
        e,d,a=start()
        signal(e)
        push(e,63,10020)
        a.samples[CODE].append(broker(64,500,700))
        push(e,64,10020)
        self.assertEqual(a.position['why'],'외국계 순매도 전환')
        push(e,65,10010)
        self.assertTrue(d.leaders.position)
        self.assertEqual(a.trades[0]['exit'],START+65)
        self.assertLess(a.balance,100000)

    def test_probe_independent(self):
        e,d,_=make()
        old=portfolio('2026-12-22')
        new=portfolio('2026-12-23',10000,102)
        new['seen']=START-10
        d.global_data={'old':old,'ewy':new}
        d.foreign.freeze(d,DAY,START-2,DAYS)
        for i in range(61):push(e,i)
        v=d.foreign.probes[CODE]
        self.assertNotIn('gap',v)
        self.assertLess(v['out']['60'][2],0)
        self.assertEqual(d.foreign.balance,100000)
        push(e,80)
        self.assertTrue(v['gap'])

    def test_access_rejection_stops(self):
        e,d,a=start()
        from kis_client import KisAccessError
        class Client:
            def inquire_investor(self,c):raise KisAccessError('denied')
        cli=Client()
        with patch('abc_foreign.asyncio.sleep',new=AsyncMock()),patch('abc_foreign.time.time',return_value=START+10):
            asyncio.run(f.poll(d,cli,START+80))
        self.assertTrue(cli.access_denied)
        self.assertTrue(a.stop)

    def test_live_and_closed_render(self):
        if not shutil.which('node'):self.skipTest('needs node')
        e,d,a=start()
        fill(e)
        am=seal(e)
        e,d,_=make('pm')
        d.carry(am)
        push(e,1)
        for c in d.names:d.foreign.samples[c]=[broker(9000,200),broker(9010)]
        pm=seal(e)
        for r in (am,pm):
            r['day']=DAY
            r['desk']={k:r['desk'][k] for k in ('names','sec','foreign','leaders','errors')}
        html=(Path(__file__).resolve().parents[1]/'docs/index.html').read_text()
        helper='\n'.join(s for s in html.splitlines() if s.startswith(('const tm=', 'const escQ=', 'const wonQ=', 'const profitQ=')))
        src=helper+'\n'+html[html.index('function foreignStudy('):html.index('function paintLeaders(')]
        js=src+'\nconst rows='+json.dumps([am,pm],ensure_ascii=False)+""";
const assert=require('node:assert/strict');
const day=rows[0].day, view=()=>paintForeign(rows,day,false,100000,false);
const study=()=>foreignStudy(rows,day,100000,rows[0].fund.since);
assert.equal(study().verdict.days,1);
assert.equal(study().labels.sec13[1].length,1);
assert(view().includes('1,349원'));
assert(view().includes('표본 부족'));
assert(view().includes('D4 − D3'));
assert(view().includes('<svg'));
assert(paintForeign([],'2026-12-24',false,100000,false).includes('이전 날짜'));
rows[0].desk.foreign.trades[0].pnl++;
assert.equal(study().verdict.days,0);
"""
        subprocess.run(['node','-'],input=js,text=True,check=True)
