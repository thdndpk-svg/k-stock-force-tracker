"""D4. Broker pressure vs the original D3 entries. Separate public-observation studies."""
import asyncio
from copy import deepcopy
import math
import re
import time

import abc_global_flow as public
from abc_edge import FIRST, profit, reason, valid_book, MAX_TRADES
from abc_leaders import Leaders, opening, replay
from abc_learning import session_end

VERSION='D4-1'
AGE=150
WINDOWS=(60,180,300,600,1800)


def member(raw,at):
    r=raw['output']
    buy,sell,net=(int(r[k]) for k in ('glob_total_shnu_qty','glob_total_seln_qty','glob_ntby_qty'))
    if not 0<=min(buy,sell)<=max(buy,sell)<10**11 or buy-sell!=net:
        raise ValueError('net')
    sides=[]
    for side in ('shnu','seln'):
        names=[]
        for i in range(1,6):
            if r.get(f'{side}_mbcr_glob_yn_{i}')!='Y':
                continue
            name=str(r.get(f'{side}_mbcr_name{i}') or '').strip()[:18]
            n=int(r[f'total_{side}_qty{i}'])
            if name and 0<n<10**11:names.append([name,n])
        sides.append(names)
    return dict(at=at,buy=buy,sell=sell,net=net,bids=sides[0],asks=sides[1])


def trend(rows,t):
    a=[r for r in rows if 0<=t-r['at']<=AGE*2]
    if len(a)<2:return None
    x,y=a[-2:]
    dt=y['at']-x['at']
    if not 5<=dt<=AGE or t-y['at']>AGE or x['buy']>y['buy'] or x['sell']>y['sell']:
        return None
    return dict(at=y['at'],prev=x['at'],net=y['net'],delta=y['net']-x['net'])


def history(raw,previous):
    dates={}
    for r in raw['output']:
        k=r['stck_bsop_date']
        if re.fullmatch('[0-9]{8}',k) and k<=previous:
            if k in dates:raise ValueError('duplicate')
            dates[k]=int(r['frgn_ntby_qty'])
    if previous not in dates:raise ValueError('date')
    q=[dates[k] for k in sorted(dates,reverse=True)]
    return dict(day=previous,last=q[0],sums=[sum(q[:n]) if len(q)>=n else None for n in (3,5,10)])


def eligible(f):
    return bool(f and f['net']>0 and f['delta']>0)


def tags(sources,row):
    c=row['code']
    symbol=row['evidence']['src'] if row['group']=='미국' else ''
    etf=sources.get('ewy',{}).get('changes',{}).get(c)
    inst=sources.get('sec13',{}).get('delta',{}).get(symbol)
    pair=sources.get('congress',{}).get('counts',{}).get(symbol)
    return dict(ewy=etf['up'] if etf else None,
                sec13=inst>0 if inst is not None else None,
                congress=pair[0]>pair[1] if pair and sum(pair) else None)


