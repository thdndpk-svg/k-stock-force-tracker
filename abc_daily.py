"""D paired, forward paper experiment. Only the D stream decides prices and times.
No placement, extra subscriptions, or changes to the live strategy. The experiment
re-sizes retained fills; skipping a trade does not invent replacement signals.
"""
import asyncio
import abc_edge
import time
from copy import deepcopy
from math import isfinite
from abc_learning import read_session, session_end

VERSION = 'D-paired-1'
FIRST = '2026-12-23'
WINDOW = 5
# Exploratory guardrails, not fitted optimal levels.
MIN_GROUP = 20
EXTRA = ('burst', 'prev')
RULES = ('event',) + EXTRA


def event(r):
    e = r.get('evidence')
    if not isinstance(e, dict) or not 0 < (r.get('checked') or 0) <= r['signal']:
        return None
    if e.get('hold') or e.get('points') == 0:
        return False
    if e.get('points', 0) > 0 and any(
        x.get('points', 0) > 0 and 0 < x.get('ts', 0) <= r['signal']
        and 0 < x.get('seen', 0) <= r['signal'] for x in e.get('reasons', [])
    ):
        return True
    return None


def match(r, rule):
    flag = event(r)
    if flag is not True or rule == 'event':
        return flag
    v = (r.get('review') or {}).get(rule)
    return v > 1 if type(v) in (int, float) and isfinite(v) and v >= 0 else None


def stats(rows):
    # Cost-adjusted per-trade bp, irrespective of prior account depletion.
    out = {k: [0, 0, 0, 0, 0] for k in RULES}
    for r in rows:
        if not r.get('exit'):
            continue
        bp = round(r['pnl'] * 10000 / (r['qty'] * r['buy']), 4)
        for k in RULES:
            if k != 'event' and event(r) is not True:
                continue
            yes = match(r, k)
            if yes is None:
                out[k][4] += 1
            else:
                i = 0 if yes else 2
                out[k][i] += 1
                out[k][i+1] = round(out[k][i+1] + bp, 4)
    return out


def merge(a, b):
    return {k: [round(x+y, 4) for x, y in zip(a[k], b[k])] for k in RULES}


def recommend(days):
    """Require repeated within-day benefit and positive net per retained trade.
    Event-only is the pre-registered exploratory control, never a proven winner.
    """
    total = stats([])
    for d in days:
        total = merge(total, d['groups'])
    options = []
    for k in EXTRA:
        n, good, m, rest, missing = total[k]
        if min(n, m) < MIN_GROUP or good <= 0 or rest >= 0:
            continue
        wins = 0
        for d in days:
            a, x, b, y, _ = d['groups'][k]
            if a and b and x/a > y/b:
                wins += 1
        if wins >= 2 and wins * 2 > len(days):
            options.append((good/n-rest/m, k))
    return max(options)[1] if options else 'event'


