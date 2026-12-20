import unittest
from unittest.mock import patch
import abc_health as h

class Health(unittest.TestCase):
    def setUp(self):
        self.day=h.DAYS[1]
        self.now=h.window(self.day,'am')[0]+1200
        self.a={k:dict(start=100000,balance=100000,n=0,wins=0,held=None,reasons={}) for k in h.KEYS}
        self.data=dict(received=4500,last_tick=self.now-25,ready=45,lab15=dict(valid=4000,accounts=self.a))
        prev=dict(closed=True,data=dict(lab15=dict(accounts=self.a)))
        self.book={h.DAYS[0]:dict(parts=dict(pm=prev)),self.day:dict(published=self.now,parts=dict(am=dict(data=self.data)))}

    def test_window(self):
        self.assertIsNone(h.slot(h.window(h.DAYS[0],'am')[0]+420))
        self.assertEqual(h.slot(self.now),(self.day,'am',False))
        self.assertIsNone(h.slot(h.window(self.day,'pm')[0]+60))
        self.assertEqual(h.slot(h.window(self.day,'pm')[1]+900),(self.day,'pm',True))
        self.assertIsNone(h.slot(h.window('2027-01-04','am')[0]-1200))
        self.assertIsNone(h.slot(h.window('2026-12-25','am')[0]+600))

    def test_no_signals_ok(self):
        self.assertIsNone(h.validate(self.book,self.day,'am',False,self.now))
        self.data['last_tick']-=260
        self.assertEqual(h.validate(self.book,self.day,'am',False,self.now),'stale-feed')

    def test_ledger(self):
        self.a['C5']['balance']=90000
        self.assertIsNotNone(h.validate(self.book,self.day,'am',False,self.now))
        del self.a['C5']
        self.assertEqual(h.validate(self.book,self.day,'am',False,self.now),'accounts-missing')

    def test_recheck(self):
        with patch.object(h.time,'sleep'),patch.object(h,'check',side_effect=['error',None,'error','error']):
            h.run()
            with self.assertRaises(SystemExit):h.run()
