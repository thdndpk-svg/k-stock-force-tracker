"""Forward-only challenger accounts. No data requests, notifications or orders."""
from collections import defaultdict, deque
from math import log, isfinite
from statistics import correlation, fmean, StatisticsError
import abc_exit_lab as lab

VERSION = 'pairs-v1'
CAPITAL = 100000
# Profile 0 is always read directly from the production paper ledger.
PROFILES = ((4,2.0),(2,1.75),(6,2.5))
MIN_DAYS = 2
MIN_TRADES = 6
SEED = dict.fromkeys(lab.KEYS,CAPITAL)


def corr(x,y):
    try:return correlation(x,y)
    except StatisticsError:return 0.


def variants(h,reverse):
    """Two challengers on exactly the same 121 consecutive paired observations."""
    if len(h)<121:return []
    pairs=list(h)
    logs=[log(b/a) for a,b in pairs]
    prior=logs[:-1]
    mean=fmean(prior)
    var=sum((p-mean)**2 for p in prior)/len(prior)
    z=(logs[-1]-mean)/var**.5 if var>1e-18 else 0
    band=None
    if abs(z)>=1.75:
        xs,ys=prior[:-1],prior[1:]
        u,v=fmean(xs),fmean(ys)
        den=sum((p-u)**2 for p in xs)
        phi=sum((x-u)*(y-v) for x,y in zip(xs,ys))/den if den>1e-15 else 0
        if 0<phi<1 and -log(2)/log(phi)<=600:band=int(z>0)
    output=[]
    for side in range(2 if reverse else 1):
        lead,follow=pairs[-1][side],pairs[-1][1-side]
        impulse=lead/pairs[-2][side]-1>=.001-1e-12 and follow<=pairs[-2][1-side]
        if not impulse and band!=side:continue
        if impulse:
            a,b=([q[j]/p[j]-1 for p,q in zip(pairs,pairs[1:])] for j in (side,1-side))
            sync=corr(a,b)
        for i,(lag,threshold) in enumerate(PROFILES[1:],1):
            hit=False
            if impulse:
                rho=corr(a[:-lag],b[lag:])
                hit=rho>=.35 and rho-max(corr(b[:-lag],a[lag:]),sync)>=.10
            wide=band==side and abs(z)>=threshold
            if hit or wide:
                output.append((i,side,'ABC' if hit and wide else 'A' if hit else 'B'))
    return output


def compact(rows,capital=CAPITAL):
    """Only settled, complete sessions can enter a subsequent comparison."""
    return {k:[a['n'],a['balance']-capital,round(a['dd']*capital),
               int(bool(a['held'] or a['gaps']))] for k,a in rows.items()}


def valid_table(table,capital=CAPITAL):
    if not isinstance(table,list) or len(table)!=3:return False
    for profile in table:
        if set(profile)!=set(lab.KEYS):return False
        for r in profile.values():
            if len(r)!=4 or not all(type(z)==int for z in r):return False
            n,pnl,dd,gap=r
            if not (0<=n<=10000 and -capital<=pnl<=100*capital and
                    -capital<=dd<=0 and gap in (0,1)):return False
            if not n and (pnl or dd):return False
    return True


def choose(days,base,others,capital=CAPITAL):
    """Paired comparisons on the same sessions. Penalize drawdown and inactivity."""
    winner=dict(profile=base[0],key=base[1],days=0,trades=0,edge=0,changed=False)
    best=0
    for pair in others:
        evidence=[]
        for day in days:
            ref=day[base[0]][base[1]]
            alt=day[pair[0]][pair[1]]
            if ref[3] or alt[3]:continue
            evidence.append((ref,alt))
        n=sum(a[0] for _,a in evidence)
        pnl=sum(a[1] for _,a in evidence)
        diff=sum(a[1]-b[1] for b,a in evidence)
        better=sum(a[1]>b[1] and a[1]>0 for b,a in evidence)
        score=sum(a[1]-b[1]+.5*(a[2]-b[2]) for b,a in evidence)
        if (n>=MIN_TRADES and better>=MIN_DAYS and pnl>0 and
                diff*1000>=capital*len(evidence) and score/max(1,len(evidence))>best):
            best=score/len(evidence)
            winner=dict(profile=pair[0],key=pair[1],days=len(evidence),
                        trades=n,edge=diff,changed=True)
    return winner


def plan(tables,capital=CAPITAL):
    rules={}
    for key in lab.KEYS:
        rules[key]=choose(tables,(0,key),[(i,key) for i in (1,2)],capital)
    exits={}
    for k in 'ABC':
        i=rules[k+'1']['profile']
        exits[k]=choose(tables,(i,k+'1'),[(i,k+str(j)) for j in range(2,6)],capital)
    return rules,exits


def traits(row):
    return (int(row['flow']>0),None if row['us'] is None else int(row['us']>0),
            int(row['issue']>0))


