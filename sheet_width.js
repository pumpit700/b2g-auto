// Overall width controls for every remaining data table; keep pre-spec preferences compatible.
function createOtherSheetWidthController({active, restore, set, apply, schedule, alignMain, pre}) {
  const sum=a=>a.reduce((x,y)=>x+y,0), px=el=>Math.ceil(el.getBoundingClientRect().width);
  const field=h=>h.dataset.field||h.textContent.trim();
  const supported=st=>!pre.isPre(st)&&!!st.table.closest('.table-wrap')&&!!st.table.closest('#view-g2b,#view-changes,#view-koica,#view-ext,#view-stats');
  const visible=st=>active()&&st.table.getBoundingClientRect().width>0&&!!st.table.getClientRects().length;
  const flexible=f=>/사업명|공고명|발주명|품명|기관|업체명|낙찰업체|입찰범위|변경내용|매칭키워드/.test(f);
  const floor=f=>/마감일시|의견등록마감|마감\/발주시기/.test(f)?205:/일시|등록일/.test(f)?165:/규격서첨부/.test(f)?170:/발굴 등록/.test(f)?88:/공고번호|등록번호|발주계획번호/.test(f)?150:/예산|금액|가격|입찰한도/.test(f)?132:/사업명|공고명|발주명|품명/.test(f)?235:/기관|업체명|낙찰업체/.test(f)?158:/입찰범위|변경내용/.test(f)?200:56;
  function load(st){
    const scope=st.table.closest('.panel[id],section[id]').id;
    const id=st.key.split(':').slice(1).join(':');
    const legacyKey='sheet-total-width-v1:'+id;
    const section=st.table.closest('.panel[id],section[id]'),signature=st.hs.map(field).join('|');
    const peers=Array.from(section.querySelectorAll('table.card-table')).filter(t=>t.closest('.panel[id],section[id]')===section&&Array.from(t.tHead?.rows[0]?.cells||[],field).join('|')===signature);
    const ordinal=Math.max(0,peers.indexOf(st.table));
    const key='sheet-total-width-v2:'+scope+':'+signature+':'+ordinal;
    // A stable fallback survives regenerated headers and temporary column changes.
    const stableKey='sheet-total-width-v3:'+scope+':'+ordinal;
    let pref={pct:100,custom:null};
    try{let p=JSON.parse(localStorage.getItem(key)||localStorage.getItem(stableKey)||localStorage.getItem(legacyKey));if(!p&&scope==='view-koica'&&st.hs.at(-1)?.hasAttribute('data-pmc-column')){const old=JSON.parse(localStorage.getItem(legacyKey.replace('|PMC 수행기관','')));if(old){p={...old,custom:null};const ratios=old.custom?.ratios,i=st.hs.findIndex(h=>h.hasAttribute('data-g2b-link-column'));if(i>=0&&Array.isArray(ratios)&&ratios.length===st.hs.length-1){const w=ratios.slice();w.push(w[i]);w[i]=0;p.custom={pct:old.custom.pct,ratios:w};}}}if(p&&Number.isFinite(p.pct)&&p.pct>=60&&p.pct<=120){pref.pct=p.pct;const c=p.custom;if(c&&c.pct===p.pct&&Array.isArray(c.ratios)&&c.ratios.length===st.hs.length&&c.ratios.every(x=>Number.isFinite(x)&&x>=0)&&Math.abs(sum(c.ratios)-100)<.1)pref.custom=c;pref.fixed=sheetWidthFixed(p,st.hs.length,true);pref.fit=p.fit===true;}}catch(_){}
    return {key,stableKey,pref,scope,base:null,mins:null,lastWidth:0,busy:false,ui:null};
  }
  function persist(d){try{const value=JSON.stringify(d.pref);localStorage.setItem(d.key,value);localStorage.setItem(d.stableKey,value);return true;}catch(_){return false;}}
  function height(st){const wrap=st.table.closest('.table-wrap');if(!st.table.hasAttribute('data-width-adjusted')||st.table.closest('#view-stats'))return;const h=Math.max(150,Math.floor(innerHeight-wrap.getBoundingClientRect().top-14))+'px';wrap.style.setProperty('--sheet-width-height',h);wrap.dataset.sheetWidthAdjusted='1';}
  function hide(st){if(!st.otherWidth)return;const d=st.otherWidth;if(st.table.hasAttribute('data-width-adjusted')){st.table.removeAttribute('data-width-adjusted');restore(st);}sheetWidthClearEdge(st);d.base=null;d.mins=null;d.lastWidth=0;const wrap=st.table.closest('.table-wrap');wrap.style.removeProperty('--sheet-width-height');delete wrap.dataset.sheetWidthAdjusted;}
  function measure(st){
    st.table.removeAttribute('data-width-adjusted');restore(st);alignMain(st);if(st.saved)apply(st,st.saved);
    const widths=st.hs.map(px),total=sum(widths);if(!total)return null;
    const flex=st.hs.map((h,i)=>widths[i]>0&&flexible(field(h))?i:-1).filter(i=>i>=0);
    // Measure protected cells even when pagination hides rows. Never reduce
    // a protected column below its text/button requirements or current safe width.
    const ctx=document.createElement('canvas').getContext('2d');
    const needs=st.hs.map(h=>floor(field(h)));
    const measureCell=(cell,i)=>{
      if(!widths[i]||flex.includes(i))return;
      const cs=getComputedStyle(cell);ctx.font=cs.font||'14px sans-serif';
      let required=ctx.measureText(cell.textContent.trim().replace(/\s+/g,' ')).width+ (parseFloat(cs.paddingLeft)||0)+(parseFloat(cs.paddingRight)||0)+18;
      let buttons=0;for(const el of cell.querySelectorAll('button,a,.dday,.dl-btn')){if(el.hidden||getComputedStyle(el).display==='none')continue;const c=getComputedStyle(el);ctx.font=c.font||cs.font||'14px sans-serif';buttons+=Math.max(px(el),ctx.measureText(el.textContent.trim()).width+(parseFloat(c.paddingLeft)||0)+(parseFloat(c.paddingRight)||0)+8)+(parseFloat(c.marginLeft)||0)+(parseFloat(c.marginRight)||0)+4;}
      required=Math.max(required,buttons+22);needs[i]=Math.max(needs[i],Math.ceil(required));
    };
    st.hs.forEach(measureCell);
    for(const row of st.table.tBodies[0]?.rows||[]){if(row.cells.length===st.hs.length)Array.from(row.cells).forEach(measureCell);}
    const mins=widths.map((w,i)=>!w?0:flex.includes(i)?Math.min(w,floor(field(st.hs[i]))):Math.min(w,needs[i]));
    return {widths,total,mins,flex};
  }
  function allocate(base,target,custom){
    const {widths,mins,flex}=base;target=Math.max(sum(mins),Math.round(target));
    let w=widths.map((v,i)=>v?Math.max(mins[i],custom?target*custom.ratios[i]/100:v):0);
    const reduce=ids=>{const excess=Math.max(0,sum(w)-target),cap=sum(ids.map(i=>Math.max(0,w[i]-mins[i])));if(cap>0&&excess>0)for(const i of ids)w[i]-=Math.min(excess,cap)*(w[i]-mins[i])/cap;};
    reduce(flex);reduce(w.map((_,i)=>i));
    const grow=flex.length?flex:widths.map((v,i)=>v?i:-1).filter(i=>i>=0);
    const extra=Math.max(0,target-sum(w));for(const i of grow)w[i]+=extra/grow.length;
    w=w.map((v,i)=>Math.max(mins[i],Math.floor(v)));w[grow[0]]+=Math.max(0,target-sum(w));return w;
  }
  function reserve(st){for(const td of st.table.querySelectorAll('td.card-title,td[data-label="발주명"]')){let used=18;for(const el of td.querySelectorAll('.new-badge,.amend-badge,.copy-btn,.stage-next,.notice-history-btn,.koica-title-copy')){if(el.hidden||getComputedStyle(el).display==='none')continue;const cs=getComputedStyle(el),w=px(el);if(w>0)used+=w+(parseFloat(cs.marginLeft)||0)+(parseFloat(cs.marginRight)||0)+2;}if(!td.getClientRects().length)used=Math.max(used,td.querySelector('.stage-next')?166:td.querySelector('.new-badge:not([hidden])')?94:50);set(st,td,'--sheet-title-reserve',used+'px');}}
  function setup(st){const d=st.otherWidth;if(d.ui)return;const wrap=st.table.closest('.table-wrap'),panel=st.table.closest('.panel[id]'),cap=panel?.querySelector(':scope > .current-tab-cap');
    const caption=document.createElement('div');caption.className='all-width-caption';if(cap){cap.before(caption);caption.append(cap);}else wrap.before(caption);
    const control=document.createElement('div');control.className='sheet-width-control all-width-control';control.innerHTML='<label>시트 전체 너비</label><button type="button" data-width-minus aria-label="전체 너비 줄이기">−</button><input type="range" min="60" max="120" step="1" value="100" aria-label="시트 전체 너비"><button type="button" data-width-plus aria-label="전체 너비 늘리기">+</button><output>100%</output><span class="sheet-width-px"></span><button type="button" class="sheet-width-action" data-width-fit>화면 맞춤</button><button type="button" class="sheet-width-action" data-width-reset>초기화</button>';caption.append(control);
    const note=document.createElement('div');note.className='sheet-width-note all-width-note';note.setAttribute('aria-live','polite');caption.after(note);
    const get=q=>control.querySelector(q);d.ui={range:get('input'),out:get('output'),pixels:get('.sheet-width-px'),narrow:get('[data-width-minus]'),wide:get('[data-width-plus]'),note};
    const change=v=>update(st,v,false,true);d.ui.range.oninput=()=>change(d.ui.range.value);d.ui.narrow.onclick=()=>change(+d.ui.range.value-5);d.ui.wide.onclick=()=>change(+d.ui.range.value+5);get('[data-width-reset]').onclick=()=>{d.pref={pct:100,custom:null};update(st,100,true,true,true);};get('[data-width-fit]').onclick=()=>{if(!d.base)return;update(st,sheetWidthAvailable(st)/d.base.total*100,false,true,false,true);};
  }
  function update(st,value,force=false,user=false,resetting=false,fit=false){const d=st.otherWidth;if(!visible(st)||!d.ui||d.busy)return;d.busy=true;try{
    const fixed=sheetWidthMatches(st,d.pref.fixed)?d.pref.fixed:null;
    if(fixed)d.base=fixed.base;else if(!d.base||force)d.base=measure(st);if(!d.base)return;const b=d.base,ui=d.ui;
    const minPct=Math.min(100,Math.ceil(sum(b.mins)/b.total*100));ui.range.min=String(Math.max(60,fixed&&!user?Math.min(minPct,d.pref.pct):minPct));
    const next=fixed&&!user?d.pref.pct:Math.max(+ui.range.min,Math.min(120,Math.round(+value)||100));if(user){if(next!==d.pref.pct||fit)d.pref.custom=null;d.pref.pct=next;d.pref.fit=fit;}const available=sheetWidthAvailable(st),target=d.pref.fit?available:Math.max(available,b.total*next/100);
    if(fixed&&!user&&!d.pref.fit){sheetWidthApplyFixed(st,fixed,set,restore);d.mins=b.mins;reserve(st);}
    else if(next===100 && !d.pref.custom && !d.pref.fit){st.table.removeAttribute('data-width-adjusted');restore(st);alignMain(st);d.mins=null;if(st.saved)apply(st,st.saved);const wrap=st.table.closest('.table-wrap');delete wrap.dataset.sheetWidthAdjusted;wrap.style.removeProperty('--sheet-width-height');}
    else{const w=allocate(b,target,d.pref.custom?.pct===next?d.pref.custom:null),total=sum(w);d.mins=b.mins;st.protectedWidths=null;set(st,st.table,'table-layout','fixed');set(st,st.table,'width',total+'px');set(st,st.table,'min-width',total+'px');set(st,st.table,'max-width','none');st.hs.forEach((h,i)=>{if(w[i])set(st,h,'width',w[i]+'px');});st.table.setAttribute('data-column-resized','');st.table.setAttribute('data-width-adjusted','');st.applied=true;reserve(st);}
    sheetWidthEdge(st,d.pref.fit,set);
    const actualPct=Math.round(px(st.table)/b.total*100);ui.range.value=String(actualPct);ui.out.value=actualPct+'%';ui.pixels.textContent=px(st.table).toLocaleString('en-US')+'px';ui.narrow.disabled=px(st.table)<=sheetWidthAvailable(st)+1||actualPct<=+ui.range.min;ui.wide.disabled=actualPct>=120;ui.note.textContent=d.pref.fit&&px(st.table)>st.table.closest('.table-wrap').clientWidth+2?'최소 너비까지 축소했습니다. 나머지 열은 가로 스크롤로 확인하세요.':'';if(user){d.pref.fixed=resetting?null:sheetWidthCapture(st,d.pref,b);if(!persist(d))ui.note.textContent='이 브라우저에서 너비를 저장할 수 없습니다.';}height(st);
    }finally{d.busy=false;}}
  function sync(st){if(!visible(st)){hide(st);return;}if(!st.otherWidth)st.otherWidth=load(st);const d=st.otherWidth;setup(st);const w=sheetWidthAvailable(st);if(!d.base||Math.abs(w-d.lastWidth)>2){d.lastWidth=w;update(st,d.pref.pct,true);}else height(st);}
  function save(st,ratios){const d=st.otherWidth;if(!d?.base||!d.ui||!visible(st))return false;d.pref.pct=Number(d.ui.range.value);d.pref.fit=false;sheetWidthEdge(st,false,set);d.pref.custom={pct:d.pref.pct,ratios:ratios.slice()};d.pref.fixed=sheetWidthCapture(st,d.pref,d.base);if(!d.pref.fixed)return false;if(!persist(d))d.ui.note.textContent='이 브라우저에서 너비를 저장할 수 없습니다.';d.ui.pixels.textContent=px(st.table).toLocaleString('en-US')+'px';reserve(st);return true;}
  function reset(st){const d=st.otherWidth;if(!d)return;hide(st);d.pref={pct:100,custom:null};persist(d);}
  function minimum(st,h){return st.otherWidth?.mins?.[st.hs.indexOf(h)]||0;}
  return {isPre:supported,sync,hide,save,reset,minimum};
}
function createAllSheetWidthController(args){
  const pre=createPrespecWidthController(args),other=createOtherSheetWidthController({...args,pre});
  const choose=st=>pre.isPre(st)?pre:other;
  return {isPre:st=>pre.isPre(st)||other.isPre(st),sync:st=>choose(st).sync(st),hide:st=>choose(st).hide(st),save:(st,w)=>choose(st).save(st,w),reset:st=>choose(st).reset(st),minimum:(st,h)=>choose(st).minimum(st,h)};
}
