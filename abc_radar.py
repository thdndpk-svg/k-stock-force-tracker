"""Affordable paper universe, sampled separately from the fixed ABC benchmark."""
from collections import deque, Counter
from datetime import datetime, timezone, timedelta
import json
import math
import re
from urllib.request import urlopen
import xml.etree.ElementTree as ET

import abc_events as events
import abc_review as review
import abc_daily
from theme_engine import classify_stock, is_etf_like, THEME_RULES

LIMIT = 14
CAPITAL = 100000
KST = timezone(timedelta(hours=9))
RISK = re.compile('거래정지|상장폐지|불성실공시|횡령|배임|파산|유상증자|감자결정|관리종목')
EXCLUDE = re.compile(r'^(PLUS |TIME |KIWOOM |1Q |HANARO |KoAct |BNK |WON |TRUSTON |FOCUS |UNICORN |KCGI |WOORI |VITA |SOL |KINDEX |ARIRANG |HK |ITF |액티브)|스팩|리츠|기업인수목적|신주인수권|공모주|ETN|ETF', re.I)
SECTOR = {'HMM':'조선','카카오':'인터넷','NAVER':'인터넷','아이씨티케이':'보안','클로봇':'로봇',
          '프로티나':'바이오','한전':'전력','한국전력':'전력'}
US = {r.sector:r.us_keys for r in THEME_RULES}


def filings(raw, day):
    if b'<!DOCTYPE' in raw.upper():
        raise ValueError('xml')
    if re.search(br'encoding=["\'](?:euc-kr|ks_c_5601-1987|cp949)',raw[:150],re.I):
        raw=raw.decode('cp949')
    root = ET.fromstring(raw)
    if not root.tag.lower().endswith('rss'):
        raise ValueError('not rss')
    found = []
    for item in root.findall('.//item'):
        title = ' '.join((item.findtext('title') or '').split())
        link = item.findtext('link') or ''
        ident = re.search(r'rcpNo=(\d{14})(?!\d)',link,re.I)
        if not ident or not ident[1].startswith(day.replace('-','')):continue
        match = re.match(r'^(?:\([^)]*\)|\[[^]]*\])?\s*(.+?)\s+-\s+(.+)',title)
        if match:
            found.append(dict(name=match[1].strip()[:40],title=match[2][:86],id=ident[1]))
    return found


def weighted(row,idx):
    ctx=events.score(idx,row['name'],row['code'],row['sector'])
    base=row.get('baseScore',row['score'])
    veto=row.get('baseVeto',row.get('veto',''))
    return dict(row,baseScore=base,baseVeto=veto,score=round(base+ctx['points'],1),
                veto='공시 확인 필요' if ctx['hold'] else veto,context=ctx)


def select(candidates,fixed):
    order=lambda r:(bool(r['veto']),-r['score'],-r['value'],r['code'])
    before=sorted(candidates,key=lambda r:(bool(r.get('baseVeto',r['veto'])),-r.get('baseScore',r['score']),-r['value'],r['code']))
    candidates.sort(key=order)
    old={x['code']:i for i,x in enumerate(before,1)}
    for i,r in enumerate(candidates,1):
        r['order']=[old[r['code']],i]
    chosen,counts = [],Counter()
    for cap in (1,2,4):
        for r in candidates:
            if len(chosen)>=LIMIT:break
            if r['code'] in fixed or r['veto'] or r in chosen or counts[r['sector']]>=cap:continue
            chosen.append(r)
            counts[r['sector']]+=1
    return chosen+[r for r in candidates if r['code'] in fixed and not r['veto']],candidates


