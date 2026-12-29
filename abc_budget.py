"""Paper-only execution events. No user balances or orders leave the device."""
from collections import deque
import json,re,copy,base64,os,zlib
from urllib.request import urlopen

def extras(payload,names,sectors):
    from theme_engine import classify_stock,is_etf_like
    selected={}
    for item in payload.get('items',[]):
        code,name=str(item.get('code','')),str(item.get('name',''))
        if not re.fullmatch('[0-9]{6}',code) or code in names or not name or is_etf_like(name):continue
        sector=classify_stock(name)[0]
        if sector not in sectors:continue
        try:price=int(item['close'])
        except (ValueError,KeyError,TypeError):continue
        if price>0 and price<selected.get(sector,(float('inf'),))[0]:
            selected[sector]=(price,code,name[:40])
    return {x[1]:(x[2],s) for s,x in selected.items()}

def discover(names,sectors):
    try:
        with urlopen('https://thdndpk-svg.github.io/k-stock-force-tracker/data.json',timeout=4) as f:
            return extras(json.loads(f.read(14000000)),names,sectors)
    except Exception:
        return {}

class Tape:
    def __init__(self,end,names,pairs,mins):
        self.end,self.mins=end,mins
        self.lab=None
        self.symbols={code:(names[code],s) for s,a,b in pairs for code in (a,b)}
        self.leaders={s:a for s,a,b in pairs}
        self.radar=None
        self.desk=None
        self.scan_rev=-1
        self.extra={}
        self.hist={}
        self.cool={}
        self.rows=[]
        self.open=[]
        self.last=None
        self.last_extra={}
        self.part='am'
        self.revision=0
        self.sent_revision=-1
        self.last_full=None

    def expand(self,selected):
        self.extra=selected
        self.symbols.update(selected)
        self.hist={k:deque(maxlen=121) for k in selected}

    def signal(self,now,code,kinds):
        mask=''.join(k for k in 'ABC' if k in kinds)
        if not mask:return
        row=[now,code,mask,None,None,[None]*len(self.mins)]
        self.revision+=1
        self.rows.append(row)
        self.open.append(row)

    def trade(self,code,t,p):
        # Per-share cost in thousandths of a won includes the 0.30% round trip.
        for row in self.open:
            if code!=row[1] or t<=row[0]:continue
            if row[3] is None:
                if t-row[0]<=5:
                    self.revision+=1
                    row[3],row[4]=t,p*1003
                    if self.lab is not None:
                        try:self.lab.enter(row,self.symbols[code][1])
                        except Exception:self.lab.errors+=1
                continue
            for i,m in enumerate(self.mins):
                if row[5][i] is None and t>=row[3]+60*m:
                    self.revision+=1
                    row[5][i]=[t,p*1000-row[4]]

    def sample(self,now,latest,classify):
        self.open=[r for r in self.open if (now<=r[0]+5 if r[3] is None else None in r[5])]
        for code,(name,sector) in self.extra.items():
            if sector not in self.leaders:continue
            h=self.hist[code]
            if self.last is None or now!=self.last+1:h.clear()
            left=latest.get(self.leaders[sector])
            right=self.last_extra.get(code)
            if not left or not right or any(not 0<=now-r[0]<=2 for r in (left,right)):
                h.clear()
                continue
            h.append((left[1],right[1]))
            kinds=[k for k,rev in classify(h) if not rev and now-self.cool.get((code,k),-1000)>=300]
            if kinds:
                self.signal(now,code,kinds)
                for k in kinds:self.cool[code,k]=now
        self.last=now
        if self.radar:
            self.radar.sample(now,self)
            if self.scan_rev!=self.radar.rev:
                self.scan_rev=self.radar.rev
                self.revision+=1

        if self.desk:
            try:self.desk.sample(now,self)
            except Exception:self.desk.errors+=1

    def frame(self,now,latest):
        # Stateless recovery on changes and every fifth second. No personal inputs.
        marks={}
        for row in self.open:
            signal,code,_,ts,unit,_=row
            item=latest.get(code) or self.last_extra.get(code)
            if ts and item and ts<=item[0] and 0<=now-item[0]<=3:
                marks[f'{code}-{signal}']=[item[0],item[1]*1000-unit]
        data=dict(part=self.part,rev=self.revision,marks=marks)
        if self.radar:data.update(self.radar.view(now))
        if self.desk:
            try:
                raw=json.dumps(self.desk.view(now),ensure_ascii=False,separators=(',',':'),allow_nan=False).encode()
                data['deskZ']=base64.b64encode(zlib.compress(raw,3)).decode()
            except Exception:self.desk.errors+=1
        if self.revision!=self.sent_revision or self.last_full is None or now-self.last_full>=5:
            if self.revision!=self.sent_revision:
                raw=json.dumps(self.result(live=True),ensure_ascii=False,separators=(',',':')).encode()
                self.packed=base64.b64encode(zlib.compress(raw,3)).decode()
                self.sent_revision=self.revision
            data['full']=self.packed
            self.last_full=now
        return data

    def result(self,live=False):
        data=dict(end=self.end,symbols=dict(self.symbols),rows=copy.deepcopy(self.rows))
        if getattr(self,'fund',None):data['fund']=self.fund
        if self.radar:
            data['fast']=self.radar.summary()
            if not live:data.update(self.radar.view(self.last or 0))
        if self.desk and not live:
            try:data['desk']=copy.deepcopy(self.desk.view(self.last or 0,True))
            except Exception:self.desk.errors+=1
        return data

