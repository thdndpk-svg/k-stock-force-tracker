"""Forward-only paper experiments. No subscriptions, account APIs or shared signals."""
from collections import Counter
from datetime import datetime
from abc_events import KST, at, UNCERTAIN

FIRST = '2026-12-29'
VERSION = 'solo-1'
US = ('MU', 'NVDA', 'AMD', 'AVGO', 'TSLA')


def net(qty, buy, bid):
    return qty * (bid * 1000 - buy * 1003) // 1000


def quote(q):
    return q and 0 < q[3] < q[2]


def back(hist, t, span):
    return next((x for x in reversed(hist) if span <= t-x[0] <= span+2), None)


class Method:
    """One rule version owns all selection, entry and exit decisions."""
    limit = 1
    rest = 0
    wait = '신호 대기'

    def restore(self, row):
        pass

    def state(self):
        return {}


class Forecast(Method):
    wait = '미국 반응 후보 없음'

    def __init__(self):
        self.frozen = 0
        self.targets = []
        self.seen_target = False
        self.partial = True

    def freeze(self, d, day, previous, now, us):
        if not us or not at(day, '060000') <= us['stamp'] <= now < d.start:
            self.wait = '장전 자료 미확인'
            return
        self.partial = bool(us['missing'])
        self.frozen = now
        for c, rows in us['rows'].items():
            for x in rows:
                if (x['src'] in US and x['src'] not in us['missing'] and
                        previous <= x['date'] < day and x['n'] >= 5 and x['ts'] <= now):
                    self.targets.append(dict(code=c, name=d.names.get(c,''), n=x['n'],
                                             label=x['label'], stamp=x['ts']))
        self.targets.sort(key=lambda r: (-r['n'], r['code'], r['label']))
        if self.targets:
            self.wait = '장전 1순위 체결 대기'

    def pick(self, d, t, rows):
        if d.part != 'am' or t >= d.start+60 or not self.targets:
            return
        x = self.targets[0]
        if x['code'] in rows:
            self.seen_target = True
            return x['code'], x['label'], str(self.frozen)

    def sell(self, x, t, tick):
        if t >= x['entry'] + 1800:
            return '30분 예측 종료'

    def state(self):
        return dict(frozen=self.frozen, candidates=len({r['code'] for r in self.targets}),
                    top=self.targets[:1], observed=self.seen_target,
                    partial=self.partial)


class Publication(Method):
    """Direct events only. No market/sector scores. One attempt per event."""
    limit = 6

    def __init__(self):
        self.used = set()
        self.last_archive = None
        self.events = []
        self.active_keys = set()
        self.observed = set()
        self.partial = True

    def restore(self, row):
        self.used.update(row['info']['used'])

    def state(self):
        return dict(used=sorted(self.used), candidates=len(self.active_keys),
                    observed=len(self.observed), partial=self.partial)

    def pick(self, d, t, rows):
        archive = d.archive
        if archive is not self.last_archive:
            self.events = []
            feeds = archive.get('feeds', {})
            self.partial = not feeds.get(self.source, {}).get('ok')
            for e in archive.get('items', []):
                if (e.get('src') != self.source or e.get('dateOnly') or e.get('risk')
                        or e.get('warning') or e.get('caution') or not e.get('key')):
                    continue
                ts, seen = e.get('ts', 0), e.get('seen', 0)
                if not (0 < ts <= seen and 0 <= seen-ts <= 3600):
                    continue
                target = self.target(e)
                if target:
                    self.events.append((seen, e['key'], ts, *target))
            self.events.sort(reverse=True)
            self.last_archive = archive
        self.wait = '자료 확인 필요' if self.partial else '직접 재료 대기'
        for seen, key, ts, target, label in self.events:
            if key in self.used or not 0 <= t-seen <= self.ttl:
                continue
            self.active_keys.add(key)
            self.wait = '해당 종목 호가 대기'
            for c in sorted(rows):
                if (d.names[c] if self.source == 'DART' else c) == target and rows[c][0] >= seen:
                    self.observed.add(key)
                    return c, label, key, ts, seen


