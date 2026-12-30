"""Independent forward paper desks. No order endpoints. All times are exchange seconds."""
import asyncio
import json
import math
import time
from collections import deque
from urllib.request import urlopen
from abc_radar import Radar, shortlist, RISK, SECTOR
from theme_engine import classify_stock
import abc_events as events
import abc_preopen
from abc_wave import Wave
from abc_engulf import Engulf
import abc_breakout
from abc_learning import Experiment
import abc_daily
from abc_edge import Edge
from abc_leaders import Leaders
import abc_foreign
import abc_sector
import abc_solo
from abc_evolve import Evolution
from datetime import datetime

PRICE = 'H0STCNT0'
BOOK = 'H0STASP0'
BUDGETS = (100000, 5000000)
LABEL = {'E':'시초 돌파', 'F':'눌림 반등', 'G':'호가 우위'}


def details(r):
    # H0STCNT0: VWAP, open, ask/bid, cumulative turnover, previous day same-time volume, daily %.
    try:
        avg,op,ask,bid,value,prev,change = [float(r[i] or 0) for i in (6,7,10,11,14,41,5)]
        if not all(math.isfinite(x) for x in (avg,op,ask,bid,value,prev,change)):return None
        return (avg,int(op),int(ask),int(bid),int(value),int(prev),change)
    except (IndexError,ValueError,OverflowError):
        return None


def relative(series):
    # Keep only ratios. Chain consecutive opening volume ratios back to yesterday ... day -14.
    if not series:return None,0
    if len(series)<14:return round(series[-1],3),1
    frac=1
    total=0
    for ratio in reversed(series[-14:]):
        frac/=ratio
        total+=frac
    return round(14/total,3),14


class OrderBook:
    def __init__(self):
        self.last=None
        self.events=deque(maxlen=2500)

    def add(self,t,ask,bid,aq,bq):
        if min(aq,bq,bid)<=0 or ask<=bid:
            self.__init__()
            return
        if self.last:
            ts,a,b,x,y=self.last
            if t<ts:return
            if t-ts>3:self.events.clear()
            else:
                # Positive contribution of new bid demand and withdrawn ask supply.
                e=(bq if bid>=b else 0)-(y if bid<=b else 0)
                e-=(aq if ask<=a else 0)-(x if ask>=a else 0)
                self.events.append((t,e))
        self.last=(t,ask,bid,aq,bq)

    def pressure(self,t):
        if not self.last or not 0<=t-self.last[0]<=2:return None
        while self.events and self.events[0][0]<=t-10:self.events.popleft()
        if len(self.events)<4 or self.events[0][0]>t-5:return None
        return round(sum(v for _,v in self.events)/sum(self.last[-2:]),3)


class Tape:
    def __init__(self):
        self.hist=deque(maxlen=210)
        self.opening=None
        self.last=None
        self.confirm={}
        self.book=OrderBook()

    def ingest(self,t,p,v,flow,info,start,history):
        if self.last and (t<self.last[0] or v<=self.last[2]):return False
        self.last=(t,p,v,flow,info)
        if self.hist and t==self.hist[-1][0]:self.hist.pop()
        self.hist.append(self.last)
        if start<=t<start+300:
            if not self.opening:
                self.opening=[t,p,p,t,0,0,[]]
            o=self.opening
            o[1]=max(o[1],p)
            o[2]=min(o[2],p)
            o[3]=t
            if t>=start+295 and o[0]<=start+5 and info and info[5]>0 and v/info[5]>=1e-7:
                o[6]=history[-13:]+[round(v/info[5],8)]
                o[4],o[5]=relative(o[6])
        return True

    def assess(self,now,start):
        s=dict(why={k:'체결 대기' for k in LABEL},rank=0)
        h=list(self.hist)
        def wait(reason):
            self.confirm.clear()
            s['why']=dict.fromkeys(LABEL,reason)
            return s
        if not h:return wait('체결 대기')
        t,p,v,flow,q=h[-1]
        if not 0<=now-t<=2:return wait('체결 지연')
        if not q or not flow or not (q[2]>q[3]>0 and q[0]>0):return wait('호가·체결 확인 중')
        avg,op,ask,bid,value,prev,change=q
        spread=100*(ask/bid-1)
        s.update(t=t,spread=round(spread,3),vs=round(100*(p/avg-1),2),change=round(change,2),ask=ask)
        if self.opening and self.opening[4] and now>=start+300:
            s.update(rv=self.opening[4],days=self.opening[5])
        pressure=self.book.pressure(now)
        if pressure is not None:s['ofi']=pressure
        if abs(change)>=15:return wait('급등락 제외')
        if spread>.15+1e-9:return wait('호가 차이 초과')
        def at(sec):
            return next((row for row in reversed(h) if sec<=now-row[0]<=sec+4),None)
        a,b,c=at(10),at(30),at(60)
        if not (a and b and c and a[3] and c[4]) or sum(y[0]>=now-60 for y in h)<15:
            return wait('1분 표본 대기')
        if any(y[0]-x[0]>6 for x,y in zip(h,h[1:]) if y[0]>=now-60):
            return wait('연속 체결 대기')
        turnover=value-c[4][4]
        sell,buy=flow[1]-a[3][1],flow[2]-a[3][2]
        if min(buy,sell)<0 or buy+sell<=0 or c[4][4]<=0 or turnover<0:return wait('수급 대기')
        share=buy/(buy+sell)
        s.update(value=turnover,share=round(100*share,1))
        s['rank']=round(min(25,turnover/1e8*4)+share*30+min(20,max(0,change*2))+min(15,5*v/prev if prev>0 else 0),2)
        if turnover<100000000:return wait('1분 거래대금 부족')
        if p<avg:return wait('VWAP 회복 대기')
        if p>b[1]*1.02:return wait('추격 방지')
        # Require a fresh crossing. Confirmation is measured on five distinct exchange seconds.
        def test(k,condition,line,reason,threshold):
            prev=self.confirm.get(k)
            if prev and (t-prev[1]>2 or p<=prev[2] or (k=='G' and not condition)):prev=None
            if prev is None and condition and p>line:prev=(t,t,line)
            if not prev:
                self.confirm.pop(k,None)
                s['why'][k]=reason
                return
            self.confirm[k]=(prev[0],t,prev[2])
            seconds=t-prev[0]
            if seconds>15 or p>prev[2]*1.006:
                self.confirm.pop(k,None)
                s['why'][k]='돌파 이탈'
            elif seconds<5:s['why'][k]=f'돌파 유지 {seconds}/5초'
            elif share<threshold:s['why'][k]='매수세 대기'
            elif k=='F' and not condition:s['why'][k]='눌림 재확인'
            else:
                s['why'][k]='조건 충족'
                s.setdefault('line',{})[k]=prev[2]
        o=self.opening
        if now<start+300:s['why']['E']='첫 5분 집계'
        elif now>=start+3600:s['why']['E']='개장 1시간 종료'
        elif not o or o[0]>start+5 or o[3]<start+295 or not o[4]:s['why']['E']='시초 자료 부족'
        elif o[4]<3:s['why']['E']='상대량 3배 미만'
        else:test('E',op>0 and p>op and a[1]<=o[1],o[1],'시초 고점 대기',.60)
        earlier=[x for x in h if 60<=now-x[0]<=180]
        pull=[x for x in h if 10<=now-x[0]<60]
        if not earlier or not pull or earlier[0][0]>now-120:s['why']['F']='눌림 표본 대기'
        else:
            peak=max(x[1] for x in earlier)
            lo=min(x[1] for x in pull)
            pivot=max(x[1] for x in pull)
            ok=(peak>=avg*1.004 and lo>=avg*.997 and lo<=avg*1.003 and
                pivot-lo<peak-min(x[1] for x in earlier) and
                (a[2]-c[2])*max(1,c[0]-earlier[0][0])<(c[2]-earlier[0][2])*(a[0]-c[0]) and
                v-a[2]>(a[2]-b[2])/2)
            test('F',ok,pivot,'VWAP 눌림 대기',.55)
        test('G',pressure is not None and pressure>=.25 and flow[4]>flow[3] and p>a[1],
             a[1],'호가 수집 대기' if pressure is None else '매수 우위 대기',.60)
        return s


