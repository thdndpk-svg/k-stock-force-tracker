self.addEventListener('install',event=>event.waitUntil(self.skipWaiting()));
self.addEventListener('activate',event=>event.waitUntil(self.clients.claim()));
self.addEventListener('push',event=>{
 let p={};
 try{p=event.data.json()}catch{}
 event.waitUntil(self.registration.showNotification(p.title||'SB STOCK',{
 body:p.body||'ABC 모의검증 화면을 확인하세요.',tag:p.tag||'abc',lang:'ko',
 vibrate:[180,100,180],renotify:true
 }));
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
