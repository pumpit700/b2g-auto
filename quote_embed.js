// Reuse the existing signed address lookup. Do not store private data or URL in GitHub.
function installQuoteEmbed({isAdmin, signed, endpoint, notify}) {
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
    retryButton.hidden=true;status.hidden=false;status.removeAttribute('aria-busy');status.textContent=mobile()?'모바일·태블릿은 이 브라우저를 관리자 기기로 등록한 뒤 사용할 수 있습니다.':'등록된 관리자 기기에서만 열 수 있습니다.';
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
      const data=googleAuth ?
        await googleAuth.postRaw('quoteLink',{id:'quote-link'}) :
        await (async()=>{
          const options=await signed({id:'quote-link'});
          const response=await fetch(endpoint+'?action=quoteLink',{...options,credentials:'omit',cache:'no-store',redirect:'follow',signal:AbortSignal.timeout(30000)});
          if(!response.ok)throw Error('견적관리 서버 연결을 확인하세요.');
          return response.json();
        })();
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
    menu.hidden=!(admin||checking||mobile());
    if(checking){lookup ||= resolveAddress();return;}
    if(admin){connect();return;}
    if(attempted||lookup)reset();
    if(mobile()&&!checking){
      status.textContent='관리자 메뉴에서 이 브라우저의 등록 상태를 확인하세요.';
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
  const portal='https://www.g2b.go.kr/';
  const pc=()=>matchMedia('(min-width:1025px) and (hover:hover) and (pointer:fine)').matches&&document.documentElement.dataset.layout!=='mobile';
  let copied='';
  const style=document.createElement('style');
  style.id='g2bOfficialSearchStyle';
  style.textContent=`
  #g2bInstantSearchTrigger{display:inline-flex;align-items:center;justify-content:center;flex:0 0 32px;width:32px;height:32px;padding:6px;margin-left:4px;border:1px solid var(--border,#dce3ea);border-radius:6px;background:var(--card,#fff);color:var(--text-sub,#536477);cursor:pointer}
  #g2bInstantSearchTrigger:hover,#g2bInstantSearchTrigger[aria-expanded=true]{color:var(--primary,#37639d);border-color:var(--primary,#37639d)}
  #g2bInstantSearchTrigger svg{width:17px;height:17px;display:block}
  #g2bOfficialSearchPop[hidden]{display:none!important}
  #g2bOfficialSearchPop{position:fixed;right:10px;top:calc(var(--header-h,52px) + 5px);z-index:12000;box-sizing:border-box;width:min(430px,calc(100vw - 20px));max-height:calc(100dvh - var(--header-h,52px) - 16px);padding:13px;display:flex;flex-direction:column;gap:10px;background:var(--card,#fff);color:var(--text,#263244);border:1px solid var(--border,#dce3ea);border-radius:10px;box-shadow:0 12px 32px rgba(22,35,54,.18);font-family:inherit;font-size:13px;line-height:1.55}
  #g2bOfficialSearchPop *{box-sizing:border-box}
  .g2b-official-head{display:flex;align-items:center;justify-content:space-between;gap:10px}
  .g2b-official-head strong{font-size:15px}
  .g2b-official-close{border:0;background:transparent;color:var(--text-sub,#66717e);font-size:22px;line-height:1;padding:2px 6px;cursor:pointer}
  .g2b-official-row{display:flex;align-items:stretch;gap:6px}
  #g2bOfficialSearchTerm{flex:1 1 0;min-width:0;width:100%;height:38px;border:1px solid var(--border,#dce3ea);border-radius:6px;padding:8px;font:inherit;font-size:14px;color:var(--text,#263244);background:var(--card,#fff)}
  .g2b-official-copy{flex:0 0 auto;border:1px solid var(--border,#dce3ea);border-radius:6px;background:var(--card,#fff);color:var(--text,#263244);padding:6px 10px;font:inherit;cursor:pointer}
  .g2b-official-launch{display:flex;align-items:center;justify-content:center;min-height:38px;padding:8px 11px;border:1px solid var(--primary,#37639d);border-radius:6px;background:var(--primary,#37639d);color:#fff!important;text-decoration:none!important;font:inherit;font-weight:600;cursor:pointer}
  .g2b-official-help{color:var(--text-sub,#66717e);font-size:12px;line-height:1.5}
  @media(max-width:780px){#g2bInstantSearchTrigger{flex-basis:30px;width:30px;height:32px;margin-left:2px}#g2bOfficialSearchPop{padding:11px}}
  `;
  document.head.append(style);
  const trigger=document.createElement('button');
  trigger.id='g2bInstantSearchTrigger';trigger.type='button';trigger.title='나라장터 검색ON에서 원문 확인';
  trigger.setAttribute('aria-label','나라장터 검색 화면 열기');trigger.setAttribute('aria-expanded','false');trigger.setAttribute('aria-controls','g2bOfficialSearchPop');
  trigger.innerHTML='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><circle cx="10.7" cy="10.7" r="6.7"/><path d="m16 16 5 5"/></svg>';
  host.append(trigger);
  const popup=document.createElement('section');
  popup.id='g2bOfficialSearchPop';popup.hidden=true;popup.setAttribute('aria-label','나라장터 검색ON 이동');
  popup.innerHTML='<div class="g2b-official-head"><strong>나라장터 공고 검색</strong><button type="button" class="g2b-official-close" aria-label="닫기">×</button></div><div class="g2b-official-row"><input id="g2bOfficialSearchTerm" type="search" autocomplete="off" placeholder="복사한 사업명 붙여넣기" aria-label="나라장터에 붙여넣을 사업명"><button type="button" class="g2b-official-copy">복사</button></div><a class="g2b-official-launch" href="https://www.g2b.go.kr/" target="_blank" rel="noopener noreferrer">나라장터 검색ON 열기 ↗</a><div class="g2b-official-help" role="status">나라장터 공식 화면의 검색ON을 연 뒤 복사한 사업명을 붙여넣으세요. 이 창에서는 자체 공고를 검색하지 않습니다.</div>';
  document.body.append(popup);
  const input=popup.querySelector('input'),message=popup.querySelector('.g2b-official-help'),copyButton=popup.querySelector('.g2b-official-copy');
  function close(){popup.hidden=true;trigger.setAttribute('aria-expanded','false');}
  function openPopup(){
    popup.hidden=false;trigger.setAttribute('aria-expanded','true');
    input.value=copied||input.value;
    input.focus();input.select();
    if(!copied&&!input.value&&navigator.clipboard?.readText){
      navigator.clipboard.readText().then(value=>{if(popup.hidden||input.value||!value.trim())return;input.value=value.trim();input.select();}).catch(()=>{});
    }
  }
  function copyTerm(){
    const term=input.value.trim();
    if(!term){message.textContent='사업명을 붙여넣은 뒤 복사를 누르세요.';input.focus();return;}
    copied=term;
    if(navigator.clipboard?.writeText)navigator.clipboard.writeText(term).then(()=>{message.textContent='복사 완료. 나라장터 검색ON에 붙여넣으세요.';}).catch(()=>{message.textContent='복사 권한이 제한되었습니다. 사업명을 길게 눌러 직접 복사하세요.';});
    else{input.focus();input.select();message.textContent='사업명을 선택했습니다. 복사 후 나라장터 검색ON에 붙여넣으세요.';}
  }
  trigger.addEventListener('click',e=>{e.stopPropagation();if(pc()){close();window.open(portal,'_blank','noopener,noreferrer');return;}if(!popup.hidden)close();else openPopup();});
  copyButton.addEventListener('click',copyTerm);
  popup.querySelector('.g2b-official-launch').addEventListener('click',()=>{if(input.value.trim())copyTerm();});
  popup.querySelector('.g2b-official-close').addEventListener('click',close);
  document.addEventListener('click',e=>{
    const btn=e.target.closest?.('button[data-copy]');
    if(btn?.closest('#view-g2b')&&btn.dataset.copy)copied=btn.dataset.copy.trim();
    if(!popup.hidden&&!popup.contains(e.target)&&!trigger.contains(e.target))close();
  },true);
  document.addEventListener('keydown',e=>{if(e.key==='Escape'&&!popup.hidden)close();});
})();
