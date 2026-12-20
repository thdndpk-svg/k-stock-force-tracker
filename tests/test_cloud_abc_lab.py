import shutil
import base64
import json
import os
import unittest
from unittest.mock import patch
import cloud_abc as c
import abc_exit_lab as lab
from abc_budget import paper_orders

class Comparison(unittest.TestCase):
    def setUp(self):
        self.e=c.Engine(0,1000)
        self.e.lab.seed=lab.seed_for({},c.DAYS[0],'am',c.DAYS)
        self.e.budget.signal(1,'000660','ABC')
        self.feed(2,30000)

    def feed(self,t,p=30000,flow=(120,100,120,50,60),lead=150000):
        self.e.trade('005930',t,lead,t,t,flow=flow)
        self.e.trade('000660',t,p,t,t,flow=flow)

    def summary(self):
        return self.e.lab.live('am')['accounts']

    def test_parse(self):
        a=['']*46
        a[45]='0'
        a[0],a[1],a[2],a[13],a[33]='005930','090000','70000','42','20261221'
        a[18:21]=['99.40','40','35']
        a[36:38]=['77','31']
        line='0|H0STCNT0|001|'+'^'.join(a)
        self.assertEqual(list(c.ticks(line,c.DAYS[0],True,(),True))[0][-1],(99.4,40,35,77,31))
        a[18]='nan'
        self.assertIsNone(lab.fields(a))

    def test_fifteen_and_next_print(self):
        self.feed(3,30800)
        self.assertIsNotNone(self.summary()['A2']['held'])
        self.feed(4,31000)
        self.feed(5,30800)
        self.feed(6,30750)
        self.feed(62,30500)
        self.feed(602,30000,None)
        a=self.summary()
        self.assertEqual(len(a),15)
        for k in 'ABC':
            self.assertEqual(a[k+'1']['balance'],paper_orders(self.e.budget.result(),k,100000)[0])
            self.assertEqual(a[k+'2']['balance'],102730)
            self.assertEqual(a[k+'3']['balance'],101980)
            self.assertEqual(a[k+'4']['reasons'],{'limit':1})
            self.assertEqual(a[k+'5']['reasons'],{'trail':1})

    def test_flow_and_missing(self):
        self.feed(12,29950,(88,140,124,200,80))
        self.feed(13,29900)
        a=self.summary()
        self.assertEqual(a['B4']['reasons'],{'flow':1})
        self.assertEqual(a['B5']['balance'],99430)
        self.assertEqual(a['B4']['gaps'],0)
        self.setUp()
        self.feed(12,29950,None)
        self.feed(13,29900,None)
        self.assertIsNotNone(self.summary()['B4']['held'])
        self.feed(602,30000,None)
        self.assertEqual(self.summary()['B4']['gaps'],1)

    def test_stop_and_leader(self):
        self.feed(12,29990,lead=149500)
        self.feed(13,29700)
        self.feed(14,29600)
        self.assertEqual(self.summary()['A5']['reasons'],{'leader':1})
        self.assertEqual(self.summary()['A2']['reasons'],{'stop':1})

    def test_separate_balances(self):
        self.e.budget.signal(3,'005930','A')
        self.feed(4,lead=9000)
        self.feed(62,31000)
        a=self.summary()
        self.assertEqual(a['A1']['n'],1)
        self.assertEqual(a['A1']['balance'],102730)
        d=c.DAYS[0]
        book={d:{'parts':{'am':dict(closed=True,data={'lab15':dict(accounts=a)})}}}
        next_seed=lab.seed_for(book,d,'pm',c.DAYS)
        self.assertEqual(next_seed['A1'],102730)
        self.assertNotIn('A4',next_seed)
        self.assertEqual(lab.seed_for({},c.DAYS[1],'am',c.DAYS),{})

    def test_published(self):
        saved=[]
        def mock(host,path,body=None,*args,**kwargs):
            if body:saved.append(json.loads(base64.b64decode(body['content'])))
        self.feed(62,31000)
        with patch.dict(os.environ,GH_TOKEN='placeholder'),patch.object(c,'request',mock):
            c.publish(c.DAYS[0],'am',dict(self.e.result(),_lab15=self.e.lab.snapshot()),True)
        data=saved[0][c.DAYS[0]]['parts']['am']['data']
        self.assertNotIn('_lab15',data)
        self.assertEqual(data['lab15']['accounts'],self.summary())
        self.assertEqual(data['lab15']['valid'],4)

    def test_rank_mark_moves_and_expires(self):
        self.assertEqual(self.e.lab.live('am',2)['marks']['A1'],-270)
        self.feed(3,30500)
        self.assertEqual(self.e.lab.live('am',3)['marks']['A1'],1230)
        self.assertEqual(self.e.lab.live('am',7)['marks'],{})
        self.feed(62,31000)
        live=self.e.lab.live('am',62)
        self.assertNotIn('A1',live['marks'])
        self.assertEqual(live['accounts']['A1']['balance'],102730)
        self.assertEqual(live['marks']['A2'],2730)

    @unittest.skipUnless(shutil.which('node'),'requires Node')
    def test_ranking_with_ties_and_ineligible_accounts(self):
        from pathlib import Path
        import subprocess
        page=(Path(__file__).resolve().parents[1]/'docs/index.html').read_text()
        rank=page[page.index('function rankAccounts('):page.index('function paintRanks(')]
        subprocess.run(['node','-e',rank+"""
const assert=require('assert');
const rows=rankAccounts([
 {k:'B5',gain:500,base:100000},{k:'C2',gain:510,base:102000},
 {k:'C1',gain:1000,base:100000,reason:'시세 대기'},
 {k:'A2',gain:-100,base:100000},{k:'A3',gain:0,base:100000,reason:'거래 없음'}]);
assert.deepEqual(rows.map(r=>r.rank),[1,1,3,undefined,undefined]);
assert.equal(rows[2].k,'A2');
"""],check=True)
