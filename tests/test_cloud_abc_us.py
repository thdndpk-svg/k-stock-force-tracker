import unittest,json,importlib.util
from unittest.mock import patch
from datetime import datetime
import cloud_abc as c
from us_watch import Tape,KST
T=c.window(c.DAYS[0],'am')[0]+4000
def tick(t,price=100,s='MU',prefix='RBAQ'):
    row=['']*26
    row[0],row[1]=prefix+s,s
    dt=datetime.fromtimestamp(t,KST)
    row[6:8]=dt.strftime('%Y%m%d'),dt.strftime('%H%M%S')
    row[11],row[19]=str(price),'25'
    return '0|HDFSCNT0|001|'+'^'.join(row)

class USTest(unittest.TestCase):
    def test_filter(self):
        f=Tape()
        f.ingest(tick(T-60),T-60)
        f.ingest(tick(T,101),T)
        self.assertEqual(f.confirmed('반도체',T),['MU'])
        self.assertFalse(f.confirmed('반도체',T+4))
        self.assertFalse(f.confirmed('금융',T))
        f.reset()
        for r in (tick(T-8),tick(T,prefix='DNAS'),tick(T,float('nan')),tick(T,0),tick(T+2)):
            f.ingest(r,T)
        self.assertFalse(f.rows['MU'])
    def test_night(self):
        f=Tape(False)
        for n in (300,60,0):f.ingest(tick(T-n,100 if n else 101,prefix='DNAS'),T-n)
        self.assertEqual(f.snapshot(T)['rows']['MU'][1:3],[1,1])
        self.assertEqual(f.confirmed('반도체',T),[])
    def test_abc(self):
        e=c.Engine(T-300,T+700)
        with patch('cloud_abc.classify',return_value=[]):
            for t in range(T-120,T):
                for k in ['005930','000660']:e.trade(k,t,10000,t,t,True)
                e.sample(t)
        e.equities.ingest(tick(T-60),T-60)
        e.equities.ingest(tick(T,100.1),T)
        with patch('cloud_abc.classify',return_value=[('A',0),('C',0)]):e.sample(T)
        self.assertEqual(e.count['U'],1)
        self.assertEqual(e.recent[-1][-1],'미국 실시간 MU↑')
        if importlib.util.find_spec('cryptography'):
            import abc_stream
            r=abc_stream.Relay('test',c.DAYS[0],list(c.NAMES))
            r.sample(e,T)
            self.assertEqual(r.outbox.qsize(),1)
            self.assertIn('미국 실시간 MU↑',r.outbox.get_nowait()[1]['msg'])
        e.trade('000660',T+1,10000,T+1,T+1)
        e.trade('000660',T+61,10100,T+61,T+61)
        self.assertEqual(c.combine([e.result()])['metrics']['U1']['hits'],1)
