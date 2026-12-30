"""D6 forward-only paper comparison. Independent balances and no order API."""
import asyncio
import math
import re
import time
from copy import deepcopy
from datetime import datetime

from abc_edge import profit, reason, valid_book
from abc_events import KST
from abc_leaders import opening
from abc_learning import read_session, session_end
from abc_radar import EXCLUDE, SECTOR
from theme_engine import classify_stock, is_etf_like

FIRST = '2026-12-28'
VERSION = 'D6-1'
KEYS = 'ABCDEFG'
MAX_SALES = 12
TTL = 180
REVISION = '2027-01-04'


def version(day):
    return 'D6-2' if day>=REVISION else VERSION


def stock(code, name):
    return (re.fullmatch('[0-9]{6}', code) and name and name != code
            and not EXCLUDE.search(name) and not is_etf_like(name))


def leaders(rows):
    groups = {}
    for r in rows:
        c, name = r['code'], r['name']
        if not stock(c, name) or r['change_rate'] < 5 or r['trading_value'] <= 0:
            continue
        sector = SECTOR.get(name) or classify_stock(name)[0]
        if sector and sector != '기타':
            groups.setdefault(sector, {})[c] = r
    result = {}
    for sector, group in groups.items():
        if len(group) >= 3:
            top = min(group.values(), key=lambda r: (-r['trading_value'], r['code']))
            result[top['code']] = dict(name=top['name'], sector=sector, count=len(group),
                                       value=top['trading_value'], members=sorted(group))
    return result


def features(tape, now):
    h = [x for x in tape.hist if now-64 <= x[0] <= now]
    if len(h) < 15 or now-h[-1][0] > 2 or not 60 <= now-h[0][0] <= 64:
        return
    if any(b[0]-a[0] > 6 for a,b in zip(h,h[1:])):
        return
    _, p, vol, flow, q = h[-1]
    if not valid_book(flow, q) or not h[0][4] or h[0][4][4] <= 0:
        return
    avg, _, ask, bid, value, _, change = q
    turnover = value-h[0][4][4]
    if not (change > 0 and p >= avg > 0 and ask*10000 <= bid*10015 and turnover >= 10**8):
        return
    a,b = [next((x for x in reversed(h) if n <= now-x[0] <= n+4), None) for n in (10,20)]
    if not a or not b or not a[3]:
        return
    sell, buy = flow[1]-a[3][1], flow[2]-a[3][2]
    if min(buy,sell) < 0 or buy+sell <= 0 or buy*100 < 55*(buy+sell):
        return
    peak = max(range(len(h)-1), key=lambda i:h[i][1])
    high = h[peak][1]
    low = min(x[1] for x in h[peak:-1])
    dip = low*1000 <= high*995 and 0 < peak+1 < len(h)-1
    return dict(turnover=turnover, ask=ask, change=round(change,3), share=round(100*buy/(buy+sell),1),
                bottom=min(x[1] for x in h), price=p, prev=h[-2][1], bid=bid, peak=h[peak][0], high=high, low=low,
                burst=vol-a[2] >= 2*(a[2]-b[2]) > 0,
                pull=dip and max(x[1] for x in h[:-1] if x[0]>=a[0]) < p < high,
                wave=dip and h[-2][1]*2 < high+low <= p*2)


def catalyst(d,c,t,kind,proof):
    screen = getattr(d.catalyst,'screen',None) or {}
    if kind == '직접' and proof and proof.get('src') in ('DART','전일공시'):
        if 0 < proof['ts'] <= proof.get('seen',0) <= t:
            return proof
    if screen and screen['frozen'] <= t:
        for x in d.catalyst.evidence(c,d.names[c]):
            if ('date' in x and x.get('src') not in screen.get('missing',[]) and
                    x['date'] < screen['day'] or x.get('src') in ('DART','전일공시')) and (
                    0 < x['ts'] <= x.get('seen',screen['frozen']) <= t):
                return x


