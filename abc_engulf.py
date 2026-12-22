"""K: completed daily candles and independent intraday paper ledgers."""
import asyncio
from collections import deque
from datetime import date, datetime, timedelta
import re
import time

from abc_events import KST, score
from abc_learning import read_session

FIRST = '2026-12-23'
VERSION = 1
WINDOWS = (1, 3, 5)


def engulf(a, b):
    # [bar start, open, high, low, close]. Shadows do not enter this test.
    return a[1] > a[4] and b[4] > b[1] and b[1] <= a[4] and b[4] >= a[1]


def entry(price, qty):
    return (price * qty * 1003 + 999) // 1000


class Ledger:
    def __init__(self, capital):
        self.capital = self.balance = capital
        self.held = self.mark = None
        self.n = self.wins = self.blocked = self.signals = 0
        self.sales = []
        self.reason = '신호 대기'

    def buy(self, signal, t, ask, size):
        if self.held or t <= signal['signal'] or min(ask, size) <= 0:
            return False
        qty = min(size, self.balance * 1000 // (ask * 1003))
        if not qty:
            self.blocked += 1
            self.reason = '예산 초과'
            return False
        self.held = dict(signal, buy=t, price=ask, qty=qty, cost=entry(ask, qty))
        self.reason = '보유 중'
        return True

    def quote(self, t, bid, size):
        h = self.held
        if not h or t <= h['buy'] or bid <= 0:
            return
        pnl = bid * h['qty'] - h['cost']
        self.mark = [t, bid, pnl]
        if not h.get('decision') or t <= h['decision']:
            return
        if size < h['qty']:
            self.reason = '매수 잔량 부족'
            return
        self.sales.append(dict(h, sell=t, exit=bid, pnl=pnl))
        self.balance += pnl
        self.n += 1
        self.wins += int(pnl > 0)
        self.held = self.mark = None
        self.reason = h['why'] + ' 매도 완료'

    def view(self, now, full):
        h = self.held
        return dict(balance=self.balance, cash=self.balance-(h['cost'] if h else 0),
                    held=h, n=self.n, wins=self.wins, signals=self.signals, blocked=self.blocked,
                    reason=self.reason, sales=self.sales if full else self.sales[-3:],
                    mark=self.mark if self.mark and 0 <= now-self.mark[0] <= 3 else None)


class Minute(Ledger):
    def __init__(self, capital, width, end):
        super().__init__(capital)
        self.width, self.end = width, end
        self.bars = {}
        self.focus = None
        self.pending = self.last = None
        self.checked = self.gaps = 0

    def reset(self):
        self.bars.clear()
        self.focus = None
        self.mark = self.pending = None
        self.gaps += 1
        if not self.held:
            self.reason = '재연결 후 새 봉 대기'

    def tick(self, c, name, t, p, flow, q, blocked):
        w = self.width
        stamp = t // w * w
        bars = self.bars.setdefault(c, deque(maxlen=14))
        if bars and t < bars[-1][5]:return
        h = self.held
        valid = flow and q and q[2] > q[3] > 0 and min(flow[3:5]) > 0
        if h and h['code'] == c and valid:
            self.quote(t, q[3], flow[4])
        if self.pending and self.pending['code'] == c and t > self.pending['signal']:
            if t > self.pending['signal']+5 or blocked():
                self.pending = None
                self.reason = '진입 만료 또는 공시 제한'
            elif valid:
                if q[2]*1000 > q[3]*1002 or p < self.pending['floor'] or q[2] > self.pending['high']:
                    self.reason = '호가 차이 또는 신호 범위 이탈'
                else:
                    self.buy(self.pending,t,q[2],flow[3])
                self.pending = None
        if bars and bars[-1][0] == stamp:
            b = bars[-1]
            b[2], b[3], b[4], b[5] = max(p,b[2]), min(p,b[3]), p, t
            return
        if bars and bars[-1][0]+w != stamp:
            bars.clear()
            self.gaps += 1
        prev = bars[-1] if bars else None
        h = self.held
        if h and h['code'] == c and not h.get('decision') and prev and prev[0] >= h['buy']//w*w:
            why = '저가 이탈' if prev[4] < h['floor'] else '고가 돌파' if prev[4] > h['high'] else ''
            if why:
                h.update(decision=t,why=why)
                self.reason = why+' · 매도 대기'
        if len(bars) >= 2 and all(b[6]-b[0] <= 5 and b[0]+w-b[5] <= 5 for b in list(bars)[-2:]) and t-stamp<=5:
            self.checked += 1
            if not self.focus:self.focus = dict(code=c,name=name)
            if engulf(bars[-2],prev):
                self.signals += 1
                sig = dict(code=c,name=name,signal=t,high=prev[2],floor=prev[3])
                self.last = sig
                if not self.held and not self.pending:
                    if t >= self.end-w-15:
                        self.reason = '구간 종료 임박'
                    elif blocked():
                        self.reason = '공시 또는 구독 제한'
                    else:
                        self.pending = sig
                        self.reason = '다음 호가 대기'
        bars.append([stamp,p,p,p,p,t,t])

    def sample(self, t):
        if self.pending and t > self.pending['signal']+5:
            self.pending = None
            self.reason = '5초 내 유효 호가 없음'
        h = self.held
        if h and not h.get('decision') and (t >= self.end-15 or t >= h['buy']+20*self.width):
            h.update(decision=t,why='구간 종료' if t >= self.end-15 else '20봉 한도')
            self.reason = h['why']+' · 매도 대기'

    def view(self, now, full):
        target = self.held or self.pending or self.last or self.focus
        return dict(super().view(now,full),checked=self.checked,gaps=self.gaps,last=self.last,focus=target,
                    bars=[list(b[:5]) for b in self.bars.get(target['code'],())] if target else [])


def daily_rows(data, end):
    rows = {}
    for r in data['output2']:
        day = r.get('stck_bsop_date')
        if not day or day > end:
            continue
        date.fromisoformat(day)
        o,h,l,c,v = (int(r[k]) for k in ('stck_oprc','stck_hgpr','stck_lwpr','stck_clpr','acml_tr_pbmn'))
        if not 0 < l <= min(o,c) <= max(o,c) <= h or v <= 0:
            continue
        rows[day] = [day,o,h,l,c,v]
    return rows


def daily_signal(rows, prior):
    bars = sorted(rows.values())
    if len(bars) < 200 or bars[-1][0] != prior:
        raise ValueError('incomplete chart')
    b = bars[-1]
    total = sum(a[4] for a in bars[-200:])
    return dict(day=prior,close=b[4],high=b[2],ma=total/200,
                pattern=engulf(bars[-2],b) and b[4]*200 > total,
                turnover=b[5],strong=b[5]*20 > sum(a[5] for a in bars[-21:-1]),
                bars=[a[:5] for a in bars[-12:]])


def flow_on(data, prior):
    for r in data.get('output',[]):
        if r.get('stck_bsop_date') == prior:
            return [int(r['frgn_ntby_qty']), int(r['orgn_ntby_qty'])]
    return None


def quote(data, now):
    row = data['output1']
    clock = datetime.strptime(row['aspr_acpt_hour'],'%H%M%S').time()
    t = int(datetime.combine(datetime.fromtimestamp(now,KST).date(),clock,KST).timestamp())
    ask,bid,aq,bq = (int(row[k]) for k in ('askp1','bidp1','askp_rsqn1','bidp_rsqn1'))
    if not (0 <= now-t <= 3 and ask > bid > 0 and min(aq,bq)>0):
        raise ValueError('stale book')
    return t,ask,bid,aq,bq


class Daily:
    def __init__(self, capital):
        self.accounts = {k:Ledger(capital) for k in ('K1','K2')}
        self.state = '오전 일봉 대기'
        self.rows = []
        self.scanned = self.total = self.missing = self.flow_missing = self.no_quote = 0
        self.asof = None
        self.complete = False
        self.queue = None
        self.disabled = False

    def restore(self, record, fund):
        old = record['desk']['engulf']
        if (record.get('closed') is not True or record.get('fund') != fund or old['version'] != VERSION
                or old['error'] or not old['daily']['complete']):
            raise ValueError('previous ledger unavailable')
        for k,a in self.accounts.items():
            past = old['daily']['accounts'][k]
            h = past['held']
            if type(past['balance']) is not int or past['balance']<0 or not 0 <= past['wins'] <= past['n']:
                raise ValueError('ledger')
            if h and (not re.fullmatch('[0-9]{6}',h['code']) or h['qty']<=0 or
                      entry(h['price'],h['qty']) != h['cost'] or h['cost']>past['balance']):
                raise ValueError('holding')
            a.balance,a.n,a.wins,a.held = past['balance'],past['n'],past['wins'],h
            if h:
                a.reason = '전일 보유 이월'

    def view(self, now, full):
        important={a.held['code'] for a in self.accounts.values() if a.held}
        visible=[r for i,r in enumerate(self.rows) if i<5 or r['code'] in important]
        return dict(state=self.state,scanned=self.scanned,total=self.total,missing=self.missing,
                    flowMissing=self.flow_missing,noQuote=self.no_quote,asof=self.asof,complete=self.complete,
                    rows=self.rows if full else visible,
                    accounts={k:a.view(now,full) for k,a in self.accounts.items()})

    def jobs(self, desk, days, day):
        # Yield one read at a time in the existing ranking client's idle interval.
        prior = days[days.index(day)-1].replace('-','')
        self.asof = prior
        held = {a.held['code']:a.held['name'] for a in self.accounts.values() if a.held}
        names = {**held, **{c:desk.names[c] for c in sorted(desk.core)}}
        for r in desk.movers + desk.reserve:
            if len(names)>=60:break
            if re.fullmatch('[0-9]{6}',r['code']) and not r.get('veto'):
                names.setdefault(r['code'],r['name'])
        self.total = len(names)
        self.state = '전일 확정봉 검사 중'
        for c,name in names.items():
            try:
                rows = {}
                end = prior
                for page in range(4):
                    start = (date.fromisoformat(end)-timedelta(days=200)).strftime('%Y%m%d')
                    data = yield ('daily_chart',c,start,end)
                    page_rows = daily_rows(data,end)
                    if not page_rows:raise ValueError('no bars')
                    rows.update(page_rows)
                    bars = sorted(rows.values())
                    if len(bars)<2 or bars[-1][0]!=prior:raise ValueError('old chart')
                    if c not in held and not engulf(bars[-2],bars[-1]):break
                    if len(rows)>=200:break
                    end = (date.fromisoformat(bars[0][0])-timedelta(days=1)).strftime('%Y%m%d')
                if c not in held and not engulf(bars[-2],bars[-1]):
                    continue
                r = dict(daily_signal(rows,prior),code=c,name=name)
                if r['pattern'] or c in held:
                    self.rows.append(r)
                if r['pattern']:
                    try:r['flow'] = flow_on((yield ('inquire_investor',c)),prior)
                    except (TypeError,KeyError,ValueError):r['flow']=None
                    if not r['flow']:self.flow_missing+=1
            except (ValueError,KeyError,TypeError,IndexError):
                self.missing += 1
                if c in held:
                    for a in self.accounts.values():
                        if a.held and a.held['code']==c:a.reason='보유 일봉 부족 · 미정산'
            finally:
                self.scanned += 1
        self.rows.sort(key=lambda r:(-r['turnover'],r['code']))
        def restricted(r):
            code,name=r['code'],r['name']
            if name in desk.pick_risks:return True
            if code not in desk.core:
                return score(desk.event_index,name,code,'기타')['hold']
            return desk.factor(code)['hold'] or (desk.radar and
                   (code in desk.radar.rejected or desk.radar.pool.get(code,{}).get('veto')))
        self.state = '후속 호가 확인 중'
        targets = {}
        for k,a in self.accounts.items():
            h = a.held
            for r in self.rows:
                if h:
                    if h['code']!=r['code']:continue
                    age = days.index(day)-days.index(h['entered'])
                    why = ('200일선 이탈' if r['close']<r['ma'] else
                           '고가 돌파' if r['close']>h['high'] else '20봉 한도' if age>=20 else '')
                    if why and not h.get('decision'):
                        h.update(decision=int(time.time()),why=why)
                    if h.get('decision'):
                        a.reason=h['why']+' · 매도 대기'
                        targets.setdefault(r['code'],[]).append((k,r))
                    break
                if not r['pattern'] or (k=='K2' and not (r['strong'] and r.get('flow') and sum(r['flow'])>0)):
                    continue
                a.signals+=1
                if r['close']*1003>a.balance*1000:
                    a.reason='예산 초과'
                    a.blocked+=1
                    continue
                if restricted(r):
                    a.reason='공시 제한'
                    continue
                targets.setdefault(r['code'],[]).append((k,r))
                break
        for c,orders in targets.items():
            when = int(time.time())
            try:
                for attempt in range(2):
                    data = yield ('book',c)
                    if not data:raise ValueError('unavailable')
                    try:
                        t,ask,bid,aq,bq = quote(data,int(time.time()))
                        if when < t < desk.end and t-when<=120:break
                    except ValueError:pass
                else:raise ValueError('not subsequent')
            except (KeyError,ValueError,TypeError):
                self.no_quote+=1
                for k,r in orders:self.accounts[k].reason='후속 호가 미확인'
                continue
            for k,r in orders:
                a=self.accounts[k]
                if a.held:
                    a.quote(t,bid,bq)
                elif ask*1000>bid*1002:
                    a.reason='호가 차이 초과'
                elif not restricted(r):
                    a.buy(dict(code=c,name=r['name'],signal=when,entered=day,high=r['high'],day=prior),t,ask,aq)
                else:a.reason='공시 제한'
        self.complete = True
        self.state = '검사 완료' if self.scanned>self.missing else '일봉 미수신'
        if 0 < self.missing < self.scanned:self.state = '일부 일봉 미수신'
        for k,a in self.accounts.items():
            if not a.held and a.reason=='신호 대기':
                a.reason = ('일봉 검증 불가' if self.scanned==self.missing else
                            '수급 검증 보류' if k=='K2' and self.flow_missing else '조건 충족 없음')

    async def idle(self, desk, client, days, until):
        from kis_client import KisAccessError, KisTransientError
        day=datetime.fromtimestamp(desk.start,KST).date().isoformat()
        if self.disabled or self.complete or day<FIRST or day not in days:return
        if client is None or getattr(client,'access_denied',False):
            self.state='시세 연결 보류'
            return
        if self.queue is None:
            fund=desk.kfund
            if not fund or fund.get('fallback') or not fund.get('since'):
                self.state='원금 확인 보류'
                return
            if day>max(FIRST,fund['since']):
                try:
                    prev=days[days.index(day)-1]
                    self.restore(await asyncio.to_thread(read_session,prev,'am'),fund)
                except Exception:
                    self.state='전일 잔고 확인 보류'
                    return
            self.queue=self.jobs(desk,days,day)
            self.job=next(self.queue)
        for _ in range(20):
            if time.time()+33>=until:return
            await asyncio.sleep(1.5)
            method,c,*args=self.job
            try:
                if method=='book':
                    data=await asyncio.to_thread(client._get,
                        '/uapi/domestic-stock/v1/quotations/inquire-asking-price-exp-ccn',
                        'FHKST01010200',{'FID_COND_MRKT_DIV_CODE':'J','FID_INPUT_ISCD':c})
                else:
                    data=await asyncio.to_thread(getattr(client,method),c,*args)
                if data.get('rt_cd')!='0':data={}
            except KisAccessError:
                client.access_denied=True
                self.disabled=True
                self.state='시세 접근 거절'
                return
            except KisTransientError as exc:
                if exc.stage=='token':client.access_denied=True
                self.state='시세 응답 지연'
                if exc.stage=='token':return
                data={}
            except Exception:
                data={}
            try:self.job=self.queue.send(data)
            except StopIteration:return


class Engulf:
    def __init__(self, capital, part, end):
        self.capital,self.part = capital,part
        self.minute={str(w):Minute(capital,60*w,end) for w in WINDOWS}
        self.daily=Daily(capital) if part=='am' else None
        self.error=False

    def tick(self,d,c,t,p,flow,q):
        if self.error or c not in d.core or not d.start<=t<d.end:return
        def blocked():
            return (c in d.paused or d.names[c] in d.pick_risks or d.factor(c)['hold']
                    or (d.radar and (c in d.radar.rejected or d.radar.pool.get(c,{}).get('veto'))))
        for a in self.minute.values():
            a.tick(c,d.names[c],t,p,flow,q,blocked)
        if self.daily:
            for a in self.daily.accounts.values():
                if a.held and a.held['code']==c and not a.held.get('decision') and q and flow and q[3]>0:
                    a.mark=[t,q[3],q[3]*a.held['qty']-a.held['cost']]

    def view(self,now,full):
        return dict(version=VERSION,part=self.part,capital=self.capital,error=self.error,
                    daily=self.daily.view(now,full) if self.daily else None,
                    minute={k:a.view(now,full) for k,a in self.minute.items()})