def opening_examples(record,start,capital=CAPITAL):
    pre=record.get('preopen') or {}
    if not 0<pre.get('stamp',0)<=pre.get('frozen',0)<start:return []
    seen=set()
    samples=[]
    for r in pre.get('rows',[]):
        q=r.get('quotes',[])
        if r['code'] in seen:raise ValueError('duplicate opening symbol')
        seen.add(r['code'])
        if len(q)!=4:continue
        t,ask,u,bid=q
        if not all(type(x) in (int,float) and isfinite(x) for x in (t,ask,u,bid)):continue
        if not (start<=t<=start+5 and start+3600<=u<=start+3605 and
                0<ask*1003<=capital*1000 and bid>0):continue
        samples.append((traits(r),max(-500,min(500,round((bid/ask-1)*10000-30)))))
    if len(samples)<2:return []
    avg=fmean(y for _,y in samples)
    return [(x,y-avg) for x,y in samples]


def rerank(rows,sessions):
    """Shrink each signal's excess first-hour performance, capped at 6 points."""
    groups=defaultdict(list)
    for examples in sessions:
        grouped=defaultdict(list)
        for factors,y in examples:
            for j,v in enumerate(factors):
                if v is not None:grouped[j,v].append(y)
        for key,values in grouped.items():groups[key].append(values)
    result=[]
    for row in rows:
        delta=0
        for j,v in enumerate(traits(row)):
            sets=groups[j,v]
            n=sum(map(len,sets))
            if len(sets)>=2 and n>=8:
                delta+=max(-2,min(2,sum(map(sum,sets))/(n+10)/25))
        result.append(dict(code=row['code'],name=row['name'],before=row['score'],
                           adjustment=round(delta,2),score=round(row['score']+delta,2)))
    return sorted(result,key=lambda r:(-r['score'],r['code']))


