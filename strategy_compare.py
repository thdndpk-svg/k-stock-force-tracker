"""Forward-only comparison on the same sector polls. No broker or order APIs."""
from datetime import datetime
from itertools import combinations
from math import log
from statistics import fmean, pstdev

from lead_lag import COST, KST, WINDOW
from lag_outcomes import MINUTES, TOLERANCE

SIZE = WINDOW + 3
COOLDOWN = 300


def band(frames, a, b):
    """Estimate log(b/a) AR(1) from prior observations only, then score the new ratio."""
    if len(frames) < SIZE:
        return None
    values = []
    last = None
    for frame in frames[-SIZE:]:
        if a not in frame or b not in frame:
            return None
        pair = frame[a], frame[b]
        if abs(pair[0][0] - pair[1][0]) > 2:
            return None
        if last and any(not (25 <= q[0]-p[0] <= 35 and q[2] > p[2] and abs(q[1]/p[1]-1) < .1)
                        for p, q in zip(last, pair)):
            return None
        values.append(log(pair[1][1]/pair[0][1]))
        last = pair
    prior = values[:-1]
    sd = pstdev(prior)
    if sd < 1e-9:
        return None
    z = (values[-1]-fmean(prior))/sd
    x, y = prior[:-1], prior[1:]
    mx, my = fmean(x), fmean(y)
    denom = sum((p-mx)**2 for p in x)
    if denom < 1e-16:
        return None
    phi = sum((p-mx)*(q-my) for p,q in zip(x,y))/denom
    if not 0 < phi < 1:
        return None
    half = -.5*log(2)/log(phi)
    if half > 10 or abs(z) < 2:
        return None
    return (a,b,z,half) if z < 0 else (b,a,-z,half)


def setup(db):
    db.execute("""CREATE TABLE IF NOT EXISTS abc_trials(
        kind TEXT, day TEXT, sector TEXT, stamp REAL, leader TEXT, follower TEXT,
        name TEXT, z REAL, half REAL, horizon INTEGER, initial_t REAL, initial_volume REAL,
        entry_t REAL, entry REAL, entry_volume REAL, exit_t REAL, exit REAL, net REAL,
        deadline REAL, state TEXT, PRIMARY KEY(kind,stamp,leader,follower,horizon))""")
    db.execute("CREATE INDEX IF NOT EXISTS abc_due ON abc_trials(state,deadline)")
    db.execute("CREATE INDEX IF NOT EXISTS abc_ledger ON abc_trials(kind,horizon,state,entry_t,follower,leader,stamp)")
    db.execute("CREATE TABLE IF NOT EXISTS abc_band(a TEXT,b TEXT,last_seen REAL,PRIMARY KEY(a,b))")


def mark(db, day, stamp, frame, groups, frames, alerts):
    """B is edge triggered. C filters A by the current band, including sustained stretches."""
    active = {(a,b) for a,b,t in db.execute("SELECT * FROM abc_band") if stamp-t <= 35}
    db.execute("DELETE FROM abc_band")
    bands = {}
    events = []
    for sector,members in groups.items():
        for pair in combinations(members,2):
            signal = band(frames,*pair)
            if signal is None:
                continue
            a,b,z,half = signal
            bands[a,b] = z,half
            db.execute("INSERT INTO abc_band VALUES(?,?,?)",(a,b,stamp))
            if (a,b) in active:
                continue
            recent = db.execute("""SELECT 1 FROM abc_trials WHERE kind='B' AND stamp>?
                                  AND leader=? AND follower=? LIMIT 1""",(stamp-COOLDOWN,a,b)).fetchone()
            if not recent:
                events.append(("B",sector,a,b))
    for alert in alerts:
        a,b = alert["leader"],alert["follower"]
        events.append(("A",alert["sector"],a,b))
        if (a,b) in bands:
            events.append(("C",alert["sector"],a,b))
    for kind,sector,a,b in events:
        t,_,volume = frame[b]
        z,half = bands.get((a,b),(None,None))
        db.executemany("""INSERT OR IGNORE INTO abc_trials
            (kind,day,sector,stamp,leader,follower,name,z,half,horizon,initial_t,
             initial_volume,deadline,state) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,'wait')""",
            [(kind,day,sector,stamp,a,b,groups[sector][b],z,half,m,t,volume,t+50)
             for m in MINUTES])


def advance(db, day, now, frame):
    db.execute("""UPDATE abc_trials SET state='missing' WHERE state IN ('wait','open')
                  AND (day<>? OR deadline<?)""",(day,now))
    rows = db.execute("""SELECT rowid,follower,state,initial_t,initial_volume,entry_t,entry,
                         entry_volume,horizon FROM abc_trials WHERE state IN ('wait','open')""").fetchall()
    for key,b,state,start,vol,entered,entry,entry_vol,m in rows:
        q = frame.get(b)
        if not q:
            continue
        t,price,volume = q
        if state == "wait":
            if 25 <= t-start <= 35 and volume > vol:
                db.execute("""UPDATE abc_trials SET entry_t=?,entry=?,entry_volume=?,state='open',
                    deadline=? WHERE rowid=?""",(t,price,volume,t+m*60+2*TOLERANCE,key))
        elif abs(t-entered-m*60) <= TOLERANCE and volume > entry_vol:
            net = (price-entry)/entry-COST
            db.execute("""UPDATE abc_trials SET exit_t=?,exit=?,net=?,state='done' WHERE rowid=?""",
                       (t,price,net,key))


def summary(db, now):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='abc_trials'").fetchone():
        return {}
    stats = {k:{} for k in "ABC"}
    day = datetime.fromtimestamp(now,KST).date().isoformat()
    for k,m,n,done,hits,wins,mean,worst,missing in db.execute("""
        SELECT kind,horizon,count(*),count(net),sum(exit>entry),sum(net>0),avg(net),min(net),
        sum(state='missing' OR (state!='done' AND (deadline<? OR day<>?)))
        FROM abc_trials GROUP BY kind,horizon""",(now,day)):
        stats[k][m] = dict(total=n,done=done,hits=hits or 0,wins=wins or 0,
            mean=mean,worst=worst,pending=n-done-missing,missing=missing)
        stats[k][m].update(single_position(db,k,m))
    return stats


def single_position(db, kind, minutes):
    """Closed equity on a non-overlapping subset. Never compound concurrent returns."""
    equity = peak = 1.0
    drawdown = available = 0.0
    count = 0
    for entered, exited, net in db.execute("""SELECT entry_t,exit_t,net FROM abc_trials
            WHERE kind=? AND horizon=? AND state='done'
            ORDER BY entry_t,follower,leader,stamp""", (kind,minutes)):
        if entered < available:
            continue
        available = exited
        equity *= 1+net
        peak = max(peak,equity)
        drawdown = min(drawdown,equity/peak-1)
        count += 1
    return dict(trades=count,cumulative=equity-1 if count else None,
                drawdown=drawdown if count else None)


def update(db, day, stamp, frame, groups, frames, alerts):
    # A comparison error must never roll back the original alerts and outcomes.
    db.execute("SAVEPOINT abc_update")
    try:
        setup(db)
        advance(db,day,stamp,frame)
        mark(db,day,stamp,frame,groups,frames,alerts)
        result = summary(db,stamp)
    except Exception as exc:
        db.execute("ROLLBACK TO abc_update")
        result = {"error":type(exc).__name__}
    finally:
        db.execute("RELEASE abc_update")
    return result
