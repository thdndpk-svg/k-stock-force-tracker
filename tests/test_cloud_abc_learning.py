"""Offline tests for the next-session paper experiment."""
import asyncio
import io
import json
import unittest
from unittest.mock import patch

import abc_learning as learn
from abc_momentum import Desk
from cloud_abc import window

C,D='005930','000660'
GOOD={'101':[60,51,3600],'001':[60,10,-3600]}
DAY='2026-12-23'


class LearningTest(unittest.TestCase):
    def setUp(self):
        self.d=Desk(1000,3000,'am',{C:'가',D:'나'},None)
        self.a=self.d.learning

    def train(self,groups=GOOD):
        with patch.object(learn,'history',return_value=groups) as f:
            asyncio.run(self.a.load('2026-12-24',[DAY,'2026-12-21','2026-12-24','2026-12-28']))
            f.assert_called_once_with(DAY,'am')

    def tick(self,i,c=C,p=10000):
        t=1000+i
        v=(i+1)*1000
        buy=v*3//4 if c==C else v//4
        self.d.trade(c,t,p,v,[125,v-buy,buy,100,100],[9990,9900,p+5,p-5,v*p,200000,2])

    def fill(self):
        for i in range(76):
            self.tick(i)
            self.tick(i,D)
            self.d.sample(1000+i,None)

    def test_forward_prices_and_freeze(self):
        self.train()
        self.fill()
        self.assertEqual(self.a.pending[C],(1075,'101',0,0))
        self.tick(76)
        self.tick(135,p=10500)
        self.assertEqual(self.a.resolved,0)
        self.tick(136,p=10100)
        self.assertEqual(self.a.recent,[[C,'101',1075,1076,10005,1136,10095,60]])
        self.assertEqual((self.a.checked,self.a.correct,self.a.benchmark),(1,1,0))
        self.assertEqual(self.a.model,GOOD)
        self.assertEqual(self.a.stats,{'101':[1,1,60]})
        self.assertNotIn('stats',self.d.view(1136)['learning'])
        self.assertEqual(self.d.view(1136,True)['learning']['stats'],self.a.stats)
        self.assertFalse(self.a.error)

    def test_identical_entry_candidates_different_choices(self):
        self.train()
        self.fill()
        d=self.d
        d.refresh=1076
        d.movers=[dict(code=c,name=d.names[c],score=s) for c,s in [(D,89),(C,71)]]
        self.tick(76)
        self.tick(76,D)
        d.sample(1076,None)
        self.assertEqual(d.discovery.position['code'],D)
        self.assertEqual(self.a.pick.position['code'],C)
        self.assertEqual(self.a.changed['I'],1)
        self.assertEqual(self.a.pick.position['forecastBps'],40)
        self.assertEqual(self.a.decisions,[[1076,'I',D,C]])
        self.assertFalse(self.a.pick.position.get('qty'))
        for i,p in [(77,10000),(78,10210),(79,10210)]:
            self.tick(i,p=p)
            self.tick(i,D,10000)
            d.sample(1000+i,None)
        self.assertEqual(self.a.pick.cash,100000+9*10205-(9*10005*1003+999)//1000)
        self.assertEqual(self.a.view(True)['I']['count'],1)
        self.assertTrue(d.discovery.position)
        self.assertFalse(self.a.error)

    def test_wave_bypasses_poor_candidate_in_shadow_only(self):
        self.train({'110':[60,50,3600],'010':[60,0,-3600]})
        self.fill()
        self.tick(76,C,10100)
        self.tick(76,D,10150)
        self.d.sample(1076,None)
        self.assertEqual(self.d.wave.code,D)
        self.assertEqual(self.a.wave.code,C)
        self.assertFalse(self.a.allow_wave(self.d,D,1076))
        self.assertTrue(self.a.allow_wave(self.d,C,1076))

    def test_cold_start_preserves_both_rules_and_handles_reset(self):
        self.train({'101':[10,0,-800]})
        self.fill()
        self.tick(76,C,10100)
        self.tick(76,D,10150)
        self.d.sample(1076,None)
        self.assertEqual(self.d.wave.code,self.a.wave.code)
        self.assertEqual(self.a.changed,dict(I=0,J=0))
        self.d.reset()
        self.assertEqual((self.a.dropped,self.a.resolved),(2,0))
        self.assertFalse(self.a.pending)

    def test_missing_quotes_do_not_count_as_losses(self):
        self.fill()
        self.tick(76,C)
        self.tick(81,D)
        self.d.sample(1081,None)
        self.tick(142,C)
        self.d.sample(1142,None)
        self.assertEqual((self.a.resolved,self.a.dropped),(0,2))
        self.assertFalse(self.a.stats)
        self.train()
        self.assertTrue(self.a.late)
        self.assertEqual(self.a.total,0)

    def test_incomplete_records_excluded(self):
        end=learn.session_end(DAY,'am')
        for day in [DAY,'2027-01-04']:
            for part in ('am','pm'):
                self.assertEqual(learn.session_end(day,part),window(day,part)[1])
        log=dict(version=learn.VERSION,part='am',error=None,stats=GOOD,resolved=120)
        ok=dict(closed=True,end=end,asof=end-1,desk=dict(sec=end-1,errors=0,learning=log))
        def read(x):
            with patch.object(learn,'urlopen',return_value=io.BytesIO(json.dumps(x).encode())):
                return learn.history(DAY,'am')
        self.assertEqual(read(ok),GOOD)
        for bad in [dict(ok,closed=False),dict(ok,end=end+1),dict(ok,asof=end-22),
                    dict(ok,desk=dict(ok['desk'],learning=dict(log,part='pm'))),
                    dict(ok,desk=dict(ok['desk'],learning=dict(log,resolved=90)))]:
            with self.assertRaises(ValueError):read(bad)
        with patch.object(learn,'history',side_effect=TimeoutError):
            asyncio.run(self.a.load('2026-12-24',[DAY]))
        self.assertEqual(self.a.skipped,[DAY])
        self.assertFalse(self.a.error)

    def test_isolate_learning_fault(self):
        with patch.object(self.a.pick,'scan',side_effect=ValueError):
            self.d.sample(1000,None)
        self.assertEqual(self.d.errors,0)
        self.assertEqual(self.a.error,'ValueError')
        self.assertFalse(self.d.discovery.error)
