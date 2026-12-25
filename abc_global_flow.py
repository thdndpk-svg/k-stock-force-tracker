"""Point-in-time context for D4. Public observations only. No trading or positions API."""
import asyncio
import csv
import io
import json
import math
import re
import time
from datetime import date, datetime, timezone
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from xml.etree import ElementTree as ET

from abc_learning import read_session

EWY = 'https://www.ishares.com/us/products/239681/ishares-msci-south-korea-etf/latest-holdings.csv'
HF = 'https://datasets-server.huggingface.co/filter?'
US = {'595112103':'MU','67066G104':'NVDA','007903107':'AMD','11135F101':'AVGO','88160R101':'TSLA'}
# Fixed public Q2/Q3 pair for the Dec-Jan experiment. Never roll forward silently.
FILING = ('000201238326003238','000201238326003985')
HEAD = 'KStockForceTracker/1.0 paper research (+https://github.com/thdndpk-svg/k-stock-force-tracker)'


def read(url, limit=1800000):
    with urlopen(Request(url,headers={'User-Agent':HEAD}),timeout=7) as f:
        raw=f.read(limit+1)
    if len(raw)>limit:
        raise ValueError('oversize')
    return raw


def ewy(raw, day):
    lines=list(csv.reader(io.StringIO(raw.decode('utf-8-sig'))))
    if 'iShares MSCI South Korea ETF' not in lines[0]:
        raise ValueError('fund')
    attrs={x[0].strip():x[1].strip() for x in lines[:8] if len(x)==2}
    stamp=datetime.strptime(attrs['Fund Holdings as of'],'%b %d, %Y').date()
    units=float(attrs['Shares Outstanding'].replace(',',''))
    if not 1 <= (date.fromisoformat(day)-stamp).days <= 7 or not 0<units<1e11:
        raise ValueError('stale')
    first=next(i for i,row in enumerate(lines) if row and row[0]=='Ticker')
    names=lines[first]
    rows={}
    for v in lines[first+1:]:
        r=dict(zip(names,v))
        if r.get('Asset Class')!='Equity' or r.get('Location')!='Korea (South)':
            continue
        c=r['Ticker'].strip()
        if not re.fullmatch('[0-9A-Z]{6}',c):
            continue
        q=float(r['Quantity'].replace(',',''))
        w=float(r['Weight (%)'])
        if c in rows or not q.is_integer() or not 0<q<1e11 or not 0<=w<=100:
            raise ValueError('holding')
        rows[c]=[int(q),w,r['Name'][:48]]
    if len(rows)<20 or not 75<sum(x[1] for x in rows.values())<115:
        raise ValueError('partial')
    return dict(date=str(stamp),units=int(units),rows=rows)


def changes(old,new):
    # AUM and prices move. Require an increase in both shares and shares per ETF unit.
    # Missing constituents, new listings and split-sized discontinuities stay unclassified.
    if not old or not 0<(date.fromisoformat(new['date'])-date.fromisoformat(old['date'])).days<=7:
        return {}
    out={}
    for c,(qty,weight,_) in new['rows'].items():
        if c not in old['rows']:
            continue
        prev=old['rows'][c][0]
        bp=round(10000*(qty*old['units']/(prev*new['units'])-1),2)
        if not -3000<=bp<=3000:
            continue
        out[c]=dict(qty=qty,delta=qty-prev,bp=bp,weight=weight,
                    up=qty>prev and bp>=10,down=qty<prev and bp<=-10)
    return out


def parse13(raw):
    if b'<!DOCTYPE' in raw.upper():
        raise ValueError('xml')
    out={}
    for _,el in ET.iterparse(io.BytesIO(raw),events=('end',)):
        if el.tag.split('}')[-1]!='infoTable':
            continue
        vals={x.tag.split('}')[-1]:(x.text or '').strip() for x in el.iter()}
        symbol=US.get(vals.get('cusip'))
        if symbol and not vals.get('putCall') and vals.get('sshPrnamtType')=='SH':
            q=int(vals['sshPrnamt'])
            if q<0:raise ValueError('shares')
            out[symbol]=out.get(symbol,0)+q
        el.clear()
    if len(out)!=len(US):
        raise ValueError('incomplete 13F')
    return out


