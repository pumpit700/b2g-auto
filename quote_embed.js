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

// Live published-notice lookup: original titles, stages and verified bid links only.
;(function installG2BQuickSearch(){
  'use strict';
  if(document.getElementById('g2bInstantSearchTrigger'))return;
  const host=document.querySelector('.main > header .header-left');
  if(!host){if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',installG2BQuickSearch,{once:true});return;}
  const official='https://www.g2b.go.kr/';
  const norm=value=>String(value||'').normalize('NFKC').toLowerCase().replace(/[\s·.,_()\[\]{}\-]+/g,'');
  const getText=el=>(el?.textContent||'').replace(/↗/g,'').trim();
  let copied='',open=false,matches=[];
  const style=document.createElement('style');
  style.id='g2bInstantSearchStyle';
  style.textContent=`
  #g2bInstantSearchTrigger{display:inline-flex;align-items:center;justify-content:center;flex:0 0 31px;width:31px;height:31px;padding:5px;margin-left:5px;border:1px solid var(--border,#dce3ea);border-radius:6px;background:var(--card,#fff);color:var(--text-sub,#536477);cursor:pointer}
  #g2bInstantSearchTrigger:hover,#g2bInstantSearchTrigger[aria-expanded=true]{color:var(--primary,#37639d);border-color:var(--primary,#37639d)}
  #g2bInstantSearchTrigger svg{display:block;width:17px;height:17px}
  #g2bInstantSearchPop[hidden]{display:none!important}
  #g2bInstantSearchPop{position:fixed;right:14px;top:calc(var(--header-h,52px) + 7px);z-index:12000;box-sizing:border-box;width:min(436px,calc(100vw - 20px));max-height:calc(100dvh - var(--header-h,52px) - 16px);display:flex;flex-direction:column;background:var(--card,#fff);color:var(--text,#263244);border:1px solid var(--border,#dce3ea);border-radius:10px;box-shadow:0 12px 32px rgba(22,35,54,.18);padding:13px;font-family:inherit;line-height:1.45}
  #g2bInstantSearchPop *{box-sizing:border-box}
  .g2b-search-head{display:flex;justify-content:space-between;align-items:center;margin-bottom:10px;gap:8px;font-size:14px}
  .g2b-search-head strong{font-size:15px}
  .g2b-search-close{border:0;background:transparent;color:var(--text-sub,#66717e);font-size:23px;cursor:pointer;line-height:1;padding:2px 6px}
  .g2b-search-form{display:flex;gap:6px;align-items:stretch}
  #g2bInstantSearchInput{flex:1 1 0;min-width:0;width:100%;height:38px;padding:7px 10px;font:inherit;font-size:14px;color:var(--text,#263244);background:var(--card,#fff);border:1px solid var(--border,#dce3ea);border-radius:6px}
  .g2b-search-submit{display:inline-flex;align-items:center;justify-content:center;min-height:36px;padding:7px 12px;white-space:nowrap;border:1px solid var(--primary,#37639d);border-radius:6px;background:var(--primary,#37639d);color:#fff;font:inherit;font-size:13px;cursor:pointer}
  .g2b-search-submit:hover{opacity:.87}
  .g2b-search-note{font-size:12px;color:var(--text-sub,#66717e);margin-top:8px;line-height:1.5}
  #g2bInstantSearchResults{overflow:auto;min-height:0;max-height:min(48dvh,360px);margin-top:9px}
  .g2b-search-item{border-top:1px solid var(--border,#e4eaf0);padding:10px 0 9px}
  .g2b-search-item-title{font-size:13px;line-height:1.45;font-weight:600;overflow-wrap:anywhere}
  .g2b-search-item-meta{font-size:12px;color:var(--text-sub,#66717e);margin:3px 0 6px;overflow-wrap:anywhere}
  .g2b-search-item a{display:inline-flex;color:var(--primary,#37639d);font-size:12px;font-weight:600;text-decoration:underline}
  .g2b-search-footer{border-top:1px solid var(--border,#e4eaf0);margin-top:8px;padding-top:9px;display:flex;align-items:center;gap:8px;flex-wrap:wrap}
  .g2b-search-footer a{font-size:12px;color:var(--primary,#37639d);text-decoration:underline}
  @media(max-width:780px){#g2bInstantSearchTrigger{width:30px;height:32px;flex-basis:30px;margin-left:2px}#g2bInstantSearchPop{right:10px;top:calc(var(--header-h,52px) + 5px);padding:11px}}
  `;
  document.head.append(style);
  const trigger=document.createElement('button');
  trigger.id='g2bInstantSearchTrigger';trigger.type='button';trigger.setAttribute('aria-label','나라장터 사업명 원문 검색');trigger.setAttribute('title','사업명 복사 후 나라장터 공고 검색');trigger.setAttribute('aria-expanded','false');trigger.setAttribute('aria-controls','g2bInstantSearchPop');
  trigger.innerHTML='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><circle cx="10.7" cy="10.7" r="6.7"/><path d="m16 16 5 5"/></svg>';
  host.append(trigger);
  const popup=document.createElement('section');popup.id='g2bInstantSearchPop';popup.hidden=true;popup.setAttribute('aria-label','나라장터 원문 찾기');
  popup.innerHTML='<div class="g2b-search-head"><strong>나라장터 공고 검색</strong><button type="button" class="g2b-search-close" aria-label="검색창 닫기">×</button></div><form class="g2b-search-form" role="search"><input id="g2bInstantSearchInput" type="search" autocomplete="off" placeholder="복사한 사업명 붙여넣기" aria-label="검색할 사업명"><button type="submit" class="g2b-search-submit">검색</button></form><div class="g2b-search-note" id="g2bInstantSearchStatus" role="status" aria-live="polite">사업명 복사 후 검색하면 수집된 실제 공고를 조회합니다.</div><div id="g2bInstantSearchResults"></div><div class="g2b-search-footer"><a href="https://www.g2b.go.kr/" target="_blank" rel="noopener noreferrer" id="g2bInstantSearchPortal">나라장터 검색ON ↗</a><a id="g2bInstantSearchWeb" href="https://www.google.com/search?q=site%3Ag2b.go.kr" target="_blank" rel="noopener noreferrer">웹에서 추가 검색 ↗</a></div>';
  document.body.append(popup);
  const input=popup.querySelector('input'),status=popup.querySelector('#g2bInstantSearchStatus'),resultBox=popup.querySelector('#g2bInstantSearchResults');
  const web=popup.querySelector('#g2bInstantSearchWeb');
  function index(){
    const result=[],seen=new Set();
    for(const panel of document.querySelectorAll('#view-g2b .panel[id^="panel-"]')){
      const n=Number(panel.id.replace('panel-',''));
      const stage=({0:'발주계획',1:'사전규격',2:'본규격',3:'키워드 매칭',4:'발굴대상',5:'낙찰결과'})[n]||'공고';
      for(const tr of panel.querySelectorAll('table.card-table tbody tr')){
        const titleNode=tr.querySelector('td.card-title .read-target,td.card-title .bid-link,td[data-field="사업명"] .read-target,td[data-field="품명/사업명"] .read-target,td[data-field="공고명"] .read-target');
        if(!titleNode)continue;
        const title=getText(titleNode);
        if(!title)continue;
        const orgNode=tr.querySelector('td[data-field="발주기관"] .org-val,td[data-field="발주/수요기관"] .org-val,td[data-field="수요기관"] .org-val,td[data-field="발주기관"],td[data-field="발주/수요기관"]');
        const org=getText(orgNode);
        const numberNode=tr.querySelector('td[data-field="공고번호"],td[data-field="공고/등록번호"],td[data-field="사전규격등록번호"],td[data-field="발주계획번호"]');
        const rawNo=getText(numberNode),bidNum=rawNo.match(/R\d{2}BK\d{8}-\d{3}/)?.[0]||'';
        const direct=tr.querySelector('a[href*="g2b.go.kr/link/"]');
        let url='';
        try{if(direct){const u=new URL(direct.href);if(u.protocol==='https:'&&['www.g2b.go.kr','g2b.go.kr'].includes(u.hostname))url=u.href;}}catch(_){}
        if(!url&&bidNum){const [bid,order]=bidNum.split('-');url=official+'link/PNPE027_01/single/?bidPbancNo='+bid+'&bidPbancOrd='+order;}
        const dedup=[title,org,rawNo,stage,url].join('|');if(seen.has(dedup))continue;seen.add(dedup);
        result.push({title,org,number:rawNo,stage,url,normTitle:norm(title)});
      }
    }
    return result;
  }
  function close(){popup.hidden=true;open=false;trigger.setAttribute('aria-expanded','false');}
  function openPanel(){
    popup.hidden=false;open=true;trigger.setAttribute('aria-expanded','true');
    if(copied)input.value=copied;
    if(input.value.trim())search(false);else{resultBox.replaceChildren();status.textContent='사업명을 붙여넣고 검색하세요.';}
    input.focus();input.select();
    if(!copied&&navigator.clipboard?.readText)navigator.clipboard.readText().then(value=>{if(!open||input.value.trim()||!value.trim())return;input.value=value.trim();input.select();}).catch(()=>{});
  }
  function search(navigate){
    const q=input.value.trim();resultBox.replaceChildren();
    if(!q){status.textContent='사업명을 입력하세요.';input.focus();return;}
    const n=norm(q);
    matches=index().filter(r=>r.normTitle.includes(n)||norm(r.number).includes(n));
    matches.sort((a,b)=>(Number(b.normTitle===n)-Number(a.normTitle===n))||(Number(!!b.url)-Number(!!a.url)));
    web.href='https://www.google.com/search?q='+encodeURIComponent('site:g2b.go.kr/link/ '+q);
    const exact=matches.filter(r=>r.normTitle===n);
    if(navigate&&exact.length===1&&exact[0].url){window.open(exact[0].url,'_blank','noopener,noreferrer');status.textContent='일치하는 본공고 원문을 새 창으로 열었습니다.';}
    else status.textContent=matches.length?'수집된 실제 공고 '+matches.length+'건을 찾았습니다.'+(matches.length>20?' 상위 20건 표시.':''):'현재 수집 목록에는 일치하는 공고가 없습니다. 아래에서 나라장터 또는 웹 전체 검색을 이용하세요.';
    for(const r of matches.slice(0,20)){
      const item=document.createElement('article');item.className='g2b-search-item';
      const title=document.createElement('div');title.className='g2b-search-item-title';title.textContent=r.title;item.append(title);
      const meta=document.createElement('div');meta.className='g2b-search-item-meta';meta.textContent=[r.stage,r.number,r.org].filter(Boolean).join(' · ');item.append(meta);
      if(r.url){const link=document.createElement('a');link.textContent='나라장터 원문 열기 ↗';link.href=r.url;link.target='_blank';link.rel='noopener noreferrer';item.append(link);}
      else{const tip=document.createElement('small');tip.textContent='이 단계는 확인된 직접 링크 없음 · 나라장터에서 사업명 또는 등록번호로 검색';tip.style.color='var(--text-sub,#66717e)';item.append(tip);}
      resultBox.append(item);
    }
  }
  trigger.addEventListener('click',e=>{e.stopPropagation();open?close():openPanel();});
  popup.querySelector('.g2b-search-close').addEventListener('click',close);
  popup.querySelector('form').addEventListener('submit',e=>{e.preventDefault();search(true);});
  document.addEventListener('click',e=>{
    const copy=e.target.closest?.('button[data-copy]');
    if(copy?.closest('#view-g2b')&&copy.dataset.copy)copied=copy.dataset.copy.trim();
    if(open&&!popup.contains(e.target)&&!trigger.contains(e.target))close();
  },true);
  document.addEventListener('keydown',e=>{if(open&&e.key==='Escape')close();});
})();