def shortlist(market, flows, signals, news, fixed,idx=None,capital=CAPITAL):
    candidates = []
    issues = {}
    for item in news:
        if item['name'] not in issues or RISK.search(item['title']):
            issues[item['name']] = item
    for code, r in market.items():
        name = str(r['name']).strip()
        if not re.fullmatch('[0-9]{6}',code) or not name or name==code or EXCLUDE.search(name) or is_etf_like(name):
            continue
        price, value = int(float(r['close'] or 0)), int(float(r['trading_value'] or 0))
        if not (price>0 and price*1003<=capital*1000 and value>0):continue
        sector = SECTOR.get(name,classify_stock(name)[0])
        change = float(r.get('change_rate') or 0)
        if not math.isfinite(change):continue
        f = flows.get(code,{}).get('foreign')
        inst = flows.get(code,{}).get('institution')
        keys = US.get(sector,('nasdaq','sp500'))
        moves = [signals[k] for k in keys if k in signals]
        us = round(sum(moves)/len(moves),2) if moves else None
        issue = issues.get(name)
        risk = bool(issue and RISK.search(issue['title']))
        veto = '공시 확인 필요' if risk else '급등락 제외' if abs(change)>=15 else ''
        flow = sum(weight*((q>0)-(q<0)) for weight,q in ((12,f),(6,inst)) if q is not None)
        score = round(30+min(36,max(0,12*math.log10(value/1e8)))+flow+
                      max(-6,min(6,2*(us or 0)))+max(-8,min(8,change*2)),1)
        candidates.append(dict(code=code,name=name[:40],sector=sector,price=price,value=value,
            change=round(change,2),foreign=f,institution=inst,us=us,score=score,issue=issue,veto=veto))
    if idx is not None:candidates=[weighted(r,idx) for r in candidates]
    return select(candidates,fixed)


def market_topics(rows,day,market):
    # Return only derived, deduplicated topic counts and codes. No article texts.
    labels='반도체 인공지능 로봇 바이오 제약 전력 원전 배터리 이차전지 2차전지 조선 방산 자동차 금융 화장품 게임 통신 건설 항공 에너지 증권 금리 환율 코스피 코스닥 외국인 기관 투자주의 수주 계약 실적 배당 자사주 유상증자 감자 상장폐지 거래정지'.split()
    seen=set()
    counts=Counter()
    tags={}
    for row in rows:
        if row.get('data_dt')!=day:continue
        title=' '.join(str(row.get('hts_pbnt_titl_cntt') or '').split())
        if not title or title in seen:continue
        seen.add(title)
        hits=[k for k in labels if k in title]
        counts.update(hits)
        for i in range(1,6):
            code=str(row.get('iscd'+str(i),'')).strip()
            if code in market and hits:tags.setdefault(code,hits[:2])
    return dict(n=len(seen),top=counts.most_common(6),tags=tags)


