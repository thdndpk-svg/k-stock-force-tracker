"""M. Forward-only catalyst screen and independent intraday paper ledger."""
from collections import Counter
from datetime import datetime
from math import isfinite
import json
import re
from urllib.request import urlopen

import abc_events as events
import abc_review as review
import abc_overseas as overseas
from abc_breakout import Paper

VERSION = 1
DIRECT = ('계약·수주', '자사주 취득', '자사주 소각', '시설투자')
US = ('MU','NVDA','AMD','AVGO','TSLA')


def overnight(data, day, previous, now):
    """Fill stale US closes only. Keep the prior KR ranking and its actual date."""
    import us_reaction as source
    from datetime import date
    from concurrent.futures import ThreadPoolExecutor
    if (now.date().isoformat()!=day or not 6<=now.hour<9 or data['end']!=previous
        or datetime.fromisoformat(data['updated'])>now):
        return data
    def usable(g):
        p=g.get('pending')
        return p and previous<=p[0]<day and p[0]==g['latest']
    fresh=datetime.fromisoformat(data['updated']).astimezone(events.KST)
    current=fresh.date()==now.date() and fresh.hour>=6
    drivers={k:g for k,g in data['drivers'].items() if k in US and current and usable(g)}
    want=[k for k in US if k in data['drivers'] and k not in drivers]
    if not want:return data
    def refresh(symbol):
        try:
            bars=source.yahoo(symbol,now)
            _,pending=source.align(bars,[date.fromisoformat(previous)],now)
            if pending and previous<=pending[0]<day and pending[0]==max(bars).isoformat():
                return symbol,dict(data['drivers'][symbol],latest=pending[0],pending=pending)
        except Exception:pass
    with ThreadPoolExecutor(2) as pool:
        rebuilt=dict(row for row in pool.map(refresh,want) if row)
    if not rebuilt:return data
    drivers.update(rebuilt)
    return dict(data,drivers=drivers,updated=now.isoformat(timespec='seconds'),
                rebuilt=sorted(rebuilt),missing=[k for k in US if k not in drivers])


def reaction(day, previous):
    """Bounded background read; a failed refresh never replaces an older record."""
    from time import time
    data=None
    for attempt in range(2):
        try:
            with urlopen(overseas.URL+'?v='+str(int(time()))+'-'+str(attempt),timeout=5) as f:
                result=json.loads(f.read(1500000))
            stamp=datetime.fromisoformat(result['updated'])
            if not stamp.tzinfo or result['end']!=previous:continue
            if data is None or stamp>datetime.fromisoformat(data['updated']):data=result
            if events.at(day,'060000')<=stamp.timestamp()<events.at(day,'090000'):break
        except Exception:continue
    if not data:return None
    try:
        data=overnight(data,day,previous,datetime.now(events.KST))
        stamp=datetime.fromisoformat(data['updated'])
        hits=overseas.candidates(data,day)
        rows={}
        for symbol in US:
            g=data['drivers'].get(symbol)
            if not g or not g.get('pending'):continue
            date,move,_=g['pending']
            label=overseas.LABELS[symbol]
            if not isfinite(move) or move<=0 or not previous<=date<day:continue
            for r in g['top'][1]:
                c=r['code']
                if label not in hits.get(c,[]) or not re.fullmatch('[0-9]{6}',c):continue
                rows.setdefault(c,[]).append(dict(src=symbol,label=f'{label} {move:+.2f}% · 과거 반응',
                                                 date=date,ts=int(stamp.timestamp()),n=r['vn']))
        return dict(stamp=int(stamp.timestamp()),rows=rows,rebuilt=data.get('rebuilt',[]),
                    missing=[s for s in US if not data['drivers'].get(s,{}).get('pending')
                             or not previous<=data['drivers'][s]['latest']<day
                             or data['drivers'][s]['pending'][0]!=data['drivers'][s]['latest']
                             or s in (data.get('missing') or [])])
    except Exception:
        return None


