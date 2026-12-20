"""Persistent event study of every alert, independent of paper fills."""
from contextlib import closing
from datetime import datetime
import json
import sqlite3
import time

from lead_lag import KST

MINUTES = (1, 3, 5, 10)
TOLERANCE = 15  # half the polling interval


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS lag_outcomes(
        day TEXT, stamp REAL, leader TEXT, follower TEXT, sector TEXT,
        base REAL, volume REAL, minutes INTEGER, target REAL,
        observed REAL, price REAL, change REAL,
        PRIMARY KEY(stamp,leader,follower,minutes))""")
    db.execute("CREATE INDEX IF NOT EXISTS lag_pending ON lag_outcomes(target) WHERE price IS NULL")
    db.execute("CREATE INDEX IF NOT EXISTS lag_alert_time ON lag_alerts(t DESC)")


def settle(db, now):
    """Resume from stored polls, including alerts created by the previous version."""
    initialize(db)
    alerts = db.execute("""SELECT a.day,a.t,a.payload,p.data FROM lag_alerts a
        LEFT JOIN polls p ON p.t=a.t AND p.day=a.day
        WHERE a.t > COALESCE((SELECT max(stamp) FROM lag_outcomes),-1) ORDER BY a.t""").fetchall()
    oldest = now - 60
    for day, stamp, payload, data in alerts:
        a = json.loads(payload)
        quote = json.loads(data or "{}").get(a["follower"])
        start, volume = (quote[0], quote[2]) if quote else (stamp, None)
        oldest = min(oldest, start)
        db.executemany("""INSERT OR IGNORE INTO lag_outcomes
            (day,stamp,leader,follower,sector,base,volume,minutes,target)
            VALUES (?,?,?,?,?,?,?,?,?)""",
            [(day,stamp,a["leader"],a["follower"],a["sector"],a["price"],volume,m,start+60*m)
             for m in MINUTES])
    # Poll receipt can be up to 15s later than the individual price receipt.
    due = db.execute("""SELECT rowid,day,follower,target,base,volume FROM lag_outcomes
        WHERE price IS NULL AND target BETWEEN ? AND ?""", (oldest, now)).fetchall()
    for row, day, code, target, base, volume in due:
        if volume is None or base <= 0:
            continue
        options = []
        for (data,) in db.execute("""SELECT data FROM polls WHERE day=? AND t BETWEEN ? AND ?
                                     AND t<=? ORDER BY t""", (day,target-TOLERANCE,target+2*TOLERANCE,now)):
            q = json.loads(data).get(code)
            if q and abs(q[0]-target) <= TOLERANCE and q[2] > volume and q[1] > 0:
                options.append(q)
        if options:
            observed, price, _ = min(options, key=lambda q: (abs(q[0]-target), -q[0]))
            db.execute("UPDATE lag_outcomes SET observed=?, price=?, change=? WHERE rowid=?",
                       (observed,price,(price-base)/base,row))


def report(db, now):
    today = datetime.fromtimestamp(now,KST).date().isoformat()
    stats = {}
    for sector, m, total, done, wins, mean, missed in db.execute("""
        SELECT sector,minutes,count(*),count(change),sum(change>0),avg(change),
               sum(price IS NULL AND (target+? < ? OR day < ?))
        FROM lag_outcomes GROUP BY sector,minutes ORDER BY sector,minutes""",
        (2*TOLERANCE,now,today)):
        wins = wins or 0
        stats.setdefault(sector,{})[m] = dict(total=total,done=done,wins=wins,
            hit=wins/done if done else None,mean=mean,missing=missed,pending=total-done-missed)
    history = []
    for day, stamp, a, b, payload in db.execute("""SELECT day,t,leader,follower,payload
        FROM lag_alerts ORDER BY t DESC,leader,follower LIMIT 50"""):
        item = json.loads(payload)
        values = {}
        for m, target, observed, price, change in db.execute("""SELECT minutes,target,observed,price,change
            FROM lag_outcomes WHERE stamp=? AND leader=? AND follower=?""", (stamp,a,b)):
            values[m] = dict(change=change,price=price,
                time=datetime.fromtimestamp(observed,KST).strftime("%H:%M:%S") if observed else None,
                missing=price is None and (target+2*TOLERANCE < now or day < today))
        history.append(dict(day=day,time=item["time"],sector=item["sector"],leader=item["leaderName"],
                            follower=item["followerName"],code=b,price=item["price"],values=values))
    return dict(stats=stats,history=history,updated=datetime.fromtimestamp(now,KST).strftime("%Y-%m-%d %H:%M:%S"))


def saved_report(path, now=None):
    now = time.time() if now is None else now
    if not path.exists():
        return dict(stats={},history=[])
    with closing(sqlite3.connect(path,timeout=2)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='lag_alerts'").fetchone():
            return dict(stats={},history=[])
        settle(db,now)
        from strategy_compare import summary
        return {**report(db,now), "comparison": summary(db,now)}


def pending_followers(path, now):
    """Use spare polling slots after the user changes sector."""
    if not path.exists():
        return []
    day = datetime.fromtimestamp(now,KST).date().isoformat()
    with closing(sqlite3.connect(path,timeout=1)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='lag_outcomes'").fetchone():
            return []
        extra = ""
        args = [day,now-TOLERANCE]
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='abc_trials'").fetchone():
            extra = """ UNION ALL SELECT follower,deadline FROM abc_trials
                         WHERE day=? AND state IN ('wait','open') AND deadline>=?"""
            args.extend([day,now])
        return [r[0] for r in db.execute("""SELECT follower FROM (SELECT follower,target FROM lag_outcomes
            WHERE day=? AND price IS NULL AND target>=?""" + extra + ") GROUP BY follower ORDER BY min(target) LIMIT 18",args)]