def build(payload,folder,now,with_events=False):
    from kis_supply import load_market_csv_rows,aggregate_supply_rows,output_rows
    from cloud_abc import NAMES,DAYS
    path=folder/'kis_market.csv'
    if payload.get('marketCsv')!='kis_market.csv' or abs(now.timestamp()-path.stat().st_mtime)>1800:
        return {}
    market={r['code']:r for r in load_market_csv_rows(path)}
    turnover=folder/'kis_raw'/'affordable_turnover.json'
    if turnover.exists() and abs(now.timestamp()-turnover.stat().st_mtime)<=1800:
        from kis_supply import market_rows_from_volume_rank
        for row in market_rows_from_volume_rank(json.loads(turnover.read_text())):
            if row['close']>0 and row['trading_value']>0:market[row['code']]=row
    movers=folder/'kis_raw'/'affordable_movers.json'
    mover_codes=set()
    if movers.exists() and abs(now.timestamp()-movers.stat().st_mtime)<=1800:
        from kis_supply import market_rows_from_volume_rank
        for row in market_rows_from_volume_rank(json.loads(movers.read_text())):
            if row['close']>0 and row['trading_value']>0:
                mover_codes.add(row['code'])
                market[row['code']]=row
    flows={}
    sell=False
    for kind in ('foreign','institution','sell'):
        for p in sorted((folder/'kis_raw').glob('foreign_institution_'+kind+'_*.json')):
            if abs(now.timestamp()-p.stat().st_mtime)>1800:continue
            data=json.loads(p.read_text())
            owner='foreign' if kind=='sell' else kind
            for raw in output_rows(data):
                qkey='frgn_ntby_qty' if owner=='foreign' else 'orgn_ntby_qty'
                if not str(raw.get(qkey) or raw.get('ntby_qty') or '').strip():continue
                for row in aggregate_supply_rows({'output':[raw]},owner):
                    q=row['net_qty']
                    if kind=='sell':
                        if q>=0:continue
                        sell=True
                    flows.setdefault(row['code'],{})[owner]=q
                    if row['code'] not in market and row['price']>0:
                        market[row['code']]=dict(row,close=row['price'],trading_value=row['price']*row['volume'])
    signals={k:round(float(x['change_pct']),3) for k,x in payload.get('signals',{}).items()
             if not x.get('error') and isinstance(x.get('change_pct'),(float,int)) and math.isfinite(x['change_pct'])}
    news=None
    if not with_events:
        try:
            with urlopen(events.FEEDS['DART'],timeout=7) as f:
                news=filings(f.read(2000000),now.date().isoformat())
        except Exception:pass
    topics={}
    file=folder/'kis_raw'/'market_topics.json'
    try:
        if file.exists() and abs(now.timestamp()-file.stat().st_mtime)<=1800:
            topics=market_topics(output_rows(json.loads(file.read_text())),now.strftime('%Y%m%d'),market)
    except Exception:
        topics={}
    archive,brief,idx={}, {}, None
    try:
        if with_events:
            fresh=events.public(now,DAYS,opener=urlopen)
            if fresh.get('DART') is not None:
                news=[dict(name=x['name'],id=x['id'],title=x['doc']) for x in fresh['DART']
                      if x['id'].startswith(now.strftime('%Y%m%d'))]
            for src,stem in [('KIS','market_topics'),('전일시황','previous_topics')]:
                fresh[src]=None
                f=folder/'kis_raw'/(stem+'.json')
                if not f.exists() or abs(now.timestamp()-f.stat().st_mtime)>1800:continue
                data=json.loads(f.read_text())
                if data.get('rt_cd','0')!='0':continue
                rows=output_rows(data)
                if src=='전일시황':
                    date=events.prior(now,DAYS).replace('-','')
                    rows=[x for x in rows if x.get('data_dt')==date]
                    if not rows:continue
                fresh[src]=[dict(e,seen=int(f.stat().st_mtime)) for e in events.korean(rows,src)]
            archive=events.merge(datetime.now(KST),DAYS,fresh)
            idx=events.index(archive)
            universe={c:(r['name'],SECTOR.get(r['name'],classify_stock(r['name'])[0])) for c,r in market.items()
                      if not EXCLUDE.search(r['name']) and not is_etf_like(r['name'])}
            brief=events.brief(archive,idx,universe)
            print('Event window',brief['since'],brief['total'],brief['kr'],brief['us'],brief['matched'],'prevDocs',brief['prevDocs'],
                  [(k,x['ok'],brief['counts'].get(k,0)) for k,x in brief['feeds'].items()])
    except Exception as exc:
        print('Optional events unavailable',type(exc).__name__)
        archive,brief,idx={}, {}, None
    picks,pool=shortlist(market,flows,signals,news or [],NAMES,idx)
    _,wide=shortlist(market,flows,signals,news or [],NAMES,idx,10_000_000_000)
    broad=[x for x in wide if not x['veto']][:64]
    # Already screened quotes. Before opening, re-rank this reserve without new subscriptions.
    reserve=[x for x in pool if x not in picks and not x['veto']][:32]
    def leaders(direction):
        a=[(v['foreign'],market[c]['name']) for c,v in flows.items()
           if c in market and direction*v.get('foreign',0)>0]
        return sorted(a,reverse=direction>0)[:5]
    return dict(stamp=int(now.timestamp()),topics=topics,archive=archive,brief=brief,broad=broad,reserve=reserve,total=len(market),movers=len(mover_codes),eligible=len(pool),picks=picks,
                excluded=[x for x in pool if x['veto']][:8],signals=signals,news=None if news is None else news[:8],
                buy=leaders(1),sell=leaders(-1),sellReceived=sell)


