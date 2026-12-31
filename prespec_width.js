// PC pre-spec overall width; share the existing column-resize state and restore path.
// Store the actual last user-selected geometry, not a percentage of a newly measured table.
function sheetWidthFixed(pref,n,other=false){
  const f=pref?.fixed,b=f?.base;
  const widths=a=>Array.isArray(a)&&a.length===n&&a.every(x=>Number.isFinite(x)&&x>=0&&x<=30000);
  const total=x=>Number.isFinite(x)&&x>0&&x<=300000;
  if(!f||f.pct!==pref.pct||!widths(f.widths)||!total(f.total)||!b||!widths(b.widths)||!total(b.total)||typeof f.adjusted!=='boolean')return null;
  // Some browsers report a table rectangle wider than the sum of visible header cells (hidden link/PMC columns). Keep the saved individual widths.
  const visibleTotal=f.widths.reduce((a,b)=>a+b,0);
  if(visibleTotal<=0)return null;
  const normalized=Math.abs(visibleTotal-f.total)>n+2?{...f,total:visibleTotal}:f;
  if(other&&(!widths(b.mins)||!Array.isArray(b.flex)||!b.flex.every(i=>Number.isInteger(i)&&i>=0&&i<n)))return null;
  return normalized;
}
function sheetWidthCapture(st,pref,base){
  if(!base)return null;
  const px=el=>Math.round(el.getBoundingClientRect().width*100)/100;
  const fixed={pct:pref.pct,widths:st.hs.map(px),total:px(st.table),base,adjusted:st.table.hasAttribute('data-width-adjusted')};
  return sheetWidthFixed({...pref,fixed},st.hs.length,Array.isArray(base.mins));
}
function sheetWidthMatches(st,f){return !!f&&st.hs.every((h,i)=>(getComputedStyle(h).display!=='none')===(f.widths[i]>0));}
function sheetWidthApplyFixed(st,f,set,restore){
  restore(st);set(st,st.table,'table-layout','fixed');set(st,st.table,'width',f.total+'px');set(st,st.table,'min-width',f.total+'px');set(st,st.table,'max-width','none');
  st.hs.forEach((h,i)=>{if(f.widths[i]>0)set(st,h,'width',f.widths[i]+'px');});
  st.table.setAttribute('data-column-resized','');
  if(f.adjusted)st.table.setAttribute('data-width-adjusted','');else st.table.removeAttribute('data-width-adjusted');
  st.applied=true;
}
// The viewport, not a previously saved percentage, is the minimum table width.
// Do not shrink the wrapper: keep its right edge aligned to the filter toolbar.
function sheetWidthAvailable(st){
  const wrap=st.table.closest('.table-wrap');
  if(!wrap)return 0;
  const cs=getComputedStyle(wrap);
  return Math.max(0,wrap.clientWidth-(parseFloat(cs.paddingLeft)||0)-(parseFloat(cs.paddingRight)||0));
}
function sheetWidthEdge(st,fit,set){
  const wrap=st.table.closest('.table-wrap');if(!wrap)return;
  wrap.style.removeProperty('width');
  const available=sheetWidthAvailable(st);
  const rect=st.table.getBoundingClientRect();
  const cells=st.hs.map((h,i)=>({h,i,rect:h.getBoundingClientRect()})).filter(x=>x.rect.width>0&&getComputedStyle(x.h).display!=='none');
  if(!available||!cells.length||!rect.width)return;
  const used=cells[cells.length-1].rect.right-rect.left;
  if(used>=available-1&&Math.abs(rect.width-used)<=2)return;
  // Preserve all existing column widths. Only the business-title column (or
  // the widest visible column if there is no title) receives the spare space.
  const total=cells.reduce((n,x)=>n+x.rect.width,0);
  const target=Math.max(available,Math.ceil(total));
  const grow=cells.find(x=>/사업명|공고명|발주명|품명/.test(x.h.dataset.field||x.h.textContent))||cells.reduce((m,x)=>x.rect.width>m.rect.width?x:m);
  const extra=Math.max(0,target-total);
  set(st,st.table,'table-layout','fixed');
  set(st,st.table,'width',target+'px');set(st,st.table,'min-width',target+'px');set(st,st.table,'max-width','none');
  for(const x of cells)set(st,x.h,'width',(x.rect.width+(x===grow?extra:0))+'px');
  st.table.setAttribute('data-column-resized','');st.applied=true;
}
function sheetWidthClearEdge(st){st.table.closest('.table-wrap')?.style.removeProperty('width');}
function createPrespecWidthController({active, restore, set, apply, schedule}) {
  const key = 'prespec-sheet-width-v1';
  const fields = ['발굴 등록','사업분야','세부분류','업무구분','사전규격등록번호','품명/사업명','발주기관','배정예산액','규격공개일시','의견등록마감일','규격서첨부'];
  const floors = [88,110,122,70,154,235,158,137,174,218,170];
  const flex = [5,6], sum = a => a.reduce((x,y)=>x+y,0);
  const px = el => Math.ceil(el.getBoundingClientRect().width);
  let pref = {pct:100, custom:null};
  try {
    const saved = JSON.parse(localStorage.getItem(key));
    if (saved && Number.isFinite(saved.pct)) {
      pref.pct = Math.max(60,Math.min(120,Math.round(saved.pct)));
      const c = saved.custom;
      if(c && c.pct===pref.pct && Array.isArray(c.ratios) && c.ratios.length===fields.length && c.ratios.every(x=>Number.isFinite(x)&&x>=0) && Math.abs(sum(c.ratios)-100)<0.1) pref.custom=c;
      pref.fixed=sheetWidthFixed(saved,fields.length);
      pref.fit=saved.fit===true;
    }
  } catch (_) {}
  const persist = () => {try {localStorage.setItem(key,JSON.stringify(pref));return true;}catch(_){return false;}};
  const isPre = st => !!st.table.closest('#panel-1') && st.hs.length===fields.length && st.hs.every((h,i)=>h.dataset.field===fields[i]);
  function hide(st) {
    if(!isPre(st))return;
    if(st.table.hasAttribute('data-width-adjusted')) {
      st.table.removeAttribute('data-width-adjusted');restore(st);
    }
    sheetWidthClearEdge(st);st.preBase=null;st.preMins=null;st.preLastWidth=0;
    st.table.closest('.table-wrap')?.style.removeProperty('--pre-available-height');
  }
  function visible(st) {
    const panel=st.table.closest('#panel-1');
    return active() && panel.classList.contains('active') && panel.closest('.view').classList.contains('active') && st.table.getBoundingClientRect().width>0;
  }
  function height(st) {
    const wrap=st.table.closest('.table-wrap');
    const h=Math.max(150,Math.floor(innerHeight-wrap.getBoundingClientRect().top-window.scrollY-14))+'px';
    if(wrap.style.getPropertyValue('--pre-available-height')!==h)wrap.style.setProperty('--pre-available-height',h);
  }
  function measure(st) {
    st.table.removeAttribute('data-width-adjusted');restore(st);st.preMins=null;
    if(st.saved)apply(st,st.saved);
    const widths=st.hs.map(px),total=px(st.table);
    return total>0&&widths.every(w=>w>0)?{widths,total}:null;
  }
  function minima(base) {
    return floors.map((m,i)=>flex.includes(i)?Math.min(m,base.widths[i]):Math.max(m,base.widths[i]));
  }
  function allocate(base,target,custom) {
    const mins=minima(base),natural=base.widths.map((w,i)=>Math.max(w,mins[i]));
    target=Math.max(sum(mins),Math.round(target));
    let w=natural.slice();
    if(custom)w=custom.ratios.map((r,i)=>Math.max(mins[i],target*r/100));
    const reduceBy=(indexes)=>{
      const excess=Math.max(0,sum(w)-target),cap=sum(indexes.map(i=>Math.max(0,w[i]-mins[i])));
      if(cap>0&&excess>0)for(const i of indexes)w[i]-=Math.min(excess,cap)*(w[i]-mins[i])/cap;
    };
    reduceBy(flex);if(custom)reduceBy(w.map((_,i)=>i));
    const extra=Math.max(0,target-sum(w));w[5]+=extra*.72;w[6]+=extra*.28;
    w=w.map((v,i)=>Math.max(mins[i],Math.floor(v)));
    w[5]+=Math.max(0,target-sum(w));
    return {widths:w,mins};
  }
  function titleReserve(st) {
    for(const td of st.table.querySelectorAll('td.card-title')) {
      let used=18;
      for(const el of td.querySelectorAll(':scope > .new-badge,:scope > .amend-badge,:scope > .copy-btn,:scope > .stage-next,:scope > .notice-history-btn')) {
        if(el.hidden||getComputedStyle(el).display==='none')continue;
        const cs=getComputedStyle(el),w=px(el);
        if(w>0)used+=w+(parseFloat(cs.marginLeft)||0)+(parseFloat(cs.marginRight)||0)+2;
      }
      // Rows on other pages may currently be hidden. Retain safe button space.
      if(!td.getClientRects().length)used=Math.max(used,td.querySelector('.stage-next')?166:td.querySelector('.new-badge:not([hidden])')?94:50);
      set(st,td,'--title-reserve',used+'px');
    }
  }
  function setup(st) {
    if(st.preUI)return;
    const panel=st.table.closest('#panel-1'),cap=panel.querySelector(':scope > .current-tab-cap'),wrap=st.table.closest('.table-wrap');
    if(!cap||!wrap)return;
    const caption=document.createElement('div');caption.className='width-caption';
    cap.before(caption);caption.append(cap);
    const control=document.createElement('div');control.className='sheet-width-control';control.id='sheetWidthControl';
    control.innerHTML='<label for="sheetWidthRange">시트 전체 너비</label><button type="button" id="sheetNarrow" title="5% 축소" aria-label="전체 너비 줄이기">−</button><input id="sheetWidthRange" type="range" min="60" max="120" step="1" value="100" aria-label="사전규격 전체 너비"><button type="button" id="sheetWide" title="5% 확대" aria-label="전체 너비 늘리기">+</button><output id="sheetWidthValue" for="sheetWidthRange">100%</output><span class="sheet-width-px" id="sheetWidthPx"></span><button type="button" class="sheet-width-action" id="sheetFit">화면 맞춤</button><button type="button" class="sheet-width-action" id="sheetReset">초기화</button>';
    caption.append(control);
    const note=document.createElement('div');note.className='sheet-width-note';note.id='sheetWidthNote';note.setAttribute('aria-live','polite');wrap.before(note);
    const find=id=>control.querySelector('#'+id);
    st.preUI={range:find('sheetWidthRange'),out:find('sheetWidthValue'),pixels:find('sheetWidthPx'),narrow:find('sheetNarrow'),wide:find('sheetWide'),note};
    const change=v=>update(st,v,false,true);
    st.preUI.range.oninput=()=>change(st.preUI.range.value);
    st.preUI.narrow.onclick=()=>change(+st.preUI.range.value-5);st.preUI.wide.onclick=()=>change(+st.preUI.range.value+5);
    find('sheetReset').onclick=()=>{pref={pct:100,custom:null};update(st,100,true,true,true);};
    find('sheetFit').onclick=()=>{
      if(!st.preBase)return;
      update(st,sheetWidthAvailable(st)/st.preBase.total*100,false,true,false,true);
    };
    if(typeof ResizeObserver!=='undefined'){
      st.preObserver=new ResizeObserver(schedule);for(const el of [wrap,caption,panel.closest('.view').querySelector('.toolbar'),document.querySelector('.main > header')])if(el)st.preObserver.observe(el);
    }
  }
  function update(st,value,force=false,user=false,resetting=false,fit=false) {
    if(!visible(st)||!st.preUI||st.preBusy)return;
    st.preBusy=true;
    try {
      height(st);
      const fixed=sheetWidthMatches(st,pref.fixed)?pref.fixed:null;
      if(fixed)st.preBase=fixed.base;else if(!st.preBase||force)st.preBase=measure(st);
      if(!st.preBase)return;
      const base=st.preBase,ui=st.preUI;
      const minPct=Math.min(100,Math.ceil(sum(minima(base))/base.total*100));
      ui.range.min=String(Math.max(60,fixed&&!user?Math.min(minPct,pref.pct):minPct));
      const next=fixed&&!user?pref.pct:Math.max(Number(ui.range.min),Math.min(120,Math.round(Number(value))||100));
      if(user){if(next!==pref.pct||fit)pref.custom=null;pref.pct=next;pref.fit=fit;}
      const available=sheetWidthAvailable(st),target=pref.fit?available:Math.max(available,base.total*next/100);
      if(fixed&&!user&&!pref.fit){sheetWidthApplyFixed(st,fixed,set,restore);st.preMins=minima(base);titleReserve(st);}
      else if(next===100 && !pref.custom && !pref.fit) {
        // Return to the normal per-column configuration, not a forced width.
        st.table.removeAttribute('data-width-adjusted');restore(st);st.preMins=null;
        if(st.saved)apply(st,st.saved);
      } else {
        const a=allocate(base,target,pref.custom?.pct===next?pref.custom:null),total=sum(a.widths);
        st.preMins=a.mins;
        set(st,st.table,'table-layout','fixed');set(st,st.table,'width',total+'px');set(st,st.table,'min-width',total+'px');set(st,st.table,'max-width','none');
        st.hs.forEach((h,i)=>set(st,h,'width',a.widths[i]+'px'));
        st.table.setAttribute('data-column-resized','');st.table.setAttribute('data-width-adjusted','');st.applied=true;
        titleReserve(st);
      }
      sheetWidthEdge(st,pref.fit,set);
      const actualPct=Math.round(px(st.table)/base.total*100);ui.range.value=String(actualPct);ui.out.value=actualPct+'%';ui.pixels.textContent=px(st.table).toLocaleString('en-US')+'px';
      ui.narrow.disabled=px(st.table)<=sheetWidthAvailable(st)+1||actualPct<=Number(ui.range.min);ui.wide.disabled=actualPct>=120;
      ui.note.textContent=pref.fit&&px(st.table)>st.table.closest('.table-wrap').clientWidth+2?'최소 너비까지 축소했습니다. 나머지 열은 가로 스크롤로 확인하세요.':'';
      if(user){pref.fixed=resetting?null:sheetWidthCapture(st,pref,base);if(!persist())ui.note.textContent='이 브라우저에서 너비를 저장할 수 없습니다.';}
      height(st);
    } finally {st.preBusy=false;}
  }
  function sync(st) {
    setup(st);
    if(!visible(st)){hide(st);return;}
    if(!st.preUI)return;
    const w=sheetWidthAvailable(st);
    if(!st.preBase||Math.abs(w-(st.preLastWidth||0))>2){st.preLastWidth=w;update(st,pref.pct,true);}
    else height(st);
  }
  function save(st,ratios) {
    if(!isPre(st))return false;
    if(!st.preBase||!st.preUI||!visible(st))return false;
    pref.pct=Number(st.preUI.range.value);
    pref.fit=false;sheetWidthEdge(st,false,set);pref.custom={pct:pref.pct,ratios:ratios.slice()};pref.fixed=sheetWidthCapture(st,pref,st.preBase);
    if(!pref.fixed)return false;
    if(!persist())st.preUI.note.textContent='이 브라우저에서 너비를 저장할 수 없습니다.';
    if(st.preUI)st.preUI.pixels.textContent=px(st.table).toLocaleString('en-US')+'px';
    titleReserve(st);return true;
  }
  function reset(st) {
    if(!isPre(st))return;
    hide(st);pref={pct:100,custom:null};persist();
  }
  function minimum(st,h) {return isPre(st)&&st.preMins?st.preMins[st.hs.indexOf(h)]||0:0;}
  return {isPre,sync,hide,save,reset,minimum};
}
