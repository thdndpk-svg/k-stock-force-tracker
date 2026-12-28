"""ABC20 forward paper comparison. Read-only KRX and overseas market data."""
from datetime import datetime, timezone, timedelta
from collections import deque, defaultdict, Counter
from statistics import correlation, StatisticsError, fmean, pstdev
from math import log
import asyncio
import abc_overseas as overseas
import us_watch
import abc_budget
import abc_radar
import abc_momentum as momentum
import abc_exit_lab as lab15
import abc_capital
import abc_breakout
import abc_catalyst
import abc_global_flow
from abc_perps import Perps
import json
import os
import time
import sys
import http.client
import base64
KST = timezone(timedelta(hours=9))
DAYS = """2026-12-21 2026-12-22 2026-12-23 2026-12-24 2026-12-28 2026-12-29 2026-12-30
2027-01-04 2027-01-05 2027-01-06 2027-01-07 2027-01-08 2027-01-11 2027-01-12
2027-01-13 2027-01-14 2027-01-15 2027-01-18 2027-01-19 2027-01-20""".split()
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


NAMES = dict(line.split() for line in DEFAULT.splitlines())
SECTORS = "반도체 2차전지 바이오 방산 조선 전력 로봇 자동차 금융".split()
PAIRS = list(zip(SECTORS,list(NAMES)[::2],list(NAMES)[1::2]))
TR = "H0STCNT0"
MINS = (1,3,5,10)
COST = .003


def window(day, part):
    midnight = int(datetime.fromisoformat(day).replace(tzinfo=KST).timestamp())
    start = 600 if day=="2027-01-04" else 540
    a,b = (start,675) if part=="am" else (675,920)
    return midnight+60*a,midnight+60*b


def ticks(raw, day, with_change=False,extra=(),with_flow=False,with_details=False):
    fields = raw.split("|",3)
    if len(fields)!=4 or fields[:2]!=["0",TR] or not fields[2].isdigit():
        return
    n=int(fields[2])
    rows=fields[3].split("^")
    if rows[-1]=="": rows.pop()
    if not n or len(rows)%n or len(rows)//n not in (46,47):
        return
    width=len(rows)//n
    for i in range(0,len(rows),width):
        r=rows[i:i+width]
        if (r[0] not in NAMES and r[0] not in extra) or r[33]!=day.replace("-","") or r[35]=="Y":
            continue
        try:
            when=int(datetime.strptime(day+r[1],"%Y-%m-%d%H%M%S").replace(tzinfo=KST).timestamp())
            price,volume=int(r[2]),int(r[13])
            if price>0 and volume>0:
                yield (r[0],when,price,volume)+((r[3] in ("3","4","5"),) if with_change else ())+((lab15.fields(r),) if with_flow else ())+((momentum.details(r),) if with_details else ())
        except ValueError:
            continue


def corr(x,y):
    try: return correlation(x,y)
    except StatisticsError: return 0.


def classify(history):
    if len(history)<121: return []
    pairs=list(history)
    spreads=[log(b/a) for a,b in pairs]
    prior=spreads[:-1]
    sd=pstdev(prior)
    z=(spreads[-1]-fmean(prior))/sd if sd>1e-9 else 0
    band=None
    if abs(z)>=2:
        xs,ys=prior[:-1],prior[1:]
        u,v=fmean(xs),fmean(ys)
        denom=sum((p-u)**2 for p in xs)
        phi=sum((p-u)*(q-v) for p,q in zip(xs,ys))/denom if denom>1e-15 else 0
        if 0<phi<1 and -log(2)/log(phi)<=600:
            band=0 if z<0 else 1
    signals=[]
    x,y=([q[j]/p[j]-1 for p,q in zip(pairs,pairs[1:])] for j in (0,1))
    for direction,(a,b) in enumerate(((x,y),(y,x))):
        if band==direction:
            signals.append(("B",direction))
        if a[-1]<.001-1e-12 or b[-1]>0: continue
        rho=corr(a[:-4],b[4:])
        if rho>=.35 and rho-max(corr(b[:-4],a[4:]),corr(a,b))>=.10:
            signals.append(("A",direction))
            if band==direction: signals.append(("C",direction))
    return signals


