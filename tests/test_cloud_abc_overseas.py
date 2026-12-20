import unittest,json,importlib.util
from unittest.mock import patch
from datetime import datetime
import cloud_abc as c
import abc_overseas as us

DAY=c.DAYS[0]
T=c.window(DAY,'am')[0]+125
def feed(ctx,t,price,delay=0):
    row=['0']*25
    row[0]='NQH27'
    dt=datetime.fromtimestamp(t,us.KST)
    row[7],row[8]=dt.strftime('%Y%m%d'),dt.strftime('%H%M%S')
    row[10],row[11]=str(price),'1'
    ctx.feed('0|HDFFF020|001|'+'^'.join(row),t+delay)

def signal(flat=True,delay=0,active=True):
    e=c.Engine(T-130,T+700)
    e.us.active={'000660':['마이크론']} if active else {}
    for t in range(T-120,T+1):
        feed(e.us,t,20000 if t<T else 20010,delay)
        e.trade('005930',t,10100 if t==T else 10000,t,t)
        e.trade('000660',t,10000,t,t,flat)
        with patch('cloud_abc.classify',return_value=[('A',0),('C',0)] if t==T else []):
            e.sample(t)
    return e

class OverseasTest(unittest.TestCase):
    def test_candidates(self):
        row=dict(code='000660',vn=5,va=.2,ve=.1)
        g=dict(latest='2026-12-18',pending=['2026-12-18',2,1],threshold=2,top=[[],[row],[]])
        d=dict(updated=DAY+'T07:30+09:00',end='2026-12-18',drivers={'MU':g})
        self.assertEqual(us.candidates(d,DAY),{'000660':['마이크론']})
        row['vn']=4
        self.assertFalse(us.candidates(d,DAY))
        with self.assertRaises(ValueError):us.candidates(d,c.DAYS[1])

    def test_stale_or_up_or_unmatched(self):
        for e in [signal(False),signal(delay=600),signal(active=False)]:
            self.assertFalse(e.count['X'])
            self.assertEqual(e.count['A'],1)
            self.assertEqual(e.count['C'],1)

    def test_fallback(self):
        e=signal(delay=600)
        self.assertEqual(e.recent[0][-1],"마이크론 · 미국 반응")
        self.assertEqual(signal(False).recent[0][-1],"")
        self.assertEqual(signal(active=False).recent[0][-1],"")
        with patch.dict("os.environ",{"KIS_FUTURES_APP_KEY":"test","KIS_FUTURES_APP_SECRET":"test"}):
            self.assertTrue(c.separate())

    def test_reconnect(self):
        e=signal()
        self.assertIsNone(e.us.move('NQH27',T+4))
        e.reset()
        self.assertFalse(e.us.quotes['NQH27'])

    def test_settlement(self):
        e=signal()
        e.trade('000660',T+1,10000,T+1,T+1)
        for m in c.MINS:
            t=T+1+60*m
            e.trade('000660',t,10100,t,t)
            result=c.combine([e.result()])['metrics']['X'+str(m)]
            self.assertEqual(result['total'],1)
            self.assertEqual(result['hits'],1)
            self.assertAlmostEqual(result['balance'],1.007)

    @unittest.skipUnless(importlib.util.find_spec('cryptography'),'relay dependency absent')
    def test_push(self):
        import abc_stream
        r=abc_stream.Relay('test',DAY,list(c.NAMES))
        e=signal()
        r.sample(e,T)
        r.sample(e,T+1)
        self.assertEqual(r.outbox.qsize(),1)
        target=json.loads(r.outbox.get_nowait()[1]['msg'])['recent']
        self.assertEqual(len(target),1)
        self.assertEqual(target[0][2:],[ 'A+C','삼성전자','SK하이닉스'])
        self.assertIn('마이크론 · NQ 선물↑',target[0][1])

def book(feed,t,mid,spread=1,delay=0,coin='xyz:XYZ100'):
    levels=[[{'px':str(mid-spread/2)}],[{'px':str(mid+spread/2)}]]
    feed.ingest(dict(channel='l2Book',data=dict(coin=coin,time=t*1000,levels=levels)),t+delay)

class PerpTest(unittest.TestCase):
    def test_quote_safety(self):
        p=c.Perps()
        for i in range(61):book(p,T+i,20000 if i<60 else 20010)
        self.assertEqual(p.trend(T+60),['XYZ100'])
        self.assertFalse(p.trend(T+64))
        book(p,T+61,21000,spread=100)
        self.assertFalse(p.trend(T+61))
        book(p,T+62,22000,delay=900)
        self.assertFalse(p.trend(T+62))
        self.assertFalse(p.series['xyz:XYZ100'])

    def test_break_in_feed(self):
        p=c.Perps()
        book(p,T,6000,coin='xyz:SP500')
        book(p,T+60,6100,coin='xyz:SP500')
        self.assertFalse(p.trend(T+60))

    @patch('cloud_abc.time.time',return_value=T)
    def test_separate_perp_settlement(self,clock):
        e=c.Engine(T-130,T+700)
        e.us.active={'000660':['마이크론']}
        for t in range(T-120,T+1):
            book(e.perps,t,20000 if t<T else 20015)
            for code in ('005930','000660'):e.trade(code,t,10000,t,t,True)
            with patch('cloud_abc.classify',return_value=[('A',0),('C',0)] if t==T else []):e.sample(t)
        self.assertEqual(e.recent[-1][-1],'마이크론 · XYZ100 무기한↑')
        self.assertEqual(e.count['P'],1)
        self.assertEqual(e.count['X'],0)
        e.trade('000660',T+1,10000,T+1,T+1)
        e.trade('000660',T+61,10100,T+61,T+61)
        self.assertEqual(c.combine([e.result()])['metrics']['P1']['hits'],1)
        if importlib.util.find_spec('cryptography'):
            import abc_stream
            relay=abc_stream.Relay('test',DAY,list(c.NAMES))
            relay.sample(e,T)
            self.assertEqual(relay.outbox.qsize(),1)
            self.assertIn('XYZ100 무기한↑',relay.outbox.get_nowait()[1]['msg'])
