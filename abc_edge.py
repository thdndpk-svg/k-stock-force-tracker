"""D2: independent, quote-based paper test. No broker, network or push I/O.

Hypotheses (not calibrated constants): turnover costs (Barber/Odean, 2000),
order flow imbalance (Cont et al., 2014), forward-only selection (Lopez de
Prado, 2013). The control keeps collecting even when its paired copy abstains.
"""
from collections import Counter
from copy import deepcopy
from abc_learning import session_end
import abc_events as events

VERSION = 'D2-1'
FIRST = '2026-12-28'
GROUPS = ('직접', '미국', '업종')
SECURITY = {'라온시큐어','지니언스','안랩','아이씨티케이','파이오링크','드림시큐리티',
            '이글루','윈스','샌즈랩','모니터랩','엔키화이트햇','시큐아이','케이사인'}
MAX_TRADES = 6


def profit(q, buy, sell):
    return q*(1000*sell-1003*buy)//1000


def valid_book(flow, info):
    return bool(flow and info and info[2] > info[3] > 0 and min(flow[3:5]) > 0)


def verify(rec, day, part, fund, initial, paired):
    """Replay the stored fills, rejecting partial, stale or discontinuous days."""
    end = session_end(day, part)
    begin = session_end(day,'am') if part=='pm' else events.at(day,'100000' if day=='2027-01-04' else '090000')
    desk = rec['desk']
    x = desk['edge']
    if (rec.get('closed') is not True or rec['end'] != end or rec['fund'].get('fallback')
        or not end-10 <= rec['asof'] == desk['sec'] == x['sec'] <= end or desk['errors']
        or rec.get('rejected') or x['error'] or x['position'] or x['gaps']
        or x['version'] != VERSION or x['day'] != day or x['part'] != part
        or x['seed'] != initial or x['pairedSeed'] != paired
        or any(rec['fund'][k] != fund[k] or x[k] != fund[k] for k in ('amount','since'))
        or not events.at(day) <= x['frozen'] < session_end(day,'am')
        or any(not fund['since']<=d<day for d in x['used']+x['skipped'])
        or len(x['trades']) > MAX_TRADES or any(g not in GROUPS for g in x['blocked'])):
        raise ValueError('incomplete')
    last = begin-1
    for r in x['trades']:
        q,b,s = r['qty'],r['buy'],r['sell']
        accepted = r['group'] not in x['blocked'] and paired*100 > 98*fund['amount']
        proof=r['evidence']
        if (not 0<proof['ts']<=proof.get('seen',x['frozen'])<=r['signal']
            or not r['signal']<r['entry']<=r['signal']+3
            or not last < r['signal'] < r['entry'] <= r['decision'] < r['exit'] < end
            or r['signal'] < x['frozen'] or r['group'] not in GROUPS
            or min(q,b,s)<=0 or q!=initial*1000//(1003*b) or r['pnl']!=profit(q,b,s)
            or r['accepted'] is not accepted):
            raise ValueError('invalid trade')
        pq = paired*1000//(1003*b) if accepted else 0
        if r.get('pairedMiss'):pq=0
        if r['pairedQty']!=pq or r['pairedPnl']!=profit(pq,b,s):
            raise ValueError('paired')
        initial += r['pnl']
        paired += r['pairedPnl']
        last = r['exit']
    if initial!=x['balance'] or paired!=x['pairedBalance']:
        raise ValueError('cash')
    return x


def audit(day, am, pm, f):
    a = verify(am, day, 'am', f, f['amount'], f['amount'])
    b = verify(pm, day, 'pm', f, a['balance'], a['pairedBalance'])
    if any(a[k]!=b[k] for k in ('blocked','frozen','used','stats')) or len(a['trades']+b['trades'])>MAX_TRADES:
        raise ValueError('plan')
    return a['trades']+b['trades']


def learn(history):
    """Avoid a category only after repeated losses on distinct complete days."""
    stats = {}
    blocked = []
    for g in GROUPS:
        samples = [[10000*r['pnl']/(r['buy']*r['qty']) for r in rows if r['group']==g]
                   for rows in history.values()]
        days = [sum(a) for a in samples if a]
        n = sum(map(len,samples))
        losses = sum(x<0 for x in days)
        stats[g] = [n, len(days), losses, round(sum(days),2)]
        if n>=5 and losses>=2 and 2*losses>len(days) and sum(days)<0:
            blocked.append(g)
    return stats, blocked


