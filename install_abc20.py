"""Install the separate, local macOS user agent. Does not edit the stock app."""
from pathlib import Path
import json
import os
import plistlib
import shutil
import subprocess
import sys
import time

from abc20 import DAYS, windows, write
from kis_supply import load_market_csv_rows

HOME=Path.home()
DEST=HOME/"Library/Application Support/SB-ABC20"
LABEL="kr.sb.abc20.20261221"
PLIST=HOME/"Library/LaunchAgents"/(LABEL+".plist")
ORIGINAL=HOME/"Documents/Codex/2026-06-20/new-chat/outputs/k-stock-force-tracker"
FILES="abc20 config csv_utils kis_client kis_supply lead_lag lag_outcomes sector_lag strategy_compare theme_engine".split()


def agent():
    return dict(Label=LABEL,ProgramArguments=[sys.executable,"-E","-s",str(DEST/"abc20.py")],
                WorkingDirectory=str(DEST),RunAtLoad=True,StartInterval=60,
                StandardOutPath=str(DEST/"status.log"),StandardErrorPath=str(DEST/"status.log"),
                Umask=0o077)


def settings(folder):
    values={}
    for line in (folder/".env").read_text(encoding="utf-8-sig").splitlines():
        k,_,v=line.partition("=")
        if k.strip() in ("KIS_APP_KEY","KIS_APP_SECRET","KIS_VIRTUAL"):
            values[k.strip()]=v.strip().strip('"').strip("'")
    if not all(values.get(k) for k in ("KIS_APP_KEY","KIS_APP_SECRET")):
        raise ValueError("기존 앱에 KIS 앱 키와 시크릿이 필요합니다.")
    return "".join(f"{k}={v}\n" for k,v in values.items())


def select_folder():
    if (ORIGINAL/".env").is_file():
        return ORIGINAL
    answer=subprocess.check_output(["/usr/bin/osascript","-e",
        'POSIX path of (choose folder with prompt "기존 주식 앱의 .env가 있는 폴더를 선택하세요")'],text=True)
    return Path(answer.strip())


def install():
    if sys.platform!="darwin" or sys.version_info<(3,10):
        raise SystemExit("맥북의 Python 3.10 이상이 필요합니다.")
    if time.time()>windows(DAYS[-1])[2]:
        raise SystemExit("검증 기간이 끝났습니다.")
    os.umask(0o077)
    original=select_folder()
    cfg=settings(original)
    DEST.mkdir(parents=True,exist_ok=True,mode=0o700)
    if PLIST.exists():
        raise SystemExit("이미 설치되어 있습니다. 먼저 상태 확인 또는 중지 파일을 실행하세요.")
    for module in FILES:
        shutil.copyfile(Path(__file__).with_name(module+".py"),DEST/(module+".py"))
    write(DEST/".env",cfg)
    (DEST/".env").chmod(0o600)
    source=original/"data/kis_market.csv"
    rows=load_market_csv_rows(source) if source.exists() else []
    write(DEST/"universe.json",json.dumps([{k:r.get(k) for k in ("code","name","close","volume","trading_value")} for r in rows]))
    (DEST/"campaign/reports").mkdir(parents=True,exist_ok=True)
    print("한국투자증권 시세 조회 연결 점검 중",flush=True)
    check="""from config import get_kis_config
from kis_client import KisClient
from abc20 import universe
assert universe()
assert float(KisClient(get_kis_config()).inquire_price('005930')['output']['stck_prpr'])>0"""
    result=subprocess.run([sys.executable,"-E","-s","-c",check],cwd=DEST,
                          stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    if result.returncode:
        (DEST/".env").unlink(missing_ok=True)
        raise SystemExit("KIS 시세 조회 실패. 기존 앱의 연결과 인터넷을 확인한 뒤 다시 실행하세요. 예약 미등록.")
    PLIST.parent.mkdir(parents=True,exist_ok=True)
    with PLIST.open("xb") as f:
        plistlib.dump(agent(),f)
    domain="gui/"+str(os.getuid())
    try:
        subprocess.run(["/bin/launchctl","bootstrap",domain,str(PLIST)],check=True)
    except Exception:
        PLIST.unlink(missing_ok=True)
        raise
    subprocess.run(["/bin/launchctl","print",domain+"/"+LABEL],stdout=subprocess.DEVNULL,check=True)
    print("KIS 조회 및 ABC20 자동 실행 등록 확인. 보고서 위치",DEST/"campaign/reports")
    subprocess.run(["/usr/bin/open",str(DEST/"campaign/reports")])


if __name__=="__main__":
    install()
