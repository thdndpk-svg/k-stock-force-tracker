(()=>{
 const el=id=>document.getElementById(id),stat=el('push-status'),on=el('push-on'),off=el('push-off'),test=el('push-test'),pin=el('push-pin');
 const url='https://glrztfhxrwrsljhibaps.supabase.co/functions/v1/abc-push';
 let owner=localStorage.getItem('abc-device')||'',reg,key,working=false;
 const api=async(op,args={})=>{
 const res=await fetch(url,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({op,owner,...args}),signal:AbortSignal.timeout(12000)});
 if(!res.ok)throw Error(res.status===403?'등록 코드 또는 기존 기기를 확인해 주세요.':res.status===429?'15초 뒤에 다시 시도해 주세요.':res.status===400?'안드로이드 Chrome에서 열어 주세요.':'서버 연결 실패 · 다시 시도해 주세요.');
 return res.json();
 };
 const mode=enabled=>{
 on.hidden=pin.hidden=enabled;off.hidden=test.hidden=!enabled;
 if(!enabled&&localStorage.getItem('abc-enabled'))off.hidden=false;
 };
 const task=fn=>async()=>{
 if(working)return;
 working=true;on.disabled=off.disabled=test.disabled=true;
 try{await fn()}catch(e){stat.textContent=e.message||'연결 실패'}
 finally{working=false;on.disabled=off.disabled=test.disabled=false}
 };
 if(!('serviceWorker' in navigator&&'PushManager' in window&&'Notification' in window&&window.isSecureContext)){
 stat.textContent='안드로이드 Chrome에서 앱 주소를 직접 열어 주세요.';on.hidden=pin.hidden=true;return;
 }
 async function setup(){
 reg=await navigator.serviceWorker.register('./abc-sw.js',{scope:'./',updateViaCache:'none'});
 reg=await navigator.serviceWorker.ready;
 await reg.update().catch(()=>{});
 }
 on.onclick=task(async()=>{
 const invite=pin.value.trim().toLowerCase();
 if(!owner&&!/^[0-9a-f]{16}$/.test(invite))throw Error('개인 등록 코드 16자리를 입력해 주세요.');
 if(await Notification.requestPermission()!=='granted')throw Error('Chrome 사이트 설정에서 알림을 허용해 주세요.');
 stat.textContent='등록 중…';
 await setup();
 if(!owner){
 owner=Array.from(crypto.getRandomValues(new Uint8Array(32)),n=>n.toString(16).padStart(2,'0')).join('');
 localStorage.setItem('abc-device',owner);
 }
 key=(await api('key')).publicKey;
 const appKey=Uint8Array.from(atob(key.replace(/-/g,'+').replace(/_/g,'/')+'='),c=>c.charCodeAt(0));
 const prev=await reg.pushManager.getSubscription();
 const sub=prev||await reg.pushManager.subscribe({userVisibleOnly:true,applicationServerKey:appKey});
 try{await api('register',{invite,sub:sub.toJSON()})}catch(e){if(!prev)await sub.unsubscribe();throw e}
 localStorage.setItem('abc-enabled','1');pin.value='';mode(true);
 stat.textContent='알림 켜짐 · 시험 알림을 눌러 확인하세요.';
 });
 test.onclick=task(async()=>{await api('test');stat.textContent='시험 알림 발송 접수 · 폰 알림창을 확인하세요.'});
 off.onclick=task(async()=>{
 await api('remove');
 localStorage.removeItem('abc-enabled');localStorage.removeItem('abc-device');owner='';mode(false);
 const r=await navigator.serviceWorker.getRegistration('./');
 const sub=await r?.pushManager.getSubscription();if(sub)await sub.unsubscribe();
 stat.textContent='알림 꺼짐 · 서버 구독 정보 삭제 완료';
 });
 mode(false);
 if(owner&&localStorage.getItem('abc-enabled'))task(async()=>{
 await setup();const sub=await reg.pushManager.getSubscription();
 const ok=!!sub&&Notification.permission==='granted';mode(ok);
 stat.textContent=ok?'이 기기 알림 등록됨':'알림 권한을 확인하고 다시 등록하세요.';
 })();
})();
