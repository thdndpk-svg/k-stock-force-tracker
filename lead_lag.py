"""Read-only market experiment. No broker or portfolio access."""
import math
import sqlite3
from contextlib import closing
from datetime import datetime, timezone, timedelta
from statistics import correlation, StatisticsError, fmean

PAIR = ("005930", "000660")
KST = timezone(timedelta(hours=9))
WINDOW = 60
COST = 0.003  # illustrative round trip, including slippage


def replay(rows, reverse=False):
    """rows: receipt epoch, Samsung price/volume, SK hynix price/volume."""
    history, returns, trades = [], [], []
    previous = None
    rho = None
    pending = entry = None
    skipped = 0
    for stamp, a, av, b, bv in rows:
        if reverse:
            a, av, b, bv = b, bv, a, av
        if previous is not None:
            t, x, xv, y, yv = previous
            if not (25 <= stamp - t <= 35 and av > xv and bv > yv
                    and abs(a/x-1) < .1 and abs(b/y-1) < .1):
                skipped += int(pending is not None or entry is not None)
                returns.clear()
                pending = entry = rho = None
            else:
                returns.append((a/x-1, b/y-1))
                if len(returns) >= WINDOW + 2:
                    try:
                        rho = correlation([p for p, _ in returns[-WINDOW-2:-2]],
                                          [q for _, q in returns[-WINDOW:]])
                    except StatisticsError:
                        rho = None
                    if entry is not None:
                        trades.append((stamp, b/entry-1-COST))
                        entry = None
                    if pending is not None:
                        entry, pending = b, None
                    elif rho is not None and rho >= .35 and returns[-1][0] >= .001:
                        pending = stamp
                        history.append(stamp)
        previous = stamp, a, av, b, bv
    return dict(samples=len(returns)+int(previous is not None), rho=rho,
                signals=len(history), completed=len(trades), skipped=skipped,
                status="가상 보유" if entry else "다음 시세 대기" if pending else "관찰",
                meanPct=100*fmean(v for _, v in trades) if trades else None,
                wins=sum(v > 0 for _, v in trades))


def observe(path, quotes):
    if not all(k in quotes for k in PAIR):
        return "두 종목의 현재가가 필요합니다."
    first, second = (quotes[k] for k in PAIR)
    stamp = max(first[0], second[0])
    now = datetime.fromtimestamp(stamp, KST)
    if now.weekday() >= 5 or not 540 <= now.hour*60+now.minute < 920:
        return "평일 09:00~15:20에 관찰합니다."
    values = (*first[1:], *second[1:])
    if abs(first[0]-second[0]) > 2 or not all(math.isfinite(v) and v > 0 for v in values):
        return "시세 지연 또는 가격·거래량 누락"
    day = now.date().isoformat()
    with closing(sqlite3.connect(path, timeout=1)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS ticks(day TEXT,t REAL PRIMARY KEY,a REAL,av REAL,b REAL,bv REAL)")
        db.execute("INSERT INTO ticks SELECT ?,?,?,?,?,? WHERE NOT EXISTS (SELECT 1 FROM ticks WHERE t>?)",
                   (day, stamp, *values, stamp-25))
        rows = db.execute("SELECT t,a,av,b,bv FROM ticks WHERE day=? ORDER BY t", (day,)).fetchall()
    lines = [now.strftime("%m/%d %H:%M:%S KST")]
    for reverse, name in enumerate(("삼성전자 → SK하이닉스", "SK하이닉스 → 삼성전자")):
        r = replay(rows, reverse)
        corr = f"상관 {r['rho']:+.2f}" if r['rho'] is not None else "상관 산출 대기"
        net = f"평균 순수익률 {r['meanPct']:+.3f}%" if r['completed'] else "결과 대기"
        lines.append(f"{name}  ·  연속 {r['samples']}회  ·  {corr}  ·  {r['status']}  ·  "
                     f"신호 {r['signals']}건 / 종료 {r['completed']}건 / 수익 {r['wins']}건 / "
                     f"중단 {r['skipped']}건  ·  {net}")
    return "\n".join(lines)
