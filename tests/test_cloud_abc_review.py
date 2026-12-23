"""Read-only attribution must not change a simulated cash balance or signal."""
import unittest
from types import SimpleNamespace
from datetime import datetime
import abc_review as review
from test_cloud_abc_catalyst import fixture, push, series
from test_cloud_abc_radar import trigger, feed


class ReviewTest(unittest.TestCase):
    def test_exact_time_and_no_lookahead(self):
        t=int(datetime(2026,12,24,9,10,tzinfo=review.KST).timestamp())
        def tick(age,v,b):
            return (t-age,10100,v,None,[0,0,0,0,0,b])
        h=[tick(20,100,80),tick(10,150,100),tick(0,250,900)]
        tape=SimpleNamespace(hist=h,last=h[-1],opening=[t-600,10000,9500,t-302])
        d=SimpleNamespace(tapes={'x':tape},start=t-600,part='am')
        obs=review.at_signal(d,'x',t)
        self.assertEqual((obs['prev'],obs['burst'],obs['above5']),(1.5,2,True))
        h[1][4][5]=0
        d.part='pm'
        obs=review.at_signal(d,'x',t)
        self.assertIsNone(obs['prev'])
        self.assertIsNone(obs['above5'])
        h.pop(1)
        self.assertIsNone(review.at_signal(d,'x',t)['burst'])
        self.assertIsNone(review.at_signal(d,'x',t+5)['prev'])

    def test_d_peak_to_sale(self):
        e=trigger()
        feed(e,61,10020)
        frozen=e.budget.radar.summary()
        feed(e,62,10170)
        feed(e,63,10160)
        r=e.budget.radar.trades[0]['review']
        self.assertEqual(frozen['trades'][0]['review']['hi'],-271)
        self.assertEqual((r['hi'],r['lo'],r['giveback'],r['gross'],r['fee']),(1079,-271,90,1260,271))
        self.assertEqual(e.budget.radar.cash,100989)

    def test_m_excursions(self):
        e,d,x=fixture()
        series(e)
        push(e,64,10050)
        push(e,65,10020)
        push(e,66,10400)
        push(e,67,10380)
        sale=x.book.events[-1]
        r=sale['review']
        self.assertEqual(r['hi']-r['lo'],(10400-10020)*19)
        self.assertEqual(r['giveback'],380)
        self.assertEqual(r['gross']-r['fee'],sale['pnl'])
        self.assertEqual(x.book.balance,1000000+sale['pnl'])
        self.assertNotIn('hi',x.signals[0]['review'])

    def test_insufficient_depth_and_reconnect(self):
        e,d,x=fixture()
        series(e)
        push(e,64,10050)
        push(e,65,10400,depth=1)
        push(e,66,10380)
        r=x.book.events[-1]['review']
        self.assertTrue(r['gap'])
        self.assertNotIn('giveback',r)
        e=trigger()
        feed(e,61,10020)
        e.budget.radar.reset()
        self.assertTrue(e.budget.radar.active['review']['gap'])
