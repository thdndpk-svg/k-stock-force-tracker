"""Offline checks for the unified paper principal. Never contact a broker."""
import base64
import json
import unittest
import zlib
from unittest.mock import patch

import abc_budget as budget
import abc_capital as funds
import abc_exit_lab as lab
import abc_momentum as momentum
import abc_radar as radar
import cloud_abc as cloud

DAY = funds.FIRST
CAP = 391_234
FUND = dict(amount=CAP, since=DAY)


class UnifiedPaperTest(unittest.TestCase):
    def test_dates(self):
        plans = [[DAY, CAP], ['2026-12-24', CAP], ['2026-12-28', 123456]]
        self.assertEqual(funds.resolve('2026-12-24', plans, cloud.DAYS), FUND)
        self.assertEqual(funds.resolve('2026-12-28', plans, cloud.DAYS),
                         dict(amount=123456, since='2026-12-28'))
        for val in (0, -2, 1.2, True, funds.MAX+1):
            with self.assertRaises(ValueError):
                funds.resolve(DAY, [[DAY,val]], cloud.DAYS)

    def test_ledger(self):
        seed = lab.seed_for({}, DAY, 'am', cloud.DAYS, FUND)
        self.assertEqual(seed,dict.fromkeys(lab.KEYS, CAP))
        sales = [[62, 121000, 'limit', False]] * 5
        rows = lab.accounts([[2,1,'123456','ABC',120360000,sales]], seed)
        book = {DAY:dict(parts=dict(am=dict(closed=True,data=dict(fund=FUND,lab15=dict(accounts=rows)))))}
        self.assertEqual(lab.seed_for(book, DAY, 'pm', cloud.DAYS, FUND),
                         dict.fromkeys(lab.KEYS,CAP+1920))
        self.assertEqual(lab.seed_for(book, DAY, 'pm', cloud.DAYS, dict(FUND,amount=2)), {})
        with patch('abc_stream.push_request',side_effect=TimeoutError) as call:
            bad=funds.get(DAY, cloud.DAYS)
            self.assertEqual(call.call_count,2)
            self.assertTrue(bad['fallback'])
            self.assertFalse(lab.seed_for({}, DAY, 'am', cloud.DAYS, bad))

    def test_one_principal_and_fill(self):
        engine=cloud.Engine(0,1000)
        t=engine.budget
        t.fund=FUND
        code=next(iter(t.symbols))
        t.signal(1,code,'ABC')
        t.trade(code,2,120000)
        t.trade(code,62,121000)
        alerts=budget.restore_alerts(DAY,'am',cloud.DAYS,None,None,None,FUND)
        orders=alerts.events(t,62)
        self.assertEqual(len(orders),3)
        self.assertTrue(all(x['qty']==3 and x['capital']==CAP and x['balance']==CAP+1920 for x in orders))
        self.assertEqual(budget.paper_orders(t.result(),'B',100000),(100000,[]))
        full=t.frame(62,{})['full']
        self.assertEqual(json.loads(zlib.decompress(base64.b64decode(full)))['fund'],FUND)
        self.assertEqual(t.result()['fund'],FUND)

    def test_watchlist_and_desk(self):
        market={'123456':dict(name='테스트',close=120000,trading_value=10**9)}
        self.assertFalse(radar.shortlist(market,{}, {},[],{},capital=120359)[0])
        picks,_=radar.shortlist(market,{}, {},[],{},capital=120360)
        self.assertEqual(len(picks),1)
        start,end=cloud.window(DAY,'am')
        r=radar.Radar(dict(picks=picks,stamp=start-20),CAP)
        d=momentum.Desk(start,end,'am',{'123456':'테스트'},r,CAP)
        with patch('abc_momentum.time.time',return_value=start-10):
            d.freeze_once(cloud.DAYS)
        self.assertIsNone(d.large)
        self.assertEqual(set(d.books),{k+str(CAP) for k in 'EFG'})
        for a in [r,*d.books.values(),d.discovery,d.wave,d.learning.wave,d.learning.pick,*d.trial.books.values()]:
            self.assertEqual(a.cash,CAP)
        self.assertEqual(d.evolution.capital,CAP)
        self.assertEqual(d.view(start)['capital'],CAP)
