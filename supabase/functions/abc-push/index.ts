import postgres from "npm:postgres@3.4.7";
import webpush from "npm:web-push@3.6.7";
const db=postgres(Deno.env.get("SUPABASE_DB_URL")!,{prepare:false,max:1,idle_timeout:10,connect_timeout:5});
const origin="https://thdndpk-svg.github.io";
const reply=(v:unknown,status=200)=>Response.json(v,{status,headers:{
 "Access-Control-Allow-Origin":origin,"Access-Control-Allow-Headers":"content-type,apikey",
 "Access-Control-Allow-Methods":"POST, OPTIONS","Cache-Control":"no-store"}});
const enc=new TextEncoder();
const hash=async(s:string)=>Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256",enc.encode(s))),n=>n.toString(16).padStart(2,"0")).join("");
const bytes=(s:string)=>Uint8Array.from(atob(s),x=>x.charCodeAt(0));
const valid=(sub:any)=>/^https:\/\/fcm\.googleapis\.com\/(?:fcm|wp)\/send\/[A-Za-z0-9_:\-]{10,1024}$/.test(sub?.endpoint)&&
 /^[\w-]{87}$/.test(sub?.keys?.p256dh)&&/^[\w-]{22}$/.test(sub?.keys?.auth);
async function vapid(){
 const [config]=await db`select vapid from abc_push.settings where id=1`;
 if(config.vapid)return config.vapid;
 const keys=webpush.generateVAPIDKeys();
 const [saved]=await db`update abc_push.settings set vapid=coalesce(vapid,${db.json(keys)}) where id=1 returning vapid`;
 return saved.vapid;
}
function details(sub:any,keys:any,payload:any){
 return webpush.generateRequestDetails(sub,JSON.stringify(payload),{TTL:20,urgency:"high",
 vapidDetails:{subject:origin+"/k-stock-force-tracker/",publicKey:keys.publicKey,privateKey:keys.privateKey}});
}
async function deliver(sub:any,payload:any){
 if(!valid(sub))throw Error();
 const req=details(sub,await vapid(),payload);
 const result=await fetch(sub.endpoint,{method:"POST",headers:req.headers,body:new Uint8Array(req.body),
 redirect:"error",signal:AbortSignal.timeout(5000)});
 await result.body?.cancel();
 if(result.status===410||result.status===404)
  await db`delete from abc_push.device where subscription->>'endpoint'=${sub.endpoint}`;
 return result.status;
}
let cached:{day:string,at:number,key:CryptoKey}|undefined;
async function signed(x:any){
 if(typeof x.msg!=="string"||typeof x.sig!=="string"||x.msg.length>10000)return null;
 const m=JSON.parse(x.msg),now=Date.now(),day=new Date(now+32400000).toISOString().slice(0,10);
 if(m.day!==day||!Number.isSafeInteger(m.sec)||Math.abs(now-m.sec*1000)>12000)return null;
 if(!cached||cached.day!==day||now-cached.at>60000){
 const resp=await fetch("https://raw.githubusercontent.com/thdndpk-svg/k-stock-force-tracker/abc20-results-20261221/abc20.json?v="+Math.floor(now/10000),{redirect:"error",signal:AbortSignal.timeout(4000)});
 if(!resp.ok)throw Error();
 const d=(await resp.json())[day];
 if(!d?.relay?.verify||d.closed)throw Error();
 cached={day,at:now,key:await crypto.subtle.importKey("spki",bytes(d.relay.verify),{name:"ECDSA",namedCurve:"P-256"},false,["verify"])};
 }
 if(!await crypto.subtle.verify({name:"ECDSA",hash:"SHA-256"},cached.key,bytes(x.sig),enc.encode(x.msg)))return null;
 return m;
}
function paperMessage(o:any){
 const won=(n:number)=>n.toLocaleString("ko-KR")+"원";
 const sign=(n:number)=>n>0?"+":"";
 const pct=(n:number,d:number)=>sign(n)+(100*n/d).toFixed(2)+"%";
 const sale=o.side==="sell";
 const tm=new Date(o.at*1000+32400000).toISOString().slice(11,19);
 const title=o.strategy+"형 모의"+(sale?"매도":"매수")+" · "+o.name+" "+o.qty+"주";
 const body=sale?
  "순손익 "+sign(o.pnl)+won(o.pnl)+" ("+pct(o.pnl,o.cost)+") · "+won(o.buy)+" → "+won(o.sell)+"\n계좌 누적 "+pct(o.balance-(o.capital??100000),o.capital??100000)+" · "+tm+" · 1분":
  "주당 "+won(o.buy)+" · 비용 포함 "+won(o.cost)+"\n"+tm+" · "+won(o.capital??100000)+" 기준 · 1분 보유";
 return {title,body,tag:["paper",o.entry,o.strategy,o.code,o.side].join("-")};
}
async function paperDelivery(m:any,sub:any){
 let count=0;
 for(const o of m.orders){
  if(!["buy","sell"].includes(o.side)||!["A","B","C"].includes(o.strategy)||
     !Number.isSafeInteger(o.at)||o.at>m.sec||m.sec-o.at>5)continue;
  const payload=paperMessage(o);
  const id=payload.tag,receipt=crypto.randomUUID(),digest=await hash(receipt);
  const claimed=await db`insert into abc_push.delivery(event_id,state,receipt_hash,detected_ms,source_kind)
   values(${id},'pending',${digest},${o.at*1000},${o.side}) on conflict do nothing returning event_id`;
  if(!claimed.length)continue;
  const sent=Date.now();
  let status=0;
  try{status=await deliver(sub,{...payload,receipt})}catch{}
  await db`update abc_push.delivery set state=${String(status)},sent_ms=${sent} where event_id=${id}`;
  if(status>=200&&status<300)count++;
 }
 return reply({state:"processed",count});
}
async function signal(x:any){
 const m=await signed(x);
 if(!m)return reply({error:"signature"},403);
 const [device]=await db`select subscription from abc_push.device where id=1`;
 if(!device)return reply({state:"unregistered"});
 if(Array.isArray(m.orders))return paperDelivery(m,device.subscription);
 if(!Array.isArray(m.recent))return reply({},400);
 let count=0;
 for(const [sec,sector,types,lead,follow] of m.recent){
 const kinds=types.split("+");
 if(sec!==m.sec||!(kinds.includes("A")||kinds.includes("C")))continue;
 const id=sec+"-"+follow;
 const receipt=crypto.randomUUID();
 const digest=await hash(receipt);
 const det=m.detected?.[follow];
 const detected=Number.isSafeInteger(det)&&Math.abs(det-sec*1000)<3000?det:null;
 const kind=sector.includes("무기한↑")?"perp":sector.includes("선물↑")?"cme":sector.includes("미국 반응")?"us":"abc";
 const claimed=await db`insert into abc_push.delivery(event_id,state,receipt_hash,detected_ms,source_kind) values(${id},'pending',${digest},${detected},${kind}) on conflict do nothing returning event_id`;
 if(!claimed.length)continue;
 const type=kinds.includes("C")?"C":"A";
 const tm=new Date(sec*1000+32400000).toISOString().slice(11,19);
 let status=0;
 const sent=Date.now();
 try{status=await deliver(device.subscription,{receipt,title:follow+" 포착 · "+type+"형",body:sector+" · "+lead+" → "+follow+" · "+tm+" KST · 모의검증",tag:id})}catch{}
 await db`update abc_push.delivery set state=${String(status)},sent_ms=${sent} where event_id=${id}`;
 if(status>=200&&status<300)count++;
 }
 return reply({state:"processed",count});
}
// Virtual capital only. A trading day's budget cannot be changed after 08:30 KST.
async function capital(save?:number){
 const days=["2026-12-23","2026-12-24","2026-12-28","2026-12-29","2026-12-30",
 "2027-01-04","2027-01-05","2027-01-06","2027-01-07","2027-01-08","2027-01-11",
 "2027-01-12","2027-01-13","2027-01-14","2027-01-15","2027-01-18","2027-01-19","2027-01-20"];
 const earliest=new Date(Date.now()+(9*60+24*60-510)*60000).toISOString().slice(0,10);
 const next=days.find(d=>d>=earliest);
 if(save!==undefined){
  if(!next||!Number.isSafeInteger(save)||save<1||save>1e10)return reply({},400);
  const changed=await db`insert into abc_push.paper_capital(effective,amount)
   select ${next}::date,${save}::bigint where (clock_timestamp() at time zone 'Asia/Seoul')<${next}::date+time '08:30'
   on conflict(effective) do update set amount=excluded.amount returning amount`;
  if(!changed.length)return reply({},409);
 }
 const rows=await db`select effective::text as day,amount::bigint as amount from abc_push.paper_capital order by effective`;
 return reply({next:next??null,plans:rows.map(r=>[r.day,Number(r.amount)])});
}
Deno.serve(async req=>{
 if(req.method==="OPTIONS")return reply({});
 if(req.method!=="POST"||Number(req.headers.get("content-length"))>16000)return reply({},400);
 try{
 const raw=await req.text();if(raw.length>16000)return reply({},400);
 const x=JSON.parse(raw);
 if(x.op==="paperBudget")return await capital();
 if(x.op==="receipt"){
 if(req.headers.get("origin")!==origin||typeof x.receipt!=="string"||!/^([a-f0-9-]{36})$/.test(x.receipt))return reply({},403);
 const now=Date.now();
 if(!Number.isSafeInteger(x.rx)||Math.abs(now-x.rx)>300000||
 (x.shown!==null&&(!Number.isSafeInteger(x.shown)||x.shown<x.rx||x.shown-x.rx>60000)))return reply({},400);
 const digest=await hash(x.receipt);
 await db`update abc_push.delivery set phone_ms=${x.rx},shown_ms=${x.shown},ack_at=now(),receipt_hash=null
 where receipt_hash=${digest} and ack_at is null and coalesce(to_timestamp(sent_ms/1000.0),created)>now()-interval '5 minutes'`;
 return reply({ok:true});
 }
 if(x.op==="signal")return await signal(x);
 if(x.op==="key"){
 const k=await vapid();
 // Exercise encryption with a disposable public key, without contacting a push service.
 const dummy=webpush.generateVAPIDKeys();
 const check=details({endpoint:"https://fcm.googleapis.com/fcm/send/abc20-test-device",keys:{p256dh:dummy.publicKey,auth:dummy.privateKey.slice(0,22)}},k,{test:true});
 if(!check.body.length)throw Error();
 return reply({publicKey:k.publicKey});
 }
 if(req.headers.get("origin")!==origin||!/^([a-f0-9]{64})$/.test(x.owner))return reply({},403);
 const owner=await hash(x.owner);
 if(x.op==="register"){
 if(!valid(x.sub))return reply({error:"chrome"},400);
 const invite=await hash(String(x.invite||""));
 const sub={endpoint:x.sub.endpoint,keys:{auth:x.sub.keys.auth,p256dh:x.sub.keys.p256dh}};
 const done=await db.begin(async tx=>{
 const ok=await tx`update abc_push.settings set owner_hash=${owner} where id=1 and (owner_hash=${owner} or (owner_hash is null and invite_hash=${invite})) returning id`;
 if(!ok.length)return false;
 await tx`insert into abc_push.device(id,subscription) values(1,${tx.json(sub)}) on conflict(id) do update set subscription=excluded.subscription,updated=now()`;
 return true;
 });
 return done?reply({ok:true}):reply({},403);
 }
 const [ok]=await db`select 1 from abc_push.settings where owner_hash=${owner} and id=1`;
 if(!ok)return reply({},403);
 if(x.op==="saveBudget"&&Number.isSafeInteger(x.amount))return await capital(x.amount);
 // Rebuild only the two known demonstration payloads for their paired recipient.
 if(x.op==="recoverDemo"){
 const rows=await db`select event_id,phone_ms,sent_ms from abc_push.delivery
 where encode(sha256(convert_to(event_id,'UTF8')),'hex') in ('142ec06c2f72822e4236532e1a6ecae4d4bc32caaaf5c0869aa6c3d4634bbde2','ef8082be2a323546bd6cb47b20d002fbd9201f62ebc75aeb84d83a3f45ab3882')
 and source_kind='test' and shown_ms is not null and phone_ms is not null
 and exists(select 1 from abc_push.device where id=1 and updated<to_timestamp(sent_ms/1000.0))`;
 return reply({items:rows.map(r=>{
 const side=r.event_id.endsWith('-buy')?'buy':'sell';
 const p=paperMessage({strategy:'A',side,name:'삼성전자',qty:3,buy:30000,cost:90270,sell:31000,pnl:2730,balance:102730,at:Math.floor(Number(r.sent_ms)/1000)});
 return {id:r.event_id,rx:Number(r.phone_ms),title:'[시험] '+p.title,body:p.body};
 })});
 }
 if(x.op==="remove"){
 await db.begin(async tx=>{
 const rows=await tx`update abc_push.settings set owner_hash=null where owner_hash=${owner} returning id`;
 if(rows.length)await tx`delete from abc_push.device where id=1`;
 });
 return reply({ok:true});
 }
 if(x.op==="test"){
 const [d]=await db`update abc_push.device set last_test=now() where id=1 and (last_test is null or last_test<now()-interval '15 seconds') and exists(select 1 from abc_push.settings where owner_hash=${owner}) returning subscription`;
 if(!d)return reply({},429);
 const receipt=crypto.randomUUID(),id="test-"+crypto.randomUUID(),digest=await hash(receipt);
 await db`insert into abc_push.delivery(event_id,state,receipt_hash,source_kind) values(${id},'pending',${digest},'test')`;
 const sent=Date.now();
 let code=0;
 try{code=await deliver(d.subscription,{receipt,title:"SB STOCK · 시험 알림",body:"A형·C형 후발주 알림이 연결됐어요. 실제 신호가 아닙니다.",tag:"test"});}finally{
 await db`update abc_push.delivery set state=${String(code)},sent_ms=${sent} where event_id=${id}`;
 }
 return reply({ok:code>=200&&code<300},code>=200&&code<300?200:502);
 }
 return reply({},400);
 }catch{return reply({error:"unavailable"},503)}
});
