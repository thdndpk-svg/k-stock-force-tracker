"""D3-1. Frozen 2+2+2 shortlist, independent paper fills, same-entry exit study.
No I/O. All thresholds are prospective hypotheses, not trading advice.
"""
from collections import Counter
from copy import deepcopy
from statistics import median
import math

import abc_events as events
from abc_edge import FIRST, SECURITY, MAX_TRADES, reason, valid_book, profit
from abc_learning import session_end
from theme_engine import classify_stock

VERSION = 'D3-1'
GROUPS = ('개별', '미국', '국내')
LEVELS = ('전일 종가', '전일 고가', '20일 고가', '250일 고가', '시초 5분')


def opening(day):
    return events.at(day, '100000' if day == '2027-01-04' else '090000')


def daily_levels(rows, prior):
    bars = sorted(v for k, v in rows.items() if k <= prior)
    if len(bars) < 2 or bars[-1][0] != prior:
        return None
    _, _, high, _, close, value = bars[-1]
    levels = {LEVELS[0]: close, LEVELS[1]: high}
    for n, label in ((20, LEVELS[2]), (250, LEVELS[3])):
        if len(bars) >= n:
            levels[label] = max(b[2] for b in bars[-n:])
    return dict(date=prior, levels=levels, value=value, bars=len(bars),
                move=round(100*(close/bars[-2][4]-1), 3))


def shortlist(d, day, now, previous):
    screen = d.catalyst and d.catalyst.screen
    since = events.at(previous, '153000')
    if not screen or screen['day'] != day or screen['since'] != since or not (
            events.at(day) <= screen['frozen'] <= now < opening(day)):
        raise ValueError('preopen')
    buckets = {g: [] for g in GROUPS}
    charts = getattr(d.breakout, 'leader_levels', {})
    missing = 0
    for c in sorted(d.core):
        name = d.names[c]
        if reason(d, c, now)[0] == '제외':
            continue
        chart = charts.get(c)
        if not chart or chart['date'] != previous.replace('-', ''):
            missing += 1
            continue
        if chart['levels'][LEVELS[0]]*1003 > d.capital*1000:
            continue
        sector = d.radar.pool.get(c, {}).get('sector') or classify_stock(name)[0]
        if name in SECURITY:
            sector = '보안'
        proofs = {}
        for a in d.catalyst.evidence(c, name):
            if not since <= a['ts'] <= a.get('seen', screen['frozen']) <= screen['frozen']:
                continue
            if 'date' in a and previous <= a['date'] < day and a['src'] not in screen['missing']:
                proofs.setdefault('미국', a)
            elif a['src'] in ('KIS','전일시황','DART','전일공시'):
                proofs.setdefault('개별', a)
        for a in d.archive.get('items', []):
            if (not since <= a['ts'] <= a.get('seen', 0) <= now or a.get('dateOnly')
                or a.get('caution') or a.get('risk') or a.get('warning') or a.get('incident')):
                continue
            domestic = a['src'] in ('KIS','전일시황') and '미국' not in a['tags']
            if not domestic or len(a.get('codes', [])) == 1:
                continue
            if sector in a['sectors'] or (a.get('security') and sector == '보안'):
                proofs.setdefault('국내', dict(a, label=sector+' 테마 연관'))
        for g, a in proofs.items():
            evidence = {k: a[k] for k in ('src','label','ts','key','date') if k in a}
            evidence['seen'] = a.get('seen', screen['frozen'])
            score = round(5*math.log10(max(1, chart['value'])) + max(-10, min(10, chart['move'])), 3)
            buckets[g].append(dict(chart, code=c, name=name, sector=sector, score=score,
                                   group=g, evidence=evidence))
    picks = {}
    # Allocate the scarcest group first. Never backfill missing evidence with general popularity.
    for g in sorted(GROUPS, key=lambda k: len(buckets[k])):
        rows = sorted(buckets[g], key=lambda x: (-x['score'], x['code']))
        for r in [x for x in rows if x['code'] not in picks][:2]:
            picks[r['code']] = r
    return dict(rows=list(picks.values()), universe=len(d.core), missing=missing,
                usMissing=screen['missing'], feeds=screen['feeds'], source=screen['frozen'],
                available={k: len(v) for k,v in buckets.items()})


def market(d, t):
    changes = [row[4][6] for c in d.core if (row := d.tapes[c].last) and row[4]
               and 0 <= t-row[0] <= 5 and math.isfinite(row[4][6])]
    n = len(changes)
    if n < 5:
        return '표본 부족', n, None
    mid = median(changes)
    if mid <= -2:
        mode = '급락'
    elif sum(v > 0 for v in changes) >= n*.6:
        mode = '상승'
    elif sum(v < 0 for v in changes) >= n*.6:
        mode = '하락'
    else:
        mode = '혼조'
    return mode, n, mid


