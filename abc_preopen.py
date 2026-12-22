"""Forward paper experiment. Never request quotes, change subscriptions or submit orders."""
import math
from datetime import datetime
import abc_events as events


def freeze(plan, core, start, now, days, capital=100000):
    """Rank already subscribed affordable stocks once. Scores are not probabilities."""
    if now >= start:
        return {'reason': '개장 전 확정 실패'}
    stamp = plan.get('stamp', 0)
    previous = events.prior(datetime.fromtimestamp(start, events.KST), days)
    if not events.at(previous, '153000') <= stamp <= now:
        return {'reason': '전일 마감 이후 자료 부족'}
    rows = []
    for x in plan.get('picks', []):
        c = x['code']
        ctx = x.get('context') or {}
        if c not in core or x.get('veto') or ctx.get('hold') or not 0 < x['price']*1003 <= capital*1000:
            continue
        if any(max(e['seen'], e['ts']) > now for e in ctx.get('reasons', [])):
            continue
        f, i, us = x.get('foreign'), x.get('institution'), x.get('us')
        ch, value = x.get('change'), x.get('value')
        if value is None or value <= 0 or ch is None or abs(ch) >= 15:
            continue
        if not all(math.isfinite(v) for v in (value, ch, f, i, us) if v is not None):
            continue
        # Missing data is neutral and remains explicitly missing in the audit record.
        flow = sum(w * ((v > 0) - (v < 0)) for v,w in ((f,12),(i,8)) if v is not None)
        liquidity = min(15, max(0, 5 * math.log10(value / 1e8)))
        overseas = min(10, max(-10, 3 * (us or 0)))
        trend = min(6, max(-6, 2 * ch)) - max(0, ch - 6)
        # Event relevance is not a directional forecast, cap its contribution.
        issue = min(3, max(0, ctx.get('points', 0) / 2))
        score = round(45 + flow + liquidity + overseas + trend + issue, 2)
        rows.append(dict(code=c, name=x['name'], score=score, flow=flow, us=us,
                         foreign=f, institution=i, value=value, change=ch, issue=issue))
    rows.sort(key=lambda r: (-r['score'], r['code']))
    if not rows:
        return {'reason':'장전 적격 종목 없음'}
    return dict(version=1, stamp=stamp, frozen=now, rows=rows, top=min(5,len(rows)))


class Trial:
    def __init__(self, snapshot, start, end, account, capital=100000):
        self.snap = snapshot
        self.start = start
        self.pool = {r['code'] for r in snapshot['rows']}
        self.top = {r['code'] for r in snapshot['rows'][:snapshot['top']]}
        self.books = {k:account('E',capital,end,False) for k in ('all','top')}
        self.coverage = {}
        self.quotes = {}
        self.invalid = ''

    def reset(self):
        for a in self.books.values():
            a.mark = None
            a.weak = 0
            if a.position and not a.position.get('qty'):
                a.cancel('재연결')

    def risk(self, factor):
        for a in self.books.values():
            p = a.position
            if p and not p.get('qty') and factor(p['code'])['hold']:
                a.cancel('위험 공시')

    def trade(self, c, t, p, flow, q):
        if c not in self.pool or t < self.start or self.invalid:
            return
        if q and flow and q[2] > q[3] > 0:
            self.coverage.setdefault(c, t)
            # Independent opening hour forecast target, not a simulated fill.
            if t <= self.start + 5 and c not in self.quotes:
                self.quotes[c] = [t, q[2]]
            if self.start+3600 <= t <= self.start+3605 and len(self.quotes.get(c,())) == 2:
                self.quotes[c].extend([t, q[3]])
        for a in self.books.values():
            a.trade(c,t,p,flow,q)

    def step(self,t,ranked,states):
        if self.invalid:
            return
        for key,a in self.books.items():
            allowed = self.pool if key == 'all' else self.top
            rows = [x for x in ranked if x[0] in allowed] if t < self.start+3600 else []
            a.step(t,rows,states)
            if t >= self.start+3600 and not a.position:
                a.wait = '첫 1시간 진입 종료'

    def view(self,now,full,describe):
        if self.invalid:
            return {'reason':self.invalid}
        out = dict(self.snap)
        out['rows'] = []
        for x in self.snap['rows']:
            c = x['code']
            q = self.quotes.get(c,[])
            row = dict(x) if full else {k:x[k] for k in ('code','name','score','flow','us','issue')}
            row.update(seen=c in self.coverage, hour=round(100*(q[3]/q[1]-1)-.30,4) if len(q)==4 else None)
            if full:
                row['quotes'] = list(q)
            out['rows'].append(row)
        for k,a in self.books.items():
            data = describe(a,now,full)
            data.pop('trace',None)
            out['topAccount' if k == 'top' else k] = data
        return out
