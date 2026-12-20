from unittest import TestCase
from datetime import date,datetime,timedelta
import us_reaction as u

class TestResponse(TestCase):
    def test_weekend_and_no_repeat(self):
        us={date(2026,12,i):(1,x) for i,x in [(17,100),(18,103)]}
        days=[date(2026,12,i) for i in (18,21,22)]
        pairs,p=u.align(us,days,datetime(2026,12,22,19,tzinfo=u.KST))
        self.assertEqual(pairs,{days[1]:3})
        self.assertIsNone(p)

    def test_holiday_compound(self):
        us={date(2026,12,i):(1,x) for i,x in [(16,100),(17,102),(18,105)]}
        d=[date(2026,12,17)]
        self.assertEqual(u.align(us,d,datetime(2026,12,21,8,tzinfo=u.KST))[1],('2026-12-18',5,2))
        self.assertEqual(u.align(us,d,datetime(2026,12,19,6,tzinfo=u.KST),True)[1][1],2)

    def test_open_close(self):
        self.assertAlmostEqual(u.changes({1:(99,100),2:(110,99)},[1,2])[2][1],-10)
        self.assertFalse(u.changes({1:(99,100),3:(110,99)},[1,2,3]))

    def test_holdout(self):
        events=set(range(0,160,4))
        bars={i:(1 if i in events else 0,0,0) for i in range(160)}
        bench={i:(0,0,0) for i in bars}
        a=u.rank(bars,bench,events,120,0)
        for i in range(120,160):bars[i]=(-5,0,0)
        b=u.rank(bars,bench,events,120,0)
        self.assertEqual(a['score'],b['score'])
        self.assertEqual(b['vr'],0)
        self.assertIsNone(u.rank(bars,bars,events,120,0))
