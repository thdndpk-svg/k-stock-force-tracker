"""Read-only market monitor. No brokerage keys, orders, AI calls or push tests."""
from datetime import datetime
import time
import json
import urllib.request
from cloud_abc import DAYS,KST,window
from abc_exit_lab import KEYS,seed_for

URL="https://thdndpk-svg.github.io/k-stock-force-tracker/#abc20"
DATA="https://raw.githubusercontent.com/thdndpk-svg/k-stock-force-tracker/abc20-results-20261221/"


def slot(now):
    day=datetime.fromtimestamp(now,KST).date().isoformat()
    if day not in DAYS[1:]:return None
    start,noon=window(day,"am")
    end=window(day,"pm")[1]
    if start+300<=now<noon-30:return day,"am",False
    if noon+300<=now<end-30:return day,"pm",False
    if end+240<=now<end+3600:return day,"pm",True


def validate(book,day,part,closed,now):
    d=book.get(day,{})
    rec=d.get('parts',{}).get(part,{})
    data=rec.get('data',{})
    if not data.get('received'):return 'missing-ticks'
    if closed and not d.get('closed'):return 'incomplete-close'
    if part=='pm' and not d.get('parts',{}).get('am',{}).get('closed'):return 'morning-not-closed'
    if not closed and now-d.get('published',0)>210:return 'stale-publish'
    age=(window(day,part)[1] if closed else now)-data.get('last_tick',0)
    if age>210:return 'stale-feed'
    if not data.get('ready') and now-window(day,part)[0]>900:return 'no-analysis'
    lab=data.get('lab15',{})
    if not lab.get('valid') or lab.get('errors'):return 'flow-data'
    rows=lab.get('accounts',{})
    if set(rows)!=set(KEYS):return 'accounts-missing'
    seed=seed_for(book,day,part,DAYS)
    for k,a in rows.items():
        if a['start']!=seed.get(k) or a['balance']<0 or not 0<=a['wins']<=a['n']:return 'ledger'
        if sum(a['reasons'].values())!=a['n']:return 'exit-count'
        if not a['n'] and a['balance']!=a['start']:return 'balance'
    return None


def get(name):
    with urllib.request.urlopen(DATA+name+'?check='+str(int(time.time())),timeout=12) as r:
        return json.load(r)


def mobile(day):
    from playwright.sync_api import sync_playwright
    with sync_playwright() as driver:
        browser=driver.chromium.launch(channel="chrome",headless=True)
        try:
            p=browser.new_page(viewport={"width":390,"height":844})
            p.goto(URL,wait_until="domcontentloaded",timeout=25000)
            p.wait_for_function("""day=>document.querySelector('#qday')?.value===day &&
             ['livestatus','labSource','budgetState'].every(id=>document.getElementById(id)?.textContent.includes('● 실시간'))""",arg=day,timeout=32000)
            prev=p.inner_text('#labSource')
            p.wait_for_function("""prev=>{const s=document.querySelector('#labSource').textContent;
              return s!==prev&&s.includes('● 실시간')}""",arg=prev,timeout=12000)
            return p.evaluate("""()=>{
              const rows=[...document.querySelectorAll('#rankRows button')];
              const grid=document.querySelectorAll('#labGrid button');
              if(grid.length!==15||rows.length!==15||new Set(rows.map(b=>b.dataset.key)).size!==15)return 'mobile-grid';
              if(!document.querySelector('#budgetState').textContent.includes('● 실시간'))return 'paper-live';
              let last=Infinity,prevRank=0,ended=false;
              for(const [i,b] of rows.entries()){
                const pct=b.querySelector('b');
                if(!pct){ended=true;continue}
                const value=parseFloat(pct.textContent);
                const rank=Number(b.querySelector('strong').textContent);
                if(ended||!Number.isFinite(value)||value>last||rank<1||rank<prevRank||rank>i+1)return 'rank-order';
                if(i===0&&!document.querySelector('#rankSummary').textContent.includes(pct.textContent))return 'top-return';
                last=value;prevRank=rank;
              }
              return null;
            }""")
        finally:browser.close()


def check_paper(tape,day,part,now):
    start,end=window(day,part)
    if now>=end and not tape.get('closed'):return 'paper-unclosed'
    if min(end,now)-(tape.get('asof') or 0)>210:return 'paper-stale'
    if part!='am':return
    desk=tape.get('desk') or {}
    h=desk.get('preopen') or {}
    if h.get('reason') or h.get('version')!=1:return 'H-unavailable'
    if not 0<h.get('stamp',0)<=h.get('frozen',0)<start:return 'H-time'
    rows=h.get('rows',[])
    n=h.get('top',0)
    codes={r['code'] for r in rows[:n]}
    if not n or n!=min(5,len(rows)) or len(codes)!=n:return 'H-rank'
    if codes.intersection(tape.get('rejected',[])):return 'H-rejected'
    if not any(r.get('seen') for r in rows[:n]):return 'H-no-quotes'
    capital=tape.get('fund',{}).get('amount',100000)
    for key in ('topAccount','all'):
        a=h.get(key) or {}
        if a.get('base')!=capital or not 0<=a['wins']<=a['count']<=a['buys']<=a['signals']:
            return 'H-account'
        if key=='topAccount' and any(x['code'] not in codes for x in a['trades']):return 'H-universe'
        if not a['held'] and a['cash']!=capital+a['real']:return 'H-balance'
        if a['held'] and now>=end:return 'H-unsettled'
        if any(x.get('exit') and not x['signal']<x['entry']<x['exit'] for x in a['trades']):
            return 'H-fill-order'


def check(now):
    interval=slot(now)
    if not interval:return None
    day,part,closed=interval
    book=get('abc20.json')
    issue=validate(book,day,part,closed,now)
    if issue:return issue
    tape=get(f'abc-budget-{day}-{part}.json')
    issue=check_paper(tape,day,part,now)
    if issue:return issue
    if not closed:return mobile(day)
    for half in ('am','pm'):
        tape=get(f'abc-budget-{day}-{half}.json')
        if half=='am':
            issue=check_paper(tape,day,half,now)
            if issue:return issue
        if not tape.get('closed') or 'exit15' not in tape:return 'audit-incomplete'
        from abc_budget import paper_orders
        rows=book[day]['parts'][half]['data']['lab15']['accounts']
        for k in 'ABC':
            a=rows[k+'1']
            balance,orders=paper_orders(tape,k,a['start'])
            if balance is not None and (balance!=a['balance'] or len(orders)//2!=a['n']):return 'paper-mismatch'
    return None


def run():
    for retry in range(2):
        try:issue=check(int(time.time()))
        except Exception as exc:issue='check-'+type(exc).__name__
        if not issue:
            print('ABC health OK or outside session')
            return
        print('ABC check',issue,flush=True)
        if not retry:time.sleep(45)
    raise SystemExit('ABC persistent fault: '+issue)


if __name__=='__main__':run()
