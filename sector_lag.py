"""Sector discovery from synchronized KIS observations. No order interface."""
from collections import defaultdict
from contextlib import closing
from datetime import datetime
from itertools import combinations
import json
import math
import sqlite3
from statistics import correlation, StatisticsError

from kis_supply import _scaled_trade_value
from lead_lag import COST, KST, WINDOW
from lag_outcomes import settle, report
from strategy_compare import update as compare_strategies
from theme_engine import classify_stock, is_etf_like, THEME_RULES

SECTORS = tuple(rule.sector for rule in THEME_RULES)
NEEDED = WINDOW + 3


def watchlist(rows, focus="", pinned=(), reserved=()):
    """Limit to 18 quotes including any legacy pair, keeping sector peers adjacent."""
    by_code = {}
    for row in rows:
        code = str(row.get("code", "")).zfill(6)
        name = str(row.get("name") or "").strip()
        if len(code) != 6 or not code.isdigit() or not code.strip("0"):
            continue
        if not name or name == code or is_etf_like(name) or name.endswith(("우", "우B", "우C")):
            continue
        sector = classify_stock(name)[0]
        if sector not in SECTORS or (focus and sector != focus):
            continue
        value = _scaled_trade_value(row.get("trading_value"), row.get("volume"), row.get("close"))
        if value > 0 and math.isfinite(value):
            by_code[code] = (sector, name, value)
    groups = defaultdict(list)
    for code in sorted(by_code, key=lambda k: (-by_code[k][2], k)):
        groups[by_code[code][0]].append(code)
    eligible = [s for s in groups if len(groups[s]) >= 2]
    eligible.sort(key=lambda s: -sum(by_code[k][2] for k in groups[s][:2]))
    chosen = defaultdict(list)
    used = set(reserved)
    if pinned:
        for k in dict.fromkeys(pinned):
            if k in by_code and len(used | {k}) <= 18:
                chosen[by_code[k][0]].append(k)
                used.add(k)
    else:
        for s in eligible:
            pair = groups[s][:2]
            if len(used.union(pair)) <= 18:
                chosen[s].extend(pair)
                used.update(pair)
        for i in range(2, 6 if focus else 3):
            for s in chosen:
                for k in groups[s][i:i+1]:
                    if len(used | {k}) <= 18:
                        chosen[s].append(k)
                        used.add(k)
    return {s: {k: by_code[k][1] for k in keys} for s, keys in chosen.items() if len(keys) >= 2}


def compare(frames, a, b):
    samples = []
    for frame in reversed(frames):
        if a not in frame or b not in frame:
            break
        x, y = frame[a], frame[b]
        if abs(x[0]-y[0]) > 2:
            break
        if samples and not all(valid_step(p, q) for p, q in zip((x, y), samples[-1])):
            break
        samples.append((x, y))
        if len(samples) == NEEDED:
            break
    if len(samples) < NEEDED:
        return len(samples), None
    samples.reverse()
    x, y = ([q[i][1]/p[i][1]-1 for p, q in zip(samples, samples[1:])] for i in (0, 1))
    try:
        fwd = correlation(x[:-2], y[2:])
        rev = correlation(y[:-2], x[2:])
        sync = correlation(x[2:], y[2:])
    except StatisticsError:
        return NEEDED, None
    if rev > fwd:
        a, b, fwd, rev, x, y = b, a, rev, fwd, y, x
    gap = fwd - max(rev, sync)
    if fwd < .35 or gap < .10:
        return NEEDED, None
    return NEEDED, dict(leader=a, follower=b, rho=fwd, reverse=rev, sync=sync,
                        gap=gap, move=x[-1], following=y[-1])


def valid_step(p, q):
    return 25 <= q[0]-p[0] <= 35 and q[2] > p[2] and abs(q[1]/p[1]-1) < .1


def discover(frames, members):
    count, candidates = 0, []
    for a, b in combinations(members, 2):
        n, result = compare(frames, a, b)
        count = max(n, count)
        if result:
            candidates.append(result)
    # Prefer leaders confirmed by several followers, then stronger lag correlation.
    def rank(r):
        return (sum(c["leader"] == r["leader"] for c in candidates), r["rho"], r["gap"])
    return count, sorted(candidates, key=rank, reverse=True)


def advance(db, day, sector, stamp, frame, candidates):
    """Settle only signals actually selected in earlier polls, even if rank changes."""
    trade = db.execute("SELECT rowid, follower, quote, entry FROM signals WHERE day=? AND sector=? AND status IN ('wait','open')",
                       (day, sector)).fetchone()
    if trade:
        key, follower, prev, entry = trade
        now = frame.get(follower)
        if not now or not valid_step(json.loads(prev), now):
            db.execute("UPDATE signals SET status='skip' WHERE rowid=?", (key,))
        elif entry is None:
            db.execute("UPDATE signals SET status='open', entry=?,quote=? WHERE rowid=?",
                       (now[1], json.dumps(now), key))
        else:
            db.execute("UPDATE signals SET status='done', net=?,exit_price=? WHERE rowid=?",
                       (now[1]/entry-1-COST, now[1], key))
    elif candidates:
        best = candidates[0]
        if best["move"] >= .001 and best["following"] < best["move"]:
            db.execute("INSERT INTO signals(day,sector,t,leader,follower,quote,status) VALUES(?,?,?,?,?,?,'wait')",
                       (day, sector, stamp, best["leader"], best["follower"], json.dumps(frame[best["follower"]])))


