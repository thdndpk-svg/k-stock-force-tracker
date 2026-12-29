"""Forward-only paper experiment. No subscription, order or brokerage calls."""
import asyncio
import json
import math
import time
from datetime import date
from urllib.request import urlopen

FIRST = '2026-12-23'
VERSION = 'quote60-v1'
ROOT = 'https://raw.githubusercontent.com/thdndpk-svg/k-stock-force-tracker/abc20-results-20261221/'
MIN_GROUP = 30
MIN_TOTAL = 100
LOOKBACK = 5


def session_end(day, part):
    midnight = (date.fromisoformat(day)-date(1970,1,1)).days*86400-32400
    return midnight+60*dict(am=675, pm=920)[part]


def read_session(day, part):
    with urlopen(ROOT+'abc-budget-'+day+'-'+part+'.json',timeout=4) as f:
        return json.loads(f.read(4000000))


def history(day, part, record=None):
    end = session_end(day, part)
    if record is None:record=read_session(day,part)
    desk = record['desk']
    log = desk['learning']
    if (record.get('closed') is not True or record['end']!=end or
            not end-10<=desk['sec']==record['asof']<=end or desk['errors'] or
            log['version']!=VERSION or log['part']!=part or log['error']):
        raise ValueError('incomplete session')
    # When sampling coverage is recorded, apply the same 95% floor as pairs.
    coverage=desk.get('evolution') or {}
    if 'scans' in coverage:
        duration=60*(245 if part=='pm' else 75 if day=='2027-01-04' else 135)
        if coverage.get('duration')!=duration or not .95*duration<=coverage['scans']<=duration:
            raise ValueError('partial session')
    stats = log['stats']
    if not stats or len(stats)>8:
        raise ValueError('missing observations')
    for key,(n,w,s) in stats.items():
        if (len(key)!=3 or set(key)-set('01') or type(n)!=int or not 0<n<=50000 or
                type(w)!=int or not 0<=w<=n or type(s)!=int or abs(s)>500*n):
            raise ValueError('invalid group')
    if sum(x[0] for x in stats.values())!=log['resolved']:
        raise ValueError('inconsistent sample count')
    return stats


def bucket(d,c):
    share = d.state.get(c,{}).get('share')
    if share is None or not math.isfinite(share) or not 0<=share<=100:
        return None
    _,p,_,_,q = d.tapes[c].last
    if not q or not q[0]>0 or p<q[0] or not q[2]>q[3]>0:
        return None
    return '%d%d%d'%(share>=55,p*100>=q[0]*101,(q[2]-q[3])*1000>q[3])