class Engine:
    def __init__(self, begin, end):
        self.begin,self.end=begin,end
        self.latest={}
        self.extra_sender=None
        self.us=overseas.Context()
        self.budget=abc_budget.Tape(end,NAMES,PAIRS,MINS)
        self.lab=self.budget.lab=lab15.Lab(end,PAIRS)
        self.equities=us_watch.Tape()
        self.perps=Perps()
        self.series={s:deque(maxlen=121) for s,*_ in PAIRS}
        self.last=None
        self.cool={}
        self.active=set()
        self.open=[]
        self.results=defaultdict(list)
        self.count=Counter()
        self.received=self.seconds=self.ready=self.reconnects=0
        
        self.traces={s:deque(maxlen=181) for s,*_ in PAIRS}
        self.recent=[]
        self.last_tick=0
        self.receipts={}
        self.baseline={}
        self.crossed={}
        self.signal_times={}
        self.display_samples=[]
        self.monitor_status="off"

    def reset(self):
        self.latest.clear()
        if self.budget.desk:self.budget.desk.reset()
        self.lab.history.clear()
        self.budget.last_extra.clear()
        if self.budget.radar:self.budget.radar.reset()
        for h in self.budget.hist.values():h.clear()
        self.us.clear()
        self.equities.reset()
        self.baseline.clear()
        self.crossed.clear()
        for h in self.series.values(): h.clear()
        self.active.clear()
        # Keep confirmed entries and their settled horizons across feed resets.
        # trade() still enforces the original 15-second settlement window.
        self.open[:] = [p for p in self.open if "entry" in p]

    def record_paper(self,code,when,price,vol,flow):
        try:self.lab.tick(code,when,price,flow)
        except Exception:self.lab.errors+=1
        self.budget.trade(code,when,price)
        if self.budget.radar:self.budget.radar.tick(code,when,price,vol,flow)

    def trade(self,code,when,price,vol,receipt,flat=False,flow=None,info=None):
        if not self.begin<=when<self.end or not 0<=receipt-when<=3: return
        desk=self.budget.desk
        if desk:
            try:desk.trade(code,when,price,vol,flow,info)
            except Exception:desk.errors+=1
            if code not in NAMES and code not in self.budget.extra:return
        if code in self.budget.extra:
            prev=self.budget.last_extra.get(code)
            if prev and (vol<=prev[2] or when<prev[0]):return
            self.budget.last_extra[code]=(when,price,vol)
            self.record_paper(code,when,price,vol,flow)
            return
        old=self.latest.get(code)
        if old and (vol<=old[2] or when<old[0]): return
        self.record_paper(code,when,price,vol,flow)
        self.us.flat[code]=flat
        self.receipts[code]=int(receipt*1000)
        base=self.baseline.get(code)
        if base and price*1000>=base*1001:
            self.crossed.setdefault(code,(when,self.receipts[code]))
        self.received+=1
        self.last_tick=max(when,self.last_tick)
        self.latest[code]=(when,price,vol)
        for p in self.open:
            if p["code"]!=code or when<=p["signal"]: continue
            if "entry" not in p:
                if when-p["signal"]<=5:
                    p.update(entry=price,t=when)
                continue
            for m in MINS:
                lag=when-p["t"]-60*m
                if m not in p["done"] and 0<=lag<=15:
                    p["done"].add(m)
                    self.results[p["kind"]+str(m)].append((p["t"],code,when,(price-p["entry"])/p["entry"]))

    def sample(self,now):
        if self.last==now: return []
        if self.last is not None and self.last+1!=now:
            for h in self.series.values(): h.clear()
            self.active.clear()
        self.last=now
        self.open=[p for p in self.open if now<=(p["t"]+615 if "entry" in p else p["signal"]+5)]
        seen=set()
        alerts=defaultdict(list)
        live=eligible=False
        for sector,a,b in PAIRS:
            h=self.series[sector]
            if now%5==0:
                prices=[self.latest.get(k) for k in (a,b)]
                point=[v[1] if v and 0<=now-v[0]<=5 else None for v in prices]
                self.traces[sector].append((now,*point))
            if any(k not in self.latest or not 0<=now-self.latest[k][0]<=2 for k in (a,b)):
                h.clear()
                continue
            live=True
            h.append((self.latest[a][1],self.latest[b][1]))
            eligible |= len(h)>=121
            for kind,rev in classify(h):
                lead,follow=(b,a) if rev else (a,b)
                key=kind,lead,follow
                seen.add(key)
                if key in self.active or now-self.cool.get(key,-1000)<300: continue
                self.cool[key]=now
                self.count[kind]+=1
                self.open.append(dict(kind=kind,code=follow,signal=now,done=set()))
                alerts[sector,lead,follow].append(kind)
        self.active=seen
        self.seconds+=int(live)
        self.ready+=int(eligible)
        events=[(now,s,a,b,k) for (s,a,b),k in alerts.items()]
        self.budget.sample(now,self.latest,classify)
        for _,s,a,b,k in events:
            self.budget.signal(now,b,k)
            reason=self.us.match(b,self.series[s],list(NAMES).index(b)%2,now) if "A" in k or "C" in k else ""
            if reason.endswith("선물↑"):
                self.count["X"]+=1
                self.open.append(dict(kind="X",code=b,signal=now,done=set()))
            if reason:
                trending=self.perps.trend(time.time())
                if trending:
                    self.count["P"]+=1
                    self.open.append(dict(kind="P",code=b,signal=now,done=set()))
                    reason=reason.removesuffix(" · 미국 반응")+" · "+"/".join(trending)+" 무기한↑"
            idx=list(NAMES).index(b)%2
            if ("A" in k or "C" in k) and len(self.series[s])>=121 and self.us.flat.get(b) and self.series[s][-1][idx]<=self.series[s][-61][idx]:
                hits=self.equities.confirmed(s,now)
                if hits:
                    reason=("미국 실시간 "+"/".join(hits)+"↑"+(" · "+reason if reason else ""))
                    self.count["U"]+=1
                    self.open.append(dict(kind="U",code=b,signal=now,done=set()))
            self.recent.append((now,s,"+".join(k),NAMES[a],NAMES[b],reason))
        self.recent=self.recent[-12:]
        self.signal_times={k:v for k,v in self.signal_times.items() if now-k[0]<=10}
        for sec,sector,leader,follow,kinds in events:
            if "A" in kinds:
                key=(sec,list(NAMES).index(leader))
                first=self.crossed.get(leader,(self.latest[leader][0],self.receipts[leader]))
                self.signal_times[key]=[*key,*first,int(time.time()*1000)]
        self.baseline={k:v[1] for k,v in self.latest.items()}
        self.crossed.clear()
        return events

    def chart(self):
        # Publish derived changes only. Never forward raw ticks.
        chart={}
        for sector,a,b in PAIRS:
            trace=list(self.traces[sector])
            base=next((r for r in trace if r[1] and r[2]),None)
            points=[]
            if base:
                for r in trace:
                    if r[0]>=base[0]:
                        points.append([r[0]]+[round(100*(r[i]/base[i]-1),4) if r[i] else None for i in (1,2)])
            h=list(self.series[sector])
            stats={}
            if len(h)==121:
                x,y=([q[j]/p[j]-1 for p,q in zip(h,h[1:])] for j in (0,1))
                spread=[log(v/u) for u,v in h]
                sd=pstdev(spread[:-1])
                stats=dict(ab=round(corr(x[:-4],y[4:]),3),ba=round(corr(y[:-4],x[4:]),3),
                           z=round((spread[-1]-fmean(spread[:-1]))/sd,2) if sd>1e-9 else None)
            chart[sector]=dict(points=points, samples=len(h), **stats)
        return chart

    def result(self):
        metrics={}
        sectors={}
        sector_for={code:s for s,a,b in PAIRS for code in (a,b)}
        for k in "ABCXPU":
            for m in MINS:
                values=sorted(self.results[k+str(m)])
                for _,code,_,gross in values:
                    if code in sector_for:
                        tally=sectors.setdefault(sector_for[code],{}).setdefault(k+str(m),[0,0])
                        tally[0]+=int(gross>0)
                        tally[1]+=1
                free=0
                balance=high=low=1.
                dd=0.
                trades=0
                for enter,_,exit_t,gross in values:
                    if enter<free: continue
                    balance*=1+gross-COST
                    high=max(high,balance)
                    low=min(low,balance)
                    dd=min(dd,balance/high-1)
                    trades+=1
                    free=exit_t
                metrics[k+str(m)]=dict(total=self.count[k],done=len(values),
                    hits=sum(x[-1]>0 for x in values),wins=sum(x[-1]>COST for x in values),
                    net=sum(x[-1]-COST for x in values),trades=trades,balance=balance,high=high,low=low,dd=dd)
        return dict(equities=self.equities.snapshot(self.last or 0),perps=self.perps.status(time.time()),overseas=self.us.status(self.last or 0,NAMES),mobile_check=dict(status=self.monitor_status,samples=list(self.display_samples)),chart=self.chart(),metrics=metrics,sectors=sectors,received=self.received,seconds=self.seconds,ready=self.ready,
                    reconnects=self.reconnects,last_tick=self.last_tick,
                    recent=list(self.recent))