class Foreign(Leaders):
    def __init__(self,*args):
        super().__init__(*args)
        self.day=''
        self.sources={}
        self.samples={}
        self.past={}
        self.log=[]
        self.notices={}
        self.managers={}
        self.last_archive=None
        self.probes={}
        self.failed=0
        self.stop=''
        self.pastOff=False
        self.cursor=0
        self.previous=''
        self.next_history=0

    def freeze(self,d,day,at,days):
        if day<FIRST or self.part!='am' or self.day:return
        self.day=day
        self.previous=days[days.index(day)-1].replace('-','')
        if at>=opening(day) or not d.kfund or d.kfund.get('fallback') or d.kfund['amount']!=self.capital:
            raise ValueError('clock/fund')
        self.sources=public.freeze(getattr(d,'global_data',{}),at)
        x=self.sources.get('ewy',{})
        for c,v in x.get('changes',{}).items():
            if v['up'] and c in d.core:
                self.probes[c]=dict(name=d.names[c],seen=x['seen'],stage='첫 호가 대기',out={})
        if d.leaders.plan and not d.leaders.error:
            self.plan=deepcopy(d.leaders.plan)
            self.wait='거래원 표본 대기'
        else:
            self.wait='D3 장전 명단 미확인'

    def carry(self,day,f,record):
        if self.part!='pm' or self.day or day<FIRST:return
        a=record['desk']['foreign']
        if (a['version']!=VERSION or a['day']!=day or a['part']!='am' or a['error'] or
            a['position'] or a['gaps'] or a['sec']!=record['asof'] or self.capital!=f['amount']
            or record['fund']!=f or f.get('fallback') or not record['closed']
            or record['end']!=session_end(day,'am') or not self.start-10<=a['sec']<self.start):
            raise ValueError('carry')
        if not a['ready']:
            self.wait='D3 장전 명단 미확인'
            return
        base=replay(record,day,f)
        if self.start!=session_end(day,'am') or not all(0<v['seen']<=base['plan']['frozen']+1
                and v['seen']<opening(day) for v in a['sources'].values()):
            raise ValueError('sources')
        self.plan=deepcopy(base['plan'])
        cash=self.capital
        last=opening(day)-1
        for r in a['trades']:
            flow=r['flow']
            if (not any((b['signal'],b['code'],b['entry'],b['buy'])==
                        (r['signal'],r['code'],r['entry'],r['buy']) for b in base['trades'])
                or not last<r['signal']<r['entry']<=r['decision']<r['exit']<self.start
                or not eligible(flow) or not 0<=r['signal']-flow['at']<=AGE
                or not 5<=flow['at']-flow['prev']<=AGE
                or r['qty']!=cash*1000//(1003*r['buy']) or r['qty']<=0
                or r['pnl']!=profit(r['qty'],r['buy'],r['sell'])
                or r['fee']!=r['qty']*(r['sell']-r['buy'])-r['pnl']):
                raise ValueError('fill')
            cash+=r['pnl']
            last=r['exit']
        if cash!=a['balance'] or a['seed']!=self.capital or a['n']!=len(a['trades']):
            raise ValueError('cash')
        self.seed=self.balance=cash
        self.prior=deepcopy(a['trades'])
        self.sources=deepcopy(a['sources'])
        self.previous=a['previous']
        self.past=deepcopy(a['past'])
        self.day=day
        self.wait='오전 잔고 이월'

    def reset(self):
        super().reset()
        self.samples.clear()
        for v in self.probes.values():
            if v.get('entry') and len(v['out'])<len(WINDOWS):v['gap']=True

    def probe(self,d,c,t,p,flow,q):
        # Equal original principal per event. No aggregation or cash side effects.
        a=self.probes[c]
        if t<=a['seen'] or not valid_book(flow,q):return
        ask,bid=q[2:4]
        if not a.get('entry'):
            if t>=self.start+60:return
            if reason(d,c,t)[0]=='제외':
                a['stage']='위험 제외'
                return
            n=self.capital*1000//(ask*1003)
            if n<1 or n>flow[3] or ask*1000>bid*1001.5:
                a['stage']='예산·잔량·호가 제한'
                return
            a.update(entry=t,buy=ask,qty=n,last=t,stage='관측 중')
        if len(a['out'])==len(WINDOWS):return
        if t-a['last']>5:a['gap']=True
        a['last']=t
        for s in WINDOWS:
            if str(s) in a['out']:continue
            lag=t-a['entry']-s
            if lag>5:a['out'][str(s)]=None
            elif lag>=0 and flow[4]>=a['qty']:
                a['out'][str(s)]=[t,bid,profit(a['qty'],a['buy'],bid)]
        if len(a['out'])==len(WINDOWS):a['stage']='관측 종료'

    def tick(self,d,c,t,p,flow,q):
        if not self.start<=t<self.end or not self.day:return
        if c in self.probes and d.kfund and not d.kfund.get('fallback') and d.kfund.get('amount')==self.capital:
            self.probe(d,c,t,p,flow,q)
        a=self.position
        if not a or a['code']!=c:return
        if not a.get('qty') and t>a['signal'] and valid_book(flow,q):
            base=d.leaders.position or {}
            if (base.get('entry')!=t or base.get('signal')!=a['signal'] or base.get('buy')!=q[2]
                or not eligible(trend(self.samples.get(c,[]),t))):
                return self.cancel('기준 미체결·수급 재확인 실패')
        super().tick(d,c,t,p,flow,q)

    def monitored(self):
        # D3 is the exit control, so no historical D2 shadows on this account.
        if self.position and self.position.get('qty'):yield self.position

    def sample(self,d,t):
        self.sec=t
        if not self.day or not self.start<=t<self.end:return
        if self.part=='am' and t>=self.start+60:
            for v in self.probes.values():
                if v['stage']=='첫 호가 대기':v['stage']='첫 1분 호가 미확인'
        if self.last_archive is not d.archive:
            self.last_archive=d.archive
            byname={v:c for c,v in d.names.items()}
            for r in d.archive.get('items',[]):
                if (r.get('id') and '대량보유' in r.get('doc','').replace(' ','')
                    and 0<r['ts']<=r.get('seen',0)<=t):
                    if r.get('manager') and len(self.managers)<16:
                        self.managers[r['id']]=[r['name'],r['manager'],r['seen']]
                    if r.get('name') in byname:
                        self.notices.setdefault(byname[r['name']],[r['id'],r['seen'],r.get('manager','')])
        if not self.plan:return
        if not d.kfund or d.kfund.get('fallback') or any(d.kfund[k]!=self.plan[k] for k in ('since','amount')):
            raise ValueError('fund')
        self.manage(d,t)
        a=self.position
        if a and not a.get('qty') and t-a['signal']>3:self.cancel('후속 호가 만료')
        if a and a.get('qty') and not a.get('decision'):
            f=trend(self.samples.get(a['code'],[]),t)
            if f and f['at']>a['entry'] and f['delta']<0 and f['net']<=0:
                a.update(decision=t,why='외국계 순매도 전환',reversal=f)
        base=d.leaders.position
        if not base or base['signal']!=t or base.get('qty') or d.leaders.error:return
        if self.log and self.log[-1]['signal']>=t:return
        c=base['code']
        f=trend(self.samples.get(c,[]),t)
        row=next(v for v in self.plan['rows'] if v['code']==c)
        group=tags(self.sources,row)
        hist=self.prior+self.trades
        if self.stop:why='거래원 조회 보류'
        elif not f:why='거래원 부족·지연'
        elif not eligible(f):why='순매수 증가 미충족'
        elif self.position:why='기존 보유'
        elif (len(hist)>=MAX_TRADES or self.balance*100<=self.capital*98
              or len(hist)>=2 and all(x['pnl']<0 for x in hist[-2:])):why='손실·횟수 제한'
        else:
            why='통과'
            self.position=dict(deepcopy(base),flow=f,labels=group)
            self.counts['신호']+=1
        self.wait=why
        self.log.append(dict(code=c,signal=t,flow=f,labels=group,why=why))
        self.log=self.log[-80:]

    def view(self,now,full):
        trades=self.prior+self.trades
        mark=self.mark if self.mark and 0<=now-self.mark[0]<=2 else None
        src=self.sources.copy()
        if 'ewy' in src and not (full and self.part=='am'):
            y=src['ewy']
            focus={r['code'] for r in (self.plan or {}).get('rows',[])}|set(self.probes)
            focus.update(sorted(y['rows'],key=lambda c:-y['rows'][c][1])[:5])
            changes=y.get('changes',{})
            top=sorted((c for c in changes if changes[c]['up']),key=lambda c:-changes[c]['bp'])[:5]
            src['ewy']=dict(date=y['date'],seen=y['seen'],previous=y.get('previous'),top=top,
                            size=len(y['rows']),increased=sum(v['up'] for v in changes.values()),rows={c:y['rows'][c] for c in focus.union(top) if c in y['rows']},
                            changes={c:changes[c] for c in focus.union(top) if c in changes})
        return deepcopy(dict(version=VERSION,day=self.day,part=self.part,sec=self.sec,ready=bool(self.plan),
            seed=self.seed,balance=self.balance,position=self.position,mark=mark,n=len(trades),wins=sum(r['pnl']>0 for r in trades),
            fees=sum(r['fee'] for r in trades),gaps=self.gaps,error=self.error,wait=self.wait,counts=dict(self.counts),
            log=self.log if full else self.log[-8:],trades=self.trades,previous=self.previous,past=self.past,
            samples={c:v[-(60 if full else 2):] for c,v in self.samples.items()},stop=self.stop,
            failed=self.failed,notices=self.notices,managers=self.managers,probes=self.probes,sources=src))


