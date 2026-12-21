from datetime import datetime,timedelta
import unittest
from unittest.mock import patch
import io,json
from pathlib import Path
from tempfile import TemporaryDirectory
import abc_events as e
import abc_radar as r
import abc_momentum as m
import cloud_abc as c
from kis_supply import save_market_csv

NOW=datetime(2026,12,22,8,50,tzinfo=e.KST)
TS=int(NOW.timestamp())
CODE='111111'
def notice(title='단일판매ㆍ공급계약체결',number='20261221000123'):
    return e.filing('DART','테스트',title,number,TS-15*3600)
def local():
    return e.korean([dict(data_dt='20261221',data_tm='183000',hts_pbnt_titl_cntt='테스트 수주',iscd1=CODE)])[0]
def us():
    return e.rss('엔비디아',b'<rss><channel><item><title>NVIDIA announces new chips</title><pubDate>Mon, 21 Dec 2026 15:30:00 -0500</pubDate><link>https://nvidianews.nvidia.com/test</link></item></channel></rss>')[0]

class TestWindow(unittest.TestCase):
    def test_holidays(self):
        self.assertEqual(e.prior(NOW,c.DAYS),'2026-12-21')
        self.assertEqual(e.prior(NOW+timedelta(days=6),c.DAYS),'2026-12-24')
        self.assertEqual(e.prior(NOW+timedelta(days=13),c.DAYS),'2026-12-30')
        self.assertEqual(e.prior(NOW-timedelta(days=1),c.DAYS),'2026-12-18')

    def test_future_timezone_and_cache(self):
        self.assertEqual(us()['ts'],e.at('20261222','053000'))
        a=e.merge(NOW,c.DAYS,{'엔비디아':[us(),us(),dict(us(),ts=TS+60,key='future'),dict(us(),ts=TS-86400*3,key='stale')]})
        self.assertEqual(len(a['items']),1)
        b=e.merge(NOW+timedelta(minutes=5),c.DAYS,{'엔비디아':None},a)
        self.assertEqual(b['items'][0]['seen'],TS)
        self.assertFalse(b['feeds']['엔비디아']['ok'])
        self.assertEqual(b['feeds']['엔비디아']['success'],TS)
        self.assertFalse(e.merge(NOW+timedelta(days=2),c.DAYS,{},b)['items'])

    def test_disclosure_merge(self):
        raw='<rss><channel><item><title>(코스닥) 테스트 - 공급계약</title><link>https://dart.fss.or.kr/dsaf001/main.do?rcpNo=20261221000123</link></item></channel></rss>'.encode()
        rows=e.rss('DART',raw)
        self.assertTrue(rows[0]['dateOnly'])
        html='<tr><td>16:20</td><td><a>테스트</a></td><td><a href="main.do?rcpNo=20261221000123">공급계약</a></td></tr>'.encode()
        x=e.dated(html,'2026-12-21')
        self.assertEqual(x[0]['ts'],e.at('20261221','162000'))
        b=e.merge(NOW,c.DAYS,{'DART':rows,'전일공시':x})
        self.assertEqual(len(b['items']),1)
        self.assertFalse(b['items'][0]['dateOnly'])
        self.assertEqual(e.brief(b,e.index(b),{})['prevDocs'],1)
        with self.assertRaises(ValueError):e.dated(html,'2026-12-20')
        with self.assertRaises(ValueError):e.rss('DART',b'<!DOCTYPE abc><rss/>')

    def test_deduplicate_and_cap(self):
        a=e.merge(NOW,c.DAYS,{'DART':[notice()],'KIS':[local(),local()],'엔비디아':[us()]})
        x=e.score(e.index(a),'테스트',CODE,'반도체')
        self.assertEqual(x['points'],6)
        self.assertEqual(len(x['reasons']),3)
        self.assertNotIn('NVIDIA announces',str(a))
        self.assertEqual(e.score(e.index(a),'미지정','222222','전력')['points'],0)
        bad=e.merge(NOW,c.DAYS,{'DART':[notice('유상증자결정','20261221000456')]},a)
        x=e.score(e.index(bad),'테스트',CODE,'반도체')
        self.assertTrue(x['hold'])
        self.assertEqual(x['points'],0)
        for label in ['[기재정정] 공급계약','실적 감소']:
            a=e.merge(NOW,c.DAYS,{'DART':[notice(label)]})
            self.assertEqual(e.score(e.index(a),'테스트',CODE,'기타')['points'],0)

    def test_disclosure_meaning_and_cached_rule_upgrade(self):
        def grade(doc):
            archive=e.merge(NOW,c.DAYS,{},dict(items=[doc]))
            return e.score(e.index(archive),'테스트',CODE,'기타')
        for title in ['증권발행실적보고서','주요사항보고서(자기주식처분결정)','영업실적공시예고','투자설명서']:
            doc=notice(title)
            self.assertEqual(grade(doc)['points'],0)
            doc.pop('rule')
            doc.update(tags=['실적'],caution=False)
            self.assertEqual(grade(doc)['points'],0)
        for title in ['중대재해발생','생산중단','단일판매ㆍ공급계약해지']:
            self.assertTrue(grade(notice(title))['hold'])
        for title in ['단일판매ㆍ공급계약체결','영업(잠정)실적','자기주식취득결정']:
            self.assertEqual(grade(notice(title))['points'],4)

    def test_reorders_not_signal(self):
        a=e.merge(NOW,c.DAYS,{'DART':[notice()]})
        menu={CODE:dict(name='테스트',close=10000,trading_value=100000000),
             '222222':dict(name='대조',close=11000,trading_value=120000000)}
        rows,pool=r.shortlist(menu,{}, {},[],{},e.index(a))
        self.assertEqual(rows[0]['order'],[2,1])
        self.assertEqual(rows[0]['code'],CODE)
        radar=r.Radar(dict(stamp=TS,picks=rows,archive=a))
        desk=m.Desk(TS,TS+3000,'am',{CODE:'테스트'},radar)
        desk.refresh_events(NOW,c.DAYS,{})
        desk.sample(TS,c.Engine(TS,TS+3000).budget)
        self.assertFalse(radar.active)
        self.assertFalse(any(x.position for x in desk.books.values()))
        self.assertNotIn('archive',radar.summary()['plan'])
        self.assertEqual(desk.timeline[0][0],TS)
        self.assertEqual(radar.pool[CODE]['score'],rows[0]['score'])

    def test_late_risk_freezes_pending_not_history(self):
        d=m.Desk(TS,TS+3000,'am',{CODE:'테스트'},None)
        d.refresh_events(NOW,c.DAYS,{'KIS':[local()]})
        state=dict(ask=10005,why={'E':'조건 충족'},line={'E':10000},value=2e8,share=65,vs=.1)
        small=d.books['E100000']
        small.decide(TS,[(CODE,'테스트',state)])
        large=d.books['E5000000']
        large.decide(TS,[(CODE,'테스트',state)])
        large.position.update(evidence=d.factor(CODE))
        large.trade(CODE,TS+1,10005,(110,1,2,10,20),(10000,9900,10010,10000))
        d.refresh_events(NOW+timedelta(seconds=3),c.DAYS,{'DART':[notice('거래정지')]})
        self.assertIsNone(small.position)
        self.assertEqual(small.trades[0]['reason'],'위험 공시 확인')
        self.assertEqual(large.position['qty'],10)
        self.assertEqual(large.position['evidence']['points'],2)
        self.assertTrue(d.factor(CODE)['hold'])

    def test_no_external_link(self):
        raw=b'<rss><item><title>AMD earnings</title><pubDate>Mon, 21 Dec 2026 15:30:00 -0500</pubDate><link>https://amd.com.example.org/abc</link></item></rss>'
        self.assertFalse(e.rss('AMD',raw)[0]['link'])

    def test_build_and_restore(self):
        with TemporaryDirectory() as folder:
            root=Path(folder)
            save_market_csv(root/'kis_market.csv',[dict(name='테스트',code=CODE,close=9300,trading_value=500000000)])
            now=datetime.now(e.KST)
            x=e.filing('DART','테스트','공급계약',now.strftime('%Y%m%d')+'000123')
            with patch.object(e,'public',return_value={'DART':[x],'CNBC':None}):
                plan=r.build(dict(marketCsv='kis_market.csv'),root,now,with_events=True)
            self.assertEqual(plan['brief']['matched'],1)
            with patch.object(r,'urlopen',return_value=io.BytesIO(json.dumps(dict(radar=plan)).encode())):
                refreshed=r.read_plan(now.timestamp()+5)
            self.assertEqual(refreshed['picks'][0]['score'],plan['picks'][0]['score'])
            self.assertNotIn('reserve',refreshed)
            with patch.object(e,'public',side_effect=TimeoutError):
                plan=r.build(dict(marketCsv='kis_market.csv'),root,now,with_events=True)
            self.assertEqual(len(plan['picks']),1)
            self.assertFalse(plan['brief'])