BRANCH="abc20-results-20261221"
REPO="thdndpk-svg/k-stock-force-tracker"


def request(host,path,body=None,headers=None,port=443,method=None):
    c=http.client.HTTPSConnection(host,port,timeout=15)
    try:
        h={"User-Agent":"ABC20","Content-Type":"application/json",**(headers or {})}
        c.request(method or ("GET" if body is None else "POST"),path,
                  None if body is None else json.dumps(body).encode(),h)
        r=c.getresponse()
        if r.status==404 and method=="GET": return None
        if not 200<=r.status<300: raise RuntimeError(f"HTTP {r.status}")
        return json.loads(r.read())
    finally: c.close()


def combine(parts):
    out=Engine(0,0).result()
    for p in parts:
        for k in ("seconds","ready","received","reconnects"): out[k]+=p[k]
        out["last_tick"]=max(out["last_tick"],p["last_tick"])
        out["equities"]=p.get("equities",{})
        out["perps"]=p.get("perps","")
        out["overseas"]=p.get("overseas","")
        out["recent"]=(out["recent"]+p["recent"])[-12:]
        for sector,rows in p.get("sectors",{}).items():
            for key,(hits,n) in rows.items():
                pair=out["sectors"].setdefault(sector,{}).setdefault(key,[0,0])
                pair[0]+=hits
                pair[1]+=n
        for label,v in p["metrics"].items():
            a=out["metrics"][label]
            for k in ("total","done","hits","wins","net","trades"): a[k]+=v[k]
            a["dd"]=min(a["dd"],v["dd"],a["balance"]*v["low"]/a["high"]-1)
            a["high"]=max(a["high"],a["balance"]*v["high"])
            a["low"]=min(a["low"],a["balance"]*v["low"])
            a["balance"]*=v["balance"]
    return out