class Filing(Publication):
    source = 'DART'
    ttl = 600

    def target(self, e):
        if ('계약·수주' in e['tags'] and e.get('id') and e.get('name')
                and not UNCERTAIN.search(e.get('doc',''))):
            return e['name'], '공급·판매계약 공시'

    def sell(self, x, t, tick):
        if t >= x['entry'] + 600:
            return '공시 후 10분'


class News(Publication):
    source = 'KIS'
    ttl = 180

    def target(self, e):
        if (len(e.get('codes', [])) == 1 and '미국' not in e['tags'] and
                e.get('catalyst') in ('전망 상향','실적 개선','계약·수주','자사주')):
            return e['codes'][0], e['catalyst']

    def sell(self, x, t, tick):
        if tick is not None and tick[4][3]*1000 <= x['buy']*993:
            return '뉴스 반응 약화'
        if t >= x['entry'] + 180:
            return '뉴스 후 3분'


class Scalp(Method):
    limit = 20
    rest = 60
    wait = '매수 체결 집중 대기'

    def pick(self, d, t, rows):
        choices = []
        for c, (_, _, _, flow, q) in rows.items():
            if not flow or q[2]*1000 > q[3]*1001:
                continue
            old = back(d.tapes[c].hist, t, 5)
            if not old or not old[3]:
                continue
            sell, buy = (flow[i]-old[3][i] for i in (1,2))
            if min(sell,buy) < 0 or sell+buy < 20 or buy*4 < (sell+buy)*3:
                continue
            choices.append((buy/(sell+buy), buy, c, sell))
        if choices:
            ratio, buy, c, sell = max(choices)
            return c, f'5초 매수 {ratio:.0%} · {buy}/{buy+sell}건', str(t)

    def sell(self, x, t, tick):
        if tick is not None:
            bid = tick[4][3]
            if bid*1000 >= x['buy']*1008:
                return '단타 목표'
            if bid*1000 <= x['buy']*996:
                return '단타 손절'
        if t >= x['entry']+30:
            return '30초 종료'


class Surge(Method):
    limit = 10
    rest = 180
    wait = '1분 고점 돌파 대기'

    def pick(self, d, t, rows):
        choices = []
        for c, (ts, p, v, _, q) in rows.items():
            if not 3 <= q[6] < 30:
                continue
            hist = d.tapes[c].hist
            a, b = back(hist, ts, 10), back(hist, ts, 60)
            if not a or not b or p*1000 < a[1]*1006:
                continue
            recent, prior = v-a[2], a[2]-b[2]
            if prior <= 0 or recent*5 < 2*prior or not a[4] or q[4]-a[4][4] < 50000000:
                continue
            values = [z[1] for z in hist if ts-60 <= z[0] < ts]
            if len(values) >= 30 and p > max(values):
                choices.append((p/a[1], c, recent*5/prior, max(values)))
        if choices:
            ratio, c, vol, high = max(choices)
            return c, f'{high:,}원 돌파 · 10초 +{100*(ratio-1):.2f}% · 거래량 {vol:.1f}배', str(t)

    def sell(self, x, t, tick):
        if tick is not None:
            bid = tick[4][3]
            if bid*1000 <= x['buy']*990:
                return '돌파 실패'
            if bid*1000 <= x['high']*994:
                return '고점 이탈'
        if t >= x['entry']+300:
            return '5분 종료'


# New methods receive a new ID. Existing IDs never change meaning.
RULES = {'P1':Forecast, 'F1':Filing, 'N1':News, 'S1':Scalp, 'R1':Surge}


