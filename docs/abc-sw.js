self.addEventListener('install',event=>event.waitUntil(self.skipWaiting()));
self.addEventListener('activate',event=>event.waitUntil(self.clients.claim()));
async function confirmReceipt(receipt,rx,shown){
 const body=JSON.stringify({op:'receipt',receipt,rx,shown});
 for(let i=0;i<2;i++){
  try{
   const res=await fetch('https://glrztfhxrwrsljhibaps.supabase.co/functions/v1/abc-push',{
    method:'POST',headers:{'Content-Type':'application/json'},credentials:'omit',redirect:'error',
    referrerPolicy:'no-referrer',body,signal:AbortSignal.timeout(4500)});
   if(res.ok||res.status<500)return;
  }catch{}
 }
}
const inbox='abc-paper-notices-v1';
async function remember(n){
 const cache=await caches.open(inbox);
 const key=new URL('./.notice/'+n.id,self.registration.scope).href;
 await cache.put(key,new Response(JSON.stringify(n),{headers:{'Content-Type':'application/json'}}));
 const keys=await cache.keys();
 await Promise.all(keys.slice(0,Math.max(0,keys.length-50)).map(k=>cache.delete(k)));
}
self.addEventListener('push',event=>{
 const rx=Date.now();
 let p={};
 try{p=event.data.json()||{}}catch{}
 const n={id:crypto.randomUUID(),rx,title:String(p.title||'SB STOCK'),body:String(p.body||'ABC 모의검증 화면을 확인하세요.')};
 event.waitUntil(remember(n).then(async()=>{
  const windows=await self.clients.matchAll({type:'window',includeUncontrolled:true});
  for(const w of windows)if(w.url.startsWith(self.registration.scope))w.postMessage({type:'abc-inbox',notice:n});
 }).catch(()=>{}));
 event.waitUntil((async()=>{
  let shown=null;
  try{
   await self.registration.showNotification(n.title,{
    body:n.body,tag:p.tag||'abc',lang:'ko',data:{id:n.id,rx},
    vibrate:[180,100,180],renotify:true
   });
   shown=Date.now();
  }finally{
   if(p.receipt)await confirmReceipt(p.receipt,rx,shown);
  }
 })());
});
self.addEventListener('notificationclick',event=>{
 const item=event.notification;
 const n={id:item.data?.id||crypto.randomUUID(),rx:item.data?.rx||item.timestamp||Date.now(),title:item.title,body:item.body};
 item.close();
 event.waitUntil((async()=>{
 const target=new URL('./',self.registration.scope);
 target.searchParams.set('abcNotice',n.id);
 target.hash='abc20';
 const [windows]=await Promise.all([self.clients.matchAll({type:'window',includeUncontrolled:true}),remember(n).catch(()=>{})]);
 const ours=windows.filter(w=>w.url.startsWith(self.registration.scope));
 const existing=ours.find(w=>w.focused)||ours[0];
 if(existing){
  try{
   await existing.focus().catch(()=>{});
   const handled=await new Promise(resolve=>{
    const ch=new MessageChannel();
    const timer=setTimeout(()=>{ch.port1.close();resolve(false)},800);
    ch.port1.onmessage=e=>{clearTimeout(timer);ch.port1.close();resolve(e.data===n.id)};
    existing.postMessage({type:'abc-open',notice:n},[ch.port2]);
   });
   if(handled)return;
   const next=await existing.navigate(target.href);
   if(next)return;
  }catch{}
 }
 await self.clients.openWindow(target.href);
 })());
});
