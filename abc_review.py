"""Read-only attribution for D/M paper fills. No inputs to execution decisions.
Volume framework: SMB Training "How to Day Trade Successfully" (Breakout),
TradingView "Relative Volume at Time". One prior session is a comparator,
NOT a full 14-session RVOL. Excursions follow TradeStation MFE / MAE.
"""
from datetime import datetime, timezone, timedelta
from math import isfinite

KST=timezone(timedelta(hours=9))


def at_signal(d, code, when):
    """Freeze what was actually visible at the signal. Never impute a missing bar."""
    r={'v':1,'prev':None,'burst':None,'above5':None}
    try:
        tape=d.tapes.get(code)
        if not tape or not tape.last:return r
        t,p,vol,_,info=tape.last
        if not 0<=when-t<=2:return r
        # The Jan 4 special opening also makes the next session's comparison unequal.
        day=datetime.fromtimestamp(t,KST).date().isoformat()
        # Measure activity before the last 10 seconds, then separately during them.
        w={}
        for item in reversed(tape.hist):
            if t-item[0]>20:break
            w[item[0]]=item
        before=w.get(t-10)
        if before and before[4] and before[4][5]>0 and before[2]>0 and day not in ('2027-01-04','2027-01-05'):
            r['prev']=before[2]/before[4][5]
        if before and t-20 in w and w[t-20][2]<before[2]<=vol:
            r['burst']=(vol-before[2])/(before[2]-w[t-20][2])
        o=tape.opening
        if d.part=='am' and t>=d.start+300 and o and o[0]<=d.start+5 and o[3]>=d.start+295:
            r['above5']=p>o[1]
        return r
    except (AttributeError,TypeError,ValueError,OverflowError,IndexError,ZeroDivisionError):
        return dict(v=1,missing=True)


def observe(r, t, net):
    """Record actual cost-adjusted marks, including the sale, without clamping losses."""
    if not r or not isfinite(net):return
    if 'hi' not in r or net>r['hi']:r.update(hi=net,hiAt=t)
    if 'lo' not in r or net<r['lo']:r.update(lo=net,loAt=t)
    r['samples']=r.get('samples',0)+1


def settle(r, buy, sell, qty, pnl):
    if not r:return
    gross=(sell-buy)*qty
    r.update(gross=gross,fee=gross-pnl)
    if 'hi' in r and not r.get('gap'):
        r.update(giveback=r['hi']-pnl)


def gap(row):
    if row and row.get('review'):row['review']['gap']=True