ALERT_COOLDOWN = 300


def record_alerts(db, day, stamp, frame, results):
    """Record rising edges independently of the best-pair paper trade."""
    db.execute("""CREATE TABLE IF NOT EXISTS lag_alerts(
        day TEXT, t REAL, leader TEXT, follower TEXT, payload TEXT,
        PRIMARY KEY(day,leader,follower,t))""")
    db.execute("""CREATE TABLE IF NOT EXISTS lag_active(
        leader TEXT, follower TEXT, t REAL, PRIMARY KEY(leader,follower))""")
    active = {(a, b) for a, b, t in db.execute("SELECT * FROM lag_active") if stamp-t <= 35}
    db.execute("DELETE FROM lag_active")
    events = []
    for group in results:
        names = group["members"]
        for c in group["candidates"]:
            # 1001/1000 - 1 can round just below 0.001.
            if c["move"] < .001 - 1e-12 or c["following"] > 0:
                continue
            a, b = c["leader"], c["follower"]
            db.execute("INSERT INTO lag_active VALUES(?,?,?)", (a, b, stamp))
            if (a, b) in active:
                continue
            last = db.execute("SELECT max(t) FROM lag_alerts WHERE day=? AND leader=? AND follower=?",
                              (day, a, b)).fetchone()[0]
            if last is not None and stamp - last < ALERT_COOLDOWN:
                continue
            event = dict(sector=group["sector"], leader=a, follower=b, leaderName=names[a],
                         followerName=names[b], move=c["move"], following=c["following"],
                         rho=c["rho"], price=frame[b][1], stamp=stamp,
                         time=datetime.fromtimestamp(stamp, KST).strftime("%H:%M:%S"))
            db.execute("INSERT INTO lag_alerts VALUES(?,?,?,?,?)",
                       (day, stamp, a, b, json.dumps(event, ensure_ascii=False)))
            events.append(event)
    recent = db.execute("SELECT payload FROM lag_alerts WHERE day=? ORDER BY t DESC, rowid DESC LIMIT 20",
                        (day,)).fetchall()
    return events, [json.loads(r[0]) for r in recent]


def scan(path, groups, quotes, stamp):
    now = datetime.fromtimestamp(stamp, KST)
    day = now.date().isoformat()
    if now.weekday() >= 5 or not 540 <= now.hour*60+now.minute < 920:
        return {"message": "평일 09:00~15:20에 기록합니다."}
    frame = {k: q for k, q in quotes.items() if all(math.isfinite(v) and v > 0 for v in q)
             and 0 <= stamp-q[0] <= 15}
    with closing(sqlite3.connect(path, timeout=2)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS polls(day TEXT,t REAL PRIMARY KEY, data TEXT)")
        db.execute("""CREATE TABLE IF NOT EXISTS signals(day TEXT,sector TEXT,t REAL,leader TEXT,
                   follower TEXT,quote TEXT,status TEXT,entry REAL,exit_price REAL,net REAL)""")
        last = db.execute("SELECT max(t) FROM polls").fetchone()[0]
        if last is not None and stamp-last < 25:
            return {"message": "중복 갱신 제외 · 다음 30초 시세 대기"}
        db.execute("UPDATE signals SET status='skip' WHERE day<? AND status IN ('wait','open')", (day,))
        db.execute("INSERT INTO polls VALUES(?,?,?)", (day, stamp, json.dumps(frame)))
        frames = [json.loads(row[0]) for row in db.execute(
            "SELECT data FROM polls WHERE day=? ORDER BY t DESC LIMIT ?", (day, NEEDED))][::-1]
        results = []
        for (old,) in db.execute("SELECT DISTINCT sector FROM signals WHERE day=? AND status IN ('wait','open')", (day,)).fetchall():
            if old not in groups:
                advance(db, day, old, stamp, frame, [])
        for sector, members in groups.items():
            count, candidates = discover(frames, members)
            advance(db, day, sector, stamp, frame, candidates)
            total, done, wins, skips, mean = db.execute(
                """SELECT count(*),count(net),sum(net>0),sum(status='skip'),avg(net)
                   FROM signals WHERE day=? AND sector=?""", (day, sector)).fetchone()
            results.append(dict(sector=sector, members=members, count=count, candidates=candidates,
                                total=total, done=done, wins=wins or 0, skips=skips or 0, mean=mean))
        results.sort(key=lambda r: -r["candidates"][0]["rho"] if r["candidates"] else 0)
        alerts, recent = record_alerts(db, day, stamp, frame, results)
        settle(db, stamp)
        comparison = compare_strategies(db, day, stamp, frame, groups, frames, alerts)
        size = len({k for g in groups.values() for k in g}.union(quotes))
        label = now.strftime("%m/%d %H:%M:%S KST")
        return {"message": f"{label} · 시세 수신 {len(frame)}/{size}종목 · 당일 업종별 모의 결과", "rows": results,
                "alerts": alerts, "recentAlerts": recent, "outcomes": {**report(db, stamp), "comparison": comparison}}
