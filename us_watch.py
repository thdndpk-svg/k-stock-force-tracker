"""KIS US stock market data only. No trading or account operations."""
import asyncio,json,time,math
from datetime import datetime,timezone,timedelta
from collections import deque
KST=timezone(timedelta(hours=9))
TR='HDFSCNT0'
SYMBOLS=('MU','NVDA','AMD','AVGO','TSLA')
KEYS=[prefix+s for prefix in ('DNAS','RBAQ') for s in SYMBOLS]

async def subscribe(ws,token,keys):
    for key in keys:
        await ws.send(json.dumps(dict(header=dict(approval_key=token,custtype="P",tr_type="1",
            **{"content-type":"utf-8"}),body={"input":{"tr_id":TR,"tr_key":key}})))
        await asyncio.sleep(.1)

async def check():
    from websockets.asyncio.client import connect
    from cloud_abc import approval
    token,port=await asyncio.to_thread(approval)
    keys=['DNASMU','RBAQMU']
    async with connect(f'ws://ops.koreainvestment.com:{port}/tryitout',proxy=None,open_timeout=10,close_timeout=2) as ws:
        await subscribe(ws,token,keys)
        async with asyncio.timeout(14):
            while keys:
                raw=await ws.recv()
                if not raw.startswith('{'):continue
                m=json.loads(raw)
                if m['header']['tr_id']=='PINGPONG':
                    await ws.pong(raw.encode());continue
                key=m['header'].get('tr_key','').strip()
                if key in keys:
                    keys.remove(key)
                    code=str(m['body'].get('msg_cd',''))
                    print('US probe',key,'accepted' if m['body']['rt_cd']=='0' else 'rejected',
                          code if code.isalnum() and len(code)<12 else '')
if __name__=='__main__':
    import os
    print('IEX credentials configured',bool(os.getenv('APCA_API_KEY_ID') and os.getenv('APCA_API_SECRET_KEY')))
    asyncio.run(check())
