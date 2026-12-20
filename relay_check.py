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
        e = c.Engine(now-60,now+90)
        book = c.book_update({},day,"am",dict(e.result(),relay=relay.config),False,now)
        async def fixture(route):
            url = route.request.url
            if "abc20.json" in url:
                await route.fulfill(json=book,headers={"Access-Control-Allow-Origin":"*"})
            elif "data.json" in url:
                await route.fulfill(json={"items":[]})
            elif url.endswith("/abc-push.js"):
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
            await stream.send(tx,"broadcast",dict(type="broadcast",event="frame",
                              payload=relay.queue.get_nowait()),"f",topic)
            await stream.reply(tx,"f")
            await asyncio.sleep(.15)
            if ("실시간" in await page.inner_text("#modeq") and
                "삼성전자" in await page.inner_text("#livealert") and
                "수집기 수신" in await page.inner_text("#timelast") and
                "+" in await page.inner_text("#legendq")):
                print("PASS mobile chart and alert through Supabase",flush=True)
                await browser.close()
                return
        raise RuntimeError("Mobile chart did not receive verified frames")

if __name__ == "__main__":
    asyncio.run(check())
