"""US closes to first subsequent Korean session. Read-only market data, no orders."""
import json, io, re, zipfile, time, urllib.parse, urllib.request
from datetime import datetime, timedelta, time as clock
from zoneinfo import ZoneInfo
from statistics import fmean, median
from collections import defaultdict, Counter
from math import isfinite
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

KST=ZoneInfo("Asia/Seoul")
NY=ZoneInfo("America/New_York")
DRIVERS={"MU":("마이크론",2),"NVDA":("엔비디아",2),"AMD":("AMD",2),"AVGO":("브로드컴",2),
         "^SOX":("미국 반도체 지수",1.5),"^IXIC":("나스닥 종합",1),"NQ=F":("나스닥100 선물",1),
         "ES=F":("S&P 500 선물",1),"TSLA":("테슬라",2),"CL=F":("WTI 선물",2)}
def read(url):
    req=urllib.request.Request(url,headers={"User-Agent":"Mozilla/5.0","Accept":"*/*"})
    with urllib.request.urlopen(req,timeout=12) as r:return r.read(16_000_000)

def yahoo(symbol,now):
    name=urllib.parse.quote(symbol,safe="")
    raw=read(f"https://query1.finance.yahoo.com/v8/finance/chart/{name}?range=2y&interval=1d")
    data=json.loads(raw)["chart"]["result"][0]
    bars=data["indicators"]["quote"][0]
    out={}
    domestic=symbol.endswith((".KS",".KQ"))
    future=symbol.endswith("=F")
    for i,t in enumerate(data["timestamp"]):
        dt=datetime.fromtimestamp(t,KST if domestic else NY)
        d=dt.date()
        if future and dt.hour>=18:d+=timedelta(days=1)
        if d.weekday()>4:continue
        cutoff=datetime.combine(d,clock(16,30) if domestic else clock(17,15) if future else clock(16,10),dt.tzinfo)
        if cutoff>now:continue
        try:
            o,c=bars["open"][i],bars["close"][i]
            if c and c>0 and (not domestic or o and o>0 and bars["volume"][i]>0):
                out[d]=(o,c)
        except (TypeError,KeyError,IndexError):continue
    return out

def universe(market):
    # KIS master suffix (excluding newline), group ST, ordinary shares only.
    pi=market=="KOSPI"
    tail=227 if pi else 221
    name=market.lower()+"_code.mst"
    found=[]
    try:
        with zipfile.ZipFile(io.BytesIO(read("https://new.real.download.dws.co.kr/common/master/"+name+".zip"))) as z:
            rows=z.read(name).decode("cp949",errors="replace").splitlines()
        for row in rows:
            code=row[:9].strip()
            body=row[-tail:]
            label=row[21:-tail].strip()
            if not re.fullmatch(r'\d{5}0',code) or body[:2]!="ST" or not label or "스팩" in label:continue
            cap=body[-15:-6].strip()
            if cap.isdigit() and int(cap)>0:found.append((int(cap),code,label))
    except Exception as ex:print(market,"master",type(ex).__name__)
    if len(found)<110:
        found=[]
        for page in [1,2,3]:
            url=f"https://m.stock.naver.com/api/stocks/marketValue/{market}?pageSize=60&page={page}"
            items=json.loads(read(url))["stocks"]
            for r in items:
                code,label=r["itemCode"],r["stockName"]
                if re.fullmatch(r'\d{5}0',code) and '스팩' not in label:
                    found.append((-len(found),code,label))
            if len(found)>=100:break
    return [(code,label,market) for _,code,label in sorted(found,reverse=True)[:100]]

def domestic(item,now):
    code,name,market=item
    time.sleep(.35)
    try:
        raw=read(f"https://fchart.stock.naver.com/sise.nhn?symbol={code}&timeframe=day&count=510&requestType=0")
        series={}
        for date,o,c,v in re.findall(rb'data="(\d{8})\|(\d+)\|\d+\|\d+\|(\d+)\|(\d+)"',raw):
            day=datetime.strptime(date.decode(),"%Y%m%d").date()
            if datetime.combine(day,clock(16,30),KST)<=now and min(int(o),int(c),int(v))>0:
                series[day]=(int(o),int(c))
        if len(series)>=2:return item,series
    except Exception:pass
    try:return item,yahoo(code+(".KS" if market=="KOSPI" else ".KQ"),now)
    except Exception:return item,{}

def align(us,dates,now,future=False):
    # Only closed US sessions after the previous local close and before the next local open.
    moves={}
    ordered=sorted(us)
    for a,b in zip(ordered,ordered[1:]):
        if (b-a).days>6:continue
        end=datetime.combine(b,clock(17,15) if future else clock(16,10),NY)
        if end<=now:moves[b]=(end,us[b][1]/us[a][1])
    def between(prev,cut):
        start=datetime.combine(prev,clock(15,30),KST)
        rows=[(d,r) for d,(end,r) in moves.items() if start<end<=cut]
        if not rows:return None
        value=1
        for _,r in rows:value*=r
        return (rows[-1][0].isoformat(),round((value-1)*100,5),len(rows))
    paired={}
    for a,b in zip(dates,dates[1:]):
        event=between(a,datetime.combine(b,clock(9),KST))
        if event:paired[b]=event[1]
    return paired,between(dates[-1],now)