class Evolution:
    def __init__(self,start,end,part,capital=CAPITAL):
        self.capital=capital
        self.start,self.end,self.part=start,end,part
        self.rules,self.exits=plan([])
        self.used,self.skipped=[],[]
        self.hdays=[]
        self.h=None
        self.hrows=[]
        self.frozen=None
        self.error=None
        self.late=False
        self.tables=[]
        self.scans=0
        self.ready=0
        self.labs=[]
        self.series=defaultdict(lambda:deque(maxlen=121))
        self.cool={}
        self.active=set()
        self.last=None
        self.pending=defaultdict(list)
        self.trials=[0,0,0]
        self.missed=[0,0,0]
        self.saved=None
        self.dirty=True
        self.symbols={}
        self.base=None

    def call(self,method,*args):
        if self.error:return
        try:getattr(self,method)(*args)
        except Exception as exc:self.error=type(exc).__name__

    def prepare(self,d,records,now,account):
        if self.frozen is not None or self.late:return
        # PM starts after the AM job. Never switch after a 121-point pair
        # window, a benchmark fill, or a challenger signal. AM stays strict.
        warm=(self.part=='pm' and d.learning.pm_warmup(now) and not self.ready
              and not any(self.trials) and not (self.base and self.base.rows))
        if (self.last is not None or now>=self.start) and not warm:
            self.late=True
            return
        hsets=[]
        seen=set()
        for day,end,record in records:
            if day in seen:continue
            seen.add(day)
            try:
                desk=record['desk']
                if (record.get('closed') is not True or record['end']!=end or
                    end>=self.start or not end-10<=record['asof']==desk['sec']<=end
                    or desk['errors']):raise ValueError('partial')
                data=desk['evolution']
                expected=60*(245 if self.part=='pm' else 75 if day=='2027-01-04' else 135)
                if (data['version']!=VERSION or data['part']!=self.part or data['error']
                    or data['duration']!=expected or type(data['ticks'])!=int or data['ticks']<=0
                    or not .95*expected<=data['scans']<=expected):
                    raise ValueError('incomplete')
                if self.part=='am':
                    try:
                        examples=opening_examples(desk,end-expected,self.capital)
                        if examples:
                            hsets.append(examples)
                            self.hdays.append(day)
                    except (TypeError,ValueError,KeyError,OverflowError,IndexError):pass
                if not 0<data['ready']<=expected or not valid_table(data['bench'],self.capital):
                    raise ValueError('invalid')
                self.tables.append(data['bench'])
                self.used.append(day)
            except Exception:
                self.skipped.append(day)
                continue
        self.rules,self.exits=plan(self.tables,self.capital)
        self.frozen=now
        if d.trial and not d.trial.invalid and self.part=='am':
            snap=d.trial.snap
            if not snap['stamp']<=snap['frozen']<=now<self.start:return
            self.hrows=rerank(snap['rows'],hsets)[:snap['top']]
            self.h=account('E',self.capital,self.end,False)

    def hstep(self,d,t,ranked):
        if not self.h:return
        allowed={x['code'] for x in self.hrows}
        pool=[x for x in ranked if x[0] in allowed] if t<self.start+3600 else []
        self.h.step(t,pool,d.state)

    def risk(self,d):
        if self.h and self.h.position and not self.h.position.get('qty'):
            if d.factor(self.h.position['code'])['hold']:self.h.cancel('위험 공시')

    def reset(self):
        self.series.clear()
        self.active.clear()
        for x in self.labs:x.history.clear()
        for waiting in self.pending.values():
            for i,_,_ in waiting:self.missed[i]+=1
        self.pending.clear()
        if self.h:
            self.h.mark=None
            self.h.weak=0
            if self.h.position and not self.h.position.get('qty'):self.h.cancel('재연결')

    def tick(self,d,c,t,p,flow,q):
        if t<self.start or t>=self.end:return
        if self.h and c in d.trial.pool:self.h.trade(c,t,p,flow,q)
        if not self.labs or c not in self.symbols:return
        for x in self.labs:
            x.tick(c,t,p,flow)
            if x.dirty:self.dirty=True
        waiting=self.pending.get(c)
        if not waiting:return
        for rec in waiting[:]:
            i,ts,mask=rec
            if t<=ts:continue
            waiting.remove(rec)
            if t>ts+5:
                self.missed[i]+=1
                continue
            self.labs[i-1].enter([ts,c,mask,t,p*1003,[]],self.symbols[c][1])
            self.dirty=True

    def sample(self,d,t,tape):
        if not self.start<=t<self.end or not getattr(tape,'lab',None):return
        if not self.labs:
            self.symbols=dict(tape.symbols)
            self.base=tape.lab
            pairs=[(s,a,self.base.peer[a]) for s,a in self.base.leader.items()]
            self.labs=[lab.Lab(self.end,pairs) for _ in range(2)]
            self.pairs=[(a,b,True) for _,a,b in pairs if a in d.core and b in d.core]
            self.pairs.extend((self.base.leader[s],c,False) for c,(_,s) in tape.extra.items()
                              if s in self.base.leader and self.base.leader[s] in d.core and c in d.core)
        if self.last is not None and t!=self.last+1:
            self.series.clear()
            self.active.clear()
        self.last=t
        self.scans+=1
        available=False
        for waiting in self.pending.values():
            for rec in waiting[:]:
                if t>rec[1]+5:
                    self.missed[rec[0]]+=1
                    waiting.remove(rec)
        seen=set()
        for a,b,reverse in self.pairs:
            x,y=d.tapes[a].last,d.tapes[b].last
            series=self.series[a,b]
            if not x or not y or not (0<=t-x[0]<=2 and 0<=t-y[0]<=2):
                series.clear()
                continue
            series.append((x[1],y[1]))
            if len(series)>=121:available=True
            for i,side,kinds in variants(series,reverse):
                c=a if side else b
                mask=''
                for k in kinds:
                    key=i,k,c
                    seen.add(key)
                    if key in self.active or t-self.cool.get(key,-1000)<300:continue
                    self.cool[key]=t
                    mask+=k
                if mask:
                    self.pending[c].append((i,t,mask))
                    self.trials[i]+=1
        self.active=seen
        self.ready+=int(available)

    def view(self,now,full,describe):
        out=dict(version=VERSION,part=self.part,error=self.error,used=self.used,skipped=self.skipped,
                 late=self.late,frozen=self.frozen,hdays=self.hdays,hrows=self.hrows,
                 scans=self.scans,ready=self.ready,duration=self.end-self.start,
                 ticks=self.base.total if self.base else 0)
        if self.error or not self.base:return out
        if self.base.errors:out['error']='source';return out
        if self.h:
            data=describe(self.h,now,full)
            data.pop('trace',None)
            out['h']=data
        sources=[self.base]+self.labs
        # Lab.live can clear the baseline dirty flag before the desk is serialized.
        stamp=tuple((len(x.rows),sum(sum(e is not None for e in r[5]) for r in x.rows))
                    for x in sources)
        if self.dirty or stamp!=self.saved:
            self.traces=[{} for x in sources]
            self.signals=[{k:sum(k in r[3] for r in x.rows) for k in 'ABC'} for x in sources]
            self.book=[lab.accounts(x.rows,dict.fromkeys(lab.KEYS,self.capital),trace=self.traces[i]) for i,x in enumerate(sources)]
            self.saved=stamp
            self.dirty=False
            for x in self.labs:x.dirty=False
        out['bench']=[compact(x,self.capital) for x in self.book]
        out['rules']=self.rules
        out['lastSales']={k:sales[-1] for k,r in self.rules.items()
                          if (sales:=self.traces[r['profile']].get(k))}
        out['signals']=self.signals
        out['refBlocked']={k:a['blocked'] for k,a in self.book[0].items()}
        out['exits']=self.exits
        out['attempts']=self.trials[1:]
        out['missed']=self.missed[1:]
        out['accounts']={k:self.book[r['profile']][k] for k,r in self.rules.items()}
        out['chosenSales']={k:sales[-1] for k,r in self.exits.items()
                            if (sales:=self.traces[r['profile']].get(r['key']))}
        out['chosen']={k:self.book[r['profile']][r['key']] for k,r in self.exits.items()}
        if full:
            out['evidence']=self.tables
            out['fills']=[x.rows for x in self.labs]
        return out
