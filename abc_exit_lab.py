"""Independent paper exits, using only observations available at the decision time."""
from collections import deque, defaultdict
from math import isfinite
import copy

KEYS = [k+str(i) for k in 'ABC' for i in range(1,6)]


def fields(r):
    """H0STCNT0 CTTR, cumulative sell/buy executions, best ask/bid quantities."""
    try:
        strength=float(r[18])
        sell,buy,ask,bid=(int(r[i]) for i in (19,20,36,37))
        if isfinite(strength) and strength>=0 and min(sell,buy)>=0 and sell+buy and min(ask,bid)>0:
            return strength,sell,buy,ask,bid
    except (IndexError,ValueError,TypeError):
        pass
    return None


class Lab:
    def __init__(self,end,pairs):
        self.end=end
        self.peer={a:b for _,a,b in pairs}
        self.peer.update({b:a for _,a,b in pairs})
        self.leader={s:a for s,a,b in pairs}
        self.history=defaultdict(lambda:deque(maxlen=14))
        self.active=defaultdict(list)
        self.rows=[]
        self.total=self.valid=self.errors=0
        self.seed=None
        self.cached=None
        self.dirty=True

    def enter(self,row,sector):
        signal,code,mask,ts,unit,_=row
        if ts+60>=self.end:return
        lead=self.peer.get(code,self.leader.get(sector))
        rec=[ts,signal,code,mask,unit,[None]*5]
        self.rows.append(rec)
        self.active[code].append(dict(rec=rec,lead=lead,high=unit//1003,pending={},missing=False))
        self.dirty=True

    def prior(self,code,t):
        for x in reversed(self.history.get(code,())):
            if x[0]<=t-10:
                return x if x[0]>=t-12 else None

    def tick(self,code,t,p,flow):
        self.total+=1
        self.valid+=int(flow is not None)
        h=self.history[code]
        if h and h[-1][0]==t:h.pop()
        h.append((t,p,flow))
        if not self.active.get(code):return
        for position in self.active[code][:]:
            ts,_,_,_,unit,exits=position['rec']
            if t<=ts:continue
            position['high']=max(position['high'],p)
            pending=position['pending']
            # Scheduled exits fill on the first eligible print. Conditional decisions
            # must wait for a strictly later exchange second.
            for i in range(5):
                if exits[i]:continue
                reason=None
                if i in pending and t>pending[i][0]:
                    reason=pending[i][1]
                elif i==0 and t>=ts+60:reason='time'
                elif i and t>=min(ts+600,self.end-15):reason='limit'
                if reason:
                    exits[i]=[t,p,reason,int((i>=3 and position['missing']) or (i==4 and position.get('lead_gap',False)))]
                    self.dirty=True
            if all(exits):
                self.active[code].remove(position)
                continue
            net=p*1000-unit
            stop=100*net<=-unit
            trail=p*1000<=position['high']*995
            target=100*net>=2*unit
            weak=fade=False
            if t-ts>=10:
                prev=self.prior(code,t)
                leader=position['lead']
                before=self.prior(leader,t)
                last=next((x for x in reversed(self.history.get(leader,())) if x[0]<=t),None)
                if before and last and t-last[0]<=2:
                    fade=last[1]*1000<=before[1]*998
                else:position['lead_gap']=True
                if flow and prev and prev[2]:
                    strength,sell,buy,ask,bid=flow
                    old,s0,b0,_,_=prev[2]
                    ds,db=sell-s0,buy-b0
                    if min(ds,db)>=0 and ds+db>0:
                        weak=(db*100<ds*80 and (strength<100 or strength<old)
                              and bid<ask and p<prev[1])
                    else:position['missing']=True
                else:position['missing']=True
            reasons=[None,'stop' if stop else 'target' if target else None,
                     'trail' if trail else None,'flow' if weak else None,
                     'stop' if stop else 'flow' if weak else 'leader' if fade and position['high']>p else
                     'trail' if trail and position['high']*1000>unit else None]
            for i,why in enumerate(reasons):
                if why and not exits[i]:pending.setdefault(i,(t,why))

    def snapshot(self):
        return dict(rows=copy.deepcopy(self.rows),ticks=self.total,valid=self.valid,errors=self.errors)

    def live(self,part,now=None):
        if self.seed is None:return None
        if self.dirty:
            self.basis={}
            self.cached=accounts(self.rows,self.seed,self.basis)
            self.dirty=False
        marks={}
        if now is not None:
            for key,unit in self.basis.items():
                code,qty,entered=self.cached[key]['held']
                history=self.history.get(code)
                if history:
                    t,price,_=history[-1]
                    if entered<=t and 0<=now-t<=3:
                        marks[key]=qty*(price*1000-unit)//1000
        return dict(part=part,accounts=self.cached,ticks=self.total,valid=self.valid,errors=self.errors,marks=marks)


def accounts(rows,seed,basis=None,trace=None):
    ordered=sorted(rows,key=lambda r:r[:3])
    result={}
    for key in KEYS:
        start=seed.get(key)
        if start is None:continue
        cash=peak=start
        n=wins=free=missing=blocked=0
        dd=0
        reasons={}
        held=None
        for ts,signal,code,mask,unit,exits in ordered:
            if key[0] not in mask or signal<free:continue
            qty=cash*1000//unit
            if not qty:
                blocked+=1
                continue
            exit_row=exits[int(key[1])-1]
            if not exit_row:
                held=[code,qty,ts]
                if basis is not None:basis[key]=unit
                break
            free,p,reason,gap=exit_row
            profit=qty*(p*1000-unit)//1000
            cash+=profit
            if trace is not None:
                trace.setdefault(key,[]).append([signal,code,ts,unit,qty,free,p,profit,reason,gap])
            peak=max(peak,cash)
            dd=min(dd,cash/peak-1)
            n+=1
            wins+=int(profit>0)
            missing+=gap
            reasons[reason]=reasons.get(reason,0)+1
        result[key]=dict(start=start,balance=cash,n=n,wins=wins,blocked=blocked,
                         gaps=missing,held=held,dd=round(dd,6),reasons=reasons)
    return result


def seed_for(book,day,part,days,fund=None):
    fund=fund or book.get(day,{}).get('parts',{}).get(part,{}).get('data',{}).get('fund')
    if fund:
        if fund.get('fallback'):return {}
        if part=='am' and day==fund['since']:return dict.fromkeys(KEYS,fund['amount'])
    i=days.index(day)
    if part=='am' and i==0:return dict.fromkeys(KEYS,100000)
    d,slot=(day,'am') if part=='pm' else (days[i-1],'pm')
    prev=book.get(d,{}).get('parts',{}).get(slot,{})
    if fund and prev.get('data',{}).get('fund')!=fund:return {}
    # Run 52433598157 missed AM. No lab accounts ran in PM. Keep the
    # gap open and only resume the next session from verified settled cash.
    if (part=='am' and day=='2026-12-30' and d=='2026-12-29' and fund
            and fund.get('since')=='2026-12-23' and not book[d].get('closed')
            and set(book[d]['parts'])=={'pm'} and prev.get('closed')
            and prev['data'].get('last_tick')==1798525199
            and prev['data'].get('received')==322192
            and prev['data'].get('lab15',{}).get('accounts')=={}
            and prev['data']['lab15'].get('errors')==0):
        settled=book.get('2026-12-28',{})
        prev=settled.get('parts',{}).get('pm',{})
        if not settled.get('closed') or prev.get('data',{}).get('fund')!=fund:return {}
        rows=prev['data'].get('lab15',{}).get('accounts',{})
        if set(rows)!=set(KEYS) or any(a.get('held') or not isinstance(a.get('balance'),int)
                                      or a['balance']<=0 for a in rows.values()):return {}
    # Run 50968396862 started after noon. No AM session or PM accounts
    # existed. Resume only the next opening from the last settled cash.
    # Never create a 22nd ledger or infer trades for unobserved time.
    if (part=='am' and day=='2026-12-23' and d=='2026-12-22'
            and 'am' not in book.get(d,{}).get('parts',{})
            and prev.get('closed') and prev['data'].get('received')==228090
            and prev['data'].get('last_tick')==1797920399
            and prev['data'].get('lab15',{}).get('accounts')=={}
            and prev['data']['lab15'].get('errors')==0):
        settled=book.get('2026-12-21',{})
        if not settled.get('closed'):return {}
        prev=settled.get('parts',{}).get('pm',{})
        accounts=prev.get('data',{}).get('lab15',{}).get('accounts',{})
        if set(accounts)!=set(KEYS) or any(a.get('held') or a.get('balance')!=100000
                                          for a in accounts.values()):return {}
    if not prev.get('closed'):return {}
    prior=prev['data'].get('lab15',{})
    if prior.get('errors'):return {}
    return {key:a['balance'] for key,a in prior.get('accounts',{}).items() if not a['held']}