def validate(day, part, record, fund, start):
    f = record['fund']
    d = record['desk']
    a = record['fast']
    end = session_end(day, part)
    begin = session_end(day, 'am') if part == 'pm' else end-(75 if day=='2027-01-04' else 135)*60
    if (record.get('closed') is not True or record['end'] != end or
        not end-10 <= record['asof'] == d['sec'] <= end or d['errors'] or
        f.get('fallback') or fund.get('fallback') or f['amount'] != fund['amount'] or
        f['since'] != fund['since'] or f['since'] > day or a['base'] != start or
        a['open'] is not False or record.get('rejected')):
        raise ValueError('session')
    free = begin
    cash = start
    last = begin-1
    for r in a['trades']:
        if not free <= r['signal'] < end or r['signal'] <= last or r['before'] != cash:
            raise ValueError('sequence')
        last = r['signal']
        if not r.get('qty'):
            if r.get('exit') or not r.get('reason'):
                raise ValueError('pending')
            continue
        b, s, q = r['buy'], r['sell'], r['qty']
        if (not r['signal'] < r['entry'] <= r['decision'] < r['exit'] <= end or
            min(b,s,q) <= 0 or q != cash*1000//(b*1003) or
            r['pnl'] != q*(s*1000-b*1003)//1000):
            raise ValueError('fill')
        cash += r['pnl']
        if cash != r['balance']:
            raise ValueError('balance')
        free = r['exit']
    if cash != a['cash']:
        raise ValueError('continuity')
    return cash


def audit(day, am, pm, fund):
    cash = validate(day, 'am', am, fund, fund['amount'])
    validate(day, 'pm', pm, fund, cash)
    return dict(day=day, groups=merge(stats(am['fast']['trades']), stats(pm['fast']['trades'])))


def previous_days(day, days, fund):
    return [x for x in days if max(FIRST, fund['since']) <= x < day][-WINDOW:]


async def prepare(d, day, days):
    if d.part != 'am':return
    if not d.radar:
        if hasattr(d,'edge'):d.edge.error='universe'
        return
    radar = d.radar
    try:
        f = d.kfund
        if f.get('fallback') or not f['since'] in days or f['since'] > day or f['amount'] != radar.capital:
            raise ValueError('fund')
        prior = previous_days(day, days, f)
        samples = {}
        async def session(x):
            am, pm = await asyncio.gather(*(asyncio.to_thread(read_session, x, p) for p in ('am','pm')))
            if x >= abc_edge.FIRST:
                try:samples[x] = abc_edge.audit(x, am, pm, f)
                except (ValueError, KeyError, IndexError, TypeError, ArithmeticError):pass
            return audit(x, am, pm, f)
        results = await asyncio.wait_for(asyncio.gather(*(session(x) for x in prior),
                                                       return_exceptions=True), 15)
        if hasattr(d, 'edge'):
            skipped_edge = [x for x in prior if x >= abc_edge.FIRST and x not in samples]
            d.edge.call('start',day,f,int(time.time()),samples,skipped_edge)
        history = [x for x in results if isinstance(x, dict)]
        skipped = [x for x, r in zip(prior, results) if not isinstance(r, dict)]
        if prior and prior[-1] in skipped:
            raise ValueError('previous day')
        now = int(time.time())
        if radar.trades or now >= d.end:
            raise ValueError('late')
        radar.daily = dict(version=VERSION, day=day, part='am', history=history, skipped=skipped, frozen=now,
                           rule=recommend(history), seed=f['amount'], amount=f['amount'], since=f['since'])
    except Exception:
        if hasattr(d,'edge') and not d.edge.plan:d.edge.error='history'
        radar.daily = dict(version=VERSION, day=day, error='history')
    radar.rev += 1


def carry(record, capital, fund=None):
    try:
        a = record['fast']['daily']
        f = record['fund']
        if (a['version'] != VERSION or a.get('error') or a['part'] != 'am' or
            a['amount'] != capital or a['since'] != f['since'] or
            a['rule'] != recommend(a['history']) or a['result']['held']):
            raise ValueError('plan')
        validate(a['day'], 'am', record, fund or f, capital)
        c = {k:a[k] for k in ('version','day','history','skipped','frozen','rule','amount','since')}
        c.update(part='pm', seed=a['result']['cash'], morning=a['groups'], priorCash=record['fast']['cash'])
        return c
    except Exception:
        return dict(version=VERSION, error='morning')


def decide(plan, row):
    # Called exactly once, when D first issues its signal. No price after the signal.
    if not plan or plan.get('error'):
        return
    try:
        end = session_end(plan['day'], plan['part'])
        start = session_end(plan['day'], 'am') if plan['part']=='pm' else end-135*60
        if not max(start, plan['frozen']) <= row['signal'] < end or plan['rule'] not in RULES:
            raise ValueError('late')
        row['accepted'] = match(row, plan['rule'])
    except Exception:
        plan['error'] = 'decision'


def snapshot(plan, rows):
    if not plan or plan.get('error'):
        return plan
    try:
        cash = plan['seed']
        count = wins = fees = unknown = skipped = blocked = 0
        held = None
        for r in rows:
            if r['accepted'] is None:
                unknown += 1
            elif not r['accepted']:
                skipped += 1
            elif r.get('qty'):
                q = cash*1000//(r['buy']*1003)
                if not q:
                    blocked += 1
                    continue
                if not r.get('exit'):
                    held = [r['code'], q, r['entry']]
                    break
                pnl = q*(r['sell']*1000-r['buy']*1003)//1000
                fees += q*(r['sell']-r['buy'])-pnl
                cash += pnl
                count += 1
                wins += int(pnl > 0)
        return dict(plan, result=dict(cash=cash, pnl=cash-plan['seed'], count=count, wins=wins,
                    fees=fees, unknown=unknown, skipped=skipped, blocked=blocked, held=held))
    except Exception:
        return dict(version=VERSION, error='snapshot')


def close(day, part, data):
    """Attach an end-of-session report only to a new close, never rewrite history."""
    fast = data.get('fast') or {}
    if not fast.get('daily'):
        return data
    a = deepcopy(fast['daily'])
    try:
        f = data['fund']
        if (a.get('error') or day != a['day'] or part != a['part'] or
            a['since'] != f['since'] or a['amount'] != f['amount'] or
            any(h['day'] >= day for h in a['history'])):
            raise ValueError('plan')
        validate(day, part, dict(data,closed=True), f, f['amount'] if part=='am' else a['priorCash'])
        a['groups'] = stats(fast['trades'])
        if part == 'pm':
            today = dict(day=day, groups=merge(a['morning'], a['groups']))
            last = sorted([x['day'] for x in a['history']] + a['skipped'] + [day])[-WINDOW:]
            a['next'] = recommend([x for x in a['history']+[today] if x['day'] in last])
    except Exception:
        a.setdefault('error','incomplete')
    return dict(data, fast=dict(fast, daily=a))