def read_plan(now,early=None,capital=CAPITAL):
    with urlopen('https://thdndpk-svg.github.io/k-stock-force-tracker/data.json',timeout=4) as f:
        plan=json.loads(f.read(16000000)).get('radar') or {}
    if not 0<=now-plan.get('stamp',0)<=4*86400:return {}
    from cloud_abc import NAMES
    candidates=(plan.get('picks') or [])+plan.get('reserve',[])+plan.pop('broad',[])
    pool={r['code']:r for r in candidates if 0<r.get('price',0)*1003<=capital*1000}
    picks,ranked=select(list(pool.values()),NAMES)
    plan.update(picks=picks,reserve=[r for r in ranked if r not in picks][:64],eligible=len(pool))
    if not isinstance(picks,list) or not 1<=len(picks)<=32:return {}
    seen=set()
    for r in picks:
        if not re.fullmatch('[0-9]{6}',r['code']) or r['code'] in seen:return {}
        if not all(isinstance(r.get(k),str) for k in ('veto','name','sector')):return {}
        if not math.isfinite(r['score']) or not 0<r['price']*1003<=capital*1000:return {}
        seen.add(r['code'])
    try:
        from cloud_abc import DAYS,NAMES
        fresh=early or {}
        archive=events.merge(datetime.fromtimestamp(now,KST),DAYS,fresh,plan.get('archive'))
        idx=events.index(archive)
        reserve=[r for r in plan.get('reserve',[]) if isinstance(r,dict)
                 and re.fullmatch('[0-9]{6}',str(r.get('code',''))) and isinstance(r.get('code'),str)
                 and 0<r.get('price',0)*1003<=capital*1000 and isinstance(r.get('name'),str)]
        rows={r['code']:weighted(r,idx) for r in picks+reserve}
        updated,pool=select(list(rows.values()),NAMES)
        brief=events.brief(archive,idx,{c:(r['name'],r['sector']) for c,r in rows.items()})
        plan=dict(plan,archive=archive,picks=updated,brief=brief,
                  excluded=[x for x in pool if x['veto']][:8]+plan.get('excluded',[])[:8])
    except Exception as exc:print('Preopen context unavailable',type(exc).__name__)
    # Keep identities only for the shared rotating slot. Do not alter the fixed picks.
    plan['_watchNames']={r['code']:r['name'] for r in ranked if not r['veto']
                         and isinstance(r['code'],str) and re.fullmatch('[0-9]{6}',r['code'])
                         and isinstance(r['name'],str) and 0<len(r['name'])<=40}
    plan.pop('reserve',None)
    return plan


def morning(day):
    path='https://raw.githubusercontent.com/thdndpk-svg/k-stock-force-tracker/abc20-results-20261221/abc-budget-'+day+'-am.json'
    with urlopen(path,timeout=6) as f:return json.loads(f.read(3000000))


