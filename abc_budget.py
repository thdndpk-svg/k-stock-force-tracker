"""Paper-only execution events. No user balances or orders leave the device."""
from collections import deque
import json,re,copy,base64,os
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
        self.symbols={code:(names[code],s) for s,a,b in pairs for code in (a,b)}
        self.leaders={s:a for s,a,b in pairs}
        self.extra={}
        self.hist={}
        self.cool={}
        self.rows=[]
        self.open=[]
        self.last=None
        self.last_extra={}

    def expand(self,selected):
        self.extra=selected
        self.symbols.update(selected)
        self.hist={k:deque(maxlen=121) for k in selected}

    def signal(self,now,code,kinds):
        mask=''.join(k for k in 'ABC' if k in kinds)
        if not mask:return
        row=[now,code,mask,None,None,[None]*len(self.mins)]
        self.rows.append(row)
        self.open.append(row)

    def trade(self,code,t,p):
        # Per-share cost in thousandths of a won includes the 0.30% round trip.
        for row in self.open:
            if code!=row[1] or t<=row[0]:continue
            if row[3] is None:
                if t-row[0]<=5:
                    row[3],row[4]=t,p*1003
                continue
            for i,m in enumerate(self.mins):
                if row[5][i] is None and t>=row[3]+60*m:
                    row[5][i]=[t,p*1000-row[4]]

    def sample(self,now,latest,classify):
        self.open=[r for r in self.open if (now<=r[0]+5 if r[3] is None else None in r[5])]
        for code,(name,sector) in self.extra.items():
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

    def result(self):
        return dict(end=self.end,symbols=dict(self.symbols),rows=copy.deepcopy(self.rows))

def publish(day,part,data,closed,request,repo,branch):
    path=f'/repos/{repo}/contents/abc-budget-{day}-{part}.json'
    auth={'Authorization':'Bearer '+os.environ['GH_TOKEN']}
    old=request('api.github.com',path+'?ref='+branch,headers=auth,method='GET')
    if old and json.loads(base64.b64decode(old['content'])).get('closed'):return
    raw=json.dumps(dict(data,closed=closed),ensure_ascii=False,separators=(',',':')).encode()
    body=dict(branch=branch,message=f'Paper fills {day} {part}',content=base64.b64encode(raw).decode())
    if old:body['sha']=old['sha']
    request('api.github.com',path,body,auth,method='PUT')
