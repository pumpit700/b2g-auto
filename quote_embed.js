// Reuse the existing signed address lookup. Do not store private data or URL in GitHub.
function installQuoteEmbed({isAdmin, signed, endpoint, notify}) {
  const menu=document.getElementById('quoteMenu'), view=document.getElementById('view-quote');
  if(!menu||!view)return ()=>{};
  const frame=document.getElementById('quoteFrame'), status=document.getElementById('quoteFrameStatus');
  const fallback=document.getElementById('quoteFrameFallback');
  let address='', loading=false, ready=false, attempted=false, sequence=0, timeout=0, source=null, nonce='';
  const active=()=>view.classList.contains('active');
  function reset(){
    ++sequence;clearTimeout(timeout);loading=ready=attempted=false;address='';source=null;nonce='';
    frame.hidden=true;frame.style.visibility='hidden';frame.removeAttribute('src');fallback.hidden=true;fallback.removeAttribute('href');
    status.hidden=false;status.textContent='관리자 인증을 확인하고 있습니다.';
  }
  function error(message){
    loading=false;clearTimeout(timeout);status.hidden=false;status.textContent=message;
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
      clearTimeout(timeout);loading=false;ready=true;status.hidden=true;fallback.hidden=true;frame.hidden=false;frame.style.visibility='visible';
    }
  });
  async function connect(retry=false){
    if(!isAdmin()||!active()||loading||ready||(!retry&&attempted))return;
    const current=++sequence;loading=attempted=true;status.hidden=false;status.textContent='견적관리 연결 확인 중…';fallback.hidden=true;
    try{
      const options=await signed({id:'quote-link'});
      const response=await fetch(endpoint+'?action=quoteLink',{...options,credentials:'omit',cache:'no-store',redirect:'follow',signal:AbortSignal.timeout(30000)});
      const data=await response.json();
      if(current!==sequence||!isAdmin())return;
      if(!data.ok||typeof data.url!=='string'||!/^https:\/\/script\.google\.com\/macros\/s\/[A-Za-z0-9_-]+\/exec$/.test(data.url))throw Error('견적관리 서버 연결 설정을 확인하세요.');
      address=data.url;const url=new URL(address);url.searchParams.set('embed','dashboard');
      frame.style.visibility='hidden';frame.src=url.href;frame.hidden=false;
      timeout=setTimeout(()=>{if(!ready&&current===sequence){frame.hidden=true;error('이 브라우저에서는 견적관리 삽입 또는 Google 인증이 차단되었습니다.');}},20000);
    }catch(e){if(current===sequence)error(e.message||'견적관리 연결 실패');}
  }
  menu.addEventListener('click',()=>{if(!isAdmin())return;openView('quote');connect(true);});
  new MutationObserver(()=>{if(active()&&isAdmin())connect();}).observe(view,{attributes:true,attributeFilter:['class']});
  return admin=>{if(!admin){if(attempted||address||loading||ready)reset();return;}if(active())connect();};
}