def book_update(book,day,part,result,closed,now):
    # Keep intraday traces for the latest day only, away from the historical metrics.
    for old in book.values():
        old.pop("chart",None)
    d=book.setdefault(day,{"parts":{}})
    result=dict(result)
    d["relay"]=result.pop("relay",None)
    d["chart"]=result.pop("chart",{})
    d["parts"][part]={"data":result,"closed":closed}
    d["today"]=combine([d["parts"][k]["data"] for k in ("am","pm") if k in d["parts"]])
    d["closed"]=all(d["parts"].get(k,{}).get("closed") for k in ("am","pm"))
    d["published"]=now
    d["ordinal"]=DAYS.index(day)+1
    return book


def publish(day,part,result,closed):
    url=f"/repos/{REPO}/contents/abc20.json"
    auth={"Authorization":"Bearer "+os.environ["GH_TOKEN"]}
    old=request("api.github.com",url+"?ref="+BRANCH,headers=auth,method="GET")
    book=json.loads(base64.b64decode(old["content"])) if old else {}
    if book.get(day,{}).get("parts",{}).get(part,{}).get("closed"):
        return
    seed=None
    raw_lab=result.pop('_lab15',None)
    if raw_lab is not None:
        try:
            seed=lab15.seed_for(book,day,part,DAYS,result.get('fund'))
            result['lab15']=dict(part=part,accounts=lab15.accounts(raw_lab['rows'],seed),
                                 ticks=raw_lab['ticks'],valid=raw_lab['valid'],errors=raw_lab['errors'])
        except Exception as err:
            print('Exit comparison unavailable',type(err).__name__,flush=True)
    book_update(book,day,part,result,closed,int(time.time()))
    content=json.dumps(book,ensure_ascii=False,separators=(",",":"),allow_nan=False).encode()
    body=dict(branch=BRANCH,message=f"ABC20 {day} {part} {'close' if closed else 'update'}",
              content=base64.b64encode(content).decode())
    if old: body["sha"]=old["sha"]
    request("api.github.com",url,body,auth,method="PUT")
    return seed


def separate():
    return bool(os.getenv("KIS_FUTURES_APP_KEY") and os.getenv("KIS_FUTURES_APP_SECRET"))


def approval(futures_only=False):
    virtual=os.getenv("KIS_VIRTUAL","true").lower()
    if virtual not in ("true","false","1","0","yes","no"): raise ValueError("server")
    paper=virtual in ("true","1","yes")
    key,secret=os.environ["KIS_APP_KEY"],os.environ["KIS_APP_SECRET"]
    if futures_only:
        paper=False
        key,secret=os.environ["KIS_FUTURES_APP_KEY"],os.environ["KIS_FUTURES_APP_SECRET"]
    if not key or not secret: raise ValueError("configuration")
    host="openapivts.koreainvestment.com" if paper else "openapi.koreainvestment.com"
    token=request(host,"/oauth2/Approval",dict(grant_type="client_credentials",appkey=key,
                  secretkey=secret),port=29443 if paper else 9443)["approval_key"]
    if not token: raise ValueError("approval")
    return token,31000 if paper else 21000


async def retry_candidate(ws,token,code):
    # Retry only an explicitly rejected, temporary subscription on this socket.
    await ws.send(json.dumps({"header":{"approval_key":token,"custtype":"P","tr_type":"1","content-type":"utf-8"},
        "body":{"input":{"tr_id":TR,"tr_key":code}}}))


