"""Isolated, quote-only KRX paper campaign. All times in Korea."""
from contextlib import closing
from datetime import datetime, timedelta
import fcntl
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import time

from config import APP_DIR, get_kis_config
from kis_client import KisClient
from lead_lag import KST
from sector_lag import scan, watchlist
from strategy_compare import setup, summary

DAYS = """2026-12-21 2026-12-22 2026-12-23 2026-12-24 2026-12-28 2026-12-29 2026-12-30
2027-01-04 2027-01-05 2027-01-06 2027-01-07 2027-01-08 2027-01-11 2027-01-12
2027-01-13 2027-01-14 2027-01-15 2027-01-18 2027-01-19 2027-01-20""".split()
ROOT = APP_DIR / "campaign"
DB = ROOT / "abc20.sqlite3"
REPORTS = ROOT / "reports"
DEFAULT = """005930 삼성전자
000660 SK하이닉스
373220 LG에너지솔루션
006400 삼성SDI
207940 삼성바이오로직스
068270 셀트리온
012450 한화에어로스페이스
064350 현대로템
329180 HD현대중공업
042660 한화오션
034020 두산에너빌리티
267260 HD현대일렉트릭
454910 두산로보틱스
277810 레인보우로보틱스
005380 현대차
000270 기아
105560 KB금융
055550 신한지주"""


def windows(day):
    midnight = datetime.fromisoformat(day).replace(tzinfo=KST)
    return tuple((midnight+timedelta(minutes=m)).timestamp()
                 for m in (600 if day=="2027-01-04" else 540,920,935))


def write(path, text):
    tmp = path.with_suffix(path.suffix+".tmp")
    tmp.write_text(text,encoding="utf-8")
    tmp.replace(path)


def universe():
    # Equal priority fallbacks only. Prefer saved, real market turnover.
    rows = [dict(code=line.split()[0],name=line.split()[1],trading_value=1)
            for line in DEFAULT.splitlines()]
    saved = APP_DIR/"universe.json"
    if saved.exists():
        rows.extend(json.loads(saved.read_text()))
    return watchlist(rows)


def collect(client, groups, end):
    frame = {}
    for members in groups.values():
        for code in members:
            if time.time() >= end:
                return frame
            try:
                response = client.inquire_price(code)
                raw = response["output"]
                price,vol = float(raw["stck_prpr"]),float(raw["acml_vol"])
                if price>0 and vol>0:
                    frame[code]=(time.time(),price,vol)
            except Exception as exc:
                print("시세 수집 실패",code,type(exc).__name__,flush=True)
            time.sleep(.52)
    return frame


def run_market(day):
    start,end,_=windows(day)
    groups=universe()
    config=get_kis_config()
    if not config or not groups:
        raise RuntimeError("설정 확인 필요")
    client=KisClient(config)
    while time.time()<end:
        before=time.time()
        if before<start:
            time.sleep(min(20,start-before))
            continue
        frame=collect(client,groups,end)
        stamp=time.time()
        if stamp>=end:
            break
        if frame:
            r=scan(DB,groups,frame,stamp)
            if r.get("outcomes",{}).get("comparison",{}).get("error"):
                raise RuntimeError("비교 계산 오류")
        else:
            print("유효 시세 없음",datetime.now(KST).isoformat(),flush=True)
            time.sleep(45)
            client=KisClient(config)
            continue
        time.sleep(max(0,30-(time.time()-before)))