def freeze(day,previous,opening,at,archive,us):
    if not events.at(day)<=at<opening:return None
    since=events.at(previous,'153000')
    names,codes={},{}
    veto=set()
    releases={}
    for x in archive.get('items',[]):
        if not since<=x['ts']<=x.get('seen',0)<=at:continue
        if x.get('dateOnly'):continue
        if x['src'] in events.CHIPS:
            if x.get('catalyst') and not x['caution'] and not x.get('warning'):
                releases.setdefault(x['src'],dict(src=x['src'],label=x['catalyst'],ts=x['ts'],key=x['key']))
            continue
        if x.get('id'):
            key=x['name']
            if x['risk'] or x['caution'] or events.UNCERTAIN.search(x['doc']):
                veto.add(key)
                continue
            label=next((v for v in DIRECT if v in x['tags']),None)
            target=names
        elif x['src'] in ('KIS','전일시황') and len(x.get('codes',[]))==1:
            key=x['codes'][0]
            if x['caution'] or x.get('warning'):
                veto.add(key)
                continue
            label=x.get('catalyst')
            target=codes
        else:continue
        if label:
            target.setdefault(key,[]).append(dict(src=x['src'],label=label,ts=x['ts'],
                                             seen=x['seen'],key=x['key']))
    if us and not events.at(day,'060000')<=us['stamp']<=at:us=None
    if us:
        for code,links in us['rows'].items():
            for link in links:
                if link['src'] not in us['missing']:
                    codes.setdefault(code,[]).append(link)
                    note=releases.get(overseas.LABELS[link['src']])
                    if note:codes[code].append(note)
    feeds=[k for k in ('KIS','전일시황','DART','전일공시') if archive.get('feeds',{}).get(k,{}).get('ok')]
    return dict(day=day,frozen=at,since=since,us=us and us['stamp'],feeds=feeds,
                rebuilt=us.get('rebuilt',[]) if us else [],missing=us['missing'] if us else list(US),veto=sorted(veto),
                names={k:v[:3] for k,v in names.items()},codes={k:v[:5] for k,v in codes.items()})


def bars(hist,highs):
    out=[]
    for t,p,*_ in hist:
        sec=t//10*10
        if not out or out[-1][0]!=sec:out.append([sec,p,p,p,p])
        row=out[-1]
        row[2],row[3],row[4]=max(row[2],highs.get(t,p)),min(row[3],p),p
    return out[-18:]