def reason(d,c,t):
    """Only evidence already seen by t. Thematic links are never direct news."""
    name = d.names[c]
    screen = getattr(d.catalyst,'screen',None) or {}
    if (c in d.paused or c in d.m_flags or name in d.pick_risks or c in screen.get('veto',[])
        or name in screen.get('veto',[]) or d.factor(c)['hold']
        or (d.radar and (c in d.radar.rejected or d.radar.pool.get(c,{}).get('veto')))):
        return '제외',None
    docs,news,_ = d.event_index
    if any(x.get('warning') or x.get('caution') for x in docs.get(name,[])+news.get(c,[])):
        return '제외',None
    since = screen.get('since') or (events.at(d.archive['since'],'153000') if d.archive.get('since') else t-86400)
    def fresh(x):
        return since<=x.get('ts',0)<=x.get('seen',0)<=t
    links = [x for x in d.factor(c)['reasons'] if x['points']>0 and fresh(x)]
    for x in links:
        if not x['label'].endswith(' 연관'):
            return '직접',x
    if screen and screen['frozen']<=t:
        for x in d.catalyst.evidence(c,name):
            if since <= x['ts'] <= x.get('seen',screen['frozen']) <= t:
                return ('미국' if 'date' in x else '직접'),x
    if links:return '업종',links[0]
    if name in SECURITY:
        for x in d.archive.get('items',[]):
            if not x.get('security') or not fresh(x) or x['caution'] or x.get('warning'):continue
            if x.get('codes') and (c not in x['codes'] or x.get('incident')):continue
            direct = x.get('codes')==[c]
            return ('직접' if direct else '업종'),dict(label='정보보안'+('' if direct else ' 연관'),
                **{k:x[k] for k in ('key','ts','seen','src')})
    return None,None