class Account:
    def __init__(self,k,amount,end,pm):
        self.key=k
        self.amount=amount
        self.end=end
        self.base=self.cash=None if pm else amount
        self.position=None
        self.trades=[]
        self.cool={}
        self.mark=None
        self.trace=deque(maxlen=90)
        self.weak=0
        self.focus=None
        self.wait='체결 대기'

    def decide(self,now,sorted_rows):
        if self.cash is None:self.wait='오전 정산 확인 중';return
        if self.position:
            a=self.position
            if not a.get('qty') and now-a['signal']>5:self.cancel('5초 내 미체결')
            return
        self.focus=None
        self.wait='예산 내 후보 대기'
        if now+65>=self.end:self.wait='구간 마감 준비';return
        for code,name,s in sorted_rows:
            if not s.get('ask') or s['ask']*1003>self.cash*1000:continue
            why=s['why'][self.key]
            if now<self.cool.get(code,0):why='재진입 대기'
            if not self.focus or why=='조건 충족':
                self.focus=code
                self.wait=why
            if why!='조건 충족':continue
            self.position=dict(code=code,name=name,signal=now,trigger=s['ask'],line=s['line'][self.key],
                share=s['share'],value=s['value'],rv=s.get('rv'),days=s.get('days'),ofi=s.get('ofi'),vs=s['vs'])
            self.trades.append(self.position)
            self.cool[code]=now+300
            self.mark=None
            self.weak=0
            return

    def cancel(self,reason):
        self.position['reason']=reason
        self.position=self.mark=None

    def trade(self,code,t,p,flow,q):
        a=self.position
        if not a or code!=a['code'] or t<=a['signal']:return
        if 'qty' not in a and t-a['signal']>5:return self.cancel('5초 내 미체결')
        if not q or not flow or not q[2]>q[3]>0:return
        avg,op,ask,bid=q[:4]
        if 'qty' not in a:
            if p<=a['line'] or p<avg or ask>a['trigger']*1.005 or ask>bid*1.001500001:
                return self.cancel('돌파·호가 이탈')
            qty=min(self.cash*1000//(ask*1003),flow[3])
            if not qty:return self.cancel('수량 부족')
            cost=(ask*1003*qty+999)//1000
            self.cash-=cost
            a.update(qty=qty,entry=t,cost=cost,buy=ask,high=bid)
        net=a['qty']*bid-a['cost']
        self.mark=[t,bid,net]
        if a.get('decision'):
            if t>a['decision'] and flow[4]>=a['qty']:
                self.cash+=a['qty']*bid
                a.update(exit=t,sell=bid,reason=a['why'],pnl=net,balance=self.cash)
                self.trace.append([t,self.cash-self.amount])
                self.position=self.mark=None
            return
        a['high']=max(a['high'],bid)
        why=None
        if net*1000<=-8*a['cost']:why='손절'
        elif net*1000>=16*a['cost']:why='목표 도달'
        elif a['high']*a['qty']>=a['cost']*1.008 and bid<=a['high']*.995:why='고점 이탈'
        elif t>=min(self.end-15,a['entry']+600):why='시간 한도'
        if why:a.update(decision=t,why=why)

    def step(self,now,ranked,states):
        self.decide(now,ranked)
        a=self.position
        if not a or not a.get('qty'):return
        if not self.mark or not 0<=now-self.mark[0]<=2:
            self.weak=0
            return
        t,p,net=self.mark
        if now%3==0:self.trace.append([now,self.cash+a['cost']+net-self.amount])
        s=states.get(a['code'],{})
        if not a.get('decision') and t-a['entry']>=10:
            broken=p<a['line'] or s.get('vs',0)<0
            weak=broken and s.get('share',100)<42
            if t!=a.get('checked'):
                self.weak=self.weak+1 if weak and t-a.get('checked',t)<=2 else int(weak)
                a['checked']=t
            if self.weak>=3:a.update(decision=now,why='지지 이탈·매도 우위')


def account_data(a,now,full):
    active=a.active if isinstance(a,Radar) else a.position
    filled=bool(active and active.get('qty'))
    mark=a.mark if filled and a.mark and 0<=now-a.mark[0]<=3 else None
    sales=[r for r in a.trades if r.get('exit')]
    return dict(base=a.base,cash=a.cash,held=filled,mark=mark,position=active,focus=getattr(a,'focus',None),
                wait=getattr(a,'wait',''),trace=list(a.trace)[-90:],count=len(sales),
                wins=sum(r['pnl']>0 for r in sales),real=sum(r['pnl'] for r in sales),
                signals=len(a.trades),buys=sum(bool(r.get('qty')) for r in a.trades),trades=a.trades if full else a.trades[-6:])


class Discovery(Account):
    """I: buy the best executable discovery on a later quote, isolated per session."""
    def __init__(self,end,capital=100000):
        super().__init__('I',capital,end,False)
        self.sampled={}
        self.wait_seconds={}
        self.candidates=[]
        self.error=None

    def sources(self,d,t):
        # Only a fresh intraday list or the current trading day's screen.
        rows={}
        if d.radar:
            stamp=d.radar.plan.get('stamp',0)
            if 0<stamp<=t and (stamp+32400)//86400==(t+32400)//86400:
                rows.update({c:('발굴',stamp,x) for c,x in d.radar.pool.items()})
        if d.refresh and 0<=t-d.refresh<=300:
            for x in d.movers:
                rows[x['code']]=('급등',d.refresh,x)
        if d.part=='am' and t<d.start+3600 and d.trial and not d.trial.invalid:
            snap=d.trial.snap
            for x in snap['rows'][:snap['top']]:
                rows[x['code']]=('장전 H',snap['frozen'],x)
        return rows

    def check(self,d,c,t,x,stamp,entry=False):
        if c not in d.tapes:return '구독 대기'
        if c in d.paused or (d.radar and c in d.radar.rejected):return '구독 확인 중'
        item=d.radar.pool.get(c,{}) if d.radar else {}
        if d.factor(c)['hold'] or d.names[c] in d.pick_risks or (x.get('context') or {}).get('hold'):
            return '위험 공시 제외'
        if item.get('veto') or x.get('veto'):return item.get('veto') or x['veto']
        if not entry and (t<self.cool.get(c,0) or stamp<=self.sampled.get(c,-1)):
            return '다음 발굴 대기'
        tick=d.tapes[c].last
        if not tick or not 0<=t-tick[0]<=2 or tick[0]<stamp:return '새 체결 대기'
        _,p,_,flow,q=tick
        if not q or not flow or not q[2]>q[3]>0 or min(flow[3:5])<=0 or q[0]<=0:
            return '호가 대기'
        if q[2]*1003>self.cash*1000:return '예산 초과'
        if not 0<q[6]<15:return '상승률 범위 밖'
        if p<q[0]:return '평균가 회복 대기'
        if q[2]*10000>q[3]*10015:return '호가 차이 초과'
        return '조건 충족'

    def scan(self,d,t):
        if not d.start<=t<self.end:return
        rows=[]
        sources=self.sources(d,t)
        for c,(source,stamp,x) in sources.items():
            why=self.check(d,c,t,x,stamp)
            s=d.state.get(c,{})
            rows.append(dict(code=c,name=x['name'],source=source,stamp=stamp,
                score=x['score'],ask=s.get('ask'),why=why))
        rows.sort(key=lambda r:(r['why']!='조건 충족',r['source']!='장전 H',
                               r['source']!='급등',-r['score'],r['code']))
        if getattr(self,'learner',None) and not self.position and t+65<self.end:
            eligible=[r['code'] for r in rows if r['why']=='조건 충족']
            order=self.learner.order(d,t,'I',eligible)
            for row in rows:
                if row['code'] in eligible and row['code'] not in order:
                    row['why']='과거 유사 조건 부진'
            rows.sort(key=lambda r:order.index(r['code']) if r['code'] in order else len(order))
        self.candidates=rows
        if not self.position and t+65<self.end and (not rows or rows[0]['why']!='조건 충족'):
            reason=rows[0]['why'] if rows else '발굴 목록 대기'
            self.wait_seconds[reason]=self.wait_seconds.get(reason,0)+1
        ranked=[]
        for r in rows:
            if r['why']!='조건 충족':break
            c=r['code']
            state=d.state[c]
            avg=d.tapes[c].last[4][0]
            ranked.append((c,r['name'],dict(ask=r['ask'],why={'I':r['why']},
                line={'I':math.ceil(avg)-1},share=state.get('share'),
                value=state.get('value'),vs=state['vs'])))
        super().step(t,ranked,d.state)
        a=self.position
        if a and a['signal']==t and 'source' not in a:
            c=a['code']
            source,stamp,x=sources[c]
            self.sampled[c]=stamp
            a.update(source=source,stamp=stamp,score=x['score'])
        if not a and not ranked and t+65<self.end:
            self.wait='발굴 목록 대기' if not rows else '매수 가능 호가 대기'

    def tick(self,d,c,t,p,flow,q):
        a=self.position
        if not a or a['code']!=c or t<=a['signal'] or t>=self.end:return
        if not a.get('qty'):
            row=self.sources(d,t).get(c)
            if not row or a['source']!=row[0]:return self.cancel('후보 제외')
            why=self.check(d,c,t,row[2],row[1],True)
            if why!='조건 충족':return self.cancel(why)
        super().trade(c,t,p,flow,q)
        if a.get('exit'):self.cool[c]=t+300

    def snapshot(self,now,full):
        result=account_data(self,now,full)
        return dict(result,error=self.error,total=len(self.candidates),waitSeconds=dict(self.wait_seconds),
                    eligible=sum(r['why']=='조건 충족' for r in self.candidates),
                    candidates=self.candidates if full else self.candidates[:5])


class FirstDiscovery(Discovery):
    """Independent I control. Count actual fills, never cancelled signals."""
    def __init__(self,end,capital):
        super().__init__(end,capital)
        self.filled=set()
        self.excluded=set()
        self.quote_gap=False

    def check(self,d,c,t,x,stamp,entry=False):
        why=super().check(d,c,t,x,stamp,entry)
        if why=='조건 충족' and c in self.filled:
            if not self.position and t+65<self.end:
                self.excluded.add(c)
            return '구간 내 매수 이력'
        return why

    def tick(self,d,c,t,p,flow,q):
        super().tick(d,c,t,p,flow,q)
        if self.position and self.position.get('qty'):
            self.filled.add(self.position['code'])

    def scan(self,d,t):
        if self.position and self.position['code'] not in d.tapes:
            self.quote_gap=True
        super().scan(d,t)

    def reset(self,d):
        self.mark=None
        self.weak=0
        if self.position:
            if self.position.get('qty'):self.quote_gap=True
            else:self.cancel('시세 재연결')

    def call(self,method,d,*args):
        if self.error:return
        try:getattr(self,method)(d,*args)
        except Exception as exc:self.error=type(exc).__name__

    def report(self,now,full,part):
        result=account_data(self,now,full)
        if not full:
            result.pop('trace',None)
            result.pop('trades',None)
        return dict(result,version='I-first-v1',part=part,error=self.error,
                    quoteGap=self.quote_gap,excludedCodes=sorted(self.excluded))


class Desk:
    def __init__(self,start,end,part,names,radar,capital=None):
        self.capital=capital or 100000
        self.start,self.end,self.part=start,end,part
        self.open_time=start if part=='am' else start-3600
        self.names=dict(names)
        self.core=set(names)
        self.solo=abc_solo.Solo(start,end,part,self.capital)
        self.edge=Edge(part,self.capital,end)
        self.leaders=Leaders(start,end,part,self.capital)
        self.foreign=abc_foreign.Foreign(start,end,part,self.capital)
        self.sector=abc_sector.Sector(start,end,part,self.capital)
        self.radar=radar
        self.archive=radar.archive if radar else {}
        self.event_index=events.index(self.archive)
        self.factors={}
        self.brief=radar.plan.get('brief',{}) if radar else {}
        self.timeline=[]
        self.large=Radar(radar.plan,5000000) if radar and capital is None else None
        if self.large and part=='pm':self.large.base=self.large.cash=None
        self.books={k+str(cap):Account(k,cap,end,part=='pm') for cap in ((capital,) if capital else BUDGETS) for k in LABEL}
        self.tapes={c:Tape() for c in names}
        self.history={}
        self.state={}
        self.errors=0
        self.last=0
        self.dynamic=None
        self.ranking=[]
        self.visited={}
        self.reserve=[]
        self.refresh=0
        self.rank_status='조회 대기'
        self.changed=0
        self.channel={PRICE:None,BOOK:None}
        self.pending={}
        self.failed=set()
        self.since={PRICE:0,BOOK:0}
        self.paused=set()
        self.trial = None
        self.forecast = None
        self.movers=[]
        self.pick_risks=set()
        self.discovery=Discovery(end,self.capital)
        self.first_only=FirstDiscovery(end,self.capital)
        self.wave=Wave(start,end,part,capital=self.capital)
        self.learning=Experiment(Discovery(end,self.capital),Wave(start,end,part,capital=self.capital))
        self.evolution=Evolution(start,end,part,self.capital)
        self.catalyst=None
        self.m_flags=set()
        self.kfund=None
        self.breakout=None
        self.engulf=Engulf(self.capital,part,end)

    def catalyst_call(self,method,*args):
        m=self.catalyst
        if not m or m.error:return
        try:return getattr(m,method)(*args)
        except Exception:
            m.error=True
            m.status='재료 검증 오류 · 모의 중지'

    def breakout_call(self,method,*args):
        b=self.breakout
        if b and not b.error:
            try:return getattr(b,method)(*args)
            except Exception:
                b.error=True
                b.state='L 자료 오류 · 정산 보류'

    def wave_call(self,method,*args):
        if self.wave.error:return
        try:getattr(self.wave,method)(self,*args)
        except Exception as exc:
            self.wave.error=type(exc).__name__
            self.errors+=1

    def discovery_call(self,method,*args):
        a=self.discovery
        if a.error:return
        try:getattr(a,method)(self,*args)
        except Exception as exc:
            a.error=type(exc).__name__
            self.errors+=1

    def paper_call(self, method, *args):
        if self.trial and not self.trial.invalid:
            try:
                getattr(self.trial,method)(*args)
            except Exception as exc:
                self.trial.invalid = '비교 중지 · '+type(exc).__name__

    def freeze_once(self, days):
        if self.part != 'am' or self.forecast is not None:
            return
        try:
            plan = self.radar.plan if self.radar else {}
            snapshot = abc_preopen.freeze(plan,self.core,self.start,int(time.time()),days,self.capital)
            if 'rows' in snapshot:
                self.trial = abc_preopen.Trial(snapshot,self.start,self.end,Account,self.capital)
            self.forecast = snapshot
        except Exception as exc:
            self.forecast = {'reason':'장전 자료 확인 필요 · '+type(exc).__name__}

    def refresh_events(self,now,days,fresh,extra=None):
        old=self.archive
        if extra:
            # Keep locally observed events even if a later Pages snapshot is incomplete.
            old=dict(old,items=old.get('items',[])+extra.get('items',[]))
        archive=events.merge(now,days,fresh,old)
        idx=events.index(archive)
        universe={c:(n,SECTOR.get(n,classify_stock(n)[0])) for c,n in self.names.items()}
        brief=events.brief(archive,idx,universe)
        self.archive,self.event_index,self.brief=archive,idx,brief
        self.m_flags={c for x in archive['items'] if x.get('mOnly') and x.get('warning')
                      for c in x.get('codes',[]) if len(x.get('codes',[]))==1}
        self.factors={}
        for radar in (self.radar,self.large):
            if radar:radar.apply_events(idx,brief)
        for a in self.books.values():
            p=a.position
            if p and not p.get('qty') and self.factor(p['code'])['hold']:
                a.cancel('위험 공시 확인')
        self.freeze_once(days)
        self.paper_call('risk',self.factor)
        self.evolution.call('risk',self)
        summary={c:[x['points'],x['hold'],[r['key'] for r in x['reasons']]] for c,x in brief['hits'].items()}
        if not self.timeline or self.timeline[-1][1]!=summary:
            self.timeline.append([brief['checked'],summary])

    def factor(self,c):
        name=self.names.get(c,'')
        if c not in self.factors:
            self.factors[c]=events.score(self.event_index,name,c,SECTOR.get(name,classify_stock(name)[0]))
        return self.factors[c]

    def carry(self,record):
        if not record.get('closed'):return False
        fund=record.get('fund',{})
        if fund.get('fallback') or fund.get('amount',self.capital)!=self.capital:return False
        self.solo.call('restore',record,self.kfund)
        self.catalyst_call('carry',record,self.kfund)
        if self.kfund and self.part=='pm':
            self.edge.call('carry',datetime.fromtimestamp(self.end,events.KST).date().isoformat(),self.kfund,record)
            self.leaders.call('carry',datetime.fromtimestamp(self.end,events.KST).date().isoformat(),self.kfund,record)
            self.foreign.call('carry',datetime.fromtimestamp(self.end,events.KST).date().isoformat(),self.kfund,record)
            self.sector.call('restore',record,self.kfund)
        a=record.get('desk',{}).get('accounts',{})
        for k,account in [*self.books.items(),('D5000000',self.large)]:
            if account is None or account.base is not None:continue
            prev=a.get(k,{})
            if prev.get('held') is False and type(prev.get('cash')) is int and prev['cash']>=0:
                account.base=account.cash=prev['cash']
        return bool(a)

    def reset(self):
        self.solo.call('reset')
        self.paper_call('reset')
        self.wave.reset()
        self.first_only.call('reset',self)
        self.learning.call('reset')
        self.evolution.call('reset')
        self.catalyst_call('reset')
        self.edge.call('reset')
        self.leaders.call('reset')
        self.foreign.call('reset')
        self.sector.call('reset')
        self.breakout_call('reset')
        for ledger in self.engulf.minute.values():ledger.reset()
        self.discovery.mark=None
        self.discovery.weak=0
        if self.discovery.position and not self.discovery.position.get('qty'):
            self.discovery.cancel('시세 재연결')
        self.pending.clear()
        self.paused.clear()
        self.failed.clear()
        self.channel={PRICE:None,BOOK:None}
        self.state={}
        if self.large:self.large.reset()
        for x in self.books.values():
            x.mark=None
            x.weak=0
        for c in self.tapes:
            o=self.tapes[c].opening if self.last>=self.start+300 else None
            self.tapes[c]=Tape()
            self.tapes[c].opening=o

    def trade(self,c,t,p,v,flow,q):
        if c not in self.tapes:return
        if not self.tapes[c].ingest(t,p,v,flow,q,self.open_time,self.history.get(c,[])):return
        self.solo.call('tick',c,t,q,flow)
        if self.large and c in self.large.pool:self.large.tick(c,t,p,v,flow)
        for a in self.books.values():a.trade(c,t,p,flow,q)
        self.paper_call('trade',c,t,p,flow,q)
        self.discovery_call('tick',c,t,p,flow,q)
        self.first_only.call('tick',self,c,t,p,flow,q)
        self.wave_call('tick',c,t,p,flow,q)
        self.learning.call('tick',self,c,t,p,flow,q)
        self.evolution.call('tick',self,c,t,p,flow,q)
        try:
            if not (self.kfund or {}).get('fallback'):
                self.engulf.tick(self,c,t,p,flow,q)
        except Exception:self.engulf.error=True
        self.breakout_call('tick',self,c,t,p,v,flow,q)
        self.catalyst_call('tick',self,c,t,p,v,flow,q)
        self.edge.call('tick',self,c,t,p,flow,q)
        self.leaders.call('tick',self,c,t,p,flow,q)
        self.foreign.call('tick',self,c,t,p,flow,q)
        self.sector.call('tick',self,c,t,p,flow,q)

    def sample(self,t,tape):
        self.kfund=getattr(tape,'fund',None)
        self.solo.call('step',self,t)
        self.breakout_call('sample',t)
        for ledger in self.engulf.minute.values():ledger.sample(t)
        if self.large:
            if self.large.plan['stamp']!=self.radar.plan['stamp']:self.large.update(self.radar.plan)
            self.large.rejected=set(self.radar.rejected)
            self.large.sample(t,tape)
        self.last=t
        self.state={}
        plan=self.radar.plan if self.radar else {}
        risks={x['name'] for x in (plan.get('news') or []) if RISK.search(x['title'])}
        for c,h in self.tapes.items():
            s=h.assess(t,self.open_time)
            item=self.radar.pool.get(c,{}) if self.radar else {}
            factor=self.factor(c)
            if c in self.paused or factor['hold'] or self.names[c] in risks or item.get('veto')=='공시 확인 필요':
                s['why']=dict.fromkeys(LABEL,'교체 중' if c in self.paused else '위험 공시 제외')
            s['baseRank']=round(s['rank']+item.get('baseScore',item.get('score',0))*.1,2)
            s['rank']=round(s['baseRank']+factor['points'],2)
            self.state[c]=s
        ranked=sorted([(c,self.names[c],s) for c,s in self.state.items()],
                      key=lambda r:(-r[2]['rank'],r[0]))
        base=sorted(ranked,key=lambda r:(-r[2]['baseRank'],r[0]))
        before={c:i for i,(c,_,_) in enumerate(base,1)}
        for i,(c,_,s) in enumerate(ranked,1):s['order']=[before[c],i]
        for a in self.books.values():
            if a.key=='G':
                a.step(t,[x for x in ranked if x[0]==self.channel[BOOK]],self.state)
                if not self.channel[BOOK] and a.cash is not None and not a.position:
                    a.wait='호가 구독 보류' if BOOK in self.failed else '집중 감시 호가 대기'
            else:a.step(t,ranked,self.state)
            if a.position and a.position['signal']==t:
                code=a.position['code']
                a.position.update(evidence=self.factor(code),order=self.state[code]['order'],eventAt=self.brief.get('checked'))
            if a.key=='E' and not a.position and a.cash is not None and t>=self.open_time+3600:
                a.wait='개장 1시간 종료'
                a.focus=None

        self.paper_call('step',t,ranked,self.state)
        self.evolution.call('hstep',self,t,ranked)
        self.pick_risks=risks
        self.catalyst_call('sample',self,t)
        self.edge.call('sample',self,t)
        self.leaders.call('sample',self,t)
        self.foreign.call('sample',self,t)
        self.sector.call('sample',self,t)
        self.discovery_call('scan',t)
        self.first_only.call('scan',self,t)
        self.wave_call('sample',t)
        self.learning.call('sample',self,t)
        self.evolution.call('sample',self,t,tape)

    def view(self,now,full=False):
        acc={k:account_data(a,now,full) for k,a in self.books.items()}
        if self.large:
            large=acc['D5000000']=account_data(self.large,now,full)
            large['scan']=self.large.state
            if not self.large.active and self.large.state:
                c=max(self.large.state,key=lambda code:(self.large.state[code][0]=='조건 충족',
                    self.large.priority(code) if len(self.large.state[code])>=6 and self.large.state[code][4] is not None else -1))
                large.update(focus=c,wait=self.large.state[c][0])
        data=dict(capital=self.capital,accounts=acc,names=dict(self.names),states=self.state,extra=self.channel[PRICE],
                  changes=self.changed,depth=self.channel[BOOK],status=self.rank_status,refresh=self.refresh,
                  blocked=sorted(self.failed),errors=self.errors,sec=self.last)
        if self.part=='am':
            try:
                data['preopen'] = self.trial.view(now,full,account_data) if self.trial else (
                    self.forecast or {'reason':'장전 확정 기록 없음'})
            except Exception:
                data['preopen'] = {'reason':'모의 비교 자료 오류'}
        data['wave']=self.wave.view(now,full)
        data['discovery']=dict(self.discovery.snapshot(now,full),part=self.part)
        try:data['firstOnly']=self.first_only.report(now,full,self.part)
        except Exception:data['firstOnly']={'error':'snapshot'}
        try:data['learning']=self.learning.view(full)
        except Exception:data['learning']={'error':'snapshot'}
        try:data['evolution']=self.evolution.view(now,full,account_data)
        except Exception:data['evolution']={'error':'snapshot'}
        try:data['engulf']=self.engulf.view(now,full)
        except Exception:data['engulf']={'error':True}
        if self.breakout:
            data['breakout']=self.breakout_call('view',self,now,full) or dict(error=True,part=self.part)
        if self.catalyst:
            data['catalyst']=self.catalyst_call('view',self,now,full) or dict(error=True,part=self.part)
        try:data['edge']=self.edge.view(now,full)
        except Exception:data['edge']={'error':'snapshot'}
        try:data['leaders']=self.leaders.view(now,full)
        except Exception:data['leaders']={'error':'snapshot'}
        try:data['foreign']=self.foreign.view(now,full)
        except Exception:data['foreign']={'error':'snapshot'}
        try:data['sector']=self.sector.view(now,full)
        except Exception:data['sector']={'error':'snapshot'}
        if self.solo.active:data['solo']=self.solo.call('view',now,full) or dict(error=True)
        if full:data['eventChanges']=self.timeline[-100:]
        if not self.radar and self.brief:data['brief']=self.brief
        if full and self.part=='am':
            data['history']={c:h.opening[6][-13:] for c,h in self.tapes.items() if h.opening and h.opening[6]}
        return data

    def pinned(self,c):
        if any((a.get('position') or {}).get('code')==c for a in self.sector.accounts.values()):
            return True
        # Solo signals need the next quote for both entry and exit.
        if any(a.position and a.position.get('code')==c for a in self.solo.books.values()):
            return True
        if self.catalyst and not self.catalyst.error:
            m=self.catalyst.book
            if any(x and x['code']==c for x in (m.held,m.pending)):return True
        return any(a.position and a.position['code']==c for a in self.books.values())

    def change(self,kind,t):
        if kind in self.pending:
            if t-self.pending[kind][2]>12:self.failed.add(kind)
            return None
        if kind in self.failed:return None
        old=self.channel[kind]
        if kind==PRICE:
            held=self.discovery.position
            if held and not self.discovery.error and held['code'] not in self.core:
                if old==held['code']:return None
                if not old and self.dynamic==held['code']:
                    self.pending[kind]=(self.dynamic,True,t)
                    return self.dynamic,'1'
            if old and (self.pinned(old) or t-self.since[kind]<240):return None
            if self.dynamic and self.pinned(self.dynamic):new=self.dynamic
            else:
                preferred=self.catalyst_call('priority',self,t) or []
                pool=[x['code'] for x in preferred if x['code']!=old]
                if not pool:pool=[x['code'] for x in self.ranking+self.reserve if x['code'] not in self.core]
                new=min((c for c in pool if c!=old),key=lambda c:self.visited.get(c,0),default=None)
            if not new or old==new:return None
            if old and self.channel[BOOK]==old:return None
        else:
            if old and (t-self.since[kind]<100 or self.pinned(old)):return None
            choices=[(s['rank'],c) for c,s in self.state.items() if 0<(s.get('ask') or 0)*1003<=self.capital*1000
                     and s.get('value',0)>0 and (c!=self.dynamic or t-self.since[PRICE]<220)]
            new=max(choices)[1] if choices else None
            if old==new or (not new and old!=self.dynamic):return None
        code=old or new
        if not code:return None
        self.pending[kind]=(code,not old,t)
        if kind==PRICE and old:
            self.paused.add(code)
        return code,'2' if old else '1'

    def ack(self,kind,code,ok,t):
        if kind not in self.pending or self.pending[kind][0]!=code:return
        _,adding,_=self.pending.pop(kind)
        if not ok:
            self.failed.add(kind)
            return
        self.channel[kind]=code if adding else None
        self.since[kind]=t
        if kind==BOOK:
            if code in self.tapes:self.tapes[code].book=OrderBook()
            return
        self.paused.discard(code)
        if adding:
            priority=(self.catalyst.movers+(self.catalyst.screen or {}).get('seed',[])) if self.catalyst else []
            name=next((x['name'] for x in priority+self.ranking+self.reserve if x['code']==code),self.names.get(code,code))
            self.visited[code]=t
            if self.dynamic!=code:self.changed+=1
            if self.dynamic and self.dynamic!=code:
                self.tapes.pop(self.dynamic,None)
                self.names.pop(self.dynamic,None)
            self.dynamic=code
            self.names[code]=name
            self.tapes[code]=Tape()
        else:
            self.names.pop(code,None)
            self.tapes.pop(code,None)
            self.dynamic=None

    def depth(self,raw,now):
        _,kind,count,data=raw.split('|',3)
        n=int(count)
        values=data.split('^')
        if not values[-1]:values.pop()
        if n<=0 or len(values)%n or len(values)//n<43:return
        for i in range(0,len(values),len(values)//n):
            c=values[i]
            if c!=self.channel[BOOK] or c not in self.tapes:continue
            hour=values[i+1]
            t=(now+32400)//86400*86400-32400+int(hour[:2])*3600+int(hour[2:4])*60+int(hour[4:6])
            if not 0<=now-t<=2:continue
            self.tapes[c].book.add(t,*(int(values[i+j] or 0) for j in (3,13,23,33)))


async def subscribe_extra(d,ws,token):
    while time.time()<d.end:
        await asyncio.sleep(1)
        try:
            for kind in (PRICE,BOOK):
                op=d.change(kind,int(time.time()))
                if not op:continue
                code,action=op
                await ws.send(json.dumps({'header':dict(approval_key=token,custtype='P',tr_type=action,
                    **{'content-type':'utf-8'}),'body':{'input':dict(tr_id=kind,tr_key=code)}}))
                await asyncio.sleep(.16)
        except Exception:
            d.errors+=1
            return


def previous(day):
    path='https://raw.githubusercontent.com/thdndpk-svg/k-stock-force-tracker/abc20-results-20261221/abc-budget-'+day+'-am.json'
    with urlopen(path,timeout=6) as f:record=json.loads(f.read(3000000))
    if not record.get('closed'):return {}
    return {c:r for c,r in record.get('desk',{}).get('history',{}).items()
            if isinstance(r,list) and len(r)<=13 and all(type(v) in (int,float) and 0<v<1e7 for v in r)}


async def load_session(d,day,days):
    if hasattr(d,'leaders'):
        d.leaders.call('freeze',d,day,int(time.time()),days)
    if hasattr(d,'foreign'):d.foreign.call('freeze',d,day,int(time.time()),days)
    tasks=[_load_base(d,day,days),d.learning.load(day,days,d,Account),abc_daily.prepare(d,day,days)]
    if hasattr(d,'sector'):
        prior=d.sector.call('configure',days,d.kfund)
        if prior:tasks.append(d.sector.overnight(prior,d.kfund))
    if d.breakout and d.kfund:tasks.append(abc_breakout.carry_later(d,day,days))
    await asyncio.gather(*tasks)


async def _load_base(d,day,days):
    if d.part=='am':
        if days.index(day):
            try:d.history=await asyncio.to_thread(previous,days[days.index(day)-1])
            except Exception:pass
    else:
        from abc_radar import morning
        while time.time()<d.end:
            try:
                if d.carry(await asyncio.to_thread(morning,day)):return
            except Exception:pass
            await asyncio.sleep(60)


def quote_client():
    # Separate, slow read-only ranking feed. No access to portfolio or order methods.
    from kis_client import KisClient
    from config import KisConfig
    import os
    class Quotes(KisClient):
        def _load_cached_token(self):return None
        def _save_token(self,*args):pass
    flag=os.environ.get('KIS_VIRTUAL','true').lower()
    if flag not in ('true','false','1','0','yes','no'):return
    return Quotes(KisConfig(os.environ['KIS_APP_KEY'],os.environ['KIS_APP_SECRET'],
                            virtual=flag in ('true','1','yes')))


async def news_batch(client,full,archive):
    from cloud_abc import DAYS
    from kis_supply import output_rows
    from kis_client import KisAccessError,KisTransientError
    async def kis():
        if client is None or getattr(client,'news_blocked',False):return None
        try:
            response=await asyncio.to_thread(client.market_topics)
            if response.get('rt_cd')!='0':
                client.news_blocked=True
                return None
            observed=int(time.time())
            return [dict(e,seen=observed) for e in events.korean(output_rows(response))]
        except KisAccessError:
            client.access_denied=True
        except KisTransientError as exc:
            if exc.stage=='token':client.access_denied=True
        except Exception:pass
        return None
    now=datetime.now(events.KST)
    result,local=await asyncio.gather(asyncio.to_thread(events.public,now,DAYS,full=full,archive=archive),kis())
    result['KIS']=local
    return result


async def scan_market(d,client=None):
    from cloud_abc import DAYS
    from kis_supply import market_rows_from_volume_rank
    from kis_client import KisAccessError,KisTransientError
    await asyncio.sleep(max(1,d.start+15-time.time()))
    cycle=0
    while time.time()<d.end-75:
        try:
            try:
                fresh=await news_batch(client if not getattr(client,'access_denied',False) else None,cycle%3==0,not d.archive)
                d.refresh_events(datetime.now(events.KST),DAYS,fresh)
            except Exception:d.errors+=1
            cycle+=1
            if client is None or getattr(client,'access_denied',False) or getattr(client,'rank_blocked',False):
                d.rank_status='순위 조회 보류'
                await scan_break(d,client,DAYS)
                continue
            await asyncio.sleep(1.2)
            ceiling=min(999999999,d.capital*1000//1003)
            if ceiling<1:
                d.rank_status='매수 가능 가격 없음'
                await asyncio.sleep(60)
                continue
            raw=await asyncio.to_thread(client.affordable_movers,ceiling=ceiling)
            if raw.get('rt_cd')!='0':
                d.rank_status='순위 조회 거절'
                client.rank_blocked=True
                if d.engulf.daily:
                    d.engulf.daily.disabled=True
                    d.engulf.daily.state='시세 요청 거절 · 일봉 보류'
                await scan_break(d,client,DAYS)
                continue
            rows=market_rows_from_volume_rank(raw)
            market={r['code']:r for r in rows if 0<r['change_rate']<15}
            if not market:
                await asyncio.sleep(2)
                more=await asyncio.to_thread(client.volume_rank,affordable=True,ceiling=ceiling)
                for r in market_rows_from_volume_rank(more):
                    if 0<r['change_rate']<15:market[r['code']]=r
            plan=d.radar.plan if d.radar else {}
            selected,pool=shortlist(market,{},plan.get('signals',{}),plan.get('news') or [],d.core,d.event_index,d.capital)
            d.catalyst_call('prioritize',d,pool,int(time.time()))
            d.movers=selected
            d.ranking=[r for r in selected if r['code'] not in d.core]
            # Also consider newly admitted candidates from the regular mobile refresh.
            d.refresh=int(time.time())
            d.rank_status='상승률 '+str(len(rows))+'종목 · 신규 후보 '+str(len(d.ranking))+'종목'
        except KisAccessError:
            d.rank_status='순위 인증 보류'
            client.access_denied=True
        except KisTransientError as exc:
            d.rank_status='순위 갱신 지연'
            if exc.stage=='token':client.access_denied=True
        except Exception:
            d.rank_status='순위 갱신 지연'
        await scan_break(d,client,DAYS)


async def scan_break(d,client,days):
    # Only use the existing read-only client's idle time, never parallel broker queries.
    until=time.time()+90
    if d.breakout:
        try:await abc_breakout.held_quotes(d,client,min(until,d.end-10))
        except Exception:d.breakout.state='이월 종목 시세 대기'
    if hasattr(d,'sector'):
        try:await abc_sector.poll(d,client,min(until,d.end-10))
        except Exception:d.sector.failed+=1
    if d.engulf.daily and not d.engulf.error:
        try:await d.engulf.daily.idle(d,client,days,min(until,d.end-10))
        except Exception:
            d.engulf.daily.disabled=True
            d.engulf.daily.state='일봉 검사 중단 · 확인 필요'
    if hasattr(d,'foreign'):
        try:await abc_foreign.poll(d,client,min(until,d.end-10))
        except Exception:d.foreign.stop='거래원 자료 확인 필요'
    await asyncio.sleep(max(0,until-time.time()))
