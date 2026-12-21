import base64
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zlib
import abc_radar as r
import cloud_abc as c
from kis_supply import save_market_csv


def fixture():
    e=c.Engine(0,1000)
    row=dict(name='모의종목',code='111111',price=10000,score=65,sector='기타',veto='')
    e.budget.expand({'111111':('모의종목','기타')})
    e.budget.radar=r.Radar(dict(stamp=1,picks=[row]))
    return e


def feed(e,t,p=10000,flow=True):
    v=1000+min(30,t)*100+max(0,t-30)*300
    x=(105,t*2,t*4,50,70) if flow else None
    e.trade('111111',t,p,v,t+.02,flow=x)
    e.sample(t)


def trigger():
    e=fixture()
    for i in range(60):feed(e,i)
    feed(e,60,10020)
    return e


class RadarTest(unittest.TestCase):
    def test_budget_and_diversity(self):
        market={f'{i:06d}':dict(name=n,close=p,trading_value=9000000000) for i,(n,p) in enumerate([
            ('예산초과',99701),('테스트',99700),('KODEX 한국',6000),('위험',8000),('카카오',30000),('HMM',22000)])}
        choices,_=r.shortlist(market,{'000004':{'foreign':4500}},{'nasdaq':1},[dict(name='위험',title='거래정지')],{})
        self.assertEqual({x['name'] for x in choices},{'테스트','카카오','HMM'})
        self.assertEqual(choices[0]['name'],'카카오')

    def test_snapshot(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            raw=root/'kis_raw'
            raw.mkdir()
            save_market_csv(root/'kis_market.csv',[dict(name='가나다',code='123456',close=9300,trading_value=500000000)])
            (raw/'foreign_institution_sell_0000.json').write_text(json.dumps(dict(output=[dict(mksc_shrn_iscd='123456',frgn_ntby_qty='-400')])))
            (raw/'affordable_movers.json').write_text(json.dumps(dict(output=[dict(stck_shrn_iscd='123457',hts_kor_isnm='샘플',stck_prpr='10000',acml_vol='100000',prdy_ctrt='4.5')])))
            with patch.object(r,'urlopen',side_effect=TimeoutError):
                p=r.build({'marketCsv':'kis_market.csv'},root,r.datetime.now(r.KST))
            self.assertEqual(p['sell'],[(-400,'가나다')])
            self.assertEqual(p['movers'],1)
            self.assertEqual(len(p['picks']),2)
            self.assertIsNone(p['news'])

    def test_topics(self):
        row=dict(data_dt='20261221',hts_pbnt_titl_cntt='반도체 수주',iscd1='123456')
        result=r.market_topics([row,row,dict(row,data_dt='20261219',hts_pbnt_titl_cntt='실적')],'20261221',{'123456':{}})
        self.assertEqual(result,dict(n=1,top=[('반도체',1),('수주',1)],tags={'123456':['반도체','수주']}))

    def test_disclosures(self):
        raw='<rss><channel><item><title>(코스닥)테스트 - 유상증자결정</title><link>https://dart.fss.or.kr/dsaf001/main.do?rcpNo=20261221000111</link></item></channel></rss>'.encode()
        self.assertEqual(r.filings(raw,'2026-12-21')[0]['name'],'테스트')
        self.assertFalse(r.filings(raw,'2026-12-22'))

    def test_fill_and_live(self):
        e=trigger()
        d=e.budget.radar
        self.assertNotIn('qty',d.active)
        feed(e,61,10020)
        self.assertEqual(d.active['qty'],9)
        self.assertEqual(d.cash,100000-90451)
        f=e.budget.frame(61,e.latest)
        record=json.loads(zlib.decompress(base64.b64decode(f['full'])))
        self.assertTrue(record['fast']['open'])
        self.assertEqual(f['mark'],[61,10020,-271])
        self.assertFalse(record['rows'])
        self.assertFalse(e.lab.rows)
        feed(e,62,10170)
        self.assertIn('decision',d.active)
        feed(e,63,10160)
        self.assertEqual(d.cash,100989)
        self.assertEqual(d.trades[0]['exit'],63)
        self.assertFalse(d.active)
        self.assertTrue(d.carry(dict(closed=True,fast=d.summary())))
        self.assertEqual(d.base,100989)

    def test_loss_and_late(self):
        e=trigger()
        feed(e,61,10020)
        feed(e,62,9900)
        e.reset()
        feed(e,65,9800)
        self.assertEqual(e.budget.radar.trades[0]['reason'],'손절')
        self.assertEqual(e.budget.radar.cash,97749)
        e=trigger()
        feed(e,67)
        self.assertEqual(e.budget.radar.trades[0]['reason'],'5초 내 미체결')
        self.assertEqual(e.budget.radar.cash,100000)

    def test_no_stale_or_incomplete(self):
        e=fixture()
        for i in range(60):feed(e,i)
        feed(e,60,10030,False)
        e.sample(65)
        self.assertEqual(e.budget.radar.state['111111'][0],'체결 지연')
        self.assertFalse(e.budget.radar.trades)
        self.assertFalse(e.budget.radar.carry(dict(closed=True,fast=dict(open=True,cash=101))))
        e=trigger()
        feed(e,61,10230)
        self.assertEqual(e.budget.radar.trades[0]['reason'],'진입가 이탈')

    def test_trailing_and_time(self):
        for prices,reason in [([(62,10100),(63,10040),(64,10050)],'고점 이탈'), ([(241,10020),(242,10010)],'시간 한도')]:
            e=trigger()
            feed(e,61,10020)
            for t,p in prices:feed(e,t,p)
            self.assertEqual(e.budget.radar.trades[0]['reason'],reason)
