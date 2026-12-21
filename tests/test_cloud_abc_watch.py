import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import patch,AsyncMock
import cloud_abc as c
import abc_health as h


class Watch(unittest.IsolatedAsyncioTestCase):
    async def test_stall_closes_socket(self):
        e=c.Engine(100,500)
        e.last_tick=110
        stopped=asyncio.Event()
        async def silent(*args):
            try:await asyncio.Event().wait()
            finally:stopped.set()
        async def tick(*args,**kwargs):
            await asyncio.sleep(0)
            return set(),set()
        with patch.object(c,'feed',silent),patch.object(c.asyncio,'wait',tick),patch.object(c,'time',SimpleNamespace(time=unittest.mock.Mock(side_effect=[100,124,124,125,125]))):
            with self.assertRaises(TimeoutError):await c.guarded_feed(e,'day')
        self.assertTrue(stopped.is_set())

    async def test_recovery(self):
        for count,delay in [(100,3),(0,65)]:
            e=c.Engine(100,500)
            async def fail(e,day):
                e.received+=count
                e.end=0
                raise ConnectionError()
            with patch.object(c,'guarded_feed',fail),patch.object(c.asyncio,'sleep',new_callable=AsyncMock) as wait,patch.object(c,'time',SimpleNamespace(time=lambda:100)):
                await c.reconnect(e,'day')
            wait.assert_awaited_once_with(delay)
            self.assertEqual(e.reconnects,1)

    async def test_no_trade_is_healthy(self):
        day=c.DAYS[1]
        start=c.window(day,'am')[0]
        a=dict(base=100000,cash=100000,real=0,held=False,wins=0,count=0,buys=0,signals=0,trades=[])
        p=dict(version=1,stamp=start-50,frozen=start-10,rows=[dict(code=str(i),seen=True) for i in range(5)],top=5,all=a,topAccount=a)
        t=dict(asof=start+500,desk=dict(preopen=p))
        def check():return h.check_paper(t,day,'am',start+510)
        self.assertIsNone(check())
        t['rejected']=['0']
        self.assertEqual(check(),'H-rejected')
        t['rejected']=[]
        a['cash']-=1
        self.assertEqual(check(),'H-balance')
        p['frozen']=start
        self.assertEqual(check(),'H-time')