def replay(rec, day, f):
    """Accept only the morning's original frozen candidates and actual settled cash."""
    a = rec['desk']['leaders']
    plan = a['plan']
    end = session_end(day, 'am')
    codes = {r['code']:r for r in plan['rows']}
    if (rec.get('closed') is not True or rec['end'] != end or rec['fund'] != f or f.get('fallback')
        or rec.get('rejected') or rec['desk']['errors'] or a['error'] or a['gaps'] or a['position']
        or not end-10 <= rec['asof'] == a['sec'] == rec['desk']['sec'] < end
        or a['part'] != 'am' or plan['version'] != VERSION or plan['day'] != day
        or plan['amount'] != f['amount'] or plan['since'] != f['since'] or a['seed'] != f['amount']
        or not events.at(day) <= plan['source'] <= plan['frozen'] < opening(day)
        or len(codes) != len(plan['rows']) or len(a['trades']) > MAX_TRADES):
        raise ValueError('carry')
    counts = Counter()
    for r in codes.values():
        counts[r['group']] += 1
        e = r['evidence']
        if (r['group'] not in GROUPS or counts[r['group']] > 2 or
            not 0 < e['ts'] <= e['seen'] <= plan['frozen']):
            raise ValueError('plan')
    cash = f['amount']
    last = opening(day)-1
    for r in a['trades']:
        q, b, s = r['qty'], r['buy'], r['sell']
        if (not last < r['signal'] < r['entry'] <= r['decision'] < r['exit'] < end
            or r['entry']-r['signal'] > 3 or r['code'] not in codes or min(q,b,s) <= 0
            or codes[r['code']]['group'] != r['group'] or q != cash*1000//(1003*b)
            or profit(q,b,s) != r['pnl'] or r['fee'] != q*(s-b)-r['pnl']):
            raise ValueError('fill')
        cash += r['pnl']
        last = r['exit']
    if cash != a['balance'] or a['n'] != len(a['trades']):
        raise ValueError('cash')
    return a


