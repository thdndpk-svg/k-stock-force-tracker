import shutil
import subprocess
import unittest
from pathlib import Path
import abc_budget as b
import cloud_abc as c


class BudgetTest(unittest.TestCase):
    def test_next_tick_and_cost(self):
        t=c.Engine(0,1000).budget
        t.signal(1,'000660','AC')
        t.trade('000660',1,100)
        t.trade('000660',2,30000)
        t.trade('000660',61,50000)
        t.trade('000660',62,31000)
        self.assertEqual(t.rows[0][3:5],[2,30090000])
        self.assertEqual(t.rows[0][5][0],[62,910000])
        t.signal(63,'000660','B')
        t.trade('000660',69,30000)
        self.assertIsNone(t.rows[1][3])

    def test_extra_only(self):
        stocks=[dict(code='010140',name='삼성중공업',close=9000),
                dict(code='042660',name='한화오션',close=5000),
                dict(code='097230',name='HJ중공업',close=12000)]
        extra=b.extras(dict(items=stocks),c.NAMES,c.SECTORS)
        self.assertEqual(extra,{'010140':('삼성중공업','조선')})
        e=c.Engine(0,1000)
        e.budget.expand(extra)
        e.trade('010140',2,9000,1,2)
        e.budget.sample(2,{'329180':(2,10000)},lambda h:[('A',False),('C',True)])
        self.assertEqual(e.budget.rows[0][:3],[2,'010140','A'])
        self.assertNotIn('010140',e.latest)
        self.assertFalse(e.open)

    @unittest.skipUnless(shutil.which('node'),'requires Node')
    def test_account(self):
        page=(Path(__file__).resolve().parents[1]/'docs/index.html').read_text()
        js=page[page.index('function runAccount('):page.index('function budgetKeys(')]
        subprocess.run(['node','-e',js+"""
const assert=require('assert');
let amount=100000;
const part={symbols:{x:['X']},end:1000,day:'1',rows:[
 [1,'x','AC',2,30090000,[[62,910000]]],
 [5,'x','A',6,30090000,[[66,910000]]],
 [70,'x','A',71,100300000,[[131,-1300000]]]]};
const a=runAccount([part],'A',1,'');
assert.equal(a.busy,1);
assert.equal(a.cash,101430);
assert.equal(a.logs[0].qty,3);
assert.equal(a.logs[1].qty,1);
assert.equal(runAccount([part],'C',1,'').cash,102730);
assert.equal(runAccount([part],'B',1,'').cash,100000);
amount=30089;
assert.equal(runAccount([part],'A',1,'').blocked,3);
"""],check=True)

    def test_live_recovery_and_stale_marks(self):
        import base64,json,zlib
        t=c.Engine(0,800).budget
        t.signal(1,'000660','AC')
        t.trade('000660',2,30000)
        first=t.frame(2,{'000660':(2,30000)})
        self.assertEqual(first['marks']['000660-1'],[2,-90000])
        self.assertNotIn('full',t.frame(3,{}))
        self.assertFalse(t.frame(6,{'000660':(2,30000)})['marks'])
        self.assertEqual(first['full'],t.frame(7,{})['full'])
        t.trade('000660',62,31000)
        out=t.frame(62,{})
        self.assertGreater(out['rev'],first['rev'])
        decoded=json.loads(zlib.decompress(base64.b64decode(out['full'])))
        self.assertEqual(decoded['rows'][0][5][0],[62,910000])
        self.assertEqual(set(decoded),{'rows','end','symbols'})

    def test_trade_alerts(self):
        t=c.Engine(0,800).budget
        a=b.PaperAlerts()
        t.signal(1,'000660','ABC')
        t.trade('000660',2,30000)
        buys=a.events(t,2)
        self.assertEqual([(o['strategy'],o['qty']) for o in buys],[('A',3),('B',3),('C',3)])
        self.assertEqual(a.events(t,3),[])
        t.signal(4,'005930','AC')
        t.trade('005930',5,4000)
        self.assertEqual(a.events(t,5),[])
        t.trade('000660',62,31000)
        sales=a.events(t,62)
        self.assertEqual([(o['side'],o['pnl'],o['balance']) for o in sales],[('sell',2730,102730)]*3)
        self.assertEqual(a.events(t,63),[])
        afternoon=b.PaperAlerts()
        afternoon.carry(t.result())
        t=c.Engine(800,1800).budget
        t.signal(810,'005930','B')
        t.trade('005930',811,101000)
        self.assertEqual(afternoon.events(t,811)[0]['qty'],1)
        t.trade('005930',871,100000)
        self.assertEqual(afternoon.events(t,871)[0]['pnl'],-1303)

    def test_alert_skip(self):
        t=c.Engine(0,800).budget
        a=b.PaperAlerts()
        t.signal(1,'000660','ABC')
        t.trade('000660',2,100000)
        self.assertEqual(a.events(t,2),[])
        t.signal(5,'005930','A')
        t.trade('005930',6,1000)
        self.assertEqual(a.events(t,20),[])
