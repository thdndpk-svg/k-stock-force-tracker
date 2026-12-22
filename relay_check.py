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
        day = c.DAYS[0]  # The relay emits the timing sample only on the original test date.
        capital = 100123
        fund = dict(since=day, amount=capital)
        relay = stream.Relay(stream.endpoint(),day,list(c.NAMES))
        e = c.Engine(now-90,now+90)
        e.budget.fund=fund
        e.lab.seed=c.lab15.seed_for({},day,"am",c.DAYS,fund)
        e.budget.signal(now-57,"005930","AC")
        e.budget.trade("005930",now-56,9000)
        # The channel is ephemeral. No alert sender or paper publisher is started.
        symbol="005930"
        plan=dict(stamp=now,total=1,movers=1,eligible=1,excluded=[],picks=[
            dict(code=symbol,name="테스트",price=10025,sector="반도체",score=75,veto="",change=1,value=100000000)])
        radar=e.budget.radar=c.abc_radar.Radar(plan,capital)
        desk=e.budget.desk=c.momentum.Desk(now-306,e.end,"am",{symbol:"테스트"},radar,capital)
        # Warm up the opening range locally before the first frame.
        for j in range(306):
            p=10000 if j<300 else 10020
            v=2000*(j+1)
            t=now-305+j
            desk.trade(symbol,t,p,v,(120,v//5,v*4//5,10000,20000),
                       (9990,9900,p+5,p-5,v*10000,v//4,2))
            desk.sample(t,e.budget)
        assert desk.books[f"E{capital}"].position['signal']==now
        seen_buy=False
        seen_desk=False
        sent_at={}
        book = c.book_update({},day,"am",dict(e.result(),relay=relay.config,fund=fund),False,now)
        async def fixture(route):
            url = route.request.url
            if url.endswith("/abc-push"):
                assert route.request.post_data_json["op"]=="paperBudget"
                await route.fulfill(json=dict(plans=[[day,capital]],next=day),
                                    headers={"Access-Control-Allow-Origin":"*"})
            elif "abc20.json" in url:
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
            p=10020 if j<3 else 10250
            v=2000*(307+j)
            desk.trade(symbol,t,p,v,(120,v//5,v*4//5,10000,20000),
                       (9990,9900,p+5,p-5,v*10000,v//4,2))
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
            if not seen_desk and "-361" in await page.inner_text("#viewE"):
                assert "9주" in await page.inner_text("#viewE")
                assert await page.locator("#fundq").input_value()==str(capital)
                assert "100,123원" in await page.inner_text("#fastStamp")
                assert "11주" in trades
                # Replay the same signals at a different principal. Never save a test setting.
                await page.locator("#fundq").fill("50000")
                await page.locator("#fundform button[type=submit]").click(timeout=2000)
                assert "5주" in await page.inner_text("#budgetTrades")
                assert "9주" in await page.inner_text("#viewE")
                await page.locator("#fundq").fill(str(capital))
                await page.locator("#fundform button[type=submit]").click(timeout=2000)
                assert "11주" in await page.inner_text("#budgetTrades")
                for key in "DFGE":
                    button=page.locator("#view"+key)
                    await button.click(timeout=2000)
                    assert await button.get_attribute("aria-pressed")=="true"
                seen_desk=True
            if (seen_buy and seen_desk and "101,832원" in await page.inner_text("#deskDetail") and "매도 " in trades and "실현 +" in cards and "● 실시간" in await page.inner_text("#budgetState") and "실시간" in await page.inner_text("#modeq") and
                "삼성전자" in await page.inner_text("#livealert") and
                "수집기 수신" in await page.inner_text("#timelast") and
                "+" in await page.inner_text("#legendq") and
                await page.locator("#labGrid button").count()==15 and
                "+" in await page.inner_text("#rankSummary") and
                "실시간" in await page.inner_text("#labSource") and
                "+" in await page.inner_text("#labA1")):
                print("Paper exit visible within %.3fs of test broadcast" % (time.monotonic()-sent_at[e.budget.rows[0][5][0][0]]),flush=True)
                print("PASS mobile chart, alert, paper entry, valuation, exit and 15 strategy cells through Supabase",flush=True)
                assert seen_desk and "1,709원" in await page.inner_text("#viewE")
                assert "101,832원" in await page.inner_text("#deskDetail")
                assert "목표 도달" in await page.inner_text("#deskDetail")
                assert await page.locator("#paperCompare").evaluate("(e)=>e.scrollWidth<=e.clientWidth+1")
                print("PASS unified capital and ABC preview, four strategies, held quantity and net settlement",flush=True)
                await browser.close()
                return
        raise RuntimeError("Mobile chart did not receive verified frames")

if __name__ == "__main__":
    asyncio.run(check())