def blackrock(day):
    if not '2026-12-28'<=day<='2027-01-20':
        raise ValueError('period')
    data=[]
    for accession in FILING:
        url='https://www.sec.gov/Archives/edgar/data/2012383/'+accession+'/form13fInfoTable.xml'
        data.append(parse13(read(url,26000000)))
    return dict(files=list(FILING),delta={s:data[1][s]-n for s,n in data[0].items()})


def stamp(s):
    x=datetime.fromisoformat(s.replace('Z','+00:00'))
    return (x if x.tzinfo else x.replace(tzinfo=timezone.utc)).timestamp()


def political(raw,now):
    # Public, noncommercial aggregate study. Discard names/owners and all identifiers.
    data=json.loads(raw)
    rows=data['rows']
    if not rows or data.get('partial') or len(rows)>100:
        raise ValueError('coverage')
    out={k:[0,0] for k in US.values()}
    seen=set()
    times=[]
    for item in rows:
        r=item['row']
        when=stamp(r['availableAt'])
        times.append(when)
        if not now-30*86400<=when<=now or (r['supersededAt'] and stamp(r['supersededAt'])<=now):
            continue
        k=r['ticker']
        if k not in out or r['eventId'] in seen or r['action'] not in ('purchase','sale'):
            continue
        if r.get('assetTypeCode') not in ('ST','Stock') and r.get('assetTypeLabel')!='Stock':
            continue
        if re.search(r'\b(put|call|options?)\b',r.get('assetDescription') or '',re.I):
            continue
        seen.add(r['eventId'])
        out[k][int(r['action']=='sale')]+=1
    if min(times)>=now-30*86400 and data['num_rows_total']>len(rows):
        raise ValueError('partial')
    if max(times)>now or max(times)<now-30*86400 or not seen:
        raise ValueError('unverified')
    return dict(counts=out,last=int(max(times)))


def congress():
    params=dict(dataset='austin-starks/congressional-stock-trades',config='political_trade_events',
                split='train',length=100,orderby='"availableAt" DESC',
                where=' OR '.join(f"\"ticker\"='{k}'" for k in US.values()))
    return political(read(HF+urlencode(params)),time.time())


async def collect(day,previous):
    # Never hold up the market feed. The caller discards responses arriving after freeze.
    out={}
    try:
        old=await asyncio.to_thread(read_session,previous,'am')
        x=old['desk']['foreign']
        if old['closed'] and x['day']==previous and x['version']=='D4-1':
            prev=x['sources']
            if prev.get('sec13',{}).get('files')==list(FILING):
                out['sec13']=prev['sec13']
            if prev.get('ewy') and prev['ewy']['date']<previous and 0<prev['ewy']['seen']<=old['asof']<time.time():
                out['old']=prev['ewy']
    except Exception:
        pass
    async def fetch(key,fn):
        try:
            data=await asyncio.to_thread(fn)
            out[key]=dict(data,seen=math.ceil(time.time()))
        except Exception:
            pass
    tasks=[fetch('ewy',lambda:ewy(read(EWY),day)),fetch('congress',congress)]
    if 'sec13' not in out:tasks.append(fetch('sec13',lambda:blackrock(day)))
    try:
        await asyncio.wait_for(asyncio.gather(*tasks),timeout=55)
    except asyncio.TimeoutError:
        pass
    return out


def freeze(data,now):
    sources={k:v for k,v in data.items() if k in ('ewy','sec13','congress') and 0<v['seen']<=now}
    if 'ewy' in sources:
        x=sources['ewy']
        old=data.get('old')
        if old and 0<old['seen']<x['seen']:
            x['previous']=old['date']
            try:x['changes']=changes(old,x)
            except (ValueError,KeyError,TypeError,ZeroDivisionError):x.pop('previous',None)
    return sources
