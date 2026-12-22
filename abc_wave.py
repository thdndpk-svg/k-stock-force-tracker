"""J. Session-local forward simulation. Uses only existing exchange observations."""
from collections import deque
from statistics import median
from math import ceil


class Wave:
    def __init__(self,start,end,part):
        self.start,self.end,self.part=start,end,part
        self.base=self.cash=100000
        self.code=self.name=None
        self.detected=None
        self.position=self.mark=None
        self.trades=[]
        self.chart=deque(maxlen=180)
        self.downs=deque(maxlen=3)
        self.periods=deque(maxlen=3)
        self.last_low=None
        self.levels=None
        self.peak=self.low=self.anchor=None
        self.last=0
        self.losses=self.watched=self.ready=0
        self.wait='급등 탐색'
        self.error=None

    def reset(self):
        self.mark=None
        self.pattern_reset()
        self.periods.clear()
        self.downs.clear()
        self.last_low=None
        self.wait='체결 재확인'
        if self.position and not self.position.get('qty'):
            self.cancel('시세 단절')

    def pattern_reset(self):
        self.levels=None
        self.peak=self.low=self.anchor=None

    def cancel(self,why):
        self.position['reason']=why
        self.position=None
        self.pattern_reset()
        self.wait=why

    def blocked(self,d,c):
        radar=d.radar
        return (c in d.paused or d.names[c] in d.pick_risks or d.factor(c)['hold']
                or (radar and (c in radar.rejected or radar.pool.get(c,{}).get('veto'))))

    def entry_guard(self,d,c,p,flow,q):
        if self.blocked(d,c):return '공시·구독 제한'
        if not flow or not q or not q[2]>q[3]>0 or min(flow[3:5])<=0:return '호가 대기'
        if q[2]*1003>self.cash*1000:return '예산 초과'
        if q[2]*1000>q[3]*1002:return '호가 차이 초과'
        if not 0<q[6]<15:return '상승률 범위 밖'
        return ''

    def select(self,d,t):
        # A rotating subscription cannot guarantee quotes throughout a locked session.
        self.watched=len(d.core)
        self.ready=0
        candidates=[]
        for c in d.core:
            h=d.tapes[c].hist
            if not h or not 0<=t-h[-1][0]<=2:continue
            ts,p,_,flow,q=h[-1]
            if self.entry_guard(d,c,p,flow,q):continue
            prev=ts
            count=0
            for old in reversed(h):
                if prev-old[0]>4 or ts-old[0]>33:break
                count+=1
                prev=old[0]
                if ts-prev<30:continue
                if count>=12 and old[4] and old[4][4]>0 and old[1]>0:
                    self.ready+=1
                    value=q[4]-old[4][4]
                    rise=p/old[1]-1
                    if value>=50000000 and p*1000>=old[1]*1007 and p>=q[0]>0:
                        candidates.append((rise,value,c))
                break
        if candidates:
            rise,value,c=max(candidates)
            self.code,self.name=c,d.names[c]
            self.detected=dict(time=t,rise=round(rise*100,3),value=value)

    def min_down(self):
        return max(3,min(15,int(median(self.downs)/2))) if self.downs else 3

    def period(self):
        return int(median(self.periods)) if self.periods else None

    def thresholds(self,d,t,high,low):
        """Use only exchange observations up to t. Never use a later candle's extremes."""
        hist=d.tapes[self.code].hist
        q=hist[-1][4]
        if not q or not q[2]>q[3]>0:return None
        recent=[(r[0],r[1]) for r in hist if 0<=t-r[0]<=30]
        changes=[abs(y[1]-x[1]) for x,y in zip(recent,recent[1:]) if y[0]-x[0]<=2]
        if len(changes)<5:return None
        spread=q[2]-q[3]
        noise=ceil(median(changes))
        buffer=max(spread,noise)
        rebound=max(2*spread,buffer)
        # Price room for a round trip, the rebound and a residual safety margin.
        drop=(3*high+999)//1000+spread+rebound+buffer
        return dict(spread=spread,noise=noise,buffer=buffer,drop=drop,
                    bounce=low+rebound,target=high,stop=low-buffer)

    def sample(self,d,t):
        if not self.start<=t<self.end:return
        a=self.position
        if a and not a.get('qty') and t-a['signal']>5:
            self.cancel('5초 내 미체결')
            return
        if not a:
            if self.losses>=2 or self.cash<=self.base*98//100:
                self.wait='손실 제한 · 구간 중단'
                return
            if t>=self.end-65:
                self.wait='구간 마감 준비'
                return
        if not self.code:self.select(d,t)
        if not self.code:return
        row=d.tapes[self.code].last
        if not row or not 0<=t-row[0]<=2:
            self.wait='체결 지연'
            return
        ts,p,_,flow,q=row
        if ts<=self.last:return
        if self.last and ts-self.last>4:self.reset()
        self.chart.append([ts,p])
        self.last=ts
        if self.position:return
        self.levels=None
        if self.anchor is None:
            self.anchor=p
            if not self.trades:self.peak=[ts,p]
        if not self.peak:
            self.anchor=min(self.anchor,p)
            if p*1000<self.anchor*1004:
                self.wait='새 상승 파동 대기'
                return
        if not self.peak or p>=self.peak[1]:
            self.peak=self.low=[ts,p]
            self.wait='고점 형성'
            return
        if p<=self.low[1]:self.low=[ts,p]
        high_at,high=self.peak
        low_at,low=self.low
        window=max(30,min(180,self.period() or 180))
        if ts-high_at>window or low*100<high*97:
            self.wait='추세 이탈 · 재관찰'
            self.pattern_reset()
            self.anchor=p
            return
        self.levels=levels=self.thresholds(d,ts,high,low)
        if not levels:
            self.wait='변동폭 확인 중'
            return
        if high-low<levels['drop']:
            self.wait='비용·변동폭을 넘는 눌림 대기'
            return
        down=low_at-high_at
        if down<self.min_down():
            self.wait='너무 빠른 하락 · 저점 재확인'
            return
        if ts-low_at<2 or p<levels['bounce']:
            self.wait='저점 반등 대기'
            return
        why=self.entry_guard(d,self.code,p,flow,q)
        if why:
            self.wait=why
            return
        if q[2]*1003>(high-levels['buffer'])*1000:
            self.wait='직전 고점까지 여유 부족'
            return
        if self.last_low is not None:self.periods.append(low_at-self.last_low)
        self.last_low=low_at
        self.downs.append(down)
        self.position=dict(code=self.code,name=self.name,signal=t,trigger=q[2],peak=high,
                           low=low,down=down,period=self.period(),**levels)
        self.trades.append(self.position)
        self.wait='매수 대기'

    def tick(self,d,c,t,p,flow,q):
        a=self.position
        if not a or c!=self.code or not a['signal']<t<self.end:return
        if not a.get('qty'):
            if t-a['signal']>5:return self.cancel('5초 내 미체결')
            why=self.entry_guard(d,c,p,flow,q)
            if why:return self.cancel(why)
            ask=q[2]
            if (p<a['bounce'] or ask*1003>(a['target']-a['buffer'])*1000
                    or ask>a['trigger']+a['buffer'] or ask-q[3]>a['buffer']):
                return self.cancel('반등 또는 호가 이탈')
            qty=min(flow[3],self.cash*1000//(ask*1003))
            cost=(ask*1003*qty+999)//1000
            self.cash-=cost
            # Freeze the observed range at entry. The protective floor may only rise.
            a.update(qty=qty,entry=t,buy=ask,cost=cost,best=q[3],floor=a['stop'])
            self.wait='보유'
        if not flow or not q or not q[2]>q[3]>0:return
        bid=q[3]
        net=bid*a['qty']-a['cost']
        self.mark=[t,bid,net]
        if a.get('decision'):
            if t>a['decision'] and flow[4]>=a['qty']:
                self.cash+=bid*a['qty']
                a.update(exit=t,sell=bid,pnl=net,balance=self.cash,reason=a['why'])
                self.losses=self.losses+1 if net<0 else 0
                self.position=self.mark=None
                self.pattern_reset()
                # Allow another pullback in the same price range after a peak exit.
                if a['why']=='직전 고점 회복' and net>0:
                    self.anchor=p
                    self.peak=self.low=[t,p]
                self.wait='새 상승 파동 대기'
            return
        why=None
        a['best']=max(a['best'],bid)
        if (a['best']-2*a['buffer'])*a['qty']>=a['cost']:
            a['floor']=max(a['floor'],a['best']-a['buffer'])
        if bid<=a['stop']:why='눌림 저점 이탈'
        elif bid<=a['floor']:why='반등 고점 이탈'
        elif p>=a['target'] and net>0:why='직전 고점 회복'
        elif t>=self.end-15:why='구간 종료'
        if why:
            a.update(decision=t,why=why,decisionBid=bid)
            self.wait='매도 대기'

    def view(self,now,full):
        mark=self.mark if self.mark and 0<=now-self.mark[0]<=3 else None
        real=self.cash+(self.position or {}).get('cost',0)-self.base
        return dict(part=self.part,code=self.code,name=self.name,detected=self.detected,
                    watched=self.watched,ready=self.ready,base=self.base,cash=self.cash,
                    position=self.position,mark=mark,real=real,peak=self.peak,low=self.low,
                    period=self.period(),levels=self.levels,minDown=self.min_down(),wait=self.wait,error=self.error,
                    last=self.last,chart=list(self.chart),signals=len(self.trades),
                    buys=sum('entry' in x for x in self.trades),count=sum('exit' in x for x in self.trades),
                    trades=self.trades if full else self.trades[-6:])
