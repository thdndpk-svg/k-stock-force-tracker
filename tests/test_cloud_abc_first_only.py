"""Exercise independent paper selection through the public engine entry points."""
import shutil
import unittest
from unittest.mock import patch
from abc_momentum import Desk
from cloud_abc import Engine

C,D='005930','000660'


class FirstOnly(unittest.TestCase):
    def setUp(self):
        self.e=Engine(1000,3000)
        self.e.budget.part='pm'
        self.d=self.e.budget.desk=Desk(1000,3000,'pm',{C:'가',D:'나'},None)
        self.d.movers=[dict(code=c,name=self.d.names[c],score=s) for c,s in [(C,90),(D,80)]]
        self.d.refresh=1000
        self.a=self.d.first_only

    def push(self,t,p=10000,c=C,sample=True):
        v=(t-999)*1000
        self.e.trade(c,t,p,v,t+.1,flow=(120,v//4,v*3//4,100,100),
                     info=(9990,9900,p+5,p-5,v*p,200000,2))
        if sample:self.e.sample(t)

    def test_next_eligible_after_exit_without_changing_original(self):
        self.push(1000)
        self.push(1001)
        self.push(1002,10250)
        self.push(1003,10250)
        self.assertEqual(self.a.cash,101889)
        self.d.reset()
        self.d.refresh=1305
        self.push(1305,c=D,sample=False)
        self.push(1305)
        self.assertEqual(self.d.discovery.position['code'],C)
        self.assertEqual(self.d.learning.pick.position['code'],C)
        self.assertEqual(self.a.position['code'],D)
        self.push(1306,c=D)
        full=self.e.budget.result()['desk']['firstOnly']
        self.assertEqual(full['excludedCodes'],[C])
        self.assertEqual((full['real'],full['buys'],full['count']),(1889,2,1))
        self.assertEqual(len(full['trades']),2)
        self.assertNotIn('trades',self.d.view(1306)['firstOnly'])
        self.assertFalse(self.e.budget.rows)

    def test_cancel_does_not_spend_entry(self):
        self.push(1000)
        self.d.reset()
        self.assertFalse(self.a.filled)
        self.d.refresh=1305
        self.push(1305)
        self.push(1306)
        self.assertEqual(self.a.filled,{C})
        self.d.reset()
        self.assertTrue(self.a.quote_gap)
        self.assertTrue(self.a.position['qty'])

    def test_failure_isolated(self):
        with patch.object(self.a,'scan',side_effect=RuntimeError):
            self.push(1000)
        self.assertEqual(self.a.error,'RuntimeError')
        self.assertTrue(self.d.discovery.position)
        self.assertFalse(self.d.errors)

    @unittest.skipUnless(shutil.which('node'),'Node.js unavailable')
    def test_paper_comparison_rendering(self):
        import subprocess
        from pathlib import Path
        page=(Path(__file__).resolve().parents[1]/'docs/index.html').read_text()
        renderer=page[page.index('function paintFirstOnly('):page.index('function paintWave(')]
        subprocess.run(['node','-'],input=renderer+"""
const assert=require('node:assert/strict'),dom={},$=k=>dom[k]??={};
const deskCash=100000,escQ=String,profitQ=String,tm=String,pc=String;
const x={part:'pm',base:deskCash,count:1,real:-100,excludedCodes:['005930'],version:'I-first-v1'};
const b={...x,count:3,real:-300},a={version:'quote60-v1',part:'pm',active:true,trained:100,
 used:[],skipped:[],last:{},changed:{I:0,J:0},I:b,J:b};
const d={discovery:b,firstOnly:x,learning:a,wave:b};
const r={day:'2026-12-30',desk:d,closed:true};
paintLearning([r],r.day,false);
assert.match(dom.firstOnlyBody.innerHTML,/손실 감소 200/);
assert.match(dom.learnBody.innerHTML,/판단 변경 없음/);
x.count=0;x.real=0;paintFirstOnly(r);
assert.match(dom.firstOnlyBody.innerHTML,/미거래/);
x.position={name:'가',qty:1};paintFirstOnly(r);
assert.match(dom.firstOnlyBody.innerHTML,/진행 중/);
x.quoteGap=true;paintFirstOnly(r);
assert.match(dom.firstOnlyBody.textContent,/보류/);
delete d.firstOnly;paintFirstOnly(r);
assert.equal(dom.firstOnlyBody.textContent,'');
""",text=True,check=True)
