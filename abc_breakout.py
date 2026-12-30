"""L: forward-only simulated breakouts. No order or brokerage account calls."""
import asyncio
import re
import time
from collections import Counter, deque
from copy import deepcopy
from datetime import date, timedelta
from statistics import fmean

from abc_engulf import daily_rows, entry, flow_on, quote
from abc_learning import read_session, session_end

FIRST = '2026-12-23'
KEYS = ('L1', 'L2', 'L3m1', 'L3m3', 'L3m5', 'L4')
WIDTH = {'L3m1':60, 'L3m3':180, 'L3m5':300, 'L4':60}
VERSION = 1
V2_DAY = '2027-01-04'


def version(day):
    return 2 if day and day >= V2_DAY else VERSION


def triple(rows, volume):
    # Only completed daily candles. No purchase at a close learned afterwards.
    bars = sorted(rows.values())
    if len(bars)<77:
        return None
    def avg(i, n):
        return fmean(r[4] for r in bars[i-n:i])
    i=len(bars)
    ma=[avg(i,n) for n in (5,25,75)]
    if not (ma[0]>ma[1]>ma[2] and all(v>avg(i-1,n) for v,n in zip(ma,(5,25,75)))):
        return None
    last=bars[-1]
    if last[4]<=max(last[1],ma[0]) or bars[-2][4]>=avg(i-1,5):
        return None
    # Reject an incomplete pullback or a close through the long average.
    j=i-1
    while j>=75 and bars[j-1][4]<=avg(j,5):
        if bars[j-1][4]<avg(j,75):
            return None
        j-=1
    if j<75:
        return None
    vol=[volume.get(r[0],0) for r in bars[-21:]]
    if min(vol)<=0 or vol[-1]*20<=sum(vol[:-1]):
        return None
    return dict(stop=min(r[3] for r in bars[j:-1]),ma=ma,relative=round(vol[-1]/fmean(vol[:-1]),3),
                day=last[0],close=last[4],bars=[x[:5] for x in bars[-12:]])



