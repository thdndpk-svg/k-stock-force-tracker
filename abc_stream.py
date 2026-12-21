"""Public derived indicators only. Session signing key never leaves this process."""
import asyncio
import base64
import json
import re
import time
from pathlib import Path
from urllib.parse import urlencode

TOPIC="realtime:abc20-v1"

def endpoint():
    path=Path(__file__).with_name("abc_relay.json")
    if not path.exists(): return None
    cfg=json.loads(path.read_text())
    ref,key=cfg["ref"],cfg["publishable"]
    if not re.fullmatch("[a-z0-9]{20}",ref) or not re.fullmatch("sb_publishable_[a-zA-Z0-9_-]{12,120}",key):
        raise ValueError("Expected public project ref and publishable key only")
    return f"wss://{ref}.supabase.co/realtime/v1/websocket?"+urlencode(dict(apikey=key,vsn="1.0.0"))

def enc(data):
    return base64.b64encode(data).decode("ascii")

class Relay:
    def __init__(self,url,day,names):
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.hazmat.primitives.serialization import Encoding,PublicFormat
        self.key=ec.generate_private_key(ec.SECP256R1())
        self.config={"url":url,"verify":enc(self.key.public_key().public_bytes(Encoding.DER,PublicFormat.SubjectPublicKeyInfo))}
        self.day=day
        self.names=names
        self.base={}
        self.queue=asyncio.Queue(1)
        self.outbox=asyncio.Queue(32)
        self.alerts=None

    def sample(self,e,now):
        changes=[]
        for code in self.names:
            item=e.latest.get(code)
            if item is None or not 0<=now-item[0]<=2:
                changes.append(None)
                continue
            changes.append(round(100*(item[1]/self.base.setdefault(code,item[1])-1),5))
        data=dict(day=self.day,sec=now,sent=int(time.time()*1000),tick=e.last_tick,
                  equities=e.equities.snapshot(now),perps=e.perps.status(time.time()),overseas=e.us.status(now,self.names),changes=changes,timing=list(e.signal_times.values()) if self.day=="2026-12-21" else [],recent=[r for r in e.recent if now-r[0]<=12])
        if hasattr(e,'budget'):
            try:
                data['paper']=e.budget.frame(now,e.latest)
            except Exception as exc:
                print("Paper frame skipped",type(exc).__name__,flush=True)
        if getattr(e,'lab',None) and e.lab.seed is not None:
            try:data['lab15']=e.lab.live(e.budget.part,now)
            except Exception as exc:print('Exit comparison skipped',type(exc).__name__)
        packet=self.sign(data)
        if self.queue.full(): self.queue.get_nowait()
        self.queue.put_nowait(packet)
        targets=[]
        detected={}
        for t,sector,kinds,a,b,*why in data["recent"]:
            if t==now and {"A","C"}.intersection(kinds.split("+")):
                title=(why[0]+" · 미상승 · "+sector) if why and why[0] else sector
                targets.append([t,title,kinds,a,b])
                from cloud_abc import NAMES
                key=(t,list(NAMES.values()).index(a)) if a in NAMES.values() else None
                if key in e.signal_times:detected[b]=e.signal_times[key][-1]
        if targets:
            if self.outbox.full(): self.outbox.get_nowait()
            self.outbox.put_nowait((now,self.sign(dict(day=self.day,sec=now,detected=detected,recent=targets))))

        if self.alerts is not None:
            orders=self.alerts.events(e.budget,now)
            if orders:
                if self.outbox.full(): self.outbox.get_nowait()
                self.outbox.put_nowait((now,self.sign(dict(day=self.day,sec=now,orders=orders))))

    def sign(self,data):
        from cryptography.hazmat.primitives.asymmetric import ec,utils
        from cryptography.hazmat.primitives import hashes
        msg=json.dumps(data,ensure_ascii=False,separators=(",",":"))
        sig=self.key.sign(msg.encode(),ec.ECDSA(hashes.SHA256()))
        r,s=utils.decode_dss_signature(sig)
        return dict(msg=msg,sig=enc(r.to_bytes(32,"big")+s.to_bytes(32,"big")))

    async def notify(self):
        while True:
            sec,packet=await self.outbox.get()
            for i in range(2):
                if time.time()-sec>10: break
                try:
                    result=await asyncio.to_thread(push_request,dict(op="signal",**packet))
                    print("ABC push",result.get("state"),result.get("count",0),flush=True)
                    break
                except Exception as exc:
                    print("Push unavailable",type(exc).__name__,flush=True)
                    await asyncio.sleep(.5)

    async def run(self):
        from websockets.asyncio.client import connect
        while True:
            try:
                async with connect(self.config["url"],open_timeout=8,close_timeout=2,max_size=65536) as ws:
                    await join(ws)
                    print("ABC relay joined",flush=True)
                    heartbeat=time.monotonic()+20
                    while True:
                        if time.monotonic()>=heartbeat:
                            await send(ws,"heartbeat",{},"hb","phoenix")
                            heartbeat=time.monotonic()+20
                        try: packet=await asyncio.wait_for(self.queue.get(),1)
                        except asyncio.TimeoutError: continue
                        if time.time()-json.loads(packet["msg"])["sec"]>=2: continue
                        await asyncio.wait_for(send(ws,"broadcast",dict(type="broadcast",event="frame",payload=packet),"f"),5)
                        await reply(ws,"f")
            except Exception as exc:
                print("ABC relay retry",type(exc).__name__,flush=True)
                await asyncio.sleep(5)

async def send(ws,event,payload,ref,topic=TOPIC):
    await ws.send(json.dumps(dict(topic=topic,event=event,payload=payload,ref=ref)))

async def reply(ws,ref):
    async with asyncio.timeout(6):
        while True:
            r=json.loads(await ws.recv())
            if r["event"] in ("phx_error","phx_close"): raise RuntimeError("channel closed")
            if r["event"]=="phx_reply" and r["ref"]==ref:
                if r["payload"]["status"]!="ok": raise RuntimeError("relay rejected")
                return

async def join(ws):
    await send(ws,"phx_join",dict(config=dict(broadcast=dict(ack=True,self=False),
        presence=dict(enabled=False),postgres_changes=[],private=False)),"1")
    await reply(ws,"1")

async def probe():
    if not endpoint(): return
    from websockets.asyncio.client import connect
    import secrets
    async with connect(endpoint(),open_timeout=8) as rx,connect(endpoint(),open_timeout=8) as tx:
        await join(rx)
        await join(tx)
        nonce=secrets.token_hex(12)
        await send(tx,"broadcast",dict(type="broadcast",event="probe",payload={"test":nonce}),"2")
        await reply(tx,"2")
        async with asyncio.timeout(8):
            while True:
                data=json.loads(await rx.recv())
                if data.get("payload",{}).get("payload",{}).get("test")==nonce:
                    print("ABC relay loopback passed")
                    return

def push_request(body):
    import http.client
    conn=http.client.HTTPSConnection("glrztfhxrwrsljhibaps.supabase.co",timeout=8)
    try:
        conn.request("POST","/functions/v1/abc-push",json.dumps(body),{"Content-Type":"application/json"})
        response=conn.getresponse()
        if response.status!=200: raise RuntimeError(f"Push HTTP {response.status}")
        return json.loads(response.read())
    finally: conn.close()
