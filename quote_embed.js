// Reuse the existing signed address lookup. Do not store private data or URL in GitHub.
function installQuoteEmbed({isAdmin, endpoint, notify}) {
  const menu=document.getElementById('quoteMenu'), view=document.getElementById('view-quote');
  if(!menu||!view||window.top!==window)return ()=>{};
  const frame=document.getElementById('quoteFrame'), status=document.getElementById('quoteFrameStatus');
  const fallback=document.getElementById('quoteFrameFallback'), retryButton=document.getElementById('quoteRetry');
  let address='', loading=false, ready=false, attempted=false, sequence=0, timeout=0, source=null, nonce='';
  const active=()=>view.classList.contains('active');
  // Use the authenticated embedded view on all devices. Direct access is only
  // an optional recovery path when browser restrictions prevent embedding.
  const mobile=()=>document.documentElement.dataset.layout!=='pc' &&
    (layoutIsMobile(1024)||window.matchMedia?.('(pointer: coarse)').matches===true);
  function reset(){
    lookup=null;++sequence;clearTimeout(timeout);loading=ready=attempted=false;address='';source=null;nonce='';
    frame.hidden=true;frame.style.visibility='hidden';frame.removeAttribute('src');fallback.hidden=true;fallback.removeAttribute('href');
    retryButton.hidden=true;status.hidden=false;status.removeAttribute('aria-busy');status.textContent='Google 계정 로그인 후 견적관리 접근 권한을 확인할 수 있습니다.';
  }
  function error(message){
    loading=false;clearTimeout(timeout);retryButton.hidden=false;status.removeAttribute('aria-busy');status.hidden=false;status.textContent=message;
    if(address && isAdmin()){
      fallback.href=address;
      if(mobile())fallback.textContent='연결 오류 시 별도 창에서 열기';
      fallback.hidden=false;
    }
  }
  function insideFrame(win){
    try{for(let i=0;win&&i<8;i++){if(win===frame.contentWindow)return true;if(win===window||win.parent===win)return false;win=win.parent;}}catch(_){}
    return false;
  }
  window.addEventListener('message',e=>{
    if(window.top!==window||!isAdmin()||!address||!insideFrame(e.source))return;
    if(!/^https:\/\/(?:script\.google\.com|script\.googleusercontent\.com|[a-z0-9-]+-script\.googleusercontent\.com)$/.test(e.origin))return;
    const d=e.data;
    if(d?.type==='quote-embed-request-v1'&&typeof d.nonce==='string'&&/^[a-f0-9]{48}$/.test(d.nonce)){
      source=e.source;nonce=d.nonce;
      source.postMessage({type:'quote-embed-allow-v1',nonce},e.origin);
    }else if(d?.type==='quote-embed-ready-v1'&&e.source===source&&d.nonce===nonce){
      clearTimeout(timeout);loading=false;ready=true;retryButton.hidden=true;status.removeAttribute('aria-busy');status.hidden=true;fallback.hidden=true;frame.hidden=false;frame.style.visibility='visible';
    }
  });
  // Run the signed URL lookup alongside the dashboard check, without starting a private frame.
  let lookup=null;
  async function resolveAddress(){
    try{
      const googleAuth=window.g2bGoogleAdmin?.enabled ? window.g2bGoogleAdmin : null;
      if(!googleAuth?.isAdmin())throw Error('Google 관리자 인증이 필요합니다.');
      const data=await googleAuth.postRaw('quoteLink',{id:'quote-link'});
      if(!data.ok||typeof data.url!=='string'||!/^https:\/\/script\.google\.com\/macros\/s\/[A-Za-z0-9_-]+\/exec$/.test(data.url))throw Error('견적관리 서버 연결 설정을 확인하세요.');
      return data;
    }catch(failure){return {failure};}
  }
  async function connect(retry=false){
    if(!isAdmin()||loading||ready||(!retry&&attempted))return;
    if(retry)reset();
    status.setAttribute('aria-busy','true');
    const current=++sequence;loading=attempted=true;status.hidden=false;status.textContent='사업과 견적을 불러오는 중…';fallback.hidden=true;
    try{
      const data=await (lookup||resolveAddress());
      if(current!==sequence||!isAdmin())return;
      lookup=null;
      if(data.failure)throw data.failure;
      address=data.url;
      const url=new URL(address);url.searchParams.set('embed','dashboard');
      frame.style.visibility='hidden';frame.src=url.href;frame.hidden=false;
      timeout=setTimeout(()=>{if(!ready&&current===sequence){frame.hidden=true;error('견적관리 연결이 지연됩니다. Google 로그인과 브라우저 쿠키 설정을 확인하세요.');}},20000);
    }catch(e){if(current===sequence)error(e.message||'견적관리 연결 실패');}
  }
  retryButton.addEventListener('click',()=>connect(true));
  menu.addEventListener('click',()=>{if(!menu.hidden)openView('quote');});
  // Start once when administrator access is confirmed. Keep the frame across view changes.
  return (admin,checking)=>{
    // Private content still requires both checks.
    const auth=window.g2bGoogleAdmin;
    const restoring=auth?.snapshot?.().phase==='checking';
    if(!auth?.isAdmin()&&(attempted||lookup))reset();
    menu.hidden=!(admin||checking||restoring||mobile());
    // Never cache an authentication failure while the saved session is still restoring.
    if(restoring)return;
    if(checking){
      if(auth?.isAdmin())lookup ||= resolveAddress();
      return;
    }
    if(admin){connect();return;}
    if(attempted||lookup)reset();
    if(mobile()&&!checking){
      status.textContent='Google 계정으로 관리자 로그인을 확인하세요.';
    }
    if(active()&&menu.hidden)openView('home');
  };
}