def setup(rows, prior):
    """Frozen, completed daily bars only. Rank the observed universe, not the whole exchange."""
    bars = sorted(v for k,v in rows.items() if k <= prior)
    if len(bars)<64 or bars[-1][0]!=prior:
        raise ValueError('daily coverage')
    close = bars[-1][4]
    ma = {n:fmean(b[4] for b in bars[-n:]) for n in (10,20)}
    rising = all(close>=ma[n] and ma[n]>fmean(b[4] for b in bars[-n-5:-5]) for n in ma)
    moves = [round(100*(close/bars[-n-1][4]-1),2) if len(bars)>n else None for n in (21,63,126)]
    adr = fmean((b[2]-b[3])/b[4] for b in bars[-20:])
    result = dict(moves=moves,ma10=ma[10],ma20=ma[20],adr=adr,close=close,
                  avgValue=int(fmean(b[5] for b in bars[-20:])),line=0,reason='이평선 조건 미달')
    if not rising or not adr:return result
    result['reason']='선행 상승 부족'
    for n in (10,15,20,30,40):
        left,right=bars[-n:-n//2],bars[-n//2:]
        # The prior advance must precede the pause, never reverse the time order.
        run=0
        low=float('inf')
        for b in bars[-64:-n]:
            low=min(low,b[4])
            run=max(run,(b[4]-low)/low)
        if run<.30:continue
        result['reason']='저점 상승·폭 축소 대기'
        lo=min(b[3] for b in left)
        hi=max(b[2] for b in left)
        low2=min(b[3] for b in right)
        high2=max(b[2] for b in right)
        if low2<=lo or high2-low2>=hi-lo:continue
        return dict(result,line=max(hi,high2),length=n,run=round(run,4),
                    contraction=round((high2-low2)/(hi-lo),3),reason='돌파 대기',
                    bars=[x[:5] for x in bars[-n:]])
    return result


def ranks(rows):
    for i in range(3):
        ordered=sorted((c for c in rows if rows[c]['moves'][i] is not None),
                       key=lambda c:(-rows[c]['moves'][i],c))
        for j,c in enumerate(ordered,1):
            rows[c].setdefault('ranks',[None]*3)[i]=j
    for r in rows.values():
        r['best']=min(x for x in r['ranks'] if x)


def size_for(cash, ask, stop, depth):
    # Worst modelled loss at stop includes costs. Gaps and insufficient depth can exceed it.
    if not 0<stop<ask or depth<1:return 0
    return min(depth,(cash//5)*1000//(ask*1003),(cash//200)*1000//(ask*1003-stop*1000))


class Paper:
    def __init__(self,key,capital):
        self.key=key
        self.capital=self.balance=self.peak=capital
        self.dd=0
        self.n=self.wins=self.gains=self.losses=self.failed=0
        self.held=self.pending=self.mark=None
        self.events=[]
        self.blocked=Counter()
        self.last='감시 중'
        self.cool={}
        self.exit_watch={}
        self.after=[0,0,0.0]
        self.regimes={}
        self.losers=0

    def reject(self,why):
        self.last=why
        self.blocked[why]+=1
        self.pending=None

    def enter(self,row,t,ask,depth):
        if self.held or not 0<t-row['signal']<=5:return self.reject('진입 시각 오류')
        qty=size_for(self.balance,ask,row['stop'],depth)
        if not qty:return self.reject('예산·위험 한도 초과')
        cost=entry(ask,qty)
        self.held=dict(row,buy=t,price=ask,qty=qty,original=qty,cost=cost,
                       risk=ask-row['stop'],high=ask,partial=False,real=0)
        self.pending=None
        self.last='보유 중'
        self.events.append(dict(code=row['code'],name=row['name'],t=t,price=ask,qty=qty,
                                signal=row['signal'],kind='재매수' if row['again'] else '매수',stop=row['stop']))

    def decide(self,t,why,split=False):
        h=self.held
        if not h or h.get('decision'):return
        if split and h['qty']<2:
            h['partial']=True
            h['stop']=max(h['stop'],(h['price']*1003+999)//1000)
            self.last='1주 · 분할 생략, 손절선 상향'
            return
        h.update(decision=t,why=why,sellQty=h['qty']//2 if split else h['qty'])
        self.last=why+' · 후속 호가 대기'

    def settle(self,t,bid,depth):
        h=self.held
        if not h or not h.get('decision') or t<=h['decision']:return
        qty=h['sellQty']
        if depth<qty:
            self.last='매수 잔량 부족 · 미청산'
            return
        remaining=h['qty']-qty
        leftover=entry(h['price'],remaining)
        pnl=bid*qty-(h['cost']-leftover)
        self.balance+=pnl
        self.peak=max(self.peak,self.balance)
        self.dd=min(self.dd,self.balance/self.peak-1)
        h['real']+=pnl
        self.events.append(dict(code=h['code'],name=h['name'],t=t,price=bid,qty=qty,
                                kind='분할 매도' if remaining else '전량 매도',decision=h['decision'],
                                why=h['why'],pnl=pnl,buy=h['buy'],total=h['real']))
        self.mark=None
        if remaining:
            h.update(qty=remaining,cost=leftover,partial=True,
                     stop=max(h['stop'],(h['price']*1003+999)//1000))
            for k in ('decision','why','sellQty'):h.pop(k)
            self.last='분할 완료 · 잔여분 추적'
        else:
            self.n+=1
            self.wins+=int(h['real']>0)
            self.losers+=int(h['real']<0)
            stats=self.regimes.setdefault(h['regime'],[0,0,0])
            stats[0]+=1
            stats[1]+=int(h['real']>0)
            stats[2]+=h['real']
            self.gains+=max(0,h['real'])
            self.losses+=max(0,-h['real'])
            self.failed+=int(h['why']=='돌파 실패')
            self.last=h['why']+' · 매도 완료'
            self.cool[h['code']]=t
            self.exit_watch[h['code']]=(t,bid)
            self.held=None

    def manage(self,t,bid,depth,day):
        h=self.held
        if not h or t<=h['buy'] or min(bid,depth)<=0:return
        if self.mark and t<self.mark[0]:return
        self.mark=[t,bid,h['qty']*bid-h['cost']]
        if h.get('decision'):
            if h['sellQty']<h['qty'] and bid<=h['stop']:
                h.update(decision=t,why='돌파 실패',sellQty=h['qty'])
            else:self.settle(t,bid,depth)
            return
        h['high']=max(bid,h['high'])
        if self.key=='L4' and h['partial']:
            h['stop']=max(h['stop'],h['high']-h['risk'])
        if bid<=h['stop']:
            self.decide(t,'추적선 이탈' if h['partial'] else '돌파 실패')
        elif self.key=='L4' and not h['partial'] and bid>=h['price']+2*h['risk']:
            self.decide(t,'위험폭 2배 도달',True)
        elif self.key=='T' and bid>=h['price']+3*h['risk']:
            self.decide(t,'위험폭 3배 도달')
        elif self.key.startswith('L3'):
            if bid>=h['price']+2*h['risk']:self.decide(t,'위험폭 2배 도달')
            elif t-h['buy']>=10*WIDTH[self.key]:self.decide(t,'10봉 한도')
        elif self.key in ('L1','L2') and day!=h['day']:
            if h.get('maExit'):self.decide(t,'10일선 하향 마감')
            elif h.get('age',0)>=3 and not h['partial']:self.decide(t,'3거래일 경과',True)

    def observe(self,c,t,bid):
        if c not in self.exit_watch:return
        sold,price=self.exit_watch[c]
        if t<sold+300:return
        del self.exit_watch[c]
        if t<=sold+305:
            self.after[0]+=1
            self.after[1]+=int(bid>price)
            self.after[2]+=bid/price-1

    def view(self,t,full):
        h=self.held
        return dict(balance=self.balance,cash=self.balance-(h['cost'] if h else 0),held=h,
                    mark=self.mark if self.mark and 0<=t-self.mark[0]<=3 else None,
                    pending=self.pending,reason=self.last,blocked=dict(self.blocked),n=self.n,wins=self.wins,
                    gains=self.gains,losses=self.losses,losers=self.losers,regimes=self.regimes,failed=self.failed,dd=self.dd,peak=self.peak,
                    after=list(self.after),events=self.events if full else self.events[-3:],
                    cool=self.cool if full else {})

    def restore(self,x):
        for k in ('balance','n','wins','gains','losses','losers','failed','peak'):
            if type(x[k]) is not int or x[k]<0:raise ValueError('invalid balance')
            setattr(self,k,x[k])
        if self.wins+self.losers>self.n or self.peak<self.balance or not -1<=x['dd']<=0:
            raise ValueError('statistics')
        h=deepcopy(x['held'])
        if h and (not re.fullmatch('[0-9]{6}',h['code']) or not 0<h['qty']<=h['original']
                  or entry(h['price'],h['qty'])!=h['cost'] or h['cost']>self.balance
                  or not 0<h.get('sellQty',h['qty'])<=h['qty']):
            raise ValueError('holding')
        if self.capital+self.gains-self.losses+(h['real'] if h else 0)!=self.balance:
            raise ValueError('cash mismatch')
        self.regimes=deepcopy(x['regimes'])
        if sum(r[0] for r in self.regimes.values())!=self.n:raise ValueError('regime count')
        self.dd=x['dd']
        self.after=list(x['after'])
        self.cool=dict(x['cool'])
        self.held=h
        if h:self.last='매도 대기 이월' if h.get('decision') else '보유 이월'


class Bars:
    def __init__(self,width):
        self.width=width
        self.data=deque(maxlen=18)
        self.line=None

    def tick(self,t,p,volume):
        # Each completed candle must have observations near both boundaries.
        w=self.width
        start=t//w*w
        bars=self.data
        if bars and bars[-1][0]==start:
            b=bars[-1]
            b[2],b[3],b[4],b[5],b[6]=max(p,b[2]),min(p,b[3]),p,t,volume
            return
        self.line=None
        if bars and (start!=bars[-1][0]+w or start-bars[-1][5]>5 or t-start>5):
            bars.clear()
        if len(bars)>=5:
            a,b,c,d,e=list(bars)[-5:]
            if (min(d[3],e[3])>min(a[3],b[3]) and
                max(d[2],e[2])-min(d[3],e[3])<max(a[2],b[2])-min(a[3],b[3])):
                self.line=(max(x[2] for x in (a,b,c,d,e)),min(d[3],e[3]),a[0])
        if t-start<=5:bars.append([start,p,p,p,p,t,volume])


class Breakout:
    def __init__(self,start,end,part,capital):
        self.start,self.end,self.part,self.capital=start,end,part,capital
        self.accounts={k:Paper(k,capital) for k in KEYS}
        self.day=None
        self.ready=False
        self.error=False
        self.state='이월 확인 중'
        self.screen={}
        self.triples={}
        self.triple_count=self.triple_valid=0
        self.leader_levels={}
        self.scanned=self.frozen=self.gaps=0
        self.status='장전 일봉 대기'
        self.opening={}
        self.bars={}
        self.last={}
        self.hits=Counter()
        self.watch=set()
        self.focus={}
        self.changes={}

    def restore(self,record,fund,prev,part):
        data=record['desk']['breakout']
        if (record.get('closed') is not True or record.get('fund')!=fund
                or record['end']!=session_end(prev,part) or data['version']!=version(self.day)
                or data['day']!=prev or data['part']!=part or not data['ready'] or data['error']
                or data['capital']!=self.capital):
            raise ValueError('incomplete session')
        if version(self.day)==2 and (record['desk']['errors'] or record.get('rejected')
                or not record['end']-10<=record['asof']==record['desk']['sec']<=record['end']
                or set(data['accounts'])!=(set(KEYS)|{'T'})):
            raise ValueError('unverified carry')
        books={k:Paper(k,self.capital) for k in self.accounts}
        for k,a in books.items():a.restore(data['accounts'][k])
        if self.part=='pm':
            self.screen={r['code']:r for r in data['screen']}
            self.scanned,self.frozen,self.status=data['scanned'],data['frozen'],data['status']
            self.opening=deepcopy(data['opening'])
            self.triple_count=data.get('tripleCount',0)
            self.triple_valid=data.get('tripleValid',0)
        self.accounts=books

    async def load(self,day,days,fund):
        self.day=day
        if version(day)==2:
            self.accounts.setdefault('T',Paper('T',self.capital))
        if not fund or fund.get('fallback') or fund['amount']!=self.capital or not fund.get('since') or fund['since']>day:
            self.state='원금 확인 보류'
            return
        if self.part=='pm' or day>max(V2_DAY if version(day)==2 else FIRST,fund['since']):
            prev,part=(day,'am') if self.part=='pm' else (days[days.index(day)-1],'pm')
            try:
                record=await asyncio.to_thread(read_session,prev,part)
                self.restore(record,fund,prev,part)
            except Exception:
                self.state='직전 구간 잔고 확인 보류'
                return
        self.ready=True
        self.state='검증 중'

    def freeze(self,days,at):
        if self.part!='am':return
        if at>=self.start:
            self.screen={}
            self.frozen=0
            self.status='장전 확정 시한 경과'
        else:self.frozen=at
        if not self.frozen:
            self.triples.clear()
            self.triple_valid=0
        self.triple_count=len(self.triples)
        if self.screen:
            ranks(self.screen)
            if version(self.day)==2:
                limits=[(sum(r['moves'][i] is not None for r in self.screen.values())+49)//50 for i in range(3)]
                for r in self.screen.values():
                    r['leader']=any(n is not None and n<=cap for n,cap in zip(r['ranks'],limits))
                    if r['line'] and not r['leader']:
                        r.update(line=0,reason='관측 상승률 상위 2% 밖')
                    elif r['line'] and not r.get('avgVol'):
                        r.update(line=0,reason='20일 거래량 미확인')
        for a in self.accounts.values():
            h=a.held
            if h:
                h['age']=days.index(self.day)-days.index(h['day'])
                r=self.screen.get(h['code'])
                h['maExit']=bool(a.key in ('L1','L2') and r and r['close']<r['ma10'])
                if not r and not h.get('decision'):a.last='이평선 미수신 · 기존 손절선 유지'

    def reset(self):
        self.bars.clear()
        self.changes.clear()
        self.last.clear()
        self.gaps+=1
        for x in self.opening.values():x['gap']=True
        for a in self.accounts.values():
            a.mark=None
            if a.pending:a.reject('재연결 · 진입 취소')

    def guard(self,d,c):
        return (c in d.paused or d.names[c] in d.pick_risks or d.factor(c)['hold'] or
                (d.radar and (c in d.radar.rejected or d.radar.pool.get(c,{}).get('veto'))))

    def tick(self,d,c,t,p,v,flow,q):
        if c not in d.core or not self.start<=t<self.end or self.error:return
        self.watch.add(c)
        prior=self.last.get(c)
        if prior and (t<prior[0] or v<=prior[2]):return
        self.last[c]=(t,p,v)
        if q:self.changes[c]=(t,q[6])
        if self.part=='am':
            o=self.opening.setdefault(c,dict(first=t,high=p,low=p,last=t,gap=False))
            if t<self.start+300:
                o.update(high=max(o['high'],p),last=t)
            o['low']=min(o['low'],p)
        series=self.bars.setdefault(c,{})
        for w in (60,180,300):
            if w not in series:series[w]=Bars(w)
            series[w].tick(t,p,v)
        if not self.ready:return
        valid=bool(q and flow and q[2]>q[3]>0 and min(flow[3:5])>0)
        for k,a in self.accounts.items():
            if valid:a.observe(c,t,q[3])
            if a.held:
                if a.held['code']==c and valid:a.manage(t,q[3],flow[4],self.day)
                continue
            if a.pending:
                signal=a.pending
                if signal['code']!=c or t<=signal['signal']:continue
                if t>signal['signal']+5:a.reject('후속 호가 만료')
                elif self.guard(d,c):a.reject('공시·구독 제한')
                elif valid:
                    ask,bid=q[2:4]
                    if k=='T':
                        if bid<=signal['stop'] or ask*1000>bid*1002:a.reject('저점 이탈·호가 차이')
                        else:a.enter(signal,t,ask,flow[3])
                    elif p<=signal['line'] or bid<signal['line'] or ask*1000>bid*1002 or ask*100>signal['line']*101:
                        a.reject('돌파 이탈·호가 차이')
                    elif ask-signal['stop']>ask*signal['maxGap']:a.reject('손절폭 초과')
                    else:a.enter(signal,t,ask,flow[3])
                continue
            if k=='T':
                r=self.triples.get(c)
                if (self.part!='am' or not self.frozen or not r or t>=self.end-65 or
                        not valid or self.guard(d,c) or a.cool.get(c,0)>=self.start or
                        any(v['kind']=='매수' for v in a.events)):
                    continue
                if q[3]<=r['stop'] or q[2]*1000>q[3]*1002:continue
                self.hits[k]+=1
                a.pending=dict(code=c,name=d.names[c],day=self.day,signal=t,line=r['stop'],
                               stop=r['stop'],regime=self.regime(t),again=False,setup=r)
                a.last='5일선 회복 · 후속 매수 호가 대기'
                continue
            if not prior or t-prior[0]>5 or t>=self.end-65:continue
            if k in WIDTH:
                line=series[WIDTH[k]].line
                if not line:continue
                trigger,stop,begin=line
                maxgap=.03
            else:
                if self.part!='am' or t<self.start+300:continue
                r=self.screen.get(c)
                if not r or not r['line'] or o['gap'] or o['first']>self.start+5 or o['last']<self.start+295:continue
                trigger,stop,begin=max(o['high'],r['line']),o['low'],self.start
                maxgap=r['adr']
            if not prior[1]<=trigger<p:continue
            self.hits[k]+=1
            evidence=dict(strength=flow[0] if flow else None,avg=q[0] if q else None,
                          turnover=q[4] if q else None)
            self.focus[k]=dict(code=c,name=d.names[c],t=t,line=trigger,stop=stop,**evidence)
            sold=a.cool.get(c,0)
            if sold and (sold>=begin or t-sold<60):
                a.reject('새 수렴 구간 대기')
                continue
            if not valid or self.guard(d,c):a.reject('호가 부족·공시 제한');continue
            if k in ('L1','L2') and version(self.day)==2:
                # Compare cumulative exchange volume against elapsed regular hours.
                if not r.get('avgVol') or v*max(1,15*3600+30*60-(self.start+32400)%86400)<=r['avgVol']*(t-self.start):
                    a.reject('거래량 속도 미달')
                    continue
            if k=='L2':
                if not r.get('flow'):a.reject('수급 미수신');continue
                if sum(r['flow'])<=0:a.reject('합산 순매수 미달');continue
                if q[4]*(23400 if version(self.day)==1 else 15*3600+30*60-(self.start+32400)%86400)<r['avgValue']*(t-self.start):a.reject('거래대금 속도 미달');continue
            if k=='L4' and (q[0]<=0 or p<q[0] or flow[0]<100):
                a.reject('평균단가·체결강도 미달')
                continue
            if stop>=p or p-stop>p*maxgap:
                a.reject('손절폭 초과')
                continue
            a.pending=dict(code=c,name=d.names[c],day=self.day,signal=t,line=trigger,stop=stop,
                           regime=self.regime(t),maxGap=maxgap,again=bool(sold and sold>=self.start),
                           **evidence)
            a.last='다음 호가 대기'

    def sample(self,now):
        for k,a in self.accounts.items():
            if a.pending and now-a.pending['signal']>5:a.reject('5초 내 미체결')
            if k in WIDTH and a.held and now>=self.end-15:
                h=a.held
                if h.get('sellQty',0)<h['qty']:
                    h.pop('decision',None)
                    a.decide(now,'구간 종료')

    def regime(self,t):
        values=[v for at,v in self.changes.values() if 0<=t-at<=5]
        if len(values)<5:return '표본 부족'
        up=sum(v>0 for v in values)/len(values)
        return '상승 우세' if up>=.6 else '하락 우세' if sum(v<0 for v in values)>=.6*len(values) else '혼조'

    def nearest(self,d,k,t):
        if k=='T':return None
        options=[]
        for c,(at,p,_) in self.last.items():
            if not 0<=t-at<=5:continue
            if k in WIDTH:
                line=self.bars[c][WIDTH[k]].line
                if not line:continue
                pivot,stop,_=line
            else:
                r,o=self.screen.get(c),self.opening.get(c)
                if not r or not r['line'] or not o or o['gap'] or self.part!='am':continue
                pivot,stop=max(o['high'],r['line']),o['low']
            if p<=pivot:options.append(((pivot-p)/pivot,c,pivot,stop,at))
        if options:
            _,c,pivot,stop,at=min(options)
            return dict(code=c,name=d.names[c],line=pivot,stop=stop,t=at,preview=True)

    def view(self,d,t,full):
        screen=sorted(self.screen.values(),key=lambda x:(not x['line'],x['best'],x['code']))
        important={a.held['code'] for a in self.accounts.values() if a.held}
        accounts={}
        for k,a in self.accounts.items():
            x=accounts[k]=a.view(t,full)
            focus=a.held or a.pending or self.focus.get(k) or self.nearest(d,k,t)
            if focus and focus['code'] in self.last:
                x['last']=self.last[focus['code']][:2]
            if focus:important.add(focus['code'])
            x['focus']=focus
            if k in WIDTH and focus:
                series=self.bars.get(focus['code'],{}).get(WIDTH[k])
                if series:x['bars']=[v[:5] for v in series.data]
        return dict(version=version(self.day),day=self.day,part=self.part,capital=self.capital,
                    tripleCount=self.triple_count,tripleValid=self.triple_valid,
                    ready=self.ready,error=self.error,state=self.state,status=self.status,frozen=self.frozen,
                    scanned=self.scanned,valid=len(screen),eligible=sum(bool(x['line']) for x in screen),
                    monitored=len(self.watch),core=len(d.core),regime=self.regime(t),gaps=self.gaps,hits=dict(self.hits),
                    screen=[dict(r,subscribed=r['code'] in d.core) for i,r in enumerate(screen)
                            if full or i<5 or r['code'] in important],
                    opening=self.opening if full else {},accounts=accounts)


async def prepare(book,client,day,days,fund,names):
    """Bounded early scan. Same quote client as the morning ranker, no extra sessions."""
    import abc_radar
    from kis_client import KisAccessError,KisTransientError
    await book.load(day,days,fund)
    if not book.ready or client is None:
        if book.ready:book.freeze(days,book.start)
        book.status='장전 시세 보류'
        return
    cutoff=book.start-150
    if time.time()>=cutoff:
        book.freeze(days,book.start)
        book.status='장전 준비 시간 부족'
        return
    prior=days[days.index(day)-1].replace('-','')
    pool={a.held['code']:a.held['name'] for a in book.accounts.values() if a.held}
    try:
        plan=await asyncio.to_thread(abc_radar.read_plan,time.time(),None,fund['amount'])
        pool.update({x['code']:x['name'] for x in plan.get('picks',[]) if not x.get('veto')})
    except Exception:pass
    pool.update(names)
    book.scanned=len(pool)

    async def get(method,*args):
        if time.time()+33>=cutoff:raise TimeoutError()
        await asyncio.sleep(1.55)
        data=await asyncio.to_thread(method,*args)
        if data.get('rt_cd')!='0':raise RuntimeError('quote rejected')
        return data

    from abc_leaders import daily_levels, FIRST as LEADER_FIRST
    extensions = {}
    book.status='장전 검사 완료'
    try:
        for c,name in pool.items():
            try:
                end=prior
                rows={}
                volume={}
                for _ in range(2):
                    start=(date.fromisoformat(end)-timedelta(days=190)).strftime('%Y%m%d')
                    data=await get(client.daily_chart,c,start,end)
                    page=daily_rows(data,end)
                    if version(day)==2:
                        for item in data.get('output2',[]):
                            v=str(item.get('acml_vol',''))
                            if v.isdigit() and item.get('stck_bsop_date') in page:
                                volume[item['stck_bsop_date']]=int(v)
                    if not page:break
                    rows.update(page)
                    if len(rows)>=127 or max(rows)!=prior:break
                    end=(date.fromisoformat(min(page))-timedelta(days=1)).strftime('%Y%m%d')
                if day >= LEADER_FIRST:
                    levels = daily_levels(rows, prior)
                    if levels:
                        book.leader_levels[c] = levels
                        if 150 <= len(rows) < 250:
                            extensions[c] = rows
                r=setup(rows,prior)
                if version(day)==2:
                    vols=[volume.get(k,0) for k in sorted(rows)[-20:]]
                    r['avgVol']=fmean(vols) if min(vols)>0 else None
                    if len(rows)>=77 and all(volume.get(k,0)>0 for k in sorted(rows)[-21:]):
                        book.triple_valid+=1
                    setup_t=triple(rows,volume)
                    if setup_t:book.triples[c]=setup_t
                book.screen[c]=dict(r,code=c,name=name,flow=None)
            except (IndexError,KeyError,ValueError,TypeError):
                continue
        for c,row in book.screen.items():
            if not row['line']:continue
            try:row['flow']=flow_on(await get(client.inquire_investor,c),prior)
            except (ValueError,TypeError,KeyError):continue
    except KisAccessError:
        client.access_denied=True
        book.status='접근 거절 · 조회 중단'
    except KisTransientError as exc:
        if exc.stage=='token':client.access_denied=True
        book.status='시세 응답 지연 · 일부만 확인'
    except TimeoutError:
        book.status='장전 시간 한도 · 일부만 확인'
    except Exception:
        book.status='장전 자료 일부 미수신'
    book.freeze(days,int(time.time()))
    # L completes first. At most one older page per symbol, within the existing
    # rate limit and pre-open deadline. Never retry errors for optional levels.
    if book.status != '장전 검사 완료' or getattr(client,'access_denied',False):
        return
    for c, rows in extensions.items():
        if time.time()+40 >= cutoff:
            break
        try:
            stop = date.fromisoformat(min(rows))-timedelta(days=1)
            data = await get(client.daily_chart,c,(stop-timedelta(days=190)).strftime('%Y%m%d'),
                             stop.strftime('%Y%m%d'))
            rows.update(daily_rows(data,stop.strftime('%Y%m%d')))
            book.leader_levels[c] = daily_levels(rows,prior)
        except KisAccessError:
            client.access_denied = True
            break
        except KisTransientError as exc:
            if exc.stage == 'token':
                client.access_denied = True
            break
        except Exception:
            break


async def carry_later(d,day,days):
    """Wait for the preceding sealed record, never recreate missing trades."""
    b=d.breakout
    while not b.ready and time.time()<d.end-15 and not d.kfund.get('fallback'):
        await b.load(day,days,d.kfund)
        if b.ready:
            if d.part=='am':
                b.status='장전 미확정 · 분봉과 이월만'
                b.freeze(days,int(time.time()))
            break
        await asyncio.sleep(45)


async def held_quotes(d,client,until):
    """Use only spare read time for a holding that rotated off the live watchlist."""
    from kis_client import KisAccessError,KisTransientError
    b=d.breakout
    if not b or not b.ready or b.error or not client or getattr(client,'access_denied',False):return
    missing={a.held['code'] for a in b.accounts.values() if a.held
             and (a.held['code'] not in d.core or (d.radar and a.held['code'] in d.radar.rejected))}
    for c in sorted(missing):
        if time.time()+33>=until or getattr(client,'l_book_denied',False):return
        await asyncio.sleep(1.55)
        try:
            data=await asyncio.to_thread(client._get,'/uapi/domestic-stock/v1/quotations/inquire-asking-price-exp-ccn',
                                         'FHKST01010200',{'FID_COND_MRKT_DIV_CODE':'J','FID_INPUT_ISCD':c})
            if data.get('rt_cd')!='0':
                client.l_book_denied=True
                return
            t,_,bid,_,depth=quote(data,int(time.time()))
            if not d.start<=t<d.end:continue
            for a in b.accounts.values():
                if a.held and a.held['code']==c:a.manage(t,bid,depth,b.day)
        except KisAccessError:
            client.access_denied=True
            return
        except KisTransientError as exc:
            if exc.stage=='token':client.access_denied=True
            return
        except Exception:continue
