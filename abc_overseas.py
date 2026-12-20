"""Read-only context for ABC20. March 2027 contracts cover this experiment only."""
import asyncio
import json
import math
import time
from datetime import datetime,timedelta,timezone
from collections import deque
from urllib.request import urlopen

KST=timezone(timedelta(hours=9))
FTR='HDFFF020'
CONTRACTS=('NQH27','ESH27')
LABELS={'MU':'마이크론','NVDA':'엔비디아','AMD':'AMD','AVGO':'브로드컴','TSLA':'테슬라','^IXIC':'나스닥','^SOX':'반도체지수'}
URL='https://raw.githubusercontent.com/thdndpk-svg/k-stock-force-tracker/abc20-results-20261221/us-reaction.json'

def candidates(data,day):
    stamp=datetime.fromisoformat(data['updated']).astimezone(KST)
    if stamp.date().isoformat()!=day or stamp.hour<6 or not data['end']<day:
        raise ValueError('not today')
    active={}
    for key,label in LABELS.items():
        g=data['drivers'].get(key)
        if not g or not g.get('pending'):continue
        date,move,_=g['pending']
        if not data['end']<=date<day or date!=g['latest'] or not move>=g['threshold']:continue
        # Use open-to-close reactions. Gap-only moves may be exhausted at the open.
        for r in g['top'][1]:
            if r['vn']>=5 and (r['va'] or 0)>0 and (r['ve'] or 0)>0:
                active.setdefault(r['code'],[]).append(label)
    return active

def read(day):
    with urlopen(URL+'?v='+str(int(time.time()/60)),timeout=10) as response:
        return candidates(json.loads(response.read(1500000)),day)

async def refresh(ctx,day,end):
    while time.time()<end:
        try:
            ctx.active=await asyncio.to_thread(read,day)
            return
        except Exception as err:
            print("US screening pending",type(err).__name__,flush=True)
            await asyncio.sleep(180)

class Context:
    def __init__(self):
        self.active=None
        self.flat={}
        self.disabled=False
        self.clear()

    def clear(self):
        self.flat.clear()
        self.quotes={k:deque() for k in CONTRACTS}
        self.states={k:'대기' for k in CONTRACTS}

    def feed(self,raw,now):
        try:
            prefix,tr,n,body=raw.split('|',3)
            if prefix!='0' or tr!=FTR:return
            fields=body.split('^')
            if len(fields)==25*int(n)+1 and not fields[-1]:fields.pop()
            if len(fields)!=25*int(n):return
            for i in range(0,len(fields),25):
                r=fields[i:i+25]
                k=r[0].strip()
                if k not in CONTRACTS:continue
                ts=int(datetime.strptime(r[7]+r[8][:6],'%Y%m%d%H%M%S').replace(tzinfo=KST).timestamp())
                price=float(r[10])
                if not math.isfinite(price) or price<=0 or int(r[11])<=0:continue
                q=self.quotes[k]
                if not 0<=now-ts<=3:
                    if not q or now-q[-1][0]>3:self.states[k]='시각 불일치'
                    continue
                if q and ts<q[-1][0]:continue
                if q and ts-q[-1][0]>5:q.clear()
                if q and ts==q[-1][0]:q.pop()
                q.append((ts,price))
                while q and ts-q[0][0]>63:q.popleft()
                self.states[k]='수집 중'
        except (ValueError,OverflowError,IndexError):return

    def move(self,k,now):
        q=self.quotes[k]
        if not q or not 0<=now-q[-1][0]<=3:return None
        base=next((p for t,p in reversed(q) if 60<=q[-1][0]-t<=63),None)
        return None if not base else round((q[-1][1]/base-1)*100,6)

    def status(self,now,names):
        parts=[]
        for k in CONTRACTS:
            value=self.move(k,now)
            state=self.states[k]
            if self.disabled:state='연결 중단'
            elif self.quotes[k] and now-self.quotes[k][-1][0]>3:state='지연'
            elif value is not None:state='상승 충족' if value>=.05 else '기준 미달'
            parts.append(k[:2]+' '+state)
        return ' · '.join(['미국 자료 대기' if self.active is None else '미국 후보 '+str(len(set(self.active)&set(names)))+'종목',*parts])

    def match(self,code,h,index,now):
        if not self.active or code not in self.active or len(h)<121:return ''
        if not self.flat.get(code) or h[-1][index]>h[-61][index]:return ''
        up=[k[:2] for k in CONTRACTS if (self.move(k,now) or 0)>=.05]
        if not up or self.disabled:return self.active[code][0]+' · 미국 반응'
        return self.active[code][0]+' · '+'/'.join(up)+' 선물↑'