async def feed(e,day,probe=False,futures_only=False):
    from websockets.asyncio.client import connect
    token,port=await asyncio.to_thread(approval,futures_only)
    async with connect(f"ws://ops.koreainvestment.com:{port}/tryitout",open_timeout=12,
                       close_timeout=2,ping_interval=None,proxy=None) as ws:
        for code in ([] if futures_only else list(NAMES)[:1 if probe else 18]):
            msg={"header":{"approval_key":token,"custtype":"P","tr_type":"1","content-type":"utf-8"},
                 "body":{"input":{"tr_id":TR,"tr_key":code}}}
            await ws.send(json.dumps(msg))
            await asyncio.sleep(.08)
        if not futures_only and not probe:
            await us_watch.subscribe(ws,token,e.equities.keys)
        if not futures_only and not probe:
            for code in e.budget.extra:
                msg["body"]["input"]={"tr_id":TR,"tr_key":code}
                await ws.send(json.dumps(msg))
                await asyncio.sleep(.08)
        pending=set()
        retry_at={}
        retried=set()
        kr_ack=futures_only
        if futures_only or (not separate() and not e.us.disabled):
            for code in overseas.CONTRACTS:
                msg={"header":{"approval_key":token,"custtype":"P","tr_type":"1","content-type":"utf-8"},
                     "body":{"input":{"tr_id":overseas.FTR,"tr_key":code}}}
                await ws.send(json.dumps(msg))
                pending.add(code)
                await asyncio.sleep(.12)
        desk=e.budget.desk if not probe and not futures_only else None
        if desk:e.extra_sender=asyncio.create_task(momentum.subscribe_extra(desk,ws,token))
        while time.time()<e.end:
            if retry_at:
                due=min(retry_at,key=retry_at.get)
                if time.monotonic()>=retry_at[due]:
                    del retry_at[due]
                    retried.add(due)
                    await retry_candidate(ws,token,due)
            try:raw=await asyncio.wait_for(ws.recv(),timeout=5 if probe and kr_ack else 45)
            except asyncio.TimeoutError:
                if probe and kr_ack:return
                raise
            if isinstance(raw,bytes): raw=raw.decode()
            if raw.startswith("{"):
                data=json.loads(raw)
                if data["header"]["tr_id"]=="PINGPONG":
                    await ws.pong(raw.encode())
                elif desk and data["header"]["tr_id"] in (TR,momentum.BOOK) and (
                        data["header"]["tr_id"]==momentum.BOOK or
                        data["header"].get("tr_key","").strip() not in desk.core and TR in desk.pending):
                    desk.ack(data["header"]["tr_id"],data["header"].get("tr_key","").strip(),
                             data.get('body',{}).get('rt_cd')=='0',int(time.time()))
                elif data["header"]["tr_id"]==us_watch.TR:
                    e.equities.ack(data)
                elif data["header"]["tr_id"]==overseas.FTR:
                    code=data["header"].get("tr_key","").strip()
                    if code in pending:
                        pending.remove(code)
                        ok=data.get("body",{}).get("rt_cd")=="0"
                        e.us.states[code]="체결 대기" if ok else "구독 거절"
                        reason=str(data["body"].get("msg1","")).upper()
                        category=next((k for k,terms in {
                            "virtual":["모의","VIRTUAL","PAPER","VTS"],
                            "permission":["권한","신청","시세료","PERMISSION","ENTITLE","AUTHORIZ"],
                            "symbol":["종목","SYMBOL","TR KEY","TR_KEY"],
                            "limit":["초과","LIMIT","MAX"],
                            "session":["시간","CLOSED"],
                            "unsupported":["지원","INVALID TR","NOT FOUND","TR ID","TR_ID"]
                        }.items() if any(term in reason for term in terms)),"other")
                        error=str(data["body"].get("msg_cd",""))
                        print("Futures",code,"acknowledged" if ok else "rejected",
                              "virtual" if port==31000 else "real",category if not ok else "",
                              error if error.isalnum() and len(error)<=12 else "",flush=True)
                elif data["header"]["tr_id"]==TR and data["header"].get("tr_key") in e.budget.extra:
                    if data.get("body",{}).get("rt_cd")!="0":
                        code=data['header']['tr_key']
                        if e.budget.radar:e.budget.radar.rejected.add(code)
                        reason=str(data.get('body',{}).get('msg1','')).lower()
                        if code not in retried and any(x in reason for x in ('일시적','잠시 후','timeout','temporar')):
                            retry_at.setdefault(code,time.monotonic()+5)
                        print("Extra candidate unavailable",flush=True)
                    else:
                        code=data['header']['tr_key']
                        retry_at.pop(code,None)
                        if e.budget.radar:e.budget.radar.rejected.discard(code)
                elif data.get("body",{}).get("rt_cd")!="0":
                    raise ValueError("subscription")
                elif probe and data["header"]["tr_id"]==TR:
                    print("KIS subscription acknowledged. Live ticks require open market.")
                    kr_ack=True
                if probe and kr_ack and not pending:return
            elif not probe:
                if desk and raw.startswith("0|"+momentum.BOOK+"|"):
                    try:desk.depth(raw,int(time.time()))
                    except Exception:desk.errors+=1
                elif raw.startswith("0|"+us_watch.TR+"|") and not futures_only:
                    e.equities.ingest(raw,time.time())
                elif raw.startswith("0|"+overseas.FTR+"|"):
                    e.us.feed(raw,time.time())
                elif not futures_only:
                    for code,when,price,vol,flat,flow,info in ticks(raw,day,True,desk.names if desk else e.budget.extra,True,True):
                        if code in retry_at:retry_at.pop(code)
                        if e.budget.radar:e.budget.radar.rejected.discard(code)
                        e.trade(code,when,price,vol,time.time(),flat,flow,info)


async def futures_reader(e,day):
    while time.time()<e.end:
        try:
            await feed(e,day,futures_only=True)
        except Exception as err:
            print("Futures connection unavailable",type(err).__name__,flush=True)
            for key,q in e.us.quotes.items():
                q.clear()
                e.us.states[key]="재연결 대기"
            await asyncio.sleep(65)


class SilentFeed(TimeoutError):
    pass