class Edge:
    def __init__(self,part,capital,end):
        self.part,self.amount,self.end = part,capital,end
        self.plan = None
        self.error = ''
        self.position = None
        self.trades = []
        self.prior = []
        self.gaps = 0
        self.confirm = {}
        self.counts = Counter()
        self.wait = '원금·이력 확인 중'
        self.mark = None
        self.sec = 0

    def call(self, method, *args):
        # Isolate this experiment from collection and all existing strategies.
        if self.error:return
        try:getattr(self,method)(*args)
        except Exception:self.error=method

    def start(self,day,f,now,history,skipped):
        if self.plan or f.get('fallback') or not f['since']<=day or f['amount']!=self.amount:
            raise ValueError('fund')
        if day<FIRST:return
        if self.part!='am' or not events.at(day)<=now<session_end(day,'am') or any(k>=day for k in history):
            raise ValueError('clock')
        stats,blocked = learn(history)
        days=[[day_key,len(rows),sum(r['pnl'] for r in rows),
               sum(r['pairedQty']>0 for r in rows),sum(r['pairedPnl'] for r in rows)]
              for day_key,rows in sorted(history.items()) if not any(r.get('pairedMiss') for r in rows)]
        self.plan = dict(results=days,version=VERSION,day=day,amount=self.amount,since=f['since'],frozen=now,
                         stats=stats,blocked=blocked if not skipped else [],used=sorted(history),skipped=skipped)
        self.seed=self.balance=self.pairedSeed=self.pairedBalance=self.amount
        self.wait='돌파 대기'

    def carry(self,day,f,record):
        if day<FIRST or self.plan:return
        if self.part!='pm' or f.get('fallback') or f['amount']!=self.amount:raise ValueError('fund')
        a = verify(record,day,'am',f,self.amount,self.amount)
        self.plan = {k:a[k] for k in ('version','day','amount','since','frozen','stats','blocked','used','skipped','results')}
        self.seed=self.balance=a['balance']
        self.pairedSeed=self.pairedBalance=a['pairedBalance']
        self.prior = a['trades']
        self.wait='오전 잔고 이월'

    def reset(self):
        self.confirm.clear()
        self.mark=None
        if self.position:
            if not self.position.get('qty'):self.cancel('재연결 취소')
            else:
                self.gaps+=1
                self.position['weak']=0

    def cancel(self,label):
        self.counts[label]+=1
        self.wait=label
        self.position=None
        self.mark=None

    def tick(self,d,c,t,p,flow,info):
        a=self.position
        if not a or c!=a['code'] or t<=a['signal']:return
        if not valid_book(flow,info):return
        ask,bid=info[2:4]
        if not a.get('qty'):
            if (t-a['signal']>3 or ask*1000>bid*1001.5 or ask*1000>a['trigger']*1003
                or bid<a['line'] or reason(d,c,t)[0]=='제외'):
                return self.cancel('호가·위험 재확인 탈락')
            q=self.balance*1000//(1003*ask)
            pq=self.pairedBalance*1000//(1003*ask) if a['accepted'] else 0
            if not q:return self.cancel('예산 초과')
            if q>flow[3]:return self.cancel('매도 잔량 부족')
            if pq>flow[3]:
                a['pairedMiss']='매도 잔량 부족'
                pq=0
            a.update(entry=t,buy=ask,qty=q,pairedQty=pq,high=bid,weak=0)
        pnl=profit(a['qty'],a['buy'],bid)
        if self.mark and t-self.mark[0]>5:self.gaps+=1
        self.mark=[t,bid,pnl]
        if a.get('decision'):
            if t<=a['decision'] or flow[4]<a['qty']:return
            if flow[4]<a['pairedQty']:
                a['pairedMiss']='동일 시점 청산 잔량 부족'
                a['pairedQty']=0
            if t-a['decision']>5:self.gaps+=1
            paired=profit(a['pairedQty'],a['buy'],bid)
            self.balance+=pnl
            self.pairedBalance+=paired
            a.update(exit=t,sell=bid,pnl=pnl,pairedPnl=paired,fee=a['qty']*(bid-a['buy'])-pnl)
            self.trades.append(a)
            self.wait=a['why']
            self.position=self.mark=None
            return
        a['high']=max(a['high'],bid)
        if bid*1000<=a['buy']*995:a.update(decision=t,why='비용 포함 약 −0.8% 손절')
        elif a['high']*1000>=a['buy']*1011 and bid*1000<=a['high']*995:
            a.update(decision=t,why='수익 추적')
        elif t>=min(a['entry']+600,self.end-20):a.update(decision=t,why='시간 한도')

    def sample(self,d,t):
        self.sec=t
        if not self.plan or t<self.plan['frozen']:return
        if not d.kfund or d.kfund.get('fallback') or any(d.kfund[k]!=self.plan[k] for k in ('since','amount')):
            raise ValueError('fund')
        a=self.position
        if a:
            if not a.get('qty'):
                if t-a['signal']>3:self.cancel('미체결')
                return
            if a.get('decision'):return
            s=d.state.get(a['code'],{})
            if t>=min(a['entry']+600,self.end-20):
                a.update(decision=t,why='시간 한도')
            elif self.mark and 0<=t-self.mark[0]<=2 and a.get('lastWeak')!=self.mark[0]:
                if a.get('lastWeak')!=self.mark[0]-1:a['weak']=0
                a['weak']=a['weak']+1 if s.get('share',100)<42 and self.mark[1]<a['line'] else 0
                a['lastWeak']=self.mark[0]
                if a['weak']>=3:a.update(decision=t,why='지지선 이탈·매수세 약화 3초')
            return
        rows=self.prior+self.trades
        if (len(rows)>=MAX_TRADES or self.balance*100<=98*self.amount or
            (len(rows)>=2 and max(r['pnl'] for r in rows[-2:])<0)):
            self.wait='당일 신규 진입 중지'
            return
        if t>=self.end-90 or (rows and t-rows[-1]['exit']<60):
            self.wait='구간 종료 전 대기' if t>=self.end-90 else '청산 후 대기'
            return
        self.wait='돌파 대기'
        for c in sorted(d.core,key=lambda k:(-d.state.get(k,{}).get('rank',0),k)):
            s=d.state.get(c,{})
            observed=s.get('t',0)
            if not 0<=t-observed<=2 or s.get('value',0)<100000000 or s.get('share',0)<55:continue
            if not 0<s['change']<15 or s['vs']<0 or s.get('ofi',0)<0:continue
            hist=d.tapes[c].hist
            recent=[x for x in hist if observed-60<=x[0]<observed]
            if not recent or recent[0][0]>observed-55:continue
            _,p,_,flow,info=hist[-1]
            if not valid_book(flow,info):continue
            ask,bid=info[2:4]
            if p<info[0] or 1000*ask>1001.5*bid:continue
            last=[r for r in rows if r['code']==c]
            if len(last)>=2 or last and (last[-1]['pnl']<=0 or t-last[-1]['exit']<300):continue
            prior=self.confirm.get(c)
            if prior and prior[1]==observed:continue
            if not prior or prior[1]!=observed-1 or bid<prior[2] or observed-prior[0]>10:
                line=max(max(x[1] for x in recent),last[-1]['high'] if last else 0)
                low=min(x[1] for x in recent)
                # Require observed price range to cover fee + spread. Not a forecast.
                if p<=line or p>line*1.006 or (p-low)*1000 < 3*p+1000*(ask-bid):continue
                prior=(observed,observed,line)
            self.confirm[c]=(prior[0],observed,prior[2])
            if observed-prior[0]<2 or ask>prior[2]*1.006:continue
            group,proof=reason(d,c,t)
            if not proof:
                self.wait='위험 제외' if group else '연관 근거 미확인'
                self.counts[self.wait]+=1
                continue
            if ask*1003>self.balance*1000:
                self.counts['예산 초과']+=1
                continue
            self.position=dict(signal=t,code=c,name=d.names[c],trigger=ask,line=prior[2],
                group=group,evidence=proof,share=s['share'],value=s['value'],ofi=s.get('ofi'),
                accepted=group not in self.plan['blocked'] and self.pairedBalance*100>98*self.amount)
            self.wait='다음 호가 대기'
            self.confirm.clear()
            return

    def view(self,now,full):
        if not self.plan:return dict(error=self.error,wait=self.wait)
        rows=self.prior+self.trades
        mark=self.mark if self.mark and 0<=now-self.mark[0]<=2 else None
        return dict(self.plan,part=self.part,sec=self.sec,error=self.error,seed=self.seed,
            pairedSeed=self.pairedSeed,balance=self.balance,pairedBalance=self.pairedBalance,
            position=deepcopy(self.position),mark=mark,wait=self.wait,gaps=self.gaps,counts=dict(self.counts),
            pairedMiss=sum(bool(r.get('pairedMiss')) for r in rows),
            wins=sum(r['pnl']>0 for r in rows),n=len(rows),pairedN=sum(r['pairedQty']>0 for r in rows),fees=sum(r['fee'] for r in rows),
            trades=deepcopy(self.trades if full else rows[-3:]))
