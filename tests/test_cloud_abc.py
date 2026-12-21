import unittest
import random
from unittest.mock import patch
import cloud_abc as c


class CloudTest(unittest.TestCase):
    def test_reconnect_keeps_only_entered_and_respects_exit_windows(self):
        e = c.Engine(0, 2000)
        e.open.append(dict(kind="B", code="005930", signal=100, done=set()))
        def trade(t):
            e.trade("005930", t, 10000+t, t, t+0.1)
        trade(101)
        trade(161)
        e.open.append(dict(kind="A", code="005930", signal=162, done=set()))
        e.reset()
        self.assertFalse(e.latest)
        self.assertEqual(len(e.open), 1)
        self.assertEqual(e.open[0]["done"], {1})
        trade(297)  # 3-minute deadline missed by one second
        trade(401)
        trade(402)
        e.reset()
        trade(716)
        self.assertEqual([len(e.results["B"+str(m)]) for m in (1,3,5,10)], [1,0,1,1])
        self.assertEqual(e.results["B10"][0][:3], (101, "005930", 716))

    def test_dates(self):
        self.assertEqual(len(set(c.DAYS)),20)
        self.assertEqual(c.window("2027-01-04","am")[1]-c.window("2027-01-04","am")[0],4500)
        for d in c.DAYS:
            self.assertEqual(c.window(d,'am')[1],c.window(d,'pm')[0])

    def test_feed(self):
        a=['']*47
        a[0],a[1],a[2],a[13],a[33],a[46]='005930','090000','70000','42','20261221','KRX'
        line='0|H0STCNT0|002|'+'^'.join(a+a)
        self.assertEqual(len(list(c.ticks(line,c.DAYS[0]))),2)
        self.assertFalse(list(c.ticks(line,c.DAYS[1])))

    def test_real_lag(self):
        r=random.Random(1)
        moves=[r.uniform(-.002,.002) for _ in range(121)]
        moves[-5:]=[-.001,.002,.002,.002,.002]
        a=b=10000
        series=[]
        for i,m in enumerate(moves):
            a*=1+m
            b*=1+(moves[i-4] if i>=4 else 0)
            series.append((a,b))
        self.assertEqual(set(c.classify(series)),{('A',0),('B',0),('C',0)})
        self.assertFalse(c.classify([(1,1)]*121))

    def test_next_fill(self):
        e=c.Engine(0,1000)
        for k in ['005930','000660']: e.trade(k,2,10000,1,2)
        with patch('cloud_abc.classify',return_value=[('A',0),('C',0)]):
            e.sample(2)
            e.sample(3)
        for t,p in [(2,8000),(4,10100),(64,10101),(184,10000),(304,10400),(604,10500)]:
            e.trade('000660',t,p,t,t)
        merged=c.combine([e.result(),e.result()])
        self.assertEqual(merged['sectors']['반도체']['A1'],[2,2])
        self.assertEqual(merged['sectors']['반도체']['C3'],[0,2])
        r=e.result()['metrics']
        self.assertEqual(r['A1']['total'],1)
        self.assertEqual(r['C1']['hits'],1)
        self.assertEqual(r['A1']['wins'],0)
        self.assertAlmostEqual(r['A10']['net'],400/10100-.003)
        self.assertEqual(r['B10']['done'],0)

    def test_stale(self):
        e=c.Engine(0,200)
        e.trade('005930',4,9000,2,10)
        self.assertEqual(e.received,0)
        e.trade('005930',11,9000,3,11)
        e.trade('005930',11,9000,3,11)
        self.assertEqual(e.received,1)

    def test_summary_only(self):
        e=c.Engine(0,100)
        e.results['B1']=[(0,'ABC',60,.02)]
        e.count['B']=1
        r=e.result()
        self.assertNotIn('ABC',str(r))
        data=c.book_update({},c.DAYS[0],'am',r,True,80)
        c.book_update(data,c.DAYS[0],'pm',r,True,120)
        v=data[c.DAYS[0]]['today']['metrics']['B1']
        self.assertEqual(v['done'],2)
        self.assertAlmostEqual(v['balance'],1.017**2)

    def test_chart_gaps_and_archive(self):
        e=c.Engine(0,200)
        for t in range(1,122):
            for k in ('005930','000660'):
                e.trade(k,t,10000+t,t,t)
            e.sample(t)
        self.assertEqual(e.chart()['반도체']['points'][0],[5,0,0])
        self.assertEqual(e.chart()['반도체']['ab'],1)
        e.sample(130)
        self.assertEqual(e.chart()['반도체']['points'][-1],[130,None,None])
        book={}
        for day in c.DAYS[:2]:
            c.book_update(book,day,'am',e.result(),False,131)
        self.assertNotIn('chart',book[c.DAYS[0]])
        self.assertIn('chart',book[c.DAYS[1]])
        self.assertNotIn('chart',book[c.DAYS[1]]['parts']['am']['data'])

    def test_relay_config_rejects_secrets(self):
        import abc_stream
        from pathlib import Path
        import json
        with patch.object(Path,'exists',return_value=True), patch.object(Path,'read_text',return_value=json.dumps({'ref':'a'*20,'publishable':'sb_secret_testonly'})):
            with self.assertRaises(ValueError): abc_stream.endpoint()

    def test_latest_frame_only(self):
        import abc_stream,json,importlib.util
        if not importlib.util.find_spec('cryptography'): self.skipTest('relay dependency absent')
        e=c.Engine(0,220)
        r=abc_stream.Relay('test',c.DAYS[0],list(c.NAMES))
        for t in (1,2):
            e.trade('005930',t,10000+t*100,t,t)
            r.sample(e,t)
        self.assertEqual(r.queue.qsize(),1)
        packet=r.queue.get_nowait()
        frame=json.loads(packet['msg'])
        self.assertEqual(frame['sec'],2)
        self.assertAlmostEqual(frame['changes'][0],100/101,places=4)
        self.assertIsNone(frame['changes'][1])
        self.assertEqual(set(r.config),{'url','verify'})
        self.assertNotIn('10200',str(frame['changes']))
        r.sample(e,6)
        self.assertIsNone(json.loads(r.queue.get_nowait()['msg'])['changes'][0])

    def test_first_crossing_not_last_trade(self):
        e=c.Engine(0,500)
        for code in ('005930','000660'): e.trade(code,10,10000,1,10)
        e.sample(10)
        e.trade('005930',10,10009,2,10.1)
        e.trade('005930',10,10010,3,10.25)
        e.trade('005930',10,10020,4,10.75)
        with patch('cloud_abc.classify',return_value=[('A',0),('C',0)]),patch('cloud_abc.time.time',return_value=11.125):
            e.sample(11)
        self.assertEqual(e.signal_times[(11,0)],[11,0,10,10250,11125])
        e.sample(22)
        self.assertFalse(e.signal_times)

    def test_push_filter(self):
        import abc_stream,importlib.util
        if not importlib.util.find_spec('cryptography'): self.skipTest('relay dependency absent')
        e=c.Engine(0,220)
        r=abc_stream.Relay('test',c.DAYS[0],list(c.NAMES))
        for t,k,n in [(1,'B',0),(2,'A',1),(3,'A+B+C',2),(4,'B+C',3),(5,'B',3)]:
            e.recent.append([t,'반도체',k,'삼성전자','SK하이닉스'])
            r.sample(e,t)
            self.assertEqual(r.outbox.qsize(),n)
