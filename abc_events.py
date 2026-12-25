"""Bounded public event window for forward-only paper candidate ranking."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone, timedelta
from email.utils import parsedate_to_datetime
from html import unescape
import hashlib
import json
import re
from urllib.parse import urlsplit, urlencode
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET

KST=timezone(timedelta(hours=9))
PAGE='https://thdndpk-svg.github.io/k-stock-force-tracker/data.json'
FEEDS={
    'DART':'https://dart.fss.or.kr/api/todayRSS.xml',
    '연준':'https://www.federalreserve.gov/feeds/press_monetary.xml',
    '엔비디아':'https://nvidianews.nvidia.com/releases.xml',
    '마이크론':'https://investors.micron.com/rss/pressrelease.aspx',
    'AMD':'https://ir.amd.com/rss-news-feed',
    'CNBC':'https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=100003114',
}
SOURCES=tuple(FEEDS)+('전일공시','KIS','전일시황')
US={'연준','엔비디아','마이크론','AMD','CNBC'}
CHIPS={'엔비디아','마이크론','AMD'}
RISK=re.compile('거래정지|상장폐지|불성실공시|횡령|배임|파산|유상증자|감자결정|관리종목|계약해지|계약취소|회생절차|의견거절|자본잠식|중대재해|영업정지|생산중단|부도발생|감사의견비적정')
# A receipt is evidence of a filing, not of a positive earnings surprise.
DOC_RULES={
    '계약·수주':'공급계약체결|판매계약체결|수주계약체결',
    '영업실적':'영업.*실적|잠정실적|매출액.*손익구조',
    '자사주 취득':'(?:자기주식|자사주)취득(?:결정|신탁계약체결결정)',
    '자사주 소각':'주식소각결정',
    '시설투자':'신규시설투자|시설투자결정',
    '배당 결정':'배당결정',
}
REVIEW=re.compile('(?:자기주식|자사주)처분|신탁계약해지|발행실적보고서|실적발표예고|실적공시예고|실적발표안내')
# Separate context for D2. Do not turn a sector headline into a D buy score.
SECURITY=re.compile(r'사이버\s*보안|정보\s*보안|정보보호|보안주|해킹|랜섬웨어|개인정보\s*유출|cyber[ -]?(?:security|attack)|ransomware|data breach',re.I)
THEMES={
    '반도체':r'반도체|마이크론|엔비디아|semiconductor|micron|nvidia|memory chip|\b(chips?|HBM|TSMC|AMD|SK hynix|DRAM)\b',
    '2차전지':r'배터리|이차전지|2차전지|batter(y|ies)|lithium',
    '전력':r'전력망|원전|power grid|nuclear power|electricity',
    '자동차':r'자동차|테슬라|전기차|tesla|automaker|electric vehicle',
    '로봇':r'로봇|휴머노이드|robot|humanoid',
    '바이오':r'바이오|제약|biotech|pharma|\bFDA\b',
    '방산':r'방산|군수|defense contract|missile',
    '조선':r'조선업|선박|해운|shipbuild|shipping',
}
TOPICS={
    '계약·수주':'공급계약|판매계약|수주|공급체결|awarded|supply agreement',
    '실적':'실적|영업이익|손익구조|earnings|financial results|guidance',
    '자사주':'자기주식|자사주|share repurchase',
    '투자':'시설투자|설비투자|증설|신규투자|expansion|investment',
    '배당':'배당|dividend',
    '금리·정책':r'기준금리|연준|FOMC|federal reserve|interest rate|rate cut|rate hike',
    '물가·고용':r'물가|고용|inflation|payroll|jobs report|\b(CPI|PCE)\b',
    '관세·수출규제':'관세|수출규제|tariff|export control|export restriction',
    'AI':r'인공지능|\bAI\b|artificial intelligence',
}
NEG=re.compile('정정|철회|취소|해지|감소|부진|하락|적자|둔화|경고|소송|우려|수사|리콜|recall|lawsuit|investigation|falls?|decline|delay|cut(s)? outlook|misses|warns?',re.I)


def prior(now,days):
    today=now.astimezone(KST).date()
    available=[d for d in days if d<today.isoformat()]
    if available and days[0]<=today.isoformat()<=days[-1]:return max(available)
    d=today-timedelta(days=1)
    while d.weekday()>4:d-=timedelta(days=1)
    return d.isoformat()


def at(day,clock='000000'):
    return int(datetime.strptime(day.replace('-','')+clock,'%Y%m%d%H%M%S').replace(tzinfo=KST).timestamp())


def stamp(value):
    try:
        try:t=parsedate_to_datetime(value)
        except (ValueError,TypeError,OverflowError):t=datetime.fromisoformat(value.replace('Z','+00:00'))
        return int(t.timestamp()) if t.tzinfo else 0
    except (ValueError,OverflowError,TypeError):return 0


def clean(s):
    return ' '.join(unescape(re.sub('<[^>]*>',' ',s)).split())


# M uses a directionally explicit headline category, never the general issue score.
CATALYST = (
    ('전망 상향',r'(?:목표주가|목표가|실적전망|이익전망|가이던스)(?:치|을|를)?(?:[0-9.,%원만]+)?(?:으로|로)?상향(?!할|예상|전망|기대|가능)'),
    ('실적 개선',r'흑자전환|영업이익.{0,18}(?:증가|급증|사상최대)|어닝서프라이즈'),
    ('계약·수주',r'(?:공급|판매)계약체결|수주(?:성공|확정|계약체결)|(?:억|조)원(?:규모)?(?:의)?.{0,12}수주'),
    ('자사주',r'(?:자사주|자기주식)(?:취득|매입|소각)결정'),
    ('미국 실적·전망',r'raises(?:its)?(?:guidance|outlook)|beat(?:s)?(?:estimates|expectations)|record(?:quarterly)?revenue'),
)
UNCERTAIN=re.compile('가능성|부인|미확정|협의중|검토중|추진|기대|예상|하향|무산|오보|정정|불발|루머|풍문|미체결|실패|아니|[?？]|cuts?guidance|lower(?:s|ed)outlook',re.I)


def event(src,title,ts,**fields):
    title=clean(title)[:260]
    if not title:return None
    document=src in ('DART','전일공시')
    compact=re.sub(r'\s+','',title)
    review=bool(REVIEW.search(compact))
    if document:
        tags=[k for k,v in DOC_RULES.items() if re.search(v,compact)]
    else:
        tags=[k for k,v in TOPICS.items() if re.search(v,title,re.I)]
    sectors=[k for k,v in THEMES.items() if re.search(v,title,re.I)]
    if src in CHIPS and '반도체' not in sectors:sectors.append('반도체')
    if src=='연준':tags=['금리·정책']
    if not document and src not in US and re.search('미국|뉴욕증시|나스닥|연준|엔비디아|마이크론|테슬라',title):tags.append('미국')
    if not document:
        flag=next((k for k,rx in CATALYST if re.search(rx,compact,re.I)),None)
        if UNCERTAIN.search(compact) or RISK.search(compact):fields['warning']=True
        elif flag:fields['catalyst']=flag
    if not document and SECURITY.search(title):
        fields['security']=True
        if re.search('유출|해킹|침해|랜섬웨어|data breach|ransomware|cyberattack',title,re.I):
            fields['incident']=True
    if src in ('KIS','전일시황','CNBC') and not tags and not sectors:
        if fields.get('security') and not fields.get('catalyst') and not fields.get('warning'):
            fields['edgeOnly']=True
        if not fields.get('catalyst') and not fields.get('warning') and not fields.get('edgeOnly'):return None
        fields['mOnly']=True
    risk=src in ('DART','전일공시') and bool(RISK.search(re.sub(r'\s+','',title)))
    caution=bool(NEG.search(title)) or review
    if not tags and src in CHIPS:tags=['기업 발표']
    key=fields.get('id') or hashlib.sha256((str(ts//86400)+title.lower()).encode()).hexdigest()[:20]
    # Store derived categories only for news. No article body, credentials or arbitrary links.
    return dict(src=src,ts=ts,key=key,tags=tags[:4],sectors=sectors[:3],risk=risk,
                caution=caution,**fields)


def filing(src,name,title,number,ts=0):
    if not re.fullmatch('[0-9]{14}',number):return None
    day=number[:8]
    try:midnight=at(day)
    except ValueError:return None
    precise=midnight<=ts<midnight+86400
    return event(src,title,ts if precise else midnight,name=clean(name)[:48],doc=clean(title)[:90],
                 id=number,dateOnly=not precise,rule=2)


def rss(src,raw):
    if b'<!DOCTYPE' in raw.upper():raise ValueError('xml')
    if re.search(br'encoding=.((euc-kr)|(ks_c_5601-1987)|cp949)',raw[:180],re.I):raw=raw.decode('cp949')
    root=ET.fromstring(raw)
    for x in root.iter():x.tag=x.tag.rsplit('}',1)[-1].lower()
    if root.tag not in ('rss','feed','rdf'):raise ValueError('not a feed')
    rows=[]
    for x in (root.findall('.//item') or root.findall('.//entry'))[:1500]:
        title=clean(x.findtext('title') or '')
        link=x.findtext('link') or (x.find('link').get('href','') if x.find('link') is not None else '')
        ts=stamp(x.findtext('pubdate') or x.findtext('published') or x.findtext('date') or x.findtext('updated') or '')
        if src=='DART':
            n=re.search(r'rcpNo=([0-9]{14})(?!\d)',link,re.I)
            m=re.match(r'^(?:\([^)]*\)|\[[^]]*\])?\s*(.+?)\s+-\s+(.+)',title)
            if not m or not n:continue
            e=filing(src,m[1],m[2],n[1],ts)
        else:
            if not ts:continue
            host=urlsplit(link).hostname or ''
            domain={'연준':'federalreserve.gov','엔비디아':'nvidia.com','마이크론':'micron.com','AMD':'amd.com','CNBC':'cnbc.com'}[src]
            ok=link.startswith('https://') and (host==domain or host.endswith('.'+domain))
            e=event(src,title,ts,link=link.split('?')[0][:350] if ok else '')
        if e:rows.append(e)
    if src=='DART' and root.findall('.//item') and not rows:raise ValueError('filing format')
    return rows


def dated(raw,day):
    # DART's previous-date list is a limited page, never a claim of complete coverage.
    page=raw.decode('utf-8','replace')
    rows=[]
    for tr in re.findall(r'<tr\b[^>]*>(.*?)</tr>',page,re.I|re.S):
        cells=re.findall(r'<td\b[^>]*>(.*?)</td>',tr,re.I|re.S)
        if len(cells)<3:continue
        ident=re.search(r'(?:rcpNo=|openReportViewer\([\s\x27"]*)([0-9]{14})',tr,re.I)
        if not ident or not ident[1].startswith(day.replace('-','')):continue
        def anchor(s):
            m=re.search(r'<a\b[^>]*>(.*?)</a>',s,re.I|re.S)
            return clean(m[1] if m else s)
        clock=re.search(r'(\d\d):(\d\d)',clean(cells[0]))
        name,title=anchor(cells[1]),anchor(cells[2])
        if not name or not title:continue
        e=filing('전일공시',name,title,ident[1],at(day,clock[1]+clock[2]+'00') if clock else 0)
        if e and len(cells)>3 and '대량보유' in title.replace(' ',''):
            # Only retain recognized corporate filers, never personal names.
            filer=re.sub(r'[^a-z가-힣]','',anchor(cells[3]).lower())
            for label,aliases in (('BlackRock',('blackrock','블랙록','블랙락')),
                                  ('Vanguard',('vanguard','뱅가드','더뱅가드')),
                                  ('Fidelity',('fidelity','피델리티')),('JPMorgan',('jpmorgan','제이피모건'))):
                if filer.startswith(aliases):e['manager']=label
        if e:rows.append(e)
    if not rows:
        print('DART list shape',len(raw),len(re.findall(r'<tr\b',page,re.I)),
              page.count(day.replace('-','')),page.count('rcpNo'),page.count('openReportViewer'))
        raise ValueError('no verified previous-date rows')
    return rows


def korean(rows,src='KIS'):
    result=[]
    for row in rows:
        day=str(row.get('data_dt',''))
        clock=str(row.get('data_tm','')).replace(':','')
        if not re.fullmatch(r'\d{8}',day) or not re.fullmatch(r'\d{6}',clock):continue
        try:ts=at(day,clock)
        except ValueError:continue
        codes=[str(row.get('iscd'+str(i),'')).strip() for i in range(1,6)]
        e=event(src,str(row.get('hts_pbnt_titl_cntt') or ''),ts,
                codes=[c for c in codes if re.fullmatch(r'[0-9]{6}',c)])
        if e:result.append(e)
    return result


def read(url,opener=urlopen):
    req=Request(url,headers={'User-Agent':'KStockForceTracker/1.0 public paper research'})
    if url==FEEDS['DART']:req=url
    if url.startswith('https://dart.fss.or.kr/dsac001/'):
        path,post=url.split('?',1)
        req=Request(path,data=post.encode('ascii'),headers={'Content-Type':'application/x-www-form-urlencoded; charset=UTF-8',
                    'Referer':'https://dart.fss.or.kr/dsac001/mainAll.do'})
    with opener(req,timeout=8 if url.startswith('https://dart.fss.or.kr/') else 5) as f:
        raw=f.read(16000001 if url==PAGE else 2500001)
    if len(raw)>(16000000 if url==PAGE else 2500000):raise ValueError('oversize')
    return raw


def public(now,days,*,full=True,archive=True,opener=urlopen):
    prev=prior(now,days)
    jobs={'DART':FEEDS['DART']}
    if full:jobs.update(FEEDS)
    if archive:
        jobs['전일공시']='https://dart.fss.or.kr/dsac001/search.ax?'+urlencode(dict(selectDate=prev.replace('-','.'),
                            currentPage=1,maxResults=100,sort='time',order='desc',series='',corpType=''))
        jobs['cache']=PAGE
    result={}
    with ThreadPoolExecutor(max_workers=8) as pool:
        fs={pool.submit(read,url,opener):key for key,url in jobs.items()}
        for f in as_completed(fs):
            k=fs[f]
            try:
                raw=f.result()
                if k=='cache':result[k]=json.loads(raw).get('radar',{}).get('archive',{})
                elif k=='전일공시':result[k]=dated(raw,prev)
                else:result[k]=rss(k,raw)
                if k!='cache':
                    observed=int(datetime.now(KST).timestamp())
                    result[k]=[dict(e,seen=observed) for e in result[k] if e['ts']<=observed]
            except Exception as exc:
                print('Public feed skipped',k,type(exc).__name__,getattr(exc,'code',0),type(getattr(exc,'reason',None)).__name__)
                result[k]=None
    return result


def merge(now,days,fresh,old=None):
    prev=prior(now,days)
    start,end=at(prev),int(now.timestamp())
    cache=old or fresh.get('cache') or {}
    feeds,unique={},{}
    def keep(e):
        if not isinstance(e,dict) or e.get('src') not in SOURCES or not isinstance(e.get('key'),str):return
        if type(e.get('ts')) is not int or not start<=e['ts']<=end:return
        if not isinstance(e.get('risk'),bool) or not isinstance(e.get('caution'),bool):return
        if not isinstance(e.get('tags'),list) or not isinstance(e.get('sectors'),list):return
        if not all(isinstance(s,str) for s in e['tags']+e['sectors']):return
        if not isinstance(e.get('codes',[]),list) or not all(isinstance(c,str) for c in e.get('codes',[])):return
        if e.get('id') and (not isinstance(e.get('doc'),str) or not re.fullmatch('[0-9]{14}',str(e['id'])) or not isinstance(e.get('name'),str)):return
        if e.get('id') and e.get('rule')!=2:
            doc=filing(e['src'],e['name'],e['doc'],e['id'],0 if e.get('dateOnly') else e['ts'])
            if not doc:return
            e=dict(doc,seen=e.get('seen',end))
        k=e['key']
        first=e.get('seen',end)
        if type(first) is not int or not e['ts']<=first<=end:first=end
        prev=unique.get(k)
        item=e if not prev or prev.get('dateOnly') and not e.get('dateOnly') else prev
        unique[k]=dict(item,seen=max(item['ts'],min(first,prev['seen'] if prev else end)))
    for k in SOURCES:
        before=cache.get('feeds',{}).get(k,{})
        if k in fresh:
            items=fresh[k]
            feeds[k]=dict(ok=items is not None,check=end,success=end if items is not None else before.get('success',0))
            for e in items or []:keep(e)
        elif before:feeds[k]=before
    for e in cache.get('items',[]):keep(e)
    items=sorted(unique.values(),key=lambda e:e['ts'],reverse=True)
    # Bound public history. Keep risk notices before other entries.
    # Extra M-only signals must not displace the existing news window.
    selected=[e for e in items if e.get('edgeOnly')][:40]
    selected.extend([e for e in items if e.get('mOnly') and not e.get('edgeOnly')][:160])
    items=[e for e in items if not e.get('mOnly')]
    for kind,limit in [('filing',1600),('us',160),('news',400)]:
        arr=[e for e in items if ('filing' if e.get('id') else 'us' if e['src'] in US else 'news')==kind]
        selected.extend(sorted(arr,key=lambda e:not e['risk'])[:limit])
    return dict(since=prev,checked=end,feeds=feeds,items=sorted(selected,key=lambda e:e['ts'],reverse=True))


def index(archive):
    names,codes,sectors={},{},{}
    for e in archive.get('items',[]):
        if e.get('mOnly'):continue
        if e.get('id'):
            names.setdefault(e['name'],[]).append(e)
            continue
        for code in e.get('codes',[]):codes.setdefault(code,[]).append(e)
        if e['src'] in US or '미국' in e['tags']:
            for sector in e['sectors']:sectors.setdefault(sector,[]).append(e)
    return names,codes,sectors


def score(idx,name,code,sector):
    # Priority only. Repeated headlines do not stack. No positive/negative prediction.
    names,codes,sectors=idx
    evidence=[]
    def add(e,label,points):
        evidence.append(dict(key=e['key'],ts=e['ts'],src=e['src'],seen=e['seen'],label=label,points=points))
    docs=names.get(name,[])
    risk=next((x for x in docs if x.get('risk')),None)
    if risk:add(risk,risk['doc'][:34],0)
    elif docs:
        e=next((x for x in docs if x['caution']),None) or next((x for x in docs if x['tags']),docs[0])
        add(e,('검토 · ' if e['caution'] else '')+e['doc'][:34],0 if e['caution'] or not e['tags'] else 4)
    direct=codes.get(code,[])
    if direct:
        e=direct[0]
        add(e,'·'.join(e['tags'] or e['sectors']),0 if e['caution'] or len(e.get('codes',[]))!=1 else 2)
    linked=sectors.get(sector,[])
    if linked:
        e=linked[0]
        if not any(x['key']==e['key'] for x in evidence):add(e,sector+' 연관',0 if e['caution'] else 2)
    return dict(hold=bool(risk),points=0 if risk else min(6,sum(x['points'] for x in evidence)),reasons=evidence)


def brief(archive,idx,universe):
    items=[e for e in archive['items'] if not e.get('mOnly')]
    counts=Counter(e['src'] for e in items)
    hits={}
    for c,(name,sector) in universe.items():
        h=score(idx,name,c,sector)
        if h['reasons']:hits[c]=dict(h,name=name)
    docs=[e for e in items if e.get('id')]
    names={x[0] for x in universe.values()}
    headline=sorted(docs,key=lambda e:(e['name'] not in names,not e['risk']))[:5]
    foreign=[e for e in items if e['src'] in US or '미국' in e['tags']]
    local=[e for e in items if not e.get('id') and e['src'] not in US and '미국' not in e['tags']]
    shown=sorted(hits.items(),key=lambda row:(not row[1]['hold'],-row[1]['points']))[:12]
    return dict(since=archive['since'],checked=archive['checked'],feeds=archive['feeds'],
                counts=dict(counts),docs=headline,foreign=foreign[:7],local=local[:5],hits=dict(shown),
                prevDocs=sum(e['id'].startswith(archive['since'].replace('-','')) for e in docs),
                total=len(docs),us=len(foreign),kr=len(local),matched=len(hits))
