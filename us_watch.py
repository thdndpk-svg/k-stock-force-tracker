"""KIS US stock market data only. No trading or account operations."""
import asyncio,json,time,math
from datetime import datetime,timezone,timedelta
from collections import deque
KST=timezone(timedelta(hours=9))
TR='HDFSCNT0'
SYMBOLS=('MU','NVDA','AMD','AVGO','TSLA')
KEYS=[prefix+s for prefix in ('DNAS','RBAQ') for s in SYMBOLS]

async def subscribe(ws,token,keys):
    for key in keys:
        await ws.send(json.dumps(dict(header=dict(approval_key=token,custtype="P",tr_type="1",
            **{"content-type":"utf-8"}),body={"input":{"tr_id":TR,"tr_key":key}})))
        await asyncio.sleep(.1)

async def check():
    from websockets.asyncio.client import connect
    from cloud_abc import approval
    token,port=await asyncio.to_thread(approval)
    keys=list(KEYS)
    async with connect(f'ws://ops.koreainvestment.com:{port}/tryitout',proxy=None,open_timeout=10,close_timeout=2) as ws:
        await subscribe(ws,token,keys)
        async with asyncio.timeout(14):
            while keys:
                raw=await ws.recv()
                if not raw.startswith('{'):continue
                m=json.loads(raw)
                if m['header']['tr_id']=='PINGPONG':
                    await ws.pong(raw.encode());continue
                key=m['header'].get('tr_key','').strip()
                if key in keys:
                    keys.remove(key)
                    code=str(m['body'].get('msg_cd',''))
                    print('US probe',key,'accepted' if m['body']['rt_cd']=='0' else 'rejected',
                          code if code.isalnum() and len(code)<12 else '')

class Tape:
    def __init__(self,daytime=True):
        self.prefix='RBAQ' if daytime else 'DNAS'
        self.keys=[self.prefix+s for s in SYMBOLS]
        self.reset()

    def reset(self):
        self.rows={s:deque(maxlen=330) for s in SYMBOLS}
        self.state={s:'대기' for s in SYMBOLS}

    def ack(self,m):
        key=(m['header'].get('tr_key') or '').strip()
        if key in self.keys:
            self.state[key[4:]]='체결 대기' if m.get('body',{}).get('rt_cd')=='0' else '구독 거절'

    def ingest(self,raw,now):
        try:
            flag,tr,n,body=raw.split('|',3)
            if flag!='0' or tr!=TR or not 0<int(n)<1000:return
            fields=body.split('^')
            if len(fields)==26*int(n)+1 and fields[-1]=='':fields.pop()
            if len(fields)!=26*int(n):return
            for i in range(0,len(fields),26):
                r=fields[i:i+26]
                s=r[1].strip()
                if s not in SYMBOLS or r[0].strip()!=self.prefix+s:continue
                ts=int(datetime.strptime(r[6]+r[7],'%Y%m%d%H%M%S').replace(tzinfo=KST).timestamp())
                px=float(r[11])
                if not 0<px<1000000 or not float(r[19])>0:continue
                q=self.rows[s]
                if not 0<=now-ts<=3:
                    if not q:self.state[s]='지연 제외'
                    continue
                if q and ts<q[-1][0]:continue
                if q and ts==q[-1][0]:q.pop()
                q.append((ts,px))
                self.state[s]='수신'
        except (ValueError,OverflowError,IndexError):return

    def move(self,s,now,span):
        q=self.rows[s]
        if not q or not 0<=now-q[-1][0]<=3:return None
        ts,px=q[-1]
        for t,v in reversed(q):
            if ts-t>span+3:break
            if ts-t>=span:return round((px/v-1)*100,4)
        return None

    def snapshot(self,now):
        # Derived indicators only; no raw quote redistribution.
        out={}
        for s,q in self.rows.items():
            last=q[-1][0] if q else None
            state='지연' if last and now-last>3 else self.state[s]
            out[s]=[last,self.move(s,now,60),self.move(s,now,300),state]
        return dict(session=self.prefix,rows=out)

    def confirmed(self,sector,now):
        if self.prefix!='RBAQ':return []
        related={'반도체':SYMBOLS[:4],'자동차':('TSLA',),'2차전지':('TSLA',)}
        return [s for s in related.get(sector,()) if (self.move(s,now,60) or 0)>=.10]

def save_config(relay,end):
    from cloud_abc import request,BRANCH,REPO
    import os,base64
    path=f'/repos/{REPO}/contents/us-watch.json'
    headers={'Authorization':'Bearer '+os.environ['GH_TOKEN']}
    old=request('api.github.com',path+'?ref='+BRANCH,headers=headers,method='GET')
    data=json.dumps(dict(relay=relay.config,end=end)).encode()
    body=dict(branch=BRANCH,message='Rotate US stock monitor verification key',content=base64.b64encode(data).decode())
    if old:body['sha']=old['sha']
    request('api.github.com',path,body,headers,method='PUT')

async def reader(tape,end):
    from websockets.asyncio.client import connect
    from cloud_abc import approval
    while time.time()<end:
        try:
            token,port=await asyncio.to_thread(approval)
            async with connect(f'ws://ops.koreainvestment.com:{port}/tryitout',open_timeout=10,close_timeout=2,ping_interval=None,proxy=None) as ws:
                await subscribe(ws,token,tape.keys)
                while time.time()<end:
                    raw=await asyncio.wait_for(ws.recv(),90)
                    if isinstance(raw,bytes):raw=raw.decode()
                    if raw.startswith('{'):
                        m=json.loads(raw)
                        if m['header']['tr_id']=='PINGPONG':await ws.pong(raw.encode())
                        elif m['header']['tr_id']==TR:tape.ack(m)
                    else:tape.ingest(raw,time.time())
        except Exception as exc:
            tape.reset()
            print('US connection retry',type(exc).__name__,flush=True)
            await asyncio.sleep(65)

async def evening(day,part):
    from abc_stream import Relay,endpoint
    base=int(datetime.fromisoformat(day).replace(tzinfo=KST).timestamp())
    hours=(17,22,27,32)
    start,end=[base+3600*h for h in hours[part:part+2]]
    if time.time()>=end:return
    await asyncio.sleep(max(0,start-time.time()))
    tape=Tape(False)
    relay=Relay(endpoint(),day,[])
    for i in range(4):
        try:
            await asyncio.to_thread(save_config,relay,end)
            break
        except Exception:
            if i==3:raise
            await asyncio.sleep(5+i*3)
    tasks=[asyncio.create_task(reader(tape,end)),asyncio.create_task(relay.run())]
    try:
        while time.time()<end:
            now=time.time()
            packet=relay.sign(dict(sec=int(now),sent=int(now*1000),equities=tape.snapshot(now)))
            if relay.queue.full():relay.queue.get_nowait()
            relay.queue.put_nowait(packet)
            await asyncio.sleep(1)
    finally:
        for t in tasks:t.cancel()
        await asyncio.gather(*tasks,return_exceptions=True)

if __name__=='__main__':
    import os,sys
    if len(sys.argv)==1:asyncio.run(check())
    elif sys.argv[1]=='plan':
        now=datetime.now(KST)
        if now.weekday()<5 and now.hour>=16:
            with open(os.environ['GITHUB_OUTPUT'],'a') as f:print('day='+now.date().isoformat(),file=f)
    else:asyncio.run(evening(sys.argv[1],int(sys.argv[2])))