class Leaders:
    def __init__(self, start, end, part, capital):
        self.start, self.end, self.part, self.capital = start, end, part, capital
        self.plan = self.position = self.mark = None
        self.seed = self.balance = capital
        self.sec = self.gaps = 0
        self.trades, self.prior = [], []
        self.confirm, self.opening, self.seen = {}, {}, {}
        self.status, self.focus = {}, []
        self.mode, self.size, self.mid = '표본 부족', 0, None
        self.scans = 0
        self.latest = {}
        self.counts = Counter()
        self.error = ''
        self.wait = '장전 확정 대기' if part == 'am' else '오전 정산 대기'

    def call(self, method, *args):
        if self.error:
            return
        try:
            getattr(self, method)(*args)
        except Exception:
            self.error = method

    def freeze(self, d, day, now, days):
        if day < FIRST or self.part != 'am' or self.plan:
            return
        f = d.kfund
        if not d.radar or f.get('fallback') or f['amount'] != self.capital or f['since'] not in days or f['since'] > day:
            raise ValueError('fund')
        if now >= self.start or days.index(day) == 0 or opening(day) != self.start:
            raise ValueError('clock')
        self.plan = dict(shortlist(d,day,now,days[days.index(day)-1]), version=VERSION,
                         day=day, frozen=now, since=f['since'], amount=self.capital)
        self.wait = '개장 대기'

    def carry(self, day, f, rec):
        if self.part != 'pm' or self.plan or day < FIRST:
            return
        if f['amount'] != self.capital or self.start != session_end(day,'am'):
            raise ValueError('fund')
        a = replay(rec, day, f)
        self.plan = deepcopy(a['plan'])
        self.opening = deepcopy(a['opening'])
        self.prior = deepcopy(a['trades'])
        self.seed = self.balance = a['balance']
        self.wait = '오전 잔고 이월'

    def cancel(self, why):
        self.counts[why] += 1
        self.position = self.mark = None
        self.wait = why

    def reset(self):
        self.confirm.clear()
        self.mark = None
        self.latest.clear()
        if self.part == 'am' and self.sec < self.start+300:
            self.opening.clear()
        if self.position:
            if self.position.get('qty'):
                self.gaps += 1
            else:
                self.cancel('재연결 취소')
        for r in self.monitored():
            r['shadow']['gap'] = True

    def monitored(self):
        for r in self.trades:
            if not r['shadow'].get('exit'):
                yield r
        if self.position and self.position.get('qty'):
            yield self.position

    def tick(self, d, c, t, p, flow, info):
        if not self.plan or not self.start <= t < self.end or not valid_book(flow, info):
            return
        if not self.position and not any(not r['shadow'].get('exit') for r in self.trades):
            return
        if not d.kfund or d.kfund.get('fallback') or any(d.kfund[k]!=self.plan[k] for k in ('since','amount')):
            raise ValueError('fund')
        ask, bid = info[2:4]
        a = self.position
        if a and a['code'] == c and not a.get('qty') and t > a['signal']:
            if (t-a['signal'] > 3 or p <= a['line'] or bid < a['line'] or ask*1000 > bid*1001.5
                or ask*1000 > a['trigger']*1003 or reason(d,c,t)[0] == '제외'
                or market(d,t)[0] in ('급락','표본 부족') or not room(ask,a['target'])):
                return self.cancel('후속 호가·위험 재검사 탈락')
            qty = self.balance*1000//(1003*ask)
            if not 0 < qty <= flow[3]:
                return self.cancel('예산·잔량 부족')
            a.update(entry=t, qty=qty, buy=ask, high=bid, weak=0, last=t,
                     shadow=dict(high=bid, weak=0, last=t))
        for r in list(self.monitored()):
            if r['code'] != c:
                continue
            # Per-fill exit comparison only. Shadow marks never change account cash.
            for actual, leg in ((False,r['shadow']), (True,r)):
                if leg.get('exit') or t < leg['last']:
                    continue
                if t-leg['last'] > 5:
                    leg['gap'] = True
                    if actual:
                        self.gaps += 1
                leg['last'] = t
                leg['bid'] = bid
                pnl = profit(r['qty'],r['buy'],bid)
                if actual:
                    self.mark = [t,bid,pnl]
                    r['best'] = max(r.get('best',pnl),pnl)
                    r['worst'] = min(r.get('worst',pnl),pnl)
                if leg.get('decision'):
                    if t <= leg['decision'] or flow[4] < r['qty']:
                        continue
                    if t-leg['decision'] > 5:
                        leg['gap'] = True
                        if actual:
                            self.gaps += 1
                    leg.update(exit=t,sell=bid,pnl=pnl)
                    if actual:
                        r['fee'] = r['qty']*(bid-r['buy'])-pnl
                        self.balance += pnl
                        self.trades.append(r)
                        self.position = self.mark = None
                        self.wait = '청산 후 대기'
                    continue
                leg['high'] = max(leg['high'],bid)
                if bid*1000 <= r['buy']*995:
                    leg.update(decision=t,why='손실 한도')
                elif actual and r['target'] and bid >= r['target']:
                    leg.update(decision=t,why='다음 저항선')
                elif leg['high']*1000 >= r['buy']*1011 and bid*1000 <= leg['high']*995:
                    leg.update(decision=t,why='고점 추적')
                elif t >= min(r['entry']+600,self.end-20):
                    leg.update(decision=t,why='시간 한도')

    def manage(self, d, t):
        for r in self.monitored():
            s = d.state.get(r['code'], {})
            for actual, leg in ((True,r),(False,r['shadow'])):
                if leg.get('exit') or leg.get('decision'):
                    continue
                if t >= min(r['entry']+600,self.end-20):
                    leg.update(decision=t,why='시간 한도')
                    continue
                at = leg['last']
                if leg.get('checked') == at or not 0 <= t-at <= 2:
                    continue
                if leg.get('checked') != at-1:
                    leg['weak'] = 0
                leg['checked'] = at
                bid = leg.get('bid',0)
                weak = bid and bid < r['line'] and (actual or s.get('share',100) < 42)
                leg['weak'] = leg['weak']+1 if weak else 0
                if leg['weak'] >= 3:
                    leg.update(decision=t, why='돌파 실패' if actual else '지지 이탈·매수 약화')

    def sample(self, d, t):
        self.sec = t
        if not self.plan or not self.start <= t < self.end:
            return
        if not d.kfund or d.kfund.get('fallback') or any(d.kfund[k]!=self.plan[k] for k in ('since','amount')):
            raise ValueError('fund')
        self.manage(d,t)
        self.mode, self.size, self.mid = market(d,t)
        if self.size >= 5:
            self.scans += 1
        rows = self.prior+self.trades
        self.focus, self.status = [], {}
        ranked = []
        for row in self.plan['rows']:
            c = row['code']
            s = d.state.get(c,{})
            if c not in d.core:
                self.status[c] = '구간 감시 제외'
                continue
            if not 0 <= t-s.get('t',-10) <= 2:
                self.status[c] = '체결 대기'
                continue
            self.seen[c] = s['t']
            self.latest[c] = [s['change'],s.get('value'),s.get('share'),d.tapes[c].last[1]]
            if self.part == 'am' and t >= self.start+300 and c not in self.opening:
                o = d.tapes[c].opening
                if o and o[0] <= self.start+5 and o[3] >= self.start+295:
                    self.opening[c] = o[1]
            self.status[c] = self.eligible(d,c,s,t)
            last = [x for x in rows if x['code']==c]
            if last and (len(last)>=2 or last[-1]['pnl']<=0 or t-last[-1]['exit']<300):
                self.status[c]='재진입 제한'
            if self.status[c] == '적격':
                ranked.append((-s['value'],-s['change'],c,row))
        for i, (_,_,c,row) in enumerate(sorted(ranked)):
            if i >= (2 if self.mode == '상승' else 1):
                self.status[c] = '우선순위 대기'
            else:
                self.focus.append(c)
        self.confirm = {c:v for c,v in self.confirm.items() if c in self.focus}
        if self.position:
            if not self.position.get('qty') and t-self.position['signal'] > 3:
                self.cancel('후속 호가 만료')
            return
        if not self.plan['rows']:
            self.wait = '장전 근거·일봉 확인 필요' if self.plan['missing'] or not self.plan['feeds'] else '적격 후보 없음'
            return
        if (len(rows) >= MAX_TRADES or self.balance*100 <= self.capital*98
            or (len(rows)>=2 and all(x['pnl']<0 for x in rows[-2:]))):
            self.wait = '당일 신규 진입 중지'
            return
        if t >= self.end-90 or (rows and t-rows[-1]['exit']<60):
            self.wait = '구간 마감·청산 후 대기'
            return
        self.wait = '주도주 대기' if not self.focus else '주요 가격 돌파 대기'
        for _,_,c,row in sorted(ranked)[:len(self.focus)]:
            last = [x for x in rows if x['code']==c]
            s = d.state[c]
            h = d.tapes[c].hist
            at,p,_,flow,q = h[-1]
            if not valid_book(flow,q) or not 0 <= t-at <= 2 or len(h)<2 or h[-2][0] < at-3:
                self.status[c]='연속 호가 대기'
                continue
            ask,bid = q[2:4]
            levels = dict(row['levels'])
            if c in self.opening:
                levels[LEVELS[4]] = self.opening[c]
            if last:
                levels['직전 보유 고점'] = last[-1]['high']
            prev = self.confirm.get(c)
            if prev and prev[1] == at:
                self.status[c]='다음 체결 대기'
                continue
            if not prev or prev[1]!=at-1 or bid < prev[2] or p <= prev[2]:
                crossed = [(v,k) for k,v in levels.items() if h[-2][1] <= v < p and bid >= v]
                if not crossed:
                    self.status[c]='돌파 대기'
                    continue
                line,key = max(crossed)
                if last and line < last[-1]['high']:
                    self.status[c]='새 고점 대기'
                    continue
                prev = (at,at,line,key)
            line,key = prev[2:]
            target = min((v for v in levels.values() if v>line), default=None)
            if ask*1000 > line*1006 or not room(ask,target):
                self.status[c]='추격·비용 여유 부족'
                self.confirm.pop(c,None)
                continue
            self.confirm[c]=(prev[0],at,line,key)
            self.status[c]=key+' '+str(at-prev[0]+1)+'/3'
            if at-prev[0]<2:
                continue
            self.position=dict(signal=t,code=c,name=row['name'],group=row['group'],line=line,
                               level=key,target=target,trigger=ask,regime=self.mode,mid=self.mid,
                               value=s['value'],share=s['share'],change=s['change'],cross=prev[0])
            self.counts['신호']+=1
            self.wait='다음 호가 대기'
            self.confirm.clear()
            return

    def eligible(self,d,c,s,t):
        if self.mode in ('급락','표본 부족'):
            return self.mode+' 대기'
        if reason(d,c,t)[0]=='제외':
            return '위험 제외'
        if not 0 < s.get('change',0) < 15 or s.get('vs',-1)<0:
            return '상승·VWAP 대기'
        if self.mode=='하락' and s['change']-self.mid < 2:
            return '상대강도 부족'
        if s.get('value',0) < (1 if self.mode=='상승' else 2)*100_000_000:
            return '거래대금 대기'
        if s.get('share',0)<55 or s.get('ofi',0)<0 or s.get('spread',1)>.15:
            return '매수세 대기'
        if s['ask']*1003>self.balance*1000:
            return '예산 초과'
        return '적격'

    def view(self,now,full):
        rows=self.prior+self.trades
        mark=self.mark if self.mark and 0<=now-self.mark[0]<=2 else None
        return deepcopy(dict(plan=self.plan,part=self.part,error=self.error,sec=self.sec,
            wait=self.wait,seed=self.seed,balance=self.balance,position=self.position,
            mark=mark,opening=self.opening,seen=self.seen,mode=self.mode,mid=self.mid,size=self.size,
            status=self.status,focus=self.focus,gaps=self.gaps,scans=self.scans,latest=self.latest,counts=dict(self.counts),
            n=len(rows),wins=sum(r['pnl']>0 for r in rows),fees=sum(r['fee'] for r in rows),
            trades=self.trades))


def room(ask,target):
    return target is None or target*1000 >= ask*1011