def account(amount):
    return dict(seed=amount,balance=amount,n=0,wins=0,fees=0,position=None,mark=None,
                wait='연속 체결 대기',samples=0,signals=0,cancelled=0,trades=[],gaps=0,blocked='',
                last=0,focus='',used=[])


def sealed(record, day, part, fund):
    desk = record['desk']
    x = desk['sector']
    end = session_end(day, part)
    if (record.get('closed') is not True or record['end'] != end or desk['errors']
            or not end-10 <= record['asof'] == desk['sec'] == x['sec'] <= end
            or x['version'] != version(day) or x['day'] != day or x['part'] != part
            or x['error'] or not x['ready'] or record['fund'].get('fallback') or fund.get('fallback')
            or any(record['fund'][k]!=fund[k] or x[k]!=fund[k] for k in ('amount','since'))):
        raise ValueError('incomplete')
    return x['accounts']


def check_am(a, amount, start, end, key):
    cash, last, wins, fees = amount, 0, 0, 0
    if a['seed']!=amount or a['position'] or a['gaps'] or a['blocked'] or len(a['trades'])>MAX_SALES:
        raise ValueError('incomplete account')
    for r in a['trades']:
        qty,buy,sell = r['qty'],r['buy'],r['sell']
        if not (all(type(i) is int and i>0 for i in (qty,buy,sell)) and
                last < r['signal'] < r['entry'] <= r['decision'] < r['exit'] < end
                and (key=='G' or start<=r['signal']) and r['exit']>=start
                and qty==cash*1000//(buy*1003) and r['pnl']==profit(qty,buy,sell)):
            raise ValueError('fill')
        last = r['exit']
        wins += r['pnl']>0
        fees += (qty*buy*3+999)//1000
        cash += r['pnl']
    if key!='G':
        codes=[r['code'] for r in a['trades']]
        if (a['used']!=codes or a['focus']!=(codes[-1] if codes else '') or
                (len(set(codes))>1 if key=='F' else len(set(codes))!=len(codes))):
            raise ValueError('invalid rotation')
    if (cash,len(a['trades']),wins,fees,last)!=(a['balance'],a['n'],a['wins'],a['fees'],a['last']):
        raise ValueError('ledger')


class Sector:
    def __init__(self,start,end,part,amount):
        self.start,self.end,self.part,self.amount = start,end,part,amount
        self.day = datetime.fromtimestamp(end,KST).date().isoformat()
        self.open = opening(self.day)
        self.v2 = self.day>=REVISION
        self.extra = set()
        self.accounts = {k:account(amount) for k in KEYS}
        self.ready = False
        self.error = self.since = self.next_day = ''
        self.sec = self.rank_time = self.flow_time = self.failed = 0
        self.top,self.joint,self.off = {},{},set()
        self.highs = {}
        self.cover = self.eligible = self.bars = 0
        self.carry_wait = '오전 이월 대기' if part=='pm' else '원금 확인 중'

    def call(self,method,*args):
        if self.error:
            return
        try:
            return getattr(self,method)(*args)
        except Exception:
            self.error = 'D6 자료 검증 보류 · '+method

    def configure(self,days,fund):
        if (self.day<FIRST or self.day not in days or not fund or fund.get('fallback')
                or fund.get('amount')!=self.amount or not fund.get('since') or fund['since']>self.day):
            self.carry_wait = '적용 원금·시작일 미확인'
            return
        self.since = fund['since']
        i = days.index(self.day)
        self.prior = days[i-1].replace('-','') if i else ''
        if i+1<len(days):
            self.next_day = days[i+1]
        if self.part=='am':
            self.ready = True
            self.carry_wait = ''
            if i and days[i-1]>=max(FIRST,self.since):
                self.accounts['G']['blocked'] = '전일 종가 보유 확인 중'
                return days[i-1]

    async def overnight(self,prior,fund):
        for attempt in range(2):
            try:
                record = await asyncio.to_thread(read_session,prior,'pm')
                a = sealed(record,prior,'pm',fund)['G']
                h = a['position']
                if ((a['blocked'] and h) or a['gaps'] or a['trades'] or a['n'] or
                        a['balance']!=self.amount or a['seed']!=self.amount):
                    raise ValueError('previous G')
                if h and not (stock(h['code'],h['name']) and h['next']==self.day and
                        record['end']-600<=h['signal']<record['end']-120 and
                        h['signal']<h['entry']<=min(record['asof'],h['signal']+3)
                        and not h.get('decision') and type(h['buy']) is int and h['buy']>0
                        and h['qty']==self.amount*1000//(h['buy']*1003)>0):
                    raise ValueError('overnight')
                self.accounts['G'].update(position=deepcopy(h),blocked='')
                return
            except Exception:
                if not attempt:
                    await asyncio.sleep(2)
        self.accounts['G']['blocked']='전일 G 미확인'

    def restore(self,record,fund):
        if self.ready or self.part!='pm' or not self.since:
            return
        try:
            old = sealed(record,self.day,'am',fund)
            self.highs={c:v for c,v in record['desk']['sector']['highs'].items()
                        if type(v) is int and v>0}
        except Exception:
            self.carry_wait='오전 마감·원금 불일치'
            return
        for k,a in self.accounts.items():
            try:
                b = old[k]
                check_am(b,self.amount,self.open,self.start,k)
                if k!='G':
                    for field in ('balance','n','wins','fees','last','focus','used','signals','cancelled'):
                        a[field] = deepcopy(b[field])
                    a['seed'] = b['balance']
            except Exception:
                a['blocked']='오전 미청산·기록 불완전'
        self.ready = True
        self.carry_wait = ''

    def reset(self):
        for a in self.accounts.values():
            a['mark']=None
            if a['position']:
                if a['position'].get('qty') and self.sec < self.start:
                    continue
                if a['position'].get('qty'):
                    a['gaps']+=1
                else:
                    self.cancel(a,'연결 변경')

    @staticmethod
    def cancel(a,why):
        a.update(position=None,wait=why,cancelled=a['cancelled']+1,notice=why)

    def manage(self,k,a,t,bid,depth,avg=None):
        h = a['position']
        if t<=h['entry'] or (h.get('seen') and t<h['seen']):
            return
        h['seen'] = t
        pnl = profit(h['qty'],h['buy'],bid)
        a['mark'] = [t,bid,pnl] if depth>=h['qty'] else None
        if h.get('decision'):
            if t<=h['decision'] or depth<h['qty']:
                return
            if t-h['decision']>5:a['gaps']+=1
            fee = (h['qty']*h['buy']*3+999)//1000
            a['trades'].append(dict(h,exit=t,sell=bid,pnl=pnl,fee=fee))
            a.update(n=a['n']+1,wins=a['wins']+int(pnl>0),fees=a['fees']+fee,
                     balance=a['balance']+pnl,last=t,position=None,mark=None,wait='청산 완료')
            return
        if k=='G':
            return
        h['high'] = max(h['high'],bid)
        why = ('손절' if bid<=h['buy']-h['risk'] else '목표' if bid>=h['buy']+2*h['risk']
               else '고점 이탈' if h['high']>=h['buy']+h['risk'] and (h['high']-bid)*2>=h['risk']
               else '')
        if self.v2 and why!='손절':
            # Each independent book exits on loss of its own setup. Absence
            # from a sampled supply ranking is not evidence of net selling.
            if k=='A' and bid<h['facts']['bottom']:
                why='대장주 기준 저점 이탈'
            elif k=='B' and bid<h['line']:
                why='20일 고가 재이탈'
            elif k=='C' and bid<max(h['line'],h['facts']['low']):
                why='눌림 지지 이탈'
            elif k=='D' and avg and bid<avg:
                why='거래량 가중평균가 이탈'
            elif k=='E' and why=='목표':
                why=''
            elif k=='F' and bid>=h['facts']['high']:
                why='직전 파동 고점 회복'
        if why:
            h.update(decision=t,why=why)

    def tick(self,d,c,t,p,flow,q):
        if (not self.ready or not self.start<=t<self.end or not d.kfund or d.kfund.get('fallback')
                or (d.kfund.get('amount'),d.kfund.get('since'))!=(self.amount,self.since)):
            return
        for k,a in self.accounts.items():
            h = a['position']
            if not h or h['code']!=c or t<=h['signal'] or not valid_book(flow,q):
                continue
            ask,bid = q[2:4]
            if h.get('qty'):
                self.manage(k,a,t,bid,flow[4],q[0])
                continue
            qty = a['balance']*1000//(ask*1003)
            if (t-h['signal']>3 or ask*10000>bid*10015 or ask>h['trigger']*1.006 or
                    p<q[0] or reason(d,c,t)[0]=='제외' or not qty or qty>flow[3]
                    or ((k=='B' or self.v2 and k=='C') and bid<h['line'])
                    or self.v2 and k=='C' and bid<h['facts']['low']
                    or self.v2 and k in ('C','D') and (c not in self.joint or not 0<=t-self.flow_time<=TTL)
                    or self.v2 and k=='A' and (c not in self.top or not 0<=t-self.rank_time<=TTL)
                    or self.v2 and k=='F' and ask>=h['facts']['high']):
                self.cancel(a,'가격·잔량·위험 재확인 탈락')
                continue
            risk=max(math.ceil(ask*.005),min(math.ceil(ask*.015),ask-h['facts']['bottom']))
            h.update(entry=t,qty=qty,buy=ask,high=bid,risk=risk)
            a['used'].append(c)
            a['focus']=c
            a['wait']='보유 중'

    def sample(self,d,t):
        self.sec=t
        if not self.ready or not self.start<=t<self.end:
            return
        if not d.kfund or d.kfund.get('fallback') or (d.kfund.get('amount'),d.kfund.get('since'))!=(self.amount,self.since):
            self.error='원금 변경 확인 필요'
            return
        candidates=[]
        if self.part=='am' and not self.highs:
            self.highs={c:int(x['levels']['20일 고가']) for c,x in getattr(d.breakout,'leader_levels',{}).items()
                        if x and x.get('date')==self.prior and x['levels'].get('20일 고가',0)>0}
        self.cover=self.bars=0
        watched=(set(d.tapes)-d.paused) if self.v2 else d.core
        for c in sorted(watched):
            if not stock(c,d.names[c]) or c not in d.tapes:
                continue
            tape=d.tapes[c]
            if tape.last and 0<=t-tape.last[0]<=2:
                self.cover+=1
                if c not in d.core:self.extra.add(c)
                self.bars+=bool(self.highs.get(c))
            f=features(tape,t)
            if f and d.catalyst is not None:
                kind,proof=reason(d,c,t)
                if kind!='제외':
                    candidates.append((c,f,kind,proof))
        screen=getattr(d.catalyst,'screen',None) or {}
        evidence=bool(screen.get('us') or screen.get('codes') or screen.get('names') or
                      {'DART','전일공시'}.intersection(screen.get('feeds',[])) or
                      any(x.get('id') for x in d.archive.get('items',[])))
        self.eligible=len(candidates)
        candidates.sort(key=lambda x:(-x[1]['turnover'],x[0]))
        for k,a in self.accounts.items():
            if a['blocked']:
                continue
            if self.cover and (k!='A' or t>=self.open+1800 and 0<=t-self.rank_time<=TTL
                    ) and (k!='B' or self.bars) and (k!='D' or 0<=t-self.flow_time<=TTL
                    ) and (not self.v2 or k!='C' or self.bars and 0<=t-self.flow_time<=TTL
                    ) and (k!='E' or evidence
                    ) and (k!='G' or self.part=='pm' and self.end-600<=t<self.end-120):
                a['samples']+=1
            h=a['position']
            if h:
                if not h.get('qty'):
                    if t-h['signal']>3 or t>=self.end-2:
                        self.cancel(a,'후속 호가 없음')
                elif not h.get('decision'):
                    if k=='G':
                        if self.part=='am' and t>=self.open+300:
                            h.update(decision=t,why='다음 개장 5분')
                    elif t>=self.end-30 or t-h['entry']>=300:
                        h.update(decision=t,why='구간 종료' if t>=self.end-30 else '5분 한도')
                continue
            if d.catalyst is None:
                a['wait']='위험 검토 자료 대기'
                continue
            if k=='G':
                if self.part=='am' or not self.next_day or not self.end-600<=t<self.end-120:
                    a['wait']=('다음 거래일 없음' if self.part=='pm' and not self.next_day
                               else '마감 진입 종료' if t>=self.end-120 and self.part=='pm' else '15:10~15:18 대기')
                    continue
            elif a['n']>=MAX_SALES or a['balance']*100<=self.amount*97 or t>=self.end-60:
                a['wait']='횟수·손실·구간 한도'
                continue
            if t-a['last']<10:
                a['wait']='재진입 대기'
                continue
            if k=='A' and t<self.open+1800:
                a['wait']='개장 30분 대기'
                continue
            if k=='A' and not 0<=t-self.rank_time<=TTL:
                a['wait']='거래대금 순위 미확인'
                continue
            if k=='A' and not self.top:
                a['wait']='주도 업종 미충족'
                continue
            if k=='A' and not watched.intersection(self.top):
                a['wait']='대장주 실시간 수집 밖'
                continue
            if k=='E' and not evidence:
                a['wait']='미국·공시 자료 대기'
                continue
            needs_flow=k=='D' or self.v2 and k=='C'
            if needs_flow and not 0<=t-self.flow_time<=TTL:
                a['wait']='동반 수급 미확인'
                continue
            if needs_flow and not self.joint:
                a['wait']='동반 순매수 종목 없음'
                continue
            if needs_flow and not watched.intersection(self.joint):
                a['wait']='동반 순매수 수집 밖'
                continue
            if (k=='B' or self.v2 and k=='C') and not self.bars:
                a['wait']='20일 고가 자료 대기'
                continue
            a['wait']='개별 조건 대기' if candidates else '유동성·매수세 대기'
            for c,f,kind,proof in candidates:
                if k!='F' and c in a['used']:
                    a['wait']='이미 진입한 종목 제외'
                    continue
                extra={}
                if k=='A':
                    if c not in self.top or f['change']<5:continue
                    extra=dict(rank=self.rank_time,leader=self.top[c])
                elif k=='B':
                    line=self.highs.get(c)
                    if not (d.tapes[c].last[0]==t and line and f['prev']<=line<f['price'] and f['bid']>=line and f['burst']):continue
                    extra=dict(line=line)
                elif k=='C':
                    if not f['pull'] or f['change']<5:continue
                    if self.v2:
                        line=self.highs.get(c)
                        if not (line and f['high']>line and f['bid']>=line and c in self.joint):
                            continue
                        extra=dict(line=line,supply=self.flow_time,net=self.joint[c])
                elif k=='D':
                    if c not in self.joint:continue
                    extra=dict(supply=self.flow_time,net=self.joint[c])
                elif k=='E':
                    x=catalyst(d,c,t,kind,proof)
                    if f['change']<5 or not x:continue
                    extra=dict(source=x['src'],label=x['label'][:50],published=x['ts'],
                               observed=x.get('seen') or d.catalyst.screen['frozen'])
                elif k=='F':
                    if (a['focus'] and a['focus']!=c) or f['change']<5 or not f['wave'] or f['peak']<=a['last']:continue
                elif f['change']<5:continue
                else:extra=dict(next=self.next_day)
                if f['ask']*1003>a['balance']*1000:
                    a['wait']='예산 초과'
                    continue
                a['signals']+=1
                a['position']=dict(code=c,name=d.names[c],signal=t,trigger=f['ask'],facts=f,**extra)
                a['wait']='다음 매도호가 대기'
                break

    def view(self,now,full):
        rows={}
        for k,a in self.accounts.items():
            r=dict(a,trades=a['trades'] if full else a['trades'][-1:])
            if r['mark'] and not 0<=now-r['mark'][0]<=3:
                r['mark']=None
            if not full:
                r.pop('used')
            rows[k]=r
        return dict(version=version(self.day),extra=len(self.extra),day=self.day,part=self.part,amount=self.amount,since=self.since,
                    ready=self.ready,error=self.error,wait=self.carry_wait,sec=self.sec,accounts=rows,
                    highs=self.highs if full else {},cover=self.cover,eligible=self.eligible,bars=self.bars,rank=self.rank_time,
                    flow=self.flow_time,top=self.top,joint=len(self.joint),failed=self.failed,off=sorted(self.off))


async def poll(d,client,until):
    """Bounded, serialized read-only snapshots. Never access a brokerage account."""
    from kis_client import KisAccessError, KisTransientError
    from kis_supply import market_rows_from_volume_rank, aggregate_supply_rows
    from abc_engulf import quote
    s=d.sector
    if (not s.ready or s.error or not client or getattr(client,'access_denied',False)
            or not s.start<=time.time()<s.end):
        return
    h=s.accounts['G']['position']
    jobs=[]
    if (s.part=='am' and h and h.get('decision') and not getattr(client,'l_book_denied',False)
            and time.time()-h.get('seen',0)>3):
        jobs.append(('book',lambda:client._get('/uapi/domestic-stock/v1/quotations/inquire-asking-price-exp-ccn',
                     'FHKST01010200',{'FID_COND_MRKT_DIV_CODE':'J','FID_INPUT_ISCD':h['code']})))
    if not getattr(client,'rank_blocked',False):
        jobs.extend([('rank',lambda:client.volume_rank(affordable=True,ceiling=999999999)),
                     ('foreign',lambda:client.foreign_institution_total(investor='1')),
                     ('institution',lambda:client.foreign_institution_total(investor='2'))])
    foreign=None
    for key,fetch in jobs:
        if time.time()+33>=until:return
        if key in s.off or (key=='institution' and foreign is None):continue
        if key=='foreign' and 'institution' in s.off:continue
        await asyncio.sleep(1.65)
        try:
            raw=await asyncio.to_thread(fetch)
            at=math.ceil(time.time())
            if at>=s.end:return
            if raw.get('rt_cd')!='0':
                s.off.add(key)
                continue
            if key=='book':
                t,_,bid,_,size=quote(raw,int(time.time()))
                if s.accounts['G']['position'] is h and t>h['decision']:
                    s.manage('G',s.accounts['G'],t,bid,size)
            elif key=='rank':
                rows=market_rows_from_volume_rank(raw)
                if not rows:raise ValueError('rank')
                s.top,s.rank_time=leaders(rows),at
            else:
                rows=aggregate_supply_rows(raw,key)
                if not rows:raise ValueError('supply')
                net={r['code']:r['net_qty'] for r in rows if r['net_qty']>0}
                if key=='foreign':
                    foreign,first=net,at
                elif at-first<=30:
                    s.joint={c:[foreign[c],net[c]] for c in foreign.keys() & net.keys()}
                    s.flow_time=at
        except KisAccessError:
            client.access_denied=True
            s.failed+=1
            return
        except KisTransientError as exc:
            if exc.stage=='token':client.access_denied=True
            s.failed+=1
            return
        except Exception:
            s.failed+=1
