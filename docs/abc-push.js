(()=>{
 const el=id=>document.getElementById(id),box=el('noticeDialog'),detail=el('noticeDetail'),list=el('noticeList');
 const inbox='abc-paper-notices-v1';
 const url=new URL(location.href);
 const requested=url.searchParams.get('abcNotice');
 const time=rx=>new Date(rx).toLocaleString('ko-KR',{timeZone:'Asia/Seoul',hour12:false});
 const node=(tag,s)=>{const n=document.createElement(tag);n.textContent=s;return n};
 function select(n){
  detail.replaceChildren(node('strong',n.title),node('small',time(n.rx)+' 수신'),node('p',n.body));
  for(const b of list.children)b.setAttribute('aria-current',String(b.dataset.key===n.id));
  box.scrollTop=0;
 }
 let entries=[];
 async function refresh(){
  try{
   const cache=await caches.open(inbox);
   const rows=await Promise.all((await cache.keys()).map(async k=>(await cache.match(k))?.json()));
   entries=rows.filter(Boolean).sort((a,b)=>b.rx-a.rx);
   el('noticeButton').textContent='🔔 알림 내역'+(entries.length?' · '+entries.length:'');
   list.replaceChildren(...entries.map(n=>{
    const b=node('button',n.title);b.type='button';b.dataset.key=n.id;
    b.append(node('small',time(n.rx)));b.onclick=()=>select(n);return b;
   }));
  }catch{entries=[]}
 }
 async function openInbox(id){
  await refresh();
  if(!box.open)box.showModal();
  const n=id?entries.find(v=>v.id===id):entries[0];
  if(n)select(n);
  else detail.textContent=id?'이 알림은 기기에 남아 있지 않습니다.':'업데이트 후 받은 알림이 여기에 표시됩니다.';
 }
 el('noticeExample').onclick=()=>{
  detail.replaceChildren(node('strong','시험 예시 · A형 삼성전자 3주'),node('p','모의매수 30,000원 × 3주\n비용 포함 90,270원\n모의매도 31,000원 × 3주\n순손익 +2,730원 (+3.02%)\n10만 원 계좌 누적 +2.73%'));
  box.scrollTop=0;
 };
 el('noticeButton').onclick=()=>openInbox();
 el('noticeClose').onclick=()=>box.close();
 navigator.serviceWorker?.addEventListener('message',e=>{if(e.data?.type==='abc-inbox')refresh()});
 if(requested){
  url.searchParams.delete('abcNotice');history.replaceState(history.state,'',url);
  openInbox(requested);
 }else refresh();
})();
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
 await caches.delete('abc-paper-notices-v1').catch(()=>{});
 document.getElementById('noticeButton').textContent='🔔 알림 내역';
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