class Catalyst:
    def __init__(self,day,part,opening,end,capital,screen=None):
        self.day,self.part,self.opening,self.end=day,part,opening,end
        self.book=Paper('M',capital)
        self.screen=screen
        self.error=False
        self.confirm={}
        self.highs={}
        self.rows=[]
        self.movers=[]
        self.checked=set()
        self.signals=[]
        self.blocks=Counter()
        self.watch={}
        self.follow={'linked':[0,0,0], 'excluded':[0,0,0]}
        self.stamps={}
        self.skipped=0
        self.warning=set()
        self.last=0
        self.status='장전 확정 자료 대기'
        self.paused=False

    def carry(self,record,fund):
        if self.part!='pm' or self.screen or not record.get('closed') or record.get('fund')!=fund:return
        m=record.get('desk',{}).get('catalyst') or {}
        s=m.get('screen')
        if (m.get('version')==VERSION and m.get('part')=='am' and s and s.get('day')==self.day
                and events.at(self.day)<=s.get('frozen',0)<self.opening):
            self.screen=s

    def evidence(self,c,name):
        s=self.screen
        if not s or c in s['veto'] or name in s['veto']:return []
        return s['names'].get(name,[])+s['codes'].get(c,[])

    def seed(self,names):
        # The reserve has passed the existing budget and instrument checks.
        available=[dict(code=c,name=n,proof=self.evidence(c,n),at=self.screen['frozen'])
                   for c,n in names.items() if self.evidence(c,n)]
        self.screen['seed']=sorted(available,key=lambda r:(-len(r['proof']),r['code']))[:32]

    def prioritize(self,d,pool,t):
        self.movers=[]
        if not self.screen or self.error or self.paused:return
        for r in pool:
            c=r['code']
            proof=self.evidence(c,r['name'])
            if (not proof or r['veto'] or not 1<=r['change']<15 or
                    self.restricted(d,c,r['name'])):continue
            self.movers.append(dict(code=c,name=r['name'],change=r['change'],at=t,proof=proof))
        self.movers.sort(key=lambda x:(-len(x['proof']),-x['change'],x['code']))
        self.movers=self.movers[:12]

    def priority(self,d,t):
        if self.paused or self.error:return []
        pool=[x for x in self.movers if 0<=t-x['at']<=120]
        if not pool and self.screen and self.part=='am' and t<self.opening+90:
            pool=self.screen.get('seed',[])
        return [x for x in pool if x['code'] not in d.core and not self.restricted(d,x['code'],x['name'])]

    def restricted(self,d,c,name):
        docs,news,_=d.event_index
        if (c in d.m_flags or name in d.pick_risks or name in self.screen['veto'] or c in self.screen['veto']
                or any(x['risk'] or x['caution'] or x.get('warning') for x in
                       docs.get(name,[])+news.get(c,[]) if x['ts']>=self.screen['since'] or x['risk'])):
            self.warning.add(c)
        return c in self.warning or c in d.paused or bool(d.radar and c in d.radar.rejected)

    def reset(self):
        self.confirm.clear()
        self.highs.clear()
        review.gap(self.book.held)
        self.book.mark=None
        if self.book.pending:self.book.reject('시세 재연결')
        self.skipped+=len(self.watch)
        self.watch.clear()

    def tick(self,d,c,t,p,v,flow,q):
        a=self.book
        valid=bool(flow and q and q[2]>q[3]>0 and min(flow[3:5])>0)
        # Tape.hist holds the last trade of each second. Preserve intrasecond highs too.
        hist=self.highs.setdefault(c,{})
        hist[t]=max(p,hist.get(t,0))
        if len(hist)>210:
            for old in list(hist)[:50]:del hist[old]
        if c in self.confirm:
            first,_,line=self.confirm[c]
            if t>=first and (p<=line or not valid or q[3]<line):self.confirm.pop(c,None)
        w=self.watch.get(c)
        if w and valid:
            if not w.get('ask') and 0<t-w['signal']<=5:
                w.update(ask=q[2],buy=t)
            elif w.get('buy') and 60<=t-w['buy']<=65:
                net=round(10000*(q[3]/w['ask']-1))-30
                group=self.follow[w['bucket']]
                group[0]+=1
                group[1]+=int(q[3]*1000>w['ask']*1003)
                group[2]+=net
                del self.watch[c]
        h=a.held
        if h and h['code']==c and t>h['buy'] and (not valid or flow[4]<h['qty']):
            review.gap(h)
        if h and h['code']==c and t>h['buy'] and valid:
            bid=q[3]
            a.mark=[t,bid,h['qty']*bid-h['cost']]
            if flow[4]>=h['qty']:review.observe(h.get('review'),t,a.mark[2])
            if h.get('decision'):
                a.settle(t,bid,flow[4])
                if a.held is None and h.get('review'):
                    sale=a.events[-1]
                    review.settle(h['review'],h['price'],bid,h['qty'],sale['pnl'])
                    sale.update(review=dict(h['review']),proof=h['proof'])
                return
            h['high']=max(h['high'],bid)
            if bid<=h['stop']:a.decide(t,'돌파 실패')
            elif bid>=h['target']:a.decide(t,'비용 후 목표 도달')
            elif t>=self.end-20 or t-h['buy']>=600:a.decide(t,'시간 종료')
            elif self.restricted(d,c,h['name']):a.decide(t,'주의 공시·뉴스')
            elif h['high']>=h['breakeven']+h['netRisk'] and bid<=h['high']-h['netRisk']:
                a.decide(t,'고점 이탈')
            return
        r=a.pending
        if not r or r['code']!=c or t<=r['signal']:return
        if t-r['signal']>5 or t>=self.end-20:return a.reject('시간 만료')
        if not valid:return
        ask,bid=q[2:4]
        if self.paused or self.restricted(d,c,r['name']):return a.reject('자료·위험 제한')
        if (bid<r['line'] or p<=r['line'] or ask>r['line']*1.008 or ask*1000>bid*1002
                or flow[0]<100 or q[0]<=0 or p<q[0] or not 1<=q[6]<15):
            return a.reject('돌파·호가 재확인 실패')
        be=(ask*1003+999)//1000
        risk=be-r['stop']
        a.enter(dict(r,review=dict(r.get('review') or {}),breakeven=be,netRisk=risk,target=be+2*risk),t,ask,flow[3])
        if a.held:a.events[-1].update(proof=r['proof'],target=a.held['target'],line=r['line'])

    def assess(self,d,c,t,row):
        h=d.tapes[c].hist
        if not h or not 0<=t-h[-1][0]<=1:return '체결 대기'
        sec,p,_,flow,q=h[-1]
        self.checked.add(c)
        row.update(price=p,sec=sec,day=q[6] if q else None)
        if self.restricted(d,c,row['name']):return '주의·정정·구독 제한'
        if not flow or not q or not q[2]>q[3]>0 or q[0]<=0:return '호가·체결 대기'
        if not 1<=q[6]<15 or p<=q[0]:return '당일 상승·평균가 대기'
        recent=[x for x in h if sec-x[0]<=64]
        if len(recent)<20 or any(y[0]-x[0]>5 for x,y in zip(recent,recent[1:])):return '연속 체결 대기'
        def ago(s):
            return next((x for x in reversed(recent) if s<=sec-x[0]<=s+4),None)
        x,y,z=ago(10),ago(30),ago(60)
        if not (x and y and z and x[3] and y[4] and z[4]):return '60초 자료 대기'
        sell,buy=flow[1]-x[3][1],flow[2]-x[3][2]
        value,prev=q[4]-y[4][4],y[4][4]-z[4][4]
        move=100*(p/y[1]-1)
        if min(sell,buy)<0 or buy+sell<=0 or prev<=0:return '수급 표본 대기'
        share=100*buy/(buy+sell)
        row.update(move=round(move,3),share=round(share,1),strength=flow[0],value=value,
                   ratio=round(value/prev,2),spread=round(100*(q[2]/q[3]-1),3))
        if not .4-1e-9<=move<=2+1e-9:return '30초 상승폭 대기' if move<.4 else '추격 제외'
        if value<30000000 or value*2<prev*3:return '거래대금 가속 대기'
        if share<60 or flow[0]<100:return '매수세 대기'
        if q[2]*1000>q[3]*1002:return '호가 차이 초과'
        old=self.confirm.get(c)
        if not old or sec-old[1]>1:
            line=max(self.highs.get(c,{}).get(r[0],r[1]) for r in recent[:-1] if sec-r[0]<=60)
            old=(sec,sec,line)
        first,_,line=old
        row['line']=line
        if p<=line or q[3]<line:return '직전 고점 돌파 대기'
        if q[2]>line*1.008:return '돌파 후 추격 제외'
        self.confirm[c]=(first,sec,line)
        if sec-first<3:return f'돌파 유지 {sec-first}/3초'
        return '돌파 확인'

    def sample(self,d,t):
        a=self.book
        self.last=t
        self.paused=not d.kfund or d.kfund.get('fallback') or d.kfund.get('amount')!=a.capital
        if self.last>=self.end-1 and self.watch:
            self.skipped+=len(self.watch)
            self.watch.clear()
        if self.paused and a.pending:a.reject('원금 확인 보류')
        if not self.screen or self.paused:
            self.status='원금 확인 보류' if self.paused else '장전 확정 자료 없음'
            return
        if not (self.screen['feeds'] or self.screen['us'] or self.screen['names'] or self.screen['codes']):
            self.status='장전 정보 미수신 · 매매 보류'
            return
        if a.pending and t-a.pending['signal']>5:a.reject('후속 호가 만료')
        if a.held and t>=self.end-20:a.decide(t,'구간 종료')
        for c,w in list(self.watch.items()):
            if t>w.get('buy',w['signal'])+(65 if 'buy' in w else 5):
                del self.watch[c]
                self.skipped+=1
        rows=[]
        blocked=('신규 진입 종료' if t>=self.end-65 else '구간 손실 제한' if a.balance*100<=a.capital*99 else
                 '구간 6회 제한' if a.n>=6 else '한 종목 보유' if a.held else '매수 대기 중' if a.pending else '')
        for c,name in d.names.items():
            r=dict(code=c,name=name,proof=self.evidence(c,name))
            why=self.assess(d,c,t,r)
            if not why.startswith('돌파 유지') and why!='돌파 확인':self.confirm.pop(c,None)
            if why=='돌파 확인':
                self.confirm.pop(c,None)
                if t<self.end-1 and t-self.stamps.get(c,-1000)>=90:
                    self.stamps[c]=t
                    self.watch[c]=dict(signal=t,bucket='linked' if r['proof'] else 'excluded')
                if not r['proof']:why='장전 근거 없음'
                elif blocked:why=blocked
                elif t-a.cool.get(c,-1000)<300:why='재진입 대기'
                else:why='진입 가능'
                if why!='진입 가능':self.blocks[why]+=1
            r['why']=why
            rows.append(r)
        self.highs={c:v for c,v in self.highs.items() if c in d.tapes}
        self.confirm={c:v for c,v in self.confirm.items() if c in d.tapes}
        rows.sort(key=lambda r:(r['why']!='진입 가능',not r['proof'],-(r.get('move') or 0),r['code']))
        self.rows=rows
        self.status=blocked or ('장전 후보 감시' if any(r['proof'] for r in rows) else '장전 근거 일치 대기')
        if rows and rows[0]['why']=='진입 가능':
            r=rows[0]
            c=r['code']
            line=r['line']
            a.pending=dict(r,review=review.at_signal(d,c,t),signal=t,stop=max(1,int(line*.996)),regime=r['proof'][0]['src'],again=c in a.cool)
            self.signals.append(dict(a.pending))
            a.last=self.status='다음 호가 대기'
            self.confirm.pop(c,None)

    def view(self,d,t,full):
        a=self.book
        focus=a.held or a.pending or next((r for r in self.rows if r['proof']),None)
        tape=d.tapes.get(focus['code']) if focus else None
        s=self.screen or {}
        return dict(version=VERSION,part=self.part,day=self.day,error=self.error,sec=self.last,
                    frozen=s.get('frozen'),us=s.get('us'),rebuilt=s.get('rebuilt',[]),feeds=s.get('feeds',[]),missing=s.get('missing',[]),
                    screen=s if full else None,capital=a.capital,account=a.view(t,full),state=self.status,
                    watched=len(self.checked),matched=sum(bool(r['proof']) for r in self.rows),
                    count=len(self.signals),signals=self.signals if full else [],blocks=dict(self.blocks),
                    rows=self.rows if full else self.rows[:5],seen=len(self.rows),
                    seed=[r for r in s.get('seed',[]) if r['code'] not in d.names][:5],
                    focus=focus,bars=bars(tape.hist,self.highs.get(focus['code'],{})) if tape else [],
                    movers=self.movers if full else self.movers[:5],follow=self.follow,
                    sales=[x for x in a.events if 'pnl' in x],
                    pending=len(self.watch),skipped=self.skipped)