class Ledger:
    def __init__(self, rule, amount):
        self.rule = rule
        self.seed = self.balance = amount
        self.position = None
        self.trades = []
        self.error = ''
        self.mark = None
        self.next_at = self.signals = self.prior_n = self.samples = self.gaps = 0
        self.stops = Counter()
        self.late = False
        self.wait = '관측 대기' if amount else '오전 잔고 확인 중'
        self.peak = amount
        self.dd = 0

    def restore(self, a, capital, start, end):
        trades = a['trades']
        if (a['seed'] != capital or a['error'] or a['position'] or a['n'] != len(trades)
                or len(trades) > self.rule.limit):
            raise ValueError('incomplete')
        cash = peak = capital
        last = start
        for r in trades:
            qty, buy, sell = r['qty'], r['buy'], r['sell']
            if not (all(type(v) is int and v > 0 for v in (qty,buy,sell))
                    and qty*buy*1003 <= cash*1000
                    and last <= r['signal'] < r['entry'] <= r['decision'] < r['exit'] < end
                    and r['pnl'] == net(qty,buy,sell)):
                raise ValueError('invalid fill')
            cash += r['pnl']
            peak = max(peak,cash)
            self.dd = min(self.dd,cash/peak-1)
            last = r['exit']
        if cash != a['balance']:
            raise ValueError('balance')
        self.rule.restore(a)
        self.next_at = last+self.rule.rest if trades else start
        self.prior_n = len(trades)
        self.peak = peak
        self.balance = self.seed = cash
        self.wait = '오전 이월'

    def cancel(self, reason):
        self.stops[reason] += 1
        self.position = self.mark = None
        self.wait = reason

    def tick(self, t, q, flow, blocked):
        x = self.position
        ask, bid = q[2:4]
        if 'qty' not in x:
            if blocked or t-x['signal'] > 3:
                return self.cancel('위험·기한 초과')
            qty = min(self.balance*1000//(ask*1003), flow[3])
            if qty <= 0:
                return self.cancel('예산·잔량 부족')
            x.update(entry=t, buy=ask, qty=qty, high=bid)
        x['high'] = max(x['high'],bid)
        pnl = net(x['qty'],x['buy'],bid)
        self.mark = [t,bid,pnl]
        if 'decision' not in x or t <= x['decision'] or flow[4] < x['qty']:
            return
        self.balance += pnl
        self.peak = max(self.peak,self.balance)
        self.dd = min(self.dd,self.balance/self.peak-1)
        x.update(exit=t, sell=bid, pnl=pnl, balance=self.balance,
                 fee=x['qty']*(bid-x['buy'])-pnl)
        self.trades.append(x)
        self.next_at = t+self.rule.rest
        self.position = self.mark = None
        self.wait = '청산 완료'

    def step(self, d, t, rows, blocked):
        if self.seed is None:
            return
        if not self.samples and not self.trades and t > d.start+120 and self.wait in ('관측 대기','오전 이월'):
            self.late = True
        self.samples += bool(rows)
        x = self.position
        if x:
            c = x['code']
            if 'qty' not in x:
                if t-x['signal'] > 3 or c in blocked:
                    self.cancel('위험·기한 초과')
                return
            self.wait = '매도 호가 대기' if 'decision' in x else '보유'
            if c not in rows:
                self.wait = '보유 시세 지연'
                if self.mark is None or t-self.mark[0] > 3:
                    self.gaps += 1
            if 'decision' not in x:
                why = '구간 종료' if t >= d.end-20 else '위험 공시' if c in blocked else None
                # A deadline can trigger without a quote. Only tick() can fill it.
                if not why:
                    why = self.rule.sell(x,t,rows.get(c))
                if why:
                    x.update(decision=t, why=why)
                    self.wait = '후속 매도 호가 대기'
            return
        if self.prior_n+len(self.trades) >= self.rule.limit or t >= d.end-30:
            self.wait = '당일 한도·구간 종료'
            return
        if t < self.next_at:
            self.wait = '재진입 대기'
            return
        if isinstance(self.rule,Forecast) and (d.part != 'am' or t >= d.start+60):
            self.wait = '장초 진입 종료'
            return
        selected = self.rule.pick(d,t,{c:r for c,r in rows.items() if c not in blocked})
        self.wait = self.rule.wait
        if not selected:
            return
        c, reason, key, *clock = selected
        if isinstance(self.rule, Publication):
            self.rule.used.add(key)
        self.signals += 1
        self.position = dict(code=c,name=d.names[c],signal=t,reason=reason,key=key)
        if clock:
            self.position.update(published=clock[0],seen=clock[1])
        self.wait = '후속 매수 호가 대기'

    def view(self, t, full):
        return dict(seed=self.seed, balance=self.balance, n=len(self.trades),
                    wins=sum(x['pnl']>0 for x in self.trades), signals=self.signals,
                    fees=sum(x['fee'] for x in self.trades), dd=self.dd, samples=self.samples,
                    position=self.position, wait=self.wait, gaps=self.gaps, error=self.error,
                    mark=self.mark if self.mark and 0 <= t-self.mark[0] <= 3 else None,
                    cancelled=dict(self.stops), info=self.rule.state(), late=self.late,
                    trades=self.trades if full else self.trades[-1:])


class Solo:
    """Only raw ticks, publications and the shared US observations enter these books."""
    def __init__(self, start, end, part, amount):
        self.start, self.end, self.part, self.amount = start,end,part,amount
        self.day = datetime.fromtimestamp(start,KST).date().isoformat()
        self.books = {k:Ledger(cls(),amount if part=='am' else None) for k,cls in RULES.items()}
        self.sec = self.coverage = 0
        self.error = ''
        self.since = None
        self.blocked = set()
        self.active = self.day >= FIRST

    def call(self, method, *args):
        if not self.active or self.error:
            return
        try:
            return getattr(self,method)(*args)
        except Exception:
            self.error = method

    def each(self, method, *args):
        for a in self.books.values():
            if not a.error:
                try:
                    getattr(a,method)(*args)
                except Exception:
                    a.error = method

    def freeze(self, d, previous, now, us):
        a = self.books['P1']
        try:
            a.rule.freeze(d,self.day,previous,now,us)
        except Exception:
            a.error = '장전 자료'

    def restore(self, record, fund):
        if self.part != 'pm' or self.since or not fund or fund.get('fallback'):
            return
        if (not record.get('closed') or record.get('fund') != fund or record.get('end') != self.start
                or fund['amount'] != self.amount):
            return
        old = record.get('desk',{}).get('solo') or {}
        if (old.get('version') != VERSION or old.get('day') != self.day or old.get('part') != 'am'
                or old.get('since') != fund['since'] or old.get('error')
                or not 0 < self.start-old.get('sec',0) <= 10 or old['sec'] != record.get('asof')):
            return
        self.since = fund['since']
        for k,a in self.books.items():
            try:
                a.restore(old['accounts'][k],self.amount,old['start'],self.start)
            except Exception:
                a.error = '오전 이월 보류'

    def reset(self):
        for a in self.books.values():
            a.mark = None
            if a.position:
                if a.position.get('qty'):
                    a.gaps += 1
                else:
                    a.cancel('재연결')

    def tick(self, c, t, q, flow):
        if not self.since or not self.start <= t < self.end or not quote(q) or not flow:
            return
        for a in self.books.values():
            x = a.position
            if x and x['code']==c and t>x['signal'] and not a.error:
                try:
                    a.tick(t,q,flow,c in self.blocked)
                except Exception:
                    a.error = '체결'

    def step(self, d, t):
        if not self.start <= t < self.end or t <= self.sec:
            return
        self.sec = t
        f = d.kfund
        if not f or f.get('fallback') or f.get('amount')!=self.amount or not f.get('since'):
            self.error = '원금 확인 필요'
            return
        if self.part == 'am' and not self.since:
            self.since = f['since']
        if not self.since:
            return
        if self.since != f['since']:
            self.error = '원금 불일치'
            return
        rows = {c:h.last for c,h in d.tapes.items() if h.last and c not in d.paused
                and 0 <= t-h.last[0] <= 2 and quote(h.last[4]) and h.last[3]}
        self.coverage = len(rows)
        docs = d.event_index[0]
        self.blocked = {c for c,n in d.names.items() if any(v.get('risk') for v in docs.get(n,()))}
        self.each('step',d,t,rows,self.blocked)

    def view(self, t, full):
        result = {}
        for k,a in self.books.items():
            try:
                result[k] = a.view(t,full)
            except Exception:
                result[k] = dict(error='저장')
        return dict(version=VERSION,day=self.day,part=self.part,amount=self.amount,since=self.since,
                    start=self.start,sec=self.sec,coverage=self.coverage,error=self.error,accounts=result)