class Experiment:
    def __init__(self, pick, wave):
        self.pick,self.wave = pick,wave
        self.part = wave.part
        pick.learner = wave.learner = self
        self.model,self.stats,self.pending = {},{},{}
        self.used,self.skipped = [],[]
        self.total = self.resolved = self.dropped = 0
        self.mean = 0
        self.started = False
        self.first_scan = self.locked_at = self.frozen = None
        self.load_requested = False
        self.late = False
        self.error = None
        self.next_scan = wave.start
        self.last = {}
        self.decisions = []
        self.changed = {'I':0,'J':0}
        self.recent = []
        self.checked = self.correct = self.benchmark = 0
        self.quote_gap = False

    def lock(self,t):
        if not self.started:
            self.started=True
            self.locked_at=t

    def pm_warmup(self,now):
        # The PM job follows the AM close. Bound startup to one 5s history
        # request plus 1s clock granularity. A reconnect cannot restart it.
        return (self.part=='pm' and self.first_scan is not None and
                self.first_scan<=now<=self.first_scan+6 and now<self.wave.end)

    async def load(self,day,days,desk=None,account=None):
        if self.load_requested:return
        self.load_requested=True
        fund=getattr(desk,'kfund',None)
        prior = sorted({x for x in days if FIRST<=x<day})[-LOOKBACK:]
        source={}
        async def get(x):
            if desk is None:
                return await asyncio.wait_for(asyncio.to_thread(history,x,self.part),5)
            record=await asyncio.wait_for(asyncio.to_thread(read_session,x,self.part),5)
            if not isinstance(record,dict):raise ValueError('invalid period')
            old=record.get('fund',{})
            if (old.get('amount',100000)!=self.wave.base or old.get('fallback') or
                    (fund is not None and (fund.get('fallback') or fund.get('amount')!=self.wave.base
                     or old.get('amount')!=self.wave.base or not fund.get('since')
                     or old.get('since')!=fund['since'] or x<fund['since']))):
                raise ValueError('different simulation principal')
            source[x]=record
            return history(x,self.part,record)
        records = await asyncio.gather(*(get(x) for x in prior),return_exceptions=True)
        now=int(time.time())
        if desk is not None:
            rows=[(x,session_end(x,self.part),source.get(x)) for x in prior]
            desk.evolution.call('prepare',desk,rows,now,account)
        if self.started or (self.part=='pm' and self.first_scan is not None and not self.pm_warmup(now)):
            self.late = bool(prior)
            self.skipped = prior
            return
        self.frozen=now
        for x,stats in zip(prior,records):
            if isinstance(stats,BaseException):
                self.skipped.append(x)
                continue
            self.used.append(x)
            for key,(n,w,s) in stats.items():
                group = self.model.setdefault(key,[0,0,0])
                group[0]+=n
                group[1]+=w
                group[2]+=s
                self.total+=n
        self.mean = sum(r[2] for r in self.model.values())/max(1,self.total)

    def rate(self,d,c,t,kind):
        key = bucket(d,c)
        n,w,s = self.model.get(key,(0,0,0))
        if n<MIN_GROUP or self.total<MIN_TOTAL:
            return 0,False
        # Shrink toward the session average. All figures are basis points.
        lift = (s-n*self.mean)/(n+MIN_GROUP)
        avoid = lift<=-10 and s<0
        self.last[kind] = dict(time=t,code=c,name=d.names[c],group=key,n=n,wins=w,
                               avg=round(s/n,2),lift=round(lift,2),avoid=avoid)
        return lift,avoid

    def order(self,d,t,kind,codes):
        if codes:self.lock(t)
        if self.total<MIN_TOTAL or not codes:
            return codes
        # Preserve the order of unscored slots. A missing group is not a forecast.
        rated = {}
        for c in codes:
            if self.model.get(bucket(d,c),[0])[0]>=MIN_GROUP:
                rated[c]=self.rate(d,c,t,kind)
        if not rated:return codes
        best = iter(sorted((c for c in rated if not rated[c][1]),key=lambda c:-rated[c][0]))
        ranked = [next(best) if c in rated else c for c in codes
                  if c not in rated or not rated[c][1]]
        if not ranked or ranked[0]!=codes[0]:
            self.changed[kind]+=1
            self.record(kind,t,codes[0],ranked[0] if ranked else None)
        if codes[0] in rated:
            self.rate(d,codes[0] if rated[codes[0]][1] else ranked[0],t,kind)
        else:
            self.last.pop(kind,None)
        return ranked

    def record(self,kind,t,old,new):
        if self.decisions and self.decisions[-1][1:]==[kind,old,new]:return
        self.decisions=(self.decisions+[[t,kind,old,new]])[-30:]

    def allow_wave(self,d,c,t):
        self.lock(t)
        if self.total<MIN_TOTAL or not self.rate(d,c,t,'J')[1]:
            return True
        self.changed['J']+=1
        self.record('J',t,c,None)
        self.wave.wait='이전 구간 성과 부진 · 진입 보류'
        return False

    def reset(self):
        self.dropped+=len(self.pending)
        self.pending.clear()
        self.wave.reset()
        self.pick.mark=None
        self.pick.weak=0
        if self.pick.position and not self.pick.position.get('qty'):
            self.pick.cancel('시세 재연결')

    def call(self,method,*args):
        if self.error:return
        try:getattr(self,method)(*args)
        except Exception as exc:self.error=type(exc).__name__

    def tick(self,d,c,t,p,flow,q):
        self.pick.tick(d,c,t,p,flow,q)
        self.wave.tick(d,c,t,p,flow,q)
        row = self.pending.get(c)
        if not row or t>=d.end:return
        signal,key,entry,ask = row
        due = entry+60 if entry else signal+1
        if not due<=t<=due+(5 if entry else 4):return
        if (not flow or not q or not q[2]>q[3]>0 or min(flow[3:5])<1 or
                c in d.paused or self.wave.blocked(d,c)):return
        if not entry:
            if q[2]*1003<=self.wave.base*1000:
                self.pending[c] = (signal,key,t,q[2])
            return
        bps = round(10000*(q[3]/ask-1)-30)
        stat = self.stats.setdefault(key,[0,0,0])
        stat[0]+=1
        stat[1]+=int(q[3]*1000>ask*1003)
        stat[2]+=max(-500,min(500,bps))
        self.resolved+=1
        n,_,net=self.model.get(key,(0,0,0))
        if self.total>=MIN_TOTAL and n>=MIN_GROUP:
            profit=q[3]*1000>ask*1003
            self.checked+=1
            self.correct+=int((net+MIN_GROUP*self.mean>0)==profit)
            self.benchmark+=int((self.mean>0)==profit)
        self.recent = (self.recent+[[c,key,signal,entry,ask,t,q[3],bps]])[-10:]
        del self.pending[c]

    def sample(self,d,t):
        if not d.start<=t<d.end:return
        if self.first_scan is None:self.first_scan=t
        # Empty PM scans cannot choose an instrument or create a forecast.
        if not self.pm_warmup(t):self.lock(t)
        if self.pick.position and self.pick.position['code'] not in d.tapes:
            self.quote_gap=True
        self.pick.scan(d,t)
        self.wave.sample(d,t)
        for account in (self.pick,self.wave):
            pos=account.position
            if pos and pos['signal']==t:
                key=bucket(d,pos['code'])
                n,_,net=self.model.get(key,(0,0,0))
                forecast=round((net+MIN_GROUP*self.mean)/(n+MIN_GROUP),2) if (
                    self.total>=MIN_TOTAL and n>=MIN_GROUP) else None
                pos.update(group=key,samples=n,forecastBps=forecast)
        for c,(signal,key,entry,_) in list(self.pending.items()):
            if t>(entry+65 if entry else signal+5):
                self.dropped+=1
                del self.pending[c]
        if t<self.next_scan or t+70>=d.end:return
        self.next_scan=t+75
        for c in sorted(d.core):
            row=d.tapes[c].last
            if not row or c in self.pending or not 0<=t-row[0]<=2:continue
            _,p,_,flow,q=row
            if (not q or not flow or q[2]*1003>self.wave.base*1000 or min(flow[3:5])<1 or
                    not 0<q[6]<15 or q[2]*1000>q[3]*1002 or self.wave.blocked(d,c)):continue
            key=bucket(d,c)
            if key:
                self.lock(t)
                self.pending[c]=(t,key,0,0)

    def view(self,full):
        data=dict(version=VERSION,part=self.part,error=self.error,used=self.used,skipped=self.skipped,
                  firstScan=self.first_scan,lockedAt=self.locked_at,frozen=self.frozen,
                  late=self.late,trained=self.total,mean=round(self.mean,2) if self.total else None,
                  active=self.total>=MIN_TOTAL and any(n>=MIN_GROUP for n,_,_ in self.model.values()),
                  resolved=self.resolved,pending=len(self.pending),dropped=self.dropped,
                  checked=self.checked,correct=self.correct,benchmark=self.benchmark,
                  quoteGap=self.quote_gap,changed=self.changed,last=self.last)
        if full:data.update(stats=self.stats,model=self.model,recent=self.recent,decisions=self.decisions)
        for key,a in [('I',self.pick),('J',self.wave)]:
            sales=[x for x in a.trades if x.get('exit')]
            data[key]=dict(base=a.base,cash=a.cash,position=a.position,wait=a.wait,
                           real=sum(x['pnl'] for x in sales),count=len(sales),
                           wins=sum(x['pnl']>0 for x in sales),signals=len(a.trades),
                           trades=a.trades if full else a.trades[-1:])
        return data
