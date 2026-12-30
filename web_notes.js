// Start the public read while the browser parses the tables. Never cache signing data.
async function fetchWebNotes(endpoint){
  try{
    const response=await fetch(endpoint+'?action=webNotes&t='+Date.now(),{
      cache:'no-store',credentials:'omit',redirect:'follow',signal:AbortSignal.timeout(15000)
    });
    if(response.ok)return await response.json();
  }catch(_){}
  return null;
}
// Hide/restore data is shared by every device; management controls and PMC editing stay PC-only.
function createWebNotes({endpoint,signed,notify}) {
  const mq=matchMedia('(min-width:1025px) and (hover:hover) and (pointer:fine)');
  const pc=()=>mq.matches&&document.documentElement.dataset.layout!=='mobile';
  const scopes={'#view-g2b':'g2b','#view-changes':'changes','#view-koica':'koica'};
  const selected=new Set(),modes=new Map(),controls=new Map();
  let anchor=null,scope='',admin=false,starState=null,ready=false,busy=false,revision='',entries=new Map(),lastRead=0,reading=false,editing=null,writeEpoch=0;
  const entryKey=(kind,id)=>kind+'|'+id;
  const value=(kind,id)=>entries.get(entryKey(kind,id))?.value||'';
  const activeScope=()=>{if(!pc())return '';const v=document.querySelector('section.view.active');if(v?.id==='view-g2b')return /^panel-[012]$/.test(v.querySelector('.panel.active')?.id||'')?'#'+v.querySelector('.panel.active').id:'';return ['view-changes','view-koica'].includes(v?.id)?'#'+v.id:'';};
  const idOf=row=>{if(!row)return '';if(row.matches('#view-changes tr.notice-event'))return row.dataset.webNoteId||'';if(row.matches('#view-koica tr[data-koica-row],#panel-0 tr[data-key],#panel-1 tr[data-key],#panel-2 tr[data-key]'))return row.querySelector('[data-star]')?.dataset.star||row.dataset.webNoteId||'';return '';};
  const valid=id=>/^(?:K:[a-f0-9]{64}|[123]:[A-Za-z0-9-]{1,120}|C:[A-Za-z0-9-]{1,120})$/.test(id);
  const belongs=(id,s)=>s==='#view-koica'?id.startsWith('K:'):s==='#view-changes'?id.startsWith('C:'):s.startsWith('#panel-')?id.startsWith((Number(s.slice(-1))+1)+':'):false;
  const rows=s=>s?[...document.querySelectorAll(s+' tbody tr')].filter(r=>valid(idOf(r))&&belongs(idOf(r),s)):[];
  const rowTitle=r=>(r.querySelector('.koica-title-text,.read-target')?.textContent||r.querySelector('[data-label="사업명"],[data-label="발주명"]')?.textContent||idOf(r)).trim().slice(0,400);
  const protectedRow=r=>{const id=idOf(r);if(id.startsWith('C:'))return (starState?.ids||[]).some(x=>x.startsWith('3:')&&x.slice(2).replace(/-\d+$/,'')===id.slice(2).replace(/-\d+$/,''));return (starState?.ids||[]).includes(id)||(starState?.koicaIds||[]).includes(id)||r.querySelector('[data-star]')?.classList.contains('registered');};
  const hiddenMode=s=>pc()&&admin&&ready&&modes.get(s)===true;
  const hiddenRow=r=>!!value('hide',idOf(r));
  const visible=r=>!r.hidden&&getComputedStyle(r).display!=='none'&&!!r.getClientRects().length;
  const scopeOf=r=>r.closest('#panel-0,#panel-1,#panel-2,#view-changes,#view-koica')?.id;
  function allows(r){if(!valid(idOf(r)))return true;const s='#'+scopeOf(r);return hiddenMode(s)?hiddenRow(r):!hiddenRow(r)||protectedRow(r);}
  window.webNotesAllows=allows;
  window.webNotesHiddenMode=r=>hiddenMode('#'+scopeOf(r));
  window.webNotesRefresh=()=>paint();
  function clear(){selected.clear();anchor=null;document.querySelectorAll('[data-web-note-selected]').forEach(r=>r.removeAttribute('data-web-note-selected'));}
  function refreshFilters(){if(document.querySelector('#view-g2b.active'))applyFilter(false);if(document.querySelector('#view-changes.active'))filterNoticeChanges();const v=document.querySelector('#view-koica');if(v)filterExtraPeriod(v);}
  function updatePmc(){for(const btn of document.querySelectorAll('#view-koica .pmc-edit')){if(editing?.button===btn)continue;const id=btn.dataset.pmc,txt=pc()?value('pmc',id):'';btn.textContent=txt||'−';btn.dataset.pmcValue=txt;btn.classList.toggle('empty',!txt);btn.disabled=!pc()||!ready||!admin||busy;btn.title=!ready?'구글 시트 저장 연결 필요':admin?(txt||'업체명 입력'):txt;}}
  const cacheKey='g2b-hidden-v1:'+endpoint, root=document.documentElement;
  const queue=[];
  let confirmed=new Map();
  function restoreCache(){
    try{
      const ids=JSON.parse(localStorage.getItem(cacheKey));
      if(!Array.isArray(ids)||!ids.every(valid))return false;
      for(const id of ids)entries.set(entryKey('hide',id),{kind:'hide',id,value:'1'});
      return true;
    }catch(_){return false;}
  }
  function ingest(data){
    if(data?.webNotes!==1||typeof data.revision!=='string'||!Array.isArray(data.entries))throw Error('not-ready');
    const records=data.entries.filter(v=>v&&['hide','pmc'].includes(v.kind)&&valid(v.id));
    confirmed=new Map(records.map(v=>[entryKey(v.kind,v.id),v]));
    revision=data.revision;ready=true;
    try{localStorage.setItem(cacheKey,JSON.stringify(records.filter(v=>v.kind==='hide'&&v.value).map(v=>v.id)));}catch(_){}
  }
  // The server revision belongs to confirmed only. Overlay later clicks after every reply.
  function projectEdits(){
    entries=new Map(confirmed);
    for(const batch of queue)for(const edit of batch){
      const key=entryKey(edit.kind,edit.id);
      if(edit.value)entries.set(key,edit);else entries.delete(key);
    }
  }
  function refreshRows(){
    updatePmc();refreshFilters();paint();
    root.removeAttribute('data-notes-loading');
    root.removeAttribute('data-notes-error');
  }
  async function read(force=false,initial=null){
    if(reading||busy||(!force&&(document.hidden||Date.now()-lastRead<30000)))return;
    reading=true;lastRead=Date.now();
    const epoch=writeEpoch,was=revision,wasReady=ready;
    try{
      const data=await (initial||fetchWebNotes(endpoint));
      if(epoch!==writeEpoch||busy)return;
      ingest(data);projectEdits();
      if(!wasReady||was!==revision)refreshRows();
    }catch(_){
      if(!ready&&root.hasAttribute('data-notes-loading'))root.setAttribute('data-notes-error','');
    }finally{reading=false;}
  }
  function save(edits){
    if(!pc()||!admin||!ready||!edits.length)return false;
    if(edits.length>300){notify('한 번에 최대 300건까지 선택하세요.',4000);return false;}
    writeEpoch++;queue.push(edits);clear();projectEdits();
    if(!busy){
      busy=true;
      // The dashboard auto-reload also checks aria-busy before navigating.
      for(const c of controls.values())c.root.setAttribute('aria-busy','true');
      void drain();
    }
    refreshRows();notify('변경사항 저장 중…');
    return true;
  }
  async function drain(){
    let error='';
    try{
      while(queue.length){
        if(!admin)throw Error();
        const googleAuth=window.g2bGoogleAdmin?.enabled ? window.g2bGoogleAdmin : null;
        const data=googleAuth ?
          await googleAuth.postRaw('webNotes',{id:'1:web-notes',active:true,notesRevision:revision,edits:queue[0]}) :
          await (async()=>{
            const options=await signed({id:'1:web-notes',active:true,notesRevision:revision,edits:queue[0]});
            const response=await fetch(endpoint+'?action=webNotes',{...options,credentials:'omit',redirect:'follow',signal:AbortSignal.timeout(20000)});
            if(!response.ok)throw Error();
            return response.json();
          })();
        if(data.error){
          error=({422:'관심사업은 숨길 수 없습니다.',409:'다른 기기에서 변경했습니다.',403:'관리자 등록 상태를 확인하세요.'})[data.error]||'';
          throw Error();
        }
        ingest(data);queue.shift();projectEdits();
      }
    }catch(_){
      error=(error||'저장 결과를 확인하지 못했습니다.')+' 미확인 변경을 되돌리고 다시 조회합니다.';
      queue.length=0;projectEdits();
    }finally{
      busy=false;
      for(const c of controls.values())c.root.removeAttribute('aria-busy');
      refreshRows();notify(error||'저장했습니다.',error?6000:1800);
      if(error)read(true);
    }
  }
  window.addEventListener('beforeunload',e=>{if(busy){e.preventDefault();e.returnValue='';}});
  const controlsFor=s=>s.startsWith('#panel-')?controls.get('#view-g2b'):controls.get(s);
  function paint(){const next=activeScope();if(next!==scope){clear();scope=next;}for(const [view,c] of controls){const show=pc()&&admin&&ready&&!!scope&&(view==='#view-g2b'?scope.startsWith('#panel-'):scope===view);if(c.root.hidden===show)c.root.hidden=!show;if(!show)continue;const list=rows(scope),mode=hiddenMode(scope);const picked=list.filter(r=>selected.has(idOf(r))&&visible(r));const allowed=picked.filter(r=>mode?hiddenRow(r):!protectedRow(r)&&!hiddenRow(r));const count=[...entries.values()].filter(v=>v.kind==='hide'&&belongs(v.id,scope)).length;c.action.textContent=(mode?'선택 공고 복원':'선택 공고 숨기기')+(allowed.length?' ('+allowed.length+')':'');c.action.disabled=!allowed.length;c.toggle.textContent=mode?'일반 목록':'숨긴 사업 '+count+'건';c.toggle.setAttribute('aria-pressed',String(mode));c.action.title=picked.length>allowed.length?'관심사업 제외 · '+allowed.length+'건 처리':'Ctrl+클릭: 개별 복수 선택 / Shift+클릭: 범위 선택';const present=new Set(list.map(idOf));const noArchive=!mode||![...entries.values()].some(v=>v.kind==='hide'&&belongs(v.id,scope)&&!present.has(v.id));if(c.archive.hidden!==noArchive)c.archive.hidden=noArchive;for(const r of list)r.toggleAttribute('data-web-note-selected',selected.has(idOf(r))&&visible(r));}}
  function choose(row,event){const list=rows(scope).filter(visible),id=idOf(row);if(!list.includes(row))return;const add=event.ctrlKey||event.metaKey;if(event.shiftKey&&list.some(r=>idOf(r)===anchor)){const a=list.findIndex(r=>idOf(r)===anchor),b=list.indexOf(row);if(!add)selected.clear();for(const r of list.slice(Math.min(a,b),Math.max(a,b)+1))selected.add(idOf(r));}else if(add){if(selected.has(id))selected.delete(id);else selected.add(id);anchor=id;}else{selected.clear();selected.add(id);anchor=id;}paint();}
  // Called by the existing row highlight handler before its single-selection logic.
  window.webNotesSelection=e=>{if(!pc()||!admin||!ready||!activeScope()||!(e.target instanceof Element))return false;const r=e.target.closest('tbody tr');if(!r||!rows(activeScope()).includes(r)||e.target.closest('a,button,input,select,textarea,.col-grip,[role="link"]'))return false;choose(r,e);return true;};
  document.addEventListener('mousedown',e=>{if(pc()&&admin&&ready&&(e.ctrlKey||e.metaKey||e.shiftKey)&&rows(activeScope()).includes(e.target.closest('tbody tr'))&&!e.target.closest('a,button,input,select,textarea,.col-grip'))e.preventDefault();});
  function archive(){const list=rows(scope),present=new Set(list.map(idOf)),records=[...entries.values()].filter(v=>v.kind==='hide'&&belongs(v.id,scope)&&!present.has(v.id));if(!records.length)return;const dialog=document.createElement('dialog');dialog.className='web-notes-archive';const heading=document.createElement('h3');heading.textContent='조회 기간이 지난 숨긴 사업';dialog.append(heading);for(const record of records){const label=document.createElement('label'),check=document.createElement('input');check.type='checkbox';check.value=record.id;label.append(check,document.createTextNode(' '+(record.title||record.id)));dialog.append(label);}const ok=document.createElement('button'),close=document.createElement('button');ok.textContent='선택 공고 복원';close.textContent='닫기';ok.onclick=async()=>{const ids=new Set([...dialog.querySelectorAll('input:checked')].map(e=>e.value));if(await save(records.filter(v=>ids.has(v.id)).map(v=>({kind:'hide',id:v.id,title:v.title,value:''}))))dialog.close();};close.onclick=()=>dialog.close();dialog.append(ok,close);dialog.addEventListener('close',()=>dialog.remove());document.body.append(dialog);dialog.showModal();}
  for(const view of Object.keys(scopes)){const bar=document.querySelector(view+' .unified-search-row');if(!bar)continue;const root=document.createElement('span');root.className='web-hide-controls';root.hidden=true;root.innerHTML='<button type="button" class="web-hide-action" disabled>선택 공고 숨기기</button><button type="button" class="web-hide-toggle">숨긴 사업 0건</button><button type="button" class="web-hide-archive" hidden>기간 경과 목록</button>';bar.append(root);const [action,toggle,archiveButton]=root.querySelectorAll('button');controls.set(view,{root,action,toggle,archive:archiveButton});action.onclick=()=>{if(!scope)return;const mode=hiddenMode(scope);const edits=rows(scope).filter(r=>visible(r)&&selected.has(idOf(r))&&(mode?hiddenRow(r):!protectedRow(r)&&!hiddenRow(r))).map(r=>({kind:'hide',id:idOf(r),title:rowTitle(r),value:mode?'':'1'}));if(edits.length)save(edits);};toggle.onclick=()=>{if(!scope)return;modes.set(scope,!hiddenMode(scope));clear();if(scope==='#view-koica')document.getElementById('koicaAll')?.click();refreshFilters();paint();};archiveButton.onclick=archive;}
  document.addEventListener('click',e=>{const btn=e.target.closest('#view-koica .pmc-edit');if(!btn||btn.disabled||editing)return;const id=btn.dataset.pmc,old=value('pmc',id),inp=document.createElement('input');inp.type='text';inp.className='pmc-input';inp.maxLength=200;inp.value=old;inp.placeholder='업체명 입력';editing={button:btn,input:inp};btn.replaceWith(inp);let done=false;const finish=async commit=>{if(done)return;done=true;const val=inp.value.trim(),title=rowTitle(inp.closest('tr'));inp.replaceWith(btn);editing=null;updatePmc();if(commit&&val!==old)await save([{kind:'pmc',id,title,value:val}]);};inp.addEventListener('blur',()=>finish(true));inp.addEventListener('keydown',e=>{if(e.key==='Enter'||e.key==='Escape'){e.preventDefault();finish(e.key==='Enter');}});inp.focus();inp.select();});
  let queued=false;function schedule(){if(queued)return;queued=true;requestAnimationFrame(()=>{queued=false;paint();});}
  new MutationObserver(schedule).observe(document.body,{subtree:true,attributes:true,attributeFilter:['class','hidden','data-layout']});
  mq.addEventListener('change',()=>{clear();modes.clear();refreshFilters();updatePmc();paint();read(true);});
  // Read independently of the star connection or page generation. Resume immediately
  // when a backgrounded phone/tablet returns; poll only while the page is visible.
  window.addEventListener('focus',()=>read(true));
  document.addEventListener('visibilitychange',()=>{if(!document.hidden)read(true);});
  window.addEventListener('pageshow',e=>{if(e.persisted)read(true);});
  window.addEventListener('online',()=>read(true));
  setInterval(()=>read(),30000);
  if(restoreCache())refreshRows();
  read(true,typeof firstNotesRead==='undefined'?null:firstNotesRead);
  return {access(a,s){const changed=admin!==a,ids=JSON.stringify([s?.ids,s?.koicaIds]),before=JSON.stringify([starState?.ids,starState?.koicaIds]);admin=a;starState=s;if(changed){clear();if(!admin)modes.clear();}updatePmc();if(changed||ids!==before)refreshFilters();paint();read();}};
}
