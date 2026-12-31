// Reuse the existing signed address lookup. Do not store private data or URL in GitHub.
function installQuoteEmbed({isAdmin, endpoint, notify}) {
  const menu=document.getElementById('quoteMenu'), view=document.getElementById('view-quote');
  if(!menu||!view||window.top!==window)return ()=>{};
  const frame=document.getElementById('quoteFrame'), status=document.getElementById('quoteFrameStatus');
  const fallback=document.getElementById('quoteFrameFallback'), retryButton=document.getElementById('quoteRetry');
  let address='', loading=false, ready=false, attempted=false, sequence=0, timeout=0, source=null, sourceOrigin='', nonce='', homeNavigation=false;
  const active=()=>view.classList.contains('active');
  // Use the authenticated embedded view on all devices. Direct access is only
  // an optional recovery path when browser restrictions prevent embedding.
  const mobile=()=>document.documentElement.dataset.layout!=='pc' &&
    (layoutIsMobile(1024)||window.matchMedia?.('(pointer: coarse)').matches===true);
  function reset(){
    lookup=null;++sequence;clearTimeout(timeout);loading=ready=attempted=false;address='';source=null;sourceOrigin='';nonce='';homeNavigation=false;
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
      source=e.source;sourceOrigin=e.origin;nonce=d.nonce;homeNavigation=false;
      source.postMessage({type:'quote-embed-allow-v1',nonce},e.origin);
    }else if(d?.type==='quote-embed-ready-v1'&&e.source===source&&d.nonce===nonce){
      clearTimeout(timeout);loading=false;ready=true;homeNavigation=d.homeNavigation===true;retryButton.hidden=true;status.removeAttribute('aria-busy');status.hidden=true;fallback.hidden=true;frame.hidden=false;frame.style.visibility='visible';
    }else if(d?.type==='quote-embed-home-result-v1'&&e.source===source&&e.origin===sourceOrigin&&d.nonce===nonce&&d.ok===false){
      notify('견적관리 로딩 또는 입력 작업을 마친 뒤 다시 눌러 주세요.');
    }
  });
  document.getElementById('quoteReturnHome')?.addEventListener('click',()=>{
    if(!active()||!isAdmin())return;
    if(!ready||!source||!homeNavigation){notify('견적관리 연결을 확인한 뒤 다시 눌러 주세요.');return;}
    source.postMessage({type:'quote-embed-home-v1',nonce},sourceOrigin);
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
// Vector traced from the user-supplied government emblem reference, using the official GOK colors; not a downloaded original.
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
  trigger.innerHTML='<img src="data:image/svg+xml,%3Csvg%20xmlns%3D%22http%3A%2F%2Fwww.w3.org%2F2000%2Fsvg%22%20viewBox%3D%22150%2075%20350%20350%22%3E%3Cpath%20fill%3D%22%23003764%22%20d%3D%22M400%20119C375%2091%20337%2085%20310%2088C226%2087%20159%20157%20159%20251C159%20339%20228%20406%20310%20405C373%20406%20415%20371%20433%20316C448%20269%20415%20232%20378%20231C348%20230%20333%20249%20314%20268C294%20289%20267%20293%20244%20279C212%20258%20210%20222%20222%20192C235%20151%20276%20121%20320%20115C349%20110%20375%20111%20400%20119Z%22%2F%3E%3Cpath%20fill%3D%22%23E4032E%22%20d%3D%22M220%20210C218%20150%20266%20114%20316%20106C389%2095%20457%20127%20483%20195C518%20285%20472%20377%20385%20407C443%20374%20468%20325%20467%20274C466%20207%20424%20154%20360%20140C295%20126%20245%20152%20220%20210Z%22%2F%3E%3C%2Fsvg%3E" alt="" width="17" height="17"><span>나라장터</span>';
  host.append(trigger);
  const home=document.createElement('button');
  home.type='button';home.id='quoteReturnHome';home.title='견적관리 대시보드로 이동';home.setAttribute('aria-label','견적관리 대시보드로 이동');
  home.innerHTML='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 10l9-7 9 7v10H3zM9 20v-7h6v7"/></svg><span>견적 홈</span>';
  host.append(home);
})();
