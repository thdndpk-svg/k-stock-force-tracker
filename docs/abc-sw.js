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
self.addEventListener('push',event=>{
 const rx=Date.now();
 let p={};
 try{p=event.data.json()}catch{}
 event.waitUntil((async()=>{
  let shown=null;
  try{
   await self.registration.showNotification(p.title||'SB STOCK',{
    body:p.body||'ABC 모의검증 화면을 확인하세요.',tag:p.tag||'abc',lang:'ko',
    vibrate:[180,100,180],renotify:true
   });
   shown=Date.now();
  }finally{
   if(p.receipt)await confirmReceipt(p.receipt,rx,shown);
  }
 })());
});
self.addEventListener('notificationclick',event=>{
 event.notification.close();
 event.waitUntil((async()=>{
 const url=new URL('./#abc20',self.registration.scope).href;
 const windows=await self.clients.matchAll({type:'window',includeUncontrolled:true});
 const existing=windows.find(w=>w.url.startsWith(self.registration.scope));
 if(!existing)return self.clients.openWindow(url);
 await existing.focus();
 if(existing.url!==url)await existing.navigate(url);
 })());
});