class Radar:
    """D is a separate paper stream. Quotes never cross session or reconnect boundaries."""
    def __init__(self,plan,capital=CAPITAL):
        self.capital=capital
        self.archive=plan.get('archive',{})
        self.plan={k:v for k,v in plan.items() if k not in ('archive','reserve','_watchNames')}
        self.pool={x['code']:x for x in plan['picks']}
        self.end=0
        self.hist={c:deque(maxlen=100) for c in self.pool}
        self.last={}
        self.state={}
        self.cool={}
        self.next_signal=0
        self.trades=[]
        self.daily=None
        self.cash=self.capital
        self.base=self.capital
        self.active=None
        self.rev=0
        self.trace=deque(maxlen=200)
        self.mark=None
        self.high=0
        self.rejected=set()

    def reset(self):
        if self.active and self.active.get('qty'):review.gap(self.active)
        for h in self.hist.values():h.clear()
        self.last.clear()
        self.state.clear()
        self.rejected.clear()
        self.mark=None

    def tick(self,c,t,p,v,flow):
        if c in self.pool:
            self.last[c]=(t,p,v,flow)
            self.fill(c,t,p)

    def update(self,plan):
        if plan.get('stamp',0)<=self.plan['stamp']:return
        fresh={x['code']:x for x in plan['picks']+plan['excluded']}
        # A subscription set cannot change underneath a position.
        for c,r in self.pool.items():
            if c in fresh:self.pool[c]=fresh[c]
            else:self.pool[c]=dict(r,veto='재선정 제외',baseVeto='재선정 제외')
        self.plan=dict({k:v for k,v in plan.items() if k not in ('archive','reserve','_watchNames')},picks=list(self.pool.values()))

    def apply_events(self,idx,brief):
        self.pool={c:weighted(row,idx) for c,row in self.pool.items()}
        ranked=[r for r in self.pool.values() if 'value' in r]
        if ranked:select(ranked,set())
        self.plan=dict(self.plan,picks=list(self.pool.values()),brief=brief)
        self.rev+=1
        if self.active and not self.active.get('qty') and self.pool[self.active['code']]['context']['hold']:
            self.finish('위험 공시 확인')

    def status(self,c,now):
        h=self.hist[c]
        x=self.last.get(c)
        if not x:return ['구독 거절' if c in self.rejected else '체결 대기']
        t,p,v,flow=x
        if not h or h[-1][0]<t:h.append(x)
        elif h[-1][0]==t:h[-1]=x
        def prior(seconds):
            return next((y for y in reversed(h) if seconds<=now-y[0]<=seconds+5),None)
        a,b=prior(30),prior(60)
        data=[None,t,None,None,None,None]
        def decision(reason):
            data[0]=reason
            return data
        if not 0<=now-t<=3:return decision('체결 지연')
        data[5]=p
        if p*1003>(self.cash if self.cash is not None and not self.active else self.capital)*1000:return decision('예산 초과')
        if self.pool[c]['veto']:return decision(self.pool[c]['veto'])
        if not a or not b or sum(now-60<=y[0]<=now for y in h)<12:return decision('60초 표본 대기')
        move=100*(p/a[1]-1)
        value=(v-a[2])*p
        prev=(a[2]-b[2])*a[1]
        data[2:4]=[round(move,3),value]
        if not flow or not a[3]:return decision('수급 대기')
        sell,buy=flow[1]-a[3][1],flow[2]-a[3][2]
        if min(sell,buy)<0 or sell+buy<=0:return decision('수급 대기')
        data[4]=round(100*buy/(sell+buy),1)
        if self.cool.get(c,0)>now:return decision('재진입 대기')
        if not .10-1e-10<=move<=2:return decision('상승폭 대기' if move<.1 else '과열 제외')
        if value<30000000 or prev<=0 or value<1.2*prev:return decision('거래대금 대기')
        if 100*buy<55*(buy+sell):return decision('매수세 대기')
        return decision('조건 충족')

    def sample(self,now,tape):
        self.state={c:self.status(c,now) for c in self.pool}
        if self.active and self.active.get('qty') and self.mark and 0<=now-self.mark[0]<=3:
            self.trace.append([now,self.active['before']-self.capital+self.mark[2]])
        self.end=tape.end
        if self.active and not self.active.get('qty') and now-self.active['signal']>5:
            self.finish('5초 내 미체결')
        if self.active and self.active.get('qty') and not self.active.get('decision'):
            c=self.active['code']
            s=self.state.get(c,[])
            if len(s)>4 and s[4] is not None and s[4]<42 and now-self.active['entry']>=10:
                self.exit_at(now,'매수세 약화')
        if self.cash is None or self.active or now<self.next_signal or now+65>=tape.end:return
        ok=[c for c,s in self.state.items() if s[0]=='조건 충족']
        if not ok:return
        c=max(ok,key=lambda c:(self.priority(c),c))
        self.active=dict(signal=now,code=c,name=self.pool[c]['name'],move=self.state[c][2],
                         value=self.state[c][3],buyShare=self.state[c][4],score=self.pool[c]['score'],
                         stamp=self.plan['stamp'],before=self.cash,trigger=self.state[c][5],
                         evidence=self.pool[c].get('context'),order=self.pool[c].get('order'),
                         checked=self.plan.get('brief',{}).get('checked'))
        self.active['review']=review.at_signal(getattr(tape,'desk',None),c,now)
        abc_daily.decide(self.daily,self.active)
        self.trades.append(self.active)
        self.rev+=1
        self.cool[c]=now+300
        self.next_signal=now+30

    def priority(self,c):
        _,_,move,value,share,_=self.state[c]
        return self.pool[c]['score']+10*move+share/2+min(15,value/1e8)

    def finish(self,reason):
        self.active['reason']=reason
        self.active=None
        self.mark=None
        self.rev+=1

    def exit_at(self,t,reason):
        self.active.update(decision=t,why=reason)
        self.rev+=1

    def fill(self,c,t,p):
        a=self.active
        if not a or a['code']!=c or t<=a['signal']:return
        if not a.get('qty'):
            if t-a['signal']>5:return self.finish('5초 내 미체결')
            unit=p*1003
            qty=self.cash*1000//unit
            if not qty:return self.finish('진입가 예산 초과')
            if abs(p-a['trigger'])*1000>5*a['trigger']:return self.finish('진입가 이탈')
            cost=(qty*unit+999)//1000
            self.cash-=cost
            a.update(entry=t,buy=p,qty=qty,cost=cost)
            self.high=p
            self.rev+=1
        net=a['qty']*(p*1000-a['buy']*1003)//1000
        self.mark=[t,p,net]
        review.observe(a.get('review'),t,net)
        if a.get('decision'):
            if t>a['decision']:
                self.cash+=a['cost']+net
                a.update(exit=t,sell=p,pnl=net,balance=self.cash)
                review.settle(a.get('review'),a['buy'],p,a['qty'],net)
                self.trace.append([t,self.cash-self.capital])
                self.next_signal=max(self.next_signal,t+15)
                self.finish(a['why'])
            return
        self.high=max(self.high,p)
        if 100*net>=a['cost']:self.exit_at(t,'목표 도달')
        elif 1000*net<=-8*a['cost']:self.exit_at(t,'손절')
        elif self.high>a['buy'] and p*1000<=self.high*995:self.exit_at(t,'고점 이탈')
        elif t>=min(a['entry']+180,self.end-15):self.exit_at(t,'시간 한도')

    def summary(self):
        return dict(plan=self.plan,daily=abc_daily.snapshot(self.daily,self.trades),trades=[dict(r,review=dict(r['review'])) if r.get('review') else dict(r) for r in self.trades],base=self.base,cash=self.cash,
                    open=bool(self.active and self.active.get('qty')))

    def view(self,now):
        return dict(trace=list(self.trace),scan=dict(self.state),mark=self.mark if self.mark and 0<=now-self.mark[0]<=3 else None)

    def carry(self,record):
        if not record.get('closed'):return False
        fund=record.get('fund',{})
        if fund.get('fallback') or fund.get('amount',self.capital)!=self.capital:return False
        prev=record.get('fast')
        if prev is None:
            self.cash=self.base=self.capital
        elif prev.get('open') or type(prev.get('cash')) is not int:
            return False
        else:
            self.cash=self.base=prev['cash']
            self.daily=abc_daily.carry(record,self.capital)
        self.rev+=1
        return True
