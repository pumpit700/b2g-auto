// Reuse the existing signed address lookup. Do not store private data or URL in GitHub.
function installQuoteEmbed({isAdmin, signed, endpoint, notify}) {
  const menu=document.getElementById('quoteMenu'), view=document.getElementById('view-quote');
  if(!menu||!view||window.top!==window)return ()=>{};
  const frame=document.getElementById('quoteFrame'), status=document.getElementById('quoteFrameStatus');
  const fallback=document.getElementById('quoteFrameFallback'), retryButton=document.getElementById('quoteRetry');
  let address='', loading=false, ready=false, attempted=false, sequence=0, timeout=0, source=null, nonce='';
  const active=()=>view.classList.contains('active');
  // Mobile/tablet browsers frequently block Google Apps Script in third-party frames.
  // Keep the signed device check and offer the standalone Google web app instead.
  const standalone=()=>window.matchMedia?.('(max-width: 900px), (pointer: coarse)').matches===true;
  function reset(){
    lookup=null;++sequence;clearTimeout(timeout);loading=ready=attempted=false;address='';source=null;nonce='';
    frame.hidden=true;frame.style.visibility='hidden';frame.removeAttribute('src');fallback.hidden=true;fallback.removeAttribute('href');
    retryButton.hidden=true;status.hidden=false;status.removeAttribute('aria-busy');status.textContent=standalone()?'모바일·태블릿은 이 브라우저를 관리자 기기로 등록한 뒤 사용할 수 있습니다.':'등록된 관리자 기기에서만 열 수 있습니다.';
  }
  function error(message){
    loading=false;clearTimeout(timeout);retryButton.hidden=false;status.removeAttribute('aria-busy');status.hidden=false;status.textContent=message;
    if(address){fallback.href=address;fallback.hidden=false;}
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
      const options=await signed({id:'quote-link'});
      const response=await fetch(endpoint+'?action=quoteLink',{...options,credentials:'omit',cache:'no-store',redirect:'follow',signal:AbortSignal.timeout(30000)});
      const data=await response.json();
      if(!response.ok||!data.ok||typeof data.url!=='string'||!/^https:\/\/script\.google\.com\/macros\/s\/[A-Za-z0-9_-]+\/exec$/.test(data.url))throw Error('견적관리 서버 연결 설정을 확인하세요.');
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
      if(standalone()){
        frame.hidden=true;frame.removeAttribute('src');frame.style.visibility='hidden';
        fallback.href=address;fallback.target='_blank';fallback.rel='noopener noreferrer';
        fallback.textContent='견적관리 새 탭에서 열기';fallback.hidden=false;
        retryButton.hidden=true;status.removeAttribute('aria-busy');
        status.textContent='모바일·태블릿에서는 아래 버튼으로 견적관리를 직접 여세요.';
        loading=false;ready=true;return;
      }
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
    menu.hidden=!(admin||checking||standalone());
    if(checking){lookup ||= resolveAddress();return;}
    if(admin){connect();return;}
    if(attempted||lookup)reset();
    if(active()&&menu.hidden)openView('home');
  };
}
