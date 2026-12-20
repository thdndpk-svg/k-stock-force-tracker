"""Public, read-only Trade[XYZ] order books. Never attribute these to CME."""
import asyncio
import json
import math
import time
from urllib.request import Request,urlopen
from collections import deque,Counter

BOOKS={'xyz:XYZ100':'XYZ100','xyz:SP500':'SP500'}
URL='wss://api.hyperliquid.xyz/ws'

def snapshot(k):
    req=Request('https://api.hyperliquid.xyz/info',json.dumps({'type':'l2Book','coin':k}).encode(),
                headers={'Content-Type':'application/json','User-Agent':'ABC20/1.0'})
    with urlopen(req,timeout=4) as resp:
        data=json.loads(resp.read(65536))
    if data['coin']!=k:raise ValueError
    return {'channel':'l2Book','data':data}

class Perps:
    def __init__(self):
        self.count=Counter()
        self.clear()

    def clear(self):
        self.series={k:deque(maxlen=70) for k in BOOKS}
        self.state={k:'대기' for k in BOOKS}

    def ingest(self,msg,now):
        if msg.get('channel')!='l2Book':return
        data=msg['data']
        k=data['coin']
        if k not in BOOKS:return
        q=self.series[k]
        ts=data['time']/1000
        if not math.isfinite(ts) or (q and ts<=q[-1][0]):return
        if not 0<=now-ts<=3:
            self.state[k]='시각 불일치'
            q.clear()
            return
        try:
            bids,asks=data['levels']
            bid,ask=float(bids[0]['px']),float(asks[0]['px'])
            if not (0<bid<ask<1e7 and ask/bid<=1.0003):raise ValueError
        except (KeyError,IndexError,ValueError,TypeError,OverflowError):
            self.state[k]='호가 제외'
            q.clear()
            return
        if q and ts-q[-1][0]>5:q.clear()
        if q and int(ts)==int(q[-1][0]):q.pop()
        q.append((ts,(bid+ask)/2))
        self.state[k]='수집 중'
        self.count[k]+=1

    def change(self,k,now):
        q=self.series[k]
        if not q or not 0<=now-q[-1][0]<=3:return None
        for ts,mid in reversed(q):
            if 60<=q[-1][0]-ts<=63:return round(100*(q[-1][1]/mid-1),6)
        return None

    def trend(self,now):
        return [label for k,label in BOOKS.items() if (self.change(k,now) or 0)>=.05]

    def status(self,now):
        parts=[]
        for k,label in BOOKS.items():
            q=self.series[k]
            v=self.change(k,now)
            state=self.state[k]
            if q and now-q[-1][0]>3:state='지연'
            elif v is not None:state=f'{v:+.3f}%'
            parts.append(label+' '+state)
        return '무기한 60초 · '+' / '.join(parts)

    async def stream(self,end):
        from websockets.asyncio.client import connect
        async with connect(URL,open_timeout=10,close_timeout=2,ping_interval=20,proxy=None) as ws:
            for k in BOOKS:
                await ws.send(json.dumps(dict(method='subscribe',subscription=dict(type='l2Book',coin=k))))
            last={k:time.time() for k in BOOKS}
            while time.time()<end:
                raw=await asyncio.wait_for(ws.recv(),timeout=15)
                msg=json.loads(raw)
                now=time.time()
                if msg.get('channel')=='l2Book' and msg['data']['coin'] in last:
                    last[msg['data']['coin']]=now
                    self.ingest(msg,now)
                if now-min(last.values())>40:raise TimeoutError('missing book')

    async def poll_idle(self,k,end):
        delay=1
        while time.time()<end:
            await asyncio.sleep(delay)
            q=self.series[k]
            if q and time.time()-q[-1][0]<1.25:continue
            try:
                msg=await asyncio.to_thread(snapshot,k)
                self.ingest(msg,time.time())
                delay=1
            except Exception:
                delay=min(30,delay*2)

    async def run(self,end):
        tasks=[asyncio.create_task(self.poll_idle(k,end)) for k in BOOKS]
        try:
            await self.reconnect(end)
        finally:
            for task in tasks:task.cancel()
            await asyncio.gather(*tasks,return_exceptions=True)

    async def reconnect(self,end):
        while time.time()<end:
            try:await self.stream(end)
            except Exception as err:
                print('Perpetual feed retry',type(err).__name__,flush=True)
                for k in BOOKS:
                    if not self.series[k]:self.state[k]='재연결 중'
                await asyncio.sleep(10)

async def probe():
    feed=Perps()
    end=time.time()+100
    task=asyncio.create_task(feed.run(end))
    seen=set()
    try:
        while time.time()<end:
            await asyncio.sleep(1)
            seen.update(k for k in BOOKS if feed.change(k,time.time()) is not None)
            if len(seen)==len(BOOKS):break
    finally:
        task.cancel()
        await asyncio.gather(task,return_exceptions=True)
    for k in BOOKS:
        print('Public book',k,'fresh frames',feed.count[k],'60s window',k in seen)
    if len(seen)!=len(BOOKS):raise RuntimeError('incomplete public books')

if __name__=='__main__':asyncio.run(probe())
