"""Check the mobile dashboard on an isolated test topic. Never write to the paper book."""
import asyncio
import json
import secrets
import time
from pathlib import Path
from playwright.async_api import async_playwright
import abc_stream as stream
import cloud_abc as c

async def check():
    await stream.probe()
    public=await asyncio.to_thread(stream.push_request,{"op":"key"})
    assert len(public["publicKey"])==87
    print("Push server encryption check passed")
    topic = "realtime:check-" + secrets.token_hex(12)
    html = Path("docs/index.html").read_text().replace(stream.TOPIC, topic)
    # send() binds its default argument at import. Pass the test topic explicitly.
    from websockets.asyncio.client import connect
    async with async_playwright() as pw, connect(stream.endpoint(),open_timeout=10) as tx:
        await stream.send(tx,"phx_join",dict(config=dict(broadcast=dict(ack=True,self=False),
            presence=dict(enabled=False),postgres_changes=[],private=False)),"1",topic)
        await stream.reply(tx,"1")
        browser = await pw.chromium.launch(channel="chrome",headless=True)
        page = await browser.new_page(viewport=dict(width=390,height=844))
        now = int(time.time())
        day = c.DAYS[0]
        relay = stream.Relay(stream.endpoint(),day,list(c.NAMES))
        e = c.Engine(now-90,now+90)
        e.lab.seed=c.lab15.seed_for({},day,"am",c.DAYS)
        e.budget.signal(now-57,"005930","AC")
        e.budget.trade("005930",now-56,9000)
        seen_buy=False
        sent_at={}
        book = c.book_update({},day,"am",dict(e.result(),relay=relay.config),False,now)
        async def fixture(route):
            url = route.request.url
            if "abc20.json" in url:
                await route.fulfill(json=book,headers={"Access-Control-Allow-Origin":"*"})
            elif "data.json" in url:
                await route.fulfill(json={"items":[]})
            elif url.split("?")[0].endswith("/abc-push.js"):
                await route.fulfill(body=Path("docs/abc-push.js").read_text(),content_type="application/javascript")
            elif url.startswith("http://localhost/"):
                await route.fulfill(body=html,content_type="text/html")
            else:
                await route.abort()
        await page.route("**/*",fixture)
        await page.goto("http://localhost/#abc20")
        for j in range(10):
            await asyncio.sleep(1)
            t=int(time.time())
            for i,k in enumerate(c.NAMES):
                e.trade(k,t,10000+j*(i+1)*10,j+1,t)
            e.sample(t)
            e.recent=[(t,"반도체","A","삼성전자","SK하이닉스")]
            e.signal_times={(t,0):[t,0,t,t*1000,int(time.time()*1000)]}
            relay.sample(e,t)
            sent_at[t]=time.monotonic()
            await stream.send(tx,"broadcast",dict(type="broadcast",event="frame",
                              payload=relay.queue.get_nowait()),"f",topic)
            await stream.reply(tx,"f")
            await asyncio.sleep(.25)
            trades=await page.inner_text("#budgetTrades")
            cards=await page.inner_text("#budgetCards")
            if "● 실시간" in await page.inner_text("#budgetState") and "매수 " in trades and "보유 중" in trades and "평가 +" in cards:
                seen_buy=True
            if (seen_buy and "매도 " in trades and "실현 +" in cards and "● 실시간" in await page.inner_text("#budgetState") and "실시간" in await page.inner_text("#modeq") and
                "삼성전자" in await page.inner_text("#livealert") and
                "수집기 수신" in await page.inner_text("#timelast") and
                "+" in await page.inner_text("#legendq") and
                await page.locator("#labGrid button").count()==15 and
                "+" in await page.inner_text("#rankSummary") and
                "실시간" in await page.inner_text("#labSource") and
                "+" in await page.inner_text("#labA1")):
                print("Paper exit visible within %.3fs of test broadcast" % (time.monotonic()-sent_at[e.budget.rows[0][5][0][0]]),flush=True)
                print("PASS mobile chart, alert, paper entry, valuation, exit and 15 strategy cells through Supabase",flush=True)
                await browser.close()
                return
        raise RuntimeError("Mobile chart did not receive verified frames")

if __name__ == "__main__":
    asyncio.run(check())