async def guarded_feed(e,day):
    # Foreign quotes and heartbeats can mask a stalled domestic socket.
    started = max(e.begin, int(time.time()))
    task = asyncio.create_task(feed(e,day))
    try:
        while not task.done():
            done,_ = await asyncio.wait({task},timeout=1)
            if done or time.time()>=e.end:
                break
            now=int(time.time())
            if now-max(started,e.last_tick)>=15:
                raise SilentFeed("domestic feed silent")
        if task.done():
            await task
            if time.time()<e.end:
                raise ConnectionError("early close")
    finally:
        task.cancel()
        await asyncio.gather(task,return_exceptions=True)


async def reconnect(e,day):
    while time.time()<e.end:
        try:
            before=e.received
            try:await guarded_feed(e,day)
            finally:
                if e.extra_sender:
                    e.extra_sender.cancel()
                    await asyncio.gather(e.extra_sender,return_exceptions=True)
                    e.extra_sender=None
        except Exception as err:
            print("Feed unavailable",type(err).__name__,flush=True)
            if not e.received and not separate():e.us.disabled=True
            e.reset()
            e.reconnects+=1
            # Only retry a previously productive connection quickly. Respect
            # authorization limits on failed starts and repeated failures.
            fast=e.received-before>=100 or (isinstance(err,SilentFeed) and e.reconnects==1)
            delay=3 if fast and not isinstance(err,(ValueError,RuntimeError,KeyError)) else 65
            await asyncio.sleep(delay)


async def monitor_mobile(e,day):
    """Read the public app. Do not upload personal browser telemetry."""
    while time.time()<e.end:
        try:
            from playwright.async_api import async_playwright
            async with async_playwright() as pw:
                browser=await pw.chromium.launch(channel="chrome",headless=True,env={k:v for k,v in os.environ.items() if k in ("HOME","PATH","LANG","TMPDIR")})
                page=await browser.new_page(viewport={"width":390,"height":844})
                await page.goto("https://thdndpk-svg.github.io/k-stock-force-tracker/#abc20",wait_until="domcontentloaded")
                await page.wait_for_selector("#timingq",timeout=15000)
                last_ok=time.time()
                seen={(r['ev'],r['n']) for r in e.display_samples}
                while time.time()<e.end:
                    status=await page.inner_text("#livestatus",timeout=5000)
                    if status.startswith("● 실시간"): last_ok=time.time()
                    e.monitor_status="receiving" if status.startswith("● 실시간") else "waiting"
                    records=await page.evaluate("() => JSON.parse(localStorage.getItem('abc-timing-20261221')||'[]')")
                    for r in records:
                        if not all(isinstance(r.get(k),int) for k in ('ev','n','tr','ing','det','sent','rx','paint')): continue
                        key=r['ev'],r['n']
                        if key not in seen and e.signal_times.get(key)==[r[k] for k in ('ev','n','tr','ing','det')]:
                            e.display_samples.append({k:r[k] for k in ('ev','n','tr','ing','det','sent','rx','paint')})
                            seen.add(key)
                            e.display_samples=e.display_samples[:100]
                    if time.time()-last_ok>120:
                        await page.reload(wait_until="domcontentloaded")
                        last_ok=time.time()
                    await asyncio.sleep(2)
                await browser.close()
        except ImportError:
            e.monitor_status="unavailable"
            return
        except Exception as exc:
            print("Mobile check retry",type(exc).__name__,flush=True)
            e.monitor_status="retrying"
            await asyncio.sleep(15)