def publish(day,part,data,closed,request,repo,branch):
    path=f'/repos/{repo}/contents/abc-budget-{day}-{part}.json'
    auth={'Authorization':'Bearer '+os.environ['GH_TOKEN']}
    old=request('api.github.com',path+'?ref='+branch,headers=auth,method='GET')
    if old and json.loads(base64.b64decode(old['content'])).get('closed'):return
    if closed and data.get('fast'):
        try:
            import abc_daily
            data=abc_daily.close(day,part,data)
        except Exception:
            print('D comparison unavailable, preserving original fills', flush=True)
    raw=json.dumps(dict(data,closed=closed),ensure_ascii=False,separators=(',',':')).encode()
    body=dict(branch=branch,message=f'Paper fills {day} {part}',content=base64.b64encode(raw).decode())
    if old:body['sha']=old['sha']
    request('api.github.com',path,body,auth,method='PUT')


def paper_orders(data,kind,start):
    """Match runAccount's 1-minute account, in integer won. None freezes unresolved cash."""
    if start is None:
        return None,[]
    cash,free=start,0
    orders=[]
    rows=sorted((r for r in data['rows'] if kind in r[2] and r[3] and r[4]),
                key=lambda r:(r[3],r[0],r[1]))
    for signal,code,_,ts,unit,exits in rows:
        if signal<free or ts+60>=data['end']:
            continue
        qty=cash*1000//unit
        if qty<1:
            continue
        cost=(qty*unit+999)//1000
        common=dict(strategy=kind,code=code,name=data['symbols'][code][0],qty=qty,
                    entry=ts,buy=unit//1003,cost=cost)
        orders.append(dict(common,side='buy',at=ts))
        if not exits[0]:
            return None,orders
        free,net=exits[0]
        pnl=qty*net//1000
        cash+=pnl
        orders.append(dict(common,side='sell',at=free,sell=(net+unit)//1000,pnl=pnl,balance=cash))
    return cash,orders


class PaperAlerts:
    def __init__(self,capital=100000):
        self.capital=capital
        self.start=dict.fromkeys('ABC',capital)
        self.seen=set()
        self.rev=-1

    def carry(self,data):
        for k in self.start:
            self.start[k]=paper_orders(data,k,self.start[k])[0]

    def events(self,tape,now):
        if self.rev==tape.revision:
            return []
        data=tape.result()
        events=[]
        for k,start in self.start.items():
            for order in paper_orders(data,k,start)[1]:
                key=(k,order['entry'],order['code'],order['side'])
                if key not in self.seen and 0<=now-order['at']<=5:
                    self.seen.add(key)
                    order['capital']=self.capital
                    events.append(order)
        if not any(r[3] and r[3]>now or r[5][0] and r[5][0][0]>now for r in data['rows']):
            self.rev=tape.revision
        return sorted(events,key=lambda o:(o['at'],o['side']!='sell'))


def restore_alerts(day,part,days,request,repo,branch,fund=None):
    alerts=PaperAlerts(fund['amount'] if fund else 100000)
    paused=False
    for d in days:
        if fund and d<fund['since']:continue
        for half in ('am','pm'):
            if (d,half)==(day,part):
                return alerts
            path=f'/repos/{repo}/contents/abc-budget-{d}-{half}.json?ref={branch}'
            old=request('api.github.com',path,headers={'Authorization':'Bearer '+os.environ['GH_TOKEN']},method='GET')
            if not old:
                # Notifications remained paused throughout this late session.
                if d=='2026-12-29' and half=='am' and day>d and fund and fund.get('since')=='2026-12-23':
                    paused='2026-12-29'
                    continue
                # Only the verified late start. Require the exact archived
                # afternoon tape and settled cash before resuming next day.
                if d=='2026-12-22' and half=='am' and day>d:
                    paused=True
                    continue
                raise ValueError('missing paper history')
            if paused=='2026-12-29':
                if (half!='pm' or d!=paused or old.get('sha')!='3fc4681f6fb84d312d772dd4634d1f63c4d0657a'):
                    raise ValueError('unverified paused session')
                tape=json.loads(base64.b64decode(old['content']))
                if not tape.get('closed') or tape.get('fund')!=fund or tape.get('asof')!=1798525199:
                    raise ValueError('invalid paused session')
                paused=False
                continue  # never replay archived signals as trades
            if paused:
                if (old.get('sha')!='d779d14574dd3a14332dcf1d2025012d6278698a'
                        or any(v!=100000 for v in alerts.start.values())):
                    raise ValueError('unverified paper gap')
                paused=False
            data=json.loads(base64.b64decode(old['content']))
            if fund and data.get('fund')!=fund:raise ValueError('capital mismatch')
            if not data.get('closed'):
                raise ValueError('unfinished paper history')
            alerts.carry(data)
    raise ValueError('invalid paper session')