def changes(bars,dates):
    result={}
    for prev,d in zip(dates,dates[1:]):
        if d not in bars or prev not in bars:continue
        o,c=bars[d];before=bars[prev][1]
        v=((o/before-1)*100,(c/o-1)*100,(c/before-1)*100)
        if all(isfinite(x) and abs(x)<30.1 for x in (v[0],v[2])):result[d]=v
    return result

def rank(records,market,events,cut,metric):
    matched=[d for d in records if d in market]
    if len(matched)<100:return None
    train=[d for d in matched if d<cut]
    hit=[d for d in train if d in events]
    rest=[d for d in train if d not in events]
    valid=[d for d in matched if d>=cut and d in events]
    if len(hit)<12 or len(rest)<40:return None
    def excess(d):return records[d][metric]-market[d][metric]
    def avg(rows,func):return round(fmean(func(d) for d in rows),3) if rows else None
    def prob(rows):return round(100*sum(records[d][metric]>0 for d in rows)/len(rows),1) if rows else None
    edge=avg(hit,excess)-avg(rest,excess)
    if edge<=0 or avg(hit,lambda d:records[d][metric])<=0:return None
    return dict(n=len(hit),rate=prob(hit),normal=prob(rest),edge=round(edge,3),
        avg=avg(hit,lambda d:records[d][metric]),med=round(median(records[d][metric] for d in hit),3),
        vn=len(valid),vr=prob(valid),va=avg(valid,lambda d:records[d][metric]),ve=avg(valid,excess),
        score=round(edge*len(hit)/(len(hit)+25),4))

def run():
    now=datetime.now(KST)
    universe_rows=[]
    for market in ("KOSPI","KOSDAQ"):
        try:universe_rows.extend(universe(market))
        except Exception as e:print(market,type(e).__name__)
    if not universe_rows:raise RuntimeError("No universe")
    series={}
    with ThreadPoolExecutor(3) as pool:
        for item,data in pool.map(lambda x:domestic(x,now),universe_rows):
            if len(data)>100:series[item]=data
    if len(series)<max(40,len(universe_rows)*.65):raise RuntimeError(f"Thin KR history {len(series)}")
    counts=Counter(d for bars in series.values() for d in bars)
    dates=sorted(d for d,n in counts.items() if n>=len(series)*.60)[-490:]
    if len(dates)<160 or (now.date()-dates[-1]).days>8:raise RuntimeError("Incomplete calendar")
    cut=dates[int(len(dates)*.75)]
    returns={i:changes(s,dates) for i,s in series.items() if dates[-1] in s}
    bench=defaultdict(dict)
    for m in ["KOSPI","KOSDAQ"]:
        members=[r for i,r in returns.items() if i[2]==m]
        for d in dates:
            obs=[r[d] for r in members if d in r]
            if len(obs)>=max(15,len(members)*.6):bench[m][d]=tuple(map(fmean,zip(*obs)))
    drivers={}
    for symbol,(label,threshold) in DRIVERS.items():
        try:
            us=yahoo(symbol,now)
            if len(us)<120:raise ValueError("thin")
            pairs,pending=align(us,dates,now,symbol.endswith('=F'))
            if len(pairs)<100:raise ValueError("no overlap")
        except Exception as ex:
            print(symbol,type(ex).__name__);continue
        events={d for d,v in pairs.items() if v>=threshold}
        top=[]
        for metric in range(3):
            rows=[]
            for (code,name,m),r in returns.items():
                res=rank({d:v for d,v in r.items() if d in pairs},bench[m],events,cut,metric)
                if not res:continue
                rows.append(dict(code=code,name=name,market=m,**res))
            rows.sort(key=lambda r:(-r["score"],r["code"]))
            top.append(rows[:12])
        drivers[symbol]=dict(label=label,threshold=threshold,pending=pending,latest=max(us).isoformat(),
            n=len(events),last=max(events).isoformat() if events else None,top=top)
        time.sleep(.4)
    if "MU" not in drivers or not any(k.endswith("=F") for k in drivers):raise RuntimeError("Missing MU or futures")
    payload=dict(updated=now.isoformat(timespec="minutes"),start=dates[0].isoformat(),end=dates[-1].isoformat(),
        cut=cut.isoformat(),coverage=len(returns),target=len(universe_rows),drivers=drivers,missing=[v[0] for k,v in DRIVERS.items() if k not in drivers])
    print("coverage",len(returns),"drivers",len(drivers),"MU events",drivers["MU"]["n"])
    Path("us-reaction.json").write_text(json.dumps(payload,ensure_ascii=False,separators=(",",":"),allow_nan=False))
if __name__=="__main__":run()