async def session(day,part):
    start,end=window(day,part)
    if time.time()>=end: return
    # Use otherwise idle pre-open time. Preserve the original feed start deadline.
    await asyncio.sleep(max(0,start-(540 if part=='am' else 100)-time.time()))
    fund_task=asyncio.create_task(asyncio.to_thread(abc_capital.get,day,DAYS))
    early={}
    try:client=momentum.quote_client()
    except Exception:client=None
    breakout=None
    if part=='am' and time.time()<start-160:
        try:
            fund=await asyncio.wait_for(asyncio.shield(fund_task),20)
            breakout=abc_breakout.Breakout(start,end,part,fund['amount'])
            await asyncio.wait_for(abc_breakout.prepare(breakout,client,day,DAYS,fund,NAMES),
                                   max(.01,start-135-time.time()))
        except Exception:
            breakout=None
            print('L pre-open incomplete; continue original feed',flush=True)
    await asyncio.sleep(max(0,start-100-time.time()))
    # Start the public read in parallel. Never hold up the exchange stream for M.
    previous=abc_catalyst.events.prior(datetime.fromtimestamp(start,KST),DAYS)
    public_task=asyncio.create_task(abc_global_flow.collect(day,previous)) if part=="am" and day>="2026-12-28" else None
    m_task=asyncio.create_task(asyncio.to_thread(abc_catalyst.reaction,day,previous)) if part=='am' else None
    if time.time()<start-35 and not getattr(client,'access_denied',False):
        try:early=await asyncio.wait_for(momentum.news_batch(client,True,True),timeout=17)
        except asyncio.TimeoutError:client=None
        except Exception:pass
    await asyncio.sleep(max(0,start-15-time.time()))
    fund=await fund_task
    capital=fund['amount']
    e=Engine(start,end)
    e.budget.fund=fund
    e.budget.part=part
    plan={}
    try:
        for attempt in range(3):
            try:
                plan=await asyncio.to_thread(abc_radar.read_plan,time.time(),early,capital)
                if plan and plan.get('picks'):break
            except Exception:
                if attempt==2:raise
            if time.time()>=start-7 or attempt==2:raise ValueError("no screen")
            await asyncio.sleep(1)
        selected={x['code']:(x['name'],x['sector']) for x in plan['picks'] if x['code'] not in NAMES}
        if len(selected)>abc_radar.LIMIT or not plan['picks']:raise ValueError("empty pool")
        e.budget.radar=abc_radar.Radar(plan,capital)
        e.budget.expand(selected)
        if part=='pm':e.budget.radar.cash=e.budget.radar.base=None
        print("Budget watch",len(plan['picks']),"additional",len(selected),flush=True)
    except Exception as exc:
        print("Screen unavailable; legacy watch",type(exc).__name__,flush=True)
        e.budget.expand(await asyncio.to_thread(abc_budget.discover,NAMES,SECTORS))

    desk=e.budget.desk=momentum.Desk(start,end,part,{c:x[0] for c,x in e.budget.symbols.items()},e.budget.radar,capital)
    if public_task:
        if public_task.done():
            try:desk.global_data=public_task.result()
            except Exception:pass
        else:public_task.cancel()
    desk.kfund=fund
    desk.breakout=breakout or abc_breakout.Breakout(start,end,part,capital)
    desk.breakout.day=day
    if fund.get('fallback'):desk.breakout.state='원금 확인 보류'
    try:desk.refresh_events(datetime.now(KST),DAYS,early)
    except Exception:desk.errors+=1
    if part=='am':
        observations=None
        if m_task.done() and not m_task.cancelled() and not m_task.exception():
            observations=m_task.result()
        desk.solo.call('freeze',desk,previous,int(time.time()),observations)
    try:
        opening=window(day,'am')[0]
        desk.catalyst=abc_catalyst.Catalyst(day,part,opening,end,capital)
        if part=='am':
            us=m_task.result() if m_task.done() else None
            desk.catalyst.screen=abc_catalyst.freeze(day,previous,opening,int(time.time()),desk.archive,us)
            if desk.catalyst.screen and plan:desk.catalyst.seed(plan.get('_watchNames',{}))
    except Exception:
        if desk.catalyst:desk.catalyst.error=True
    load_desk=asyncio.create_task(momentum.load_session(desk,day,DAYS))
    scan_desk=asyncio.create_task(momentum.scan_market(desk,client))
    async def update_radar():
        while e.budget.radar and time.time()<end:
            if e.budget.radar.cash is None:
                try:
                    record=await asyncio.to_thread(abc_radar.morning,day)
                    if e.budget.radar.carry(record):
                        e.budget.revision+=1
                        continue
                except Exception:pass
                await asyncio.sleep(45)
                continue
            await asyncio.sleep(300)
            try:
                plan=await asyncio.to_thread(abc_radar.read_plan,time.time(),None,capital)
                if plan and plan['picks'] and plan['stamp']>e.budget.radar.plan['stamp']:
                    desk.reserve=[x for x in plan['picks'] if x['code'] not in desk.core]
                    e.budget.radar.update(plan)
                    if desk.large:desk.large.update(plan)
                    desk.refresh_events(datetime.now(KST),DAYS,{},plan.get('archive'))
                    e.budget.revision+=1
            except Exception as exc:print("Watch update skipped",type(exc).__name__)
    radar_task=asyncio.create_task(update_radar())
    public=asyncio.create_task(e.perps.run(end))
    context=asyncio.create_task(overseas.refresh(e.us,day,end))
    market=asyncio.create_task(futures_reader(e,day)) if separate() else None
    reader=asyncio.create_task(reconnect(e,day))
    relay=sender=writer=notifier=None
    try:
        import abc_stream
        url=abc_stream.endpoint()
        if url:
            relay=abc_stream.Relay(url,day,list(NAMES))
            sender=asyncio.create_task(relay.run())
            notifier=asyncio.create_task(relay.notify())
    except Exception as exc:
        print("Relay disabled",type(exc).__name__)

    async def restore_paper():
        while time.time()<end:
            try:
                relay.alerts=await asyncio.to_thread(abc_budget.restore_alerts,day,part,DAYS,request,REPO,BRANCH,fund)
                print("Paper notifications ready",flush=True)
                return
            except Exception as exc:
                print("Paper notifications waiting for history",type(exc).__name__,flush=True)
                await asyncio.sleep(20)
    restore_task=asyncio.create_task(restore_paper()) if relay and not fund.get('fallback') else None

    def snapshot():
        data=e.result()
        data['fund']=fund
        data['_lab15']=e.lab.snapshot()
        if relay: data["relay"]=relay.config
        return data

    last_budget=None
    async def save_budget(closed):
        nonlocal last_budget
        payload=e.budget.result()
        if e.budget.radar:
            payload['rejected']=sorted(e.budget.radar.rejected)
        if closed:
            # Independent audit of realized returns without adding raw quotes.
            payload['exit15']=[[row[1],row[2],[
                [x[0],x[1]*1000-row[4],x[2],x[3]] if x else None for x in row[5]
            ]] for row in e.lab.rows]
        if payload==last_budget and not closed:return
        try:
            await asyncio.to_thread(abc_budget.publish,day,part,dict(payload,asof=e.last),closed,request,REPO,BRANCH)
            last_budget=payload
        except Exception as err:
            print("Budget save unavailable",type(err).__name__,flush=True)
            raise

    async def save(data):
        # Retry only failed outputs. publish consumes _lab15, so pass a fresh copy.
        pending={'book','budget'}
        for delay in (0,3,10):
            if delay:
                if time.time()+delay>=end:break
                await asyncio.sleep(delay)
            if 'book' in pending:
                try:
                    seed=await asyncio.to_thread(publish,day,part,dict(data),False)
                    if seed is not None and seed!=e.lab.seed:
                        e.lab.seed=seed
                        e.lab.dirty=True
                    pending.remove('book')
                except Exception as err:print("Snapshot unavailable",type(err).__name__)
            if 'budget' in pending:
                try:
                    await save_budget(False)
                    pending.remove('budget')
                except Exception as err:print("Budget retry",type(err).__name__)
            if not pending:return
        print("Unconfirmed output",sorted(pending),flush=True)

    watcher=asyncio.create_task(monitor_mobile(e,day)) if day=="2026-12-21" and relay else None
    next_save=start if relay else start+45
    watch_error=None
    while time.time()<end:
        now=int(time.time())
        if now>=start and now!=e.last:
            e.sample(now)
            # Never restart the benchmark for an H-only ledger fault.
            if part=='am':
                trial=desk.trial
                fault='no-preopen' if not trial else trial.invalid
                if trial and not fault:
                    for a in trial.books.values():
                        if not a.position and a.cash!=a.amount+sum(x.get('pnl',0) for x in a.trades):
                            trial.invalid=fault='H-balance'
                            break
                if fault and fault!=watch_error:
                    print("H audit pending",fault,flush=True)
                    next_save=min(next_save,now)
                watch_error=fault
            if relay and sender.done():
                if not sender.cancelled():sender.exception()
                sender=asyncio.create_task(relay.run())
            if relay:
                try: relay.sample(e,now)
                except Exception as exc: print("Frame dropped",type(exc).__name__)
        if now>=next_save and (not writer or writer.done()):
            print("seconds / eligible / ticks",e.seconds,e.ready,e.received,flush=True)
            writer=asyncio.create_task(save(snapshot()))
            next_save=now+45
        await asyncio.sleep(max(.01,now+1.01-time.time()))
    tasks=[reader,context,public,radar_task,load_desk,scan_desk]+([sender] if sender else [])
    if market: tasks.append(market)
    if watcher: tasks.append(watcher)
    if notifier: tasks.append(notifier)
    if restore_task: tasks.append(restore_task)
    for task in tasks: task.cancel()
    await asyncio.gather(*tasks,return_exceptions=True)
    if writer: await writer
    result=snapshot()
    for attempt in range(3):
        try:
            await asyncio.to_thread(publish,day,part,dict(result),True)
            break
        except Exception:
            if attempt==2: raise
            await asyncio.sleep(5)
    for attempt in range(3):
        try:
            await save_budget(True)
            break
        except Exception:
            if attempt==2:raise
            await asyncio.sleep(4)
    print("Coverage",result["seconds"],"eligible",result["ready"],"ticks",result["received"])
    if not e.ready: raise RuntimeError("no eligible samples")


def main():
    command=sys.argv[1]
    now=time.time()
    day=datetime.fromtimestamp(now,KST).date().isoformat()
    if command=="plan":
        with open(os.environ["GITHUB_OUTPUT"],"a") as f:
            print("day="+(day if day in DAYS and now<window(day,"pm")[1] else ""),file=f)
        return
    if command=="probe":
        check=Engine(0,now+70)
        asyncio.run(asyncio.wait_for(feed(check,day,True),70))
        if separate():
            try:asyncio.run(asyncio.wait_for(feed(check,day,True,True),20))
            except Exception as err:print("Futures probe unavailable",type(err).__name__)
        report=check.us.status(now,NAMES)
        print("Subscription probe",report)
        if os.getenv("GITHUB_STEP_SUMMARY"):
            with open(os.environ["GITHUB_STEP_SUMMARY"],"a") as f:
                print("ABC20 · "+report+" (구독 응답만 확인, 체결 별도 검증)",file=f)
    elif command in ("am","pm") and day in DAYS and day==sys.argv[2]:
        asyncio.run(session(day,command))


if __name__=="__main__":
    try: main()
    except Exception as exc:
        print("ABC20 failed:",type(exc).__name__)
        sys.exit(1)