def daily(path,day):
    start,end,at=windows(day)
    with closing(sqlite3.connect(path)) as db:
        setup(db)
        db.execute("CREATE TABLE IF NOT EXISTS polls(day TEXT,t REAL PRIMARY KEY,data TEXT)")
        frames=db.execute("SELECT t,data FROM polls WHERE day=? ORDER BY t",(day,)).fetchall()
        count, longest, streak, prev = 0, 0, 0, None
        for t,data in frames:
            if len(json.loads(data))>=2:
                count+=1
                streak=streak+1 if prev and 25<=t-prev<=35 else 1
                longest=max(streak,longest)
                prev=t
        expected=int((end-start)//30)
        status="자료 없음" if not count else ("관찰 부족" if longest<63 else
                "부분 수집" if count<expected*.95 else "수집 완료")
        def period(op):
            with closing(sqlite3.connect(":memory:")) as tmp:
                setup(tmp)
                rows=db.execute("SELECT * FROM abc_trials WHERE day "+op+" ?",(day,))
                tmp.executemany("INSERT INTO abc_trials VALUES("+",".join(["?"]*20)+")",rows)
                return summary(tmp,at)
        return dict(day=day,session=DAYS.index(day)+1,status=status,polls=count,expected=expected,
                    longest=longest,today=period("="),cumulative=period("<="))


def html_report(data):
    def pct(v):
        return "—" if v is None else f"{v:+.2%}"
    def table(key):
        rows=[]
        for m in (1,3,5,10):
            for k,label in zip("ABC",("선행·후행","평균회귀","결합")):
                r=data[key][k].get(m,{})
                n=r.get("done",0)
                def rate(col):
                    return f"{r[col]/n:.1%} ({r[col]}/{n})" if n else "—"
                cells=[f"{m}분",k+" "+label,r.get("total",0),n,r.get("missing",0),rate("hits"),
                       rate("wins"),pct(r.get("mean")),r.get("trades",0),pct(r.get("cumulative")),pct(r.get("drawdown"))]
                rows.append("<tr>"+"".join(f"<td>{v}</td>" for v in cells)+"</tr>")
        return "<table><thead><tr>"+"".join("<th>"+v+"</th>" for v in
            "보유 전략 신호 정산 누락 적중률 순수익비율 평균순수익률 계좌거래수 계좌수익률 최대낙폭".split())+"</tr></thead><tbody>"+"".join(rows)+"</tbody></table>"
    return f"""<!doctype html><html lang="ko"><meta charset="utf-8"><title>ABC 모의검증 {data['day']}</title>
    <style>body{{font:15px -apple-system,sans-serif;margin:32px;color:#163348}}table{{width:100%;border-collapse:collapse;white-space:nowrap;font-size:14px}}
    td,th{{text-align:right;padding:9px;border-bottom:1px solid #d8e6ee}}th{{background:#123248;color:white}}
    tr:nth-child(3n+1){{background:#eef7f7}}h2{{color:#007364;margin-top:32px}}p{{line-height:1.6}}</style>
    <h1>ABC 모의검증　{data['session']} / 20　·　{data['day']}</h1>
    <p>{data['status']}　·　2종목 이상 수신 {data['polls']} / {data['expected']}회　·　최장 연속 수신 {data['longest']}회</p>
    <h2>당일 비교</h2>{table("today")}<h2>시작일부터 누적</h2>{table("cumulative")}
    <p>진입가보다 오른 경우를 적중으로 집계합니다. 왕복 비용 0.30%를 가정하며 누락은 분모에서 제외합니다.
    계좌 수익률과 최대 낙폭은 정산 가능한 거래 중 한 번에 한 종목만 보유한 가상 잔고 기준입니다.
    자료 없는 날의 0건은 성과를 의미하지 않습니다. 연속 시세 63회와 종목별 거래량 증가가 필요합니다.</p></html>"""


def finalize(now):
    REPORTS.mkdir(parents=True,exist_ok=True)
    latest=None
    for day in DAYS:
        path=REPORTS/f"ABC20-{day}.html"
        if windows(day)[2]>now or path.exists():
            continue
        data=daily(DB,day)
        write(path.with_suffix(".json"),json.dumps(data,ensure_ascii=False,indent=2))
        write(path,html_report(data))
        latest=path
    return latest


def main():
    os.umask(0o077)
    ROOT.mkdir(exist_ok=True)
    with (ROOT/"lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        now=time.time()
        day=datetime.fromtimestamp(now,KST).date().isoformat()
        latest=finalize(now)
        if latest:
            subprocess.run(["/usr/bin/open",str(latest)],check=False)
        if day in DAYS:
            start,end,at=windows(day)
            if start-300<=now<at:
                with subprocess.Popen(["/usr/bin/caffeinate","-i","-t",str(int(at-now)+90)]) as awake:
                    try:
                        if now<end:
                            run_market(day)
                        time.sleep(max(0,at-time.time()))
                        latest=finalize(time.time())
                        if latest:
                            subprocess.run(["/usr/bin/open",str(latest)],check=False)
                    finally:
                        awake.terminate()
        if (REPORTS/f"ABC20-{DAYS[-1]}.html").exists():
            # Only remove files created in the isolated campaign installation.
            if APP_DIR == Path.home()/"Library/Application Support/SB-ABC20":
                for name in (".env",".kis_token_cache.json"):
                    (APP_DIR/name).unlink(missing_ok=True)
                (Path.home()/"Library/LaunchAgents/kr.sb.abc20.20261221.plist").unlink(missing_ok=True)
                subprocess.run(["/bin/launchctl","bootout",f"gui/{os.getuid()}/kr.sb.abc20.20261221"],check=False)


if __name__=="__main__":
    try:
        main()
    except Exception as exc:
        print(datetime.now(KST).isoformat(),type(exc).__name__,flush=True)
        raise SystemExit(1)