async def poll(d,client,until):
    """Use only spare time on the existing, serialized KIS quote connection."""
    from kis_client import KisAccessError, KisTransientError
    a=d.foreign
    if a.error or a.stop or not a.plan or not a.plan['rows']:return
    if not client or getattr(client,'access_denied',False):
        a.stop='시세 연결 보류'
        return
    codes=[r['code'] for r in a.plan['rows'] if r['code'] in d.core and re.fullmatch('[0-9]{6}',r['code'])]
    if not codes:return
    # Don't preempt other studies. Allow for the client's 30s timeout.
    while time.time()+33<until:
        c=codes[a.cursor%len(codes)]
        a.cursor+=1
        past=not a.pastOff and time.time()>=a.next_history and any(k not in a.past for k in codes)
        if past:
            c=next(k for k in codes if k not in a.past)
            a.cursor-=1
            a.next_history=time.time()+15
        await asyncio.sleep(1.65)
        try:
            if past:
                raw=await asyncio.to_thread(client.inquire_investor,c)
            else:
                raw=await asyncio.to_thread(client._get,'/uapi/domestic-stock/v1/quotations/inquire-member',
                       'FHKST01010600',{'FID_COND_MRKT_DIV_CODE':'J','FID_INPUT_ISCD':c})
            at=math.ceil(time.time())
            if raw.get('rt_cd')!='0':
                if past:
                    a.pastOff=True
                    continue
                a.stop='회원사 조회 거절'
                return
            if at>=a.end:return
            if past:
                try:a.past[c]=history(raw,a.previous)
                except (ValueError,KeyError,TypeError):a.past[c]=None
            else:
                row=member(raw,at)
                rows=a.samples.setdefault(c,[])
                if rows and (row['buy']<rows[-1]['buy'] or row['sell']<rows[-1]['sell']):
                    rows.clear()
                    a.failed+=1
                rows.append(row)
                del rows[:-60]
                # Spread out requests, including when there is just one candidate.
                if len(codes)<3:await asyncio.sleep(5)
        except KisAccessError:
            client.access_denied=True
            a.stop='시세 접근 보류'
            return
        except KisTransientError as exc:
            if exc.stage=='token':
                client.access_denied=True
                a.stop='시세 인증 보류'
            a.failed+=1
            return
        except Exception:
            a.failed+=1
            return