// Open the actual official KONEPS portal, not cached dashboard search results.
;(function installOfficialKonepsSearch(){
  'use strict';
  if(document.getElementById('g2bInstantSearchTrigger'))return;
  const host=document.querySelector('.main > header .header-left');
  if(!host){if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',installOfficialKonepsSearch,{once:true});return;}
  const trigger=document.createElement('a');
  trigger.id='g2bInstantSearchTrigger';
  trigger.href='https://www.g2b.go.kr/';
  trigger.target='_blank';
  trigger.rel='noopener noreferrer';
  trigger.title='나라장터 공식 홈페이지 바로가기';
  trigger.setAttribute('aria-label','나라장터 공식 홈페이지 새 탭에서 열기');
  trigger.innerHTML='<img src="data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAABgAAAAYCAMAAADXqc3KAAAAYFBMVEUAAAAINGRxbXH4+fyqK1cbL2wVRHEwW41SaZdma6uprOqrbqXSaZCxq7clcHVbh7NzKjJ4JnFgm6qiXnCeSmys7v9XcJ5ti7GmcZKuzvHvZqLjlLEzTm85bqCIM1WwaJDp6H1+AAAAIHRSTlMA+wUH+A/z8/QIEwfyEgTmBAMQDOQHYKWjYRFolQ6Z43p382kAAAEkSURBVHjaXVLZYsMgDBO43IHcV9s0//+Xs9N0zaaHBFsSNgbgA62bVqeMP6BogLHrQEj3S17LR7SLLFp9cawT4DEM+84B7h99QO0Vbm9UnHh7uhFeKWCocJD7g5LkAwGS1/1dtqjY80DPq0JwyiOd5R7VTcqwIXJeTQma9X0PYmYQy5Znr6xBYZERS8KtWnIPo5/WOoONgkE3TZFbGl5tI90q5UCBFxucr0NG9WoadhzESmM0luH4VNx3c2zFTA3M/BcY2aqFCUIwU3Nz1h7E/mpalCznPnESWHRCpLVWF1gvM876GIm7EA55AckUI9YL4zjmy5SZ0Ejrbxk3dyJ9D248ZuZr7/2TD17OG/1inkURkC75WAw/iJFQ/onlHoPZQvnGP1PvDKaMDMNRAAAAAElFTkSuQmCC" alt="" width="17" height="17"><span>나라장터</span>';
  host.append(trigger);
})();
