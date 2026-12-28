(() => {
  const endpoint = dashboardApi;
  const byId = id => document.getElementById(id);
  const role = byId('starRole');
  const setup = byId('starSetup');
  const retry = byId('starRetry');
  let storage = 'loading', connectionError = '', readId = 0;
  const status = document.createElement('div');
  status.id = 'starMessage';
  status.setAttribute('role', 'status');
  status.hidden = true;
  document.body.append(status);
  let state, device, etag, timer, hideTimer, busy = false, failures = 0;
  let pending = null, readController;
  const initialWeekly = byId('weeklySummaryBox').value;
  const weeklyTail = initialWeekly.slice(initialWeekly.indexOf('\n\n2. 주요 키워드'));
  function notify(text, delay = 0) {
    clearTimeout(hideTimer);
    status.textContent = text;
    status.hidden = !text;
    if (delay) hideTimer = setTimeout(() => status.hidden = true, delay);
  }

  const encode = data => btoa(String.fromCharCode(...new Uint8Array(data)));
  function keyStore(create) {
    return new Promise((resolve, reject) => {
      const open = indexedDB.open('g2b-star-device-v1', 1);
      open.onupgradeneeded = () => open.result.createObjectStore('device');
      open.onerror = () => reject(open.error);
      open.onsuccess = () => {
        const db = open.result;
        const tx = db.transaction('device', create ? 'readwrite' : 'readonly');
        const store = tx.objectStore('device');
        const request = store.get('key');
        let keys;
        request.onsuccess = () => {
          keys = create || request.result;
          if (create) store.put(create, 'key');
        };
        tx.oncomplete = () => { db.close(); resolve(keys); };
        tx.onabort = () => { db.close(); reject(tx.error); };
      };
    });
  }

  const isAdmin = () => Boolean(device?.key && state?.device && device.fingerprint === state.device);
  const progressOptions = ["확인중","견적중","영업보호걸림","입찰예정","보류","포기","입찰완료","결과대기중"];
  const progressClass = {"확인중":"progress-check","견적중":"progress-quote","영업보호걸림":"progress-lock","입찰예정":"progress-bid","보류":"progress-hold","포기":"progress-drop","입찰완료":"progress-done","결과대기중":"progress-wait"};
  const normalizeProgress = s => s === '영업보호 걸림' ? '영업보호걸림' : s === '투찰예정' ? '입찰예정' : String(s || '');
  // Keep the deployed Apps Script protocol compatible with existing stored values.
  const apiProgress = s => s === '입찰예정' && !state?.statusOptions?.includes(s) ? '투찰예정' : s;
  const supportsProgress = () => Array.isArray(state?.statusOptions) && progressOptions.every(s=>state.statusOptions.includes(apiProgress(s)));

  function showAccess() {
    const admin = isAdmin();
    document.querySelectorAll('[data-admin-only]').forEach(el => { el.hidden = !admin; });
    const code = byId('starCode');
    setup.hidden = admin || !state || storage !== 'ready';
    if (setup.hidden) {
      code.hidden = true;
      code.value = '';
      setup.textContent = '관리자 브라우저 등록';
    }
    if (connectionError) {
      role.textContent = connectionError + (device?.key ? ' 이 브라우저에 등록 정보가 남아 있습니다.' : '');
    } else if (!state || storage === 'loading') {
      role.textContent = '별표 연결과 이 브라우저의 등록 정보를 확인하고 있습니다…';
    } else if (storage === 'failed') {
      role.textContent = '이 브라우저의 저장소를 읽지 못했습니다. 일반 창에서 등록 상태를 다시 확인하세요.';
    } else if (admin) {
      role.textContent = '이 브라우저에서 별표를 관리할 수 있습니다.' + (supportsProgress() ? ' 발굴 진행상태도 변경할 수 있습니다.' : ' 진행상태 변경은 Apps Script 업데이트 후 가능합니다.');
    } else if (device?.key) {
      role.textContent = '보기 전용 · 저장된 등록 코드가 현재 코드와 다릅니다. 가장 최근에 발급한 코드로 등록하세요.';
    } else {
      role.textContent = '보기 전용 · 이 브라우저에 저장된 등록 정보가 없습니다. 등록했던 브라우저와 프로필을 확인하거나 기존 코드를 입력하세요.';
    }
  }

  // Other tabs and restored pages can outlive a registration. Read the local
  // non-exportable key again without sending the code or key to another tab.
  async function readDevice() {
    const current = ++readId;
    const before = device;
    try {
      const saved = await keyStore();
      if (current !== readId) return;
      device = saved;
      storage = 'ready';
    } catch {
      if (current !== readId) return;
      storage = 'failed';
      device = undefined;
    }
    if (state && (before?.fingerprint !== device?.fingerprint || !!before?.key !== !!device?.key)) paint();
    else showAccess();
  }
  function checkAccess() {
    readDevice();
    sync();
  }
  retry.onclick = checkAccess;
  // Broadcast only a change notification. Each tab reads its own origin's key store.
  const registrationEvent = 'g2b-star-registration-updated';
  window.addEventListener('storage', event => {
    if (event.key === registrationEvent) checkAccess();
  });
  setup.onclick = async () => {
    const code = byId('starCode');
    if (code.hidden) {
      code.hidden = false;
      code.focus();
      setup.textContent = '등록 확인';
      return;
    }
    try {
      const bytes = new TextEncoder().encode(code.value.trim());
      code.value = '';
      const fingerprint = encode(await crypto.subtle.digest('SHA-256', bytes));
      if (!state || fingerprint !== state.device) {
        notify('등록 코드를 확인하세요. 발급 직후라면 잠시 후 다시 시도하세요.', 5000);
        sync();
        return;
      }
      const key = await crypto.subtle.importKey('raw', bytes, {name:'HMAC', hash:'SHA-256'}, false, ['sign']);
      const saved = await keyStore({key, fingerprint});
      ++readId;
      device = saved;
      storage = 'ready';
      paint();
      try { localStorage.setItem(registrationEvent, String(Date.now())); } catch { /* recheck on focus */ }
      notify('이 브라우저에 관리자 등록을 저장했습니다.', 3000);
    } catch {
      notify('이 브라우저에서는 기기 등록 정보를 저장할 수 없습니다.', 6000);
    }
  };

  let onlyInterested = false;
  function filterPlans(selected, ready) {
    if (!byId('koicaOnly')) return;
    if (!ready) onlyInterested = false;
    let count = 0;
    for (const row of document.querySelectorAll('#view-koica tr[data-koica-row]')) {
      const active = selected.has(row.querySelector('[data-star]')?.dataset.star);
      if (active) count++;
      row.hidden = onlyInterested && !active;
    }
    byId('koicaAll').setAttribute('aria-pressed', String(!onlyInterested));
    byId('koicaOnly').setAttribute('aria-pressed', String(onlyInterested));
    byId('koicaOnly').disabled = !ready;
    byId('koicaCount').textContent = ready ? count+'건' : '–';
    byId('koicaNote').textContent = !ready ? '관심사업 저장 기능을 연결하기 전입니다.' :
      onlyInterested && !count ? '별표를 등록한 사업이 없습니다.' : '';
  }
  for (const id of ['koicaAll','koicaOnly']) {
    byId(id)?.addEventListener('click', () => {
      onlyInterested = id === 'koicaOnly';
      paint();
    });
  }
  function paint() {
    if (!state) return;
    const admin = isAdmin();
    showAccess();
    const ready = Array.isArray(state.koicaIds);
    const selected = new Set([...state.ids, ...(ready ? state.koicaIds : [])]);
    if (pending && typeof pending.active === 'boolean') {
      if (pending.active) selected.add(pending.id);
      else selected.delete(pending.id);
    }
    for (const button of document.querySelectorAll('[data-star]')) {
      const id = button.dataset.star;
      const active = id ? selected.has(id) : button.classList.contains('registered');
      const plan = id.startsWith('K:');
      if (plan && !ready) {
        button.disabled = true;
        button.title = '관심사업 연결 대기 중';
        button.setAttribute('aria-label', button.title);
        continue;
      }
      const label = (plan ? '관심사업' : '발굴') + (active ? ' 등록 해제' : ' 등록');
      const inSheet = Boolean(button.closest('table.card-table'));
      button.disabled = !inSheet || !admin || !id || Boolean(pending);
      button.title = !inSheet ? '시트에서만 변경 가능' : !id ? '공고번호 확인 필요' : admin ? label : '보기 전용';
      button.setAttribute('aria-label', inSheet && admin ? label : (active ? (plan ? '관심사업' : '발굴 등록됨') : '미등록'));
      button.setAttribute('aria-pressed', String(active));
      button.classList.toggle('registered', active);
      button.textContent = active ? '★' : '☆';
    }
    for (const el of document.querySelectorAll('#panel-4 [data-progress-id]')) {
      const editable=admin && supportsProgress() && !!el.dataset.progressId;
      const select=el.querySelector('select'), badge=el.querySelector('.progress-read');
      select.hidden=!editable;
      badge.hidden=editable;
      select.disabled=!editable || Boolean(pending);
      select.value=el.dataset.progressValue;
      select.className='progress-select '+(progressClass[select.value]||'progress-hold');
    }
    filterPlans(selected, ready);
    const count = state.count + (pending && typeof pending.active==='boolean' && !pending.id.startsWith('K:') ? (pending.active ? 1 : -1) : 0);
    document.querySelector('#favMetric .metric-value').firstChild.nodeValue = count;
    document.querySelector('#panel-4 .current-tab-cap').lastChild.nodeValue = ' (총 ' + count + '건)';
  }

  // Keep the existing table headers, home cards and calendar in sync from one response.
  function project(data) {
    const today = new Date(Date.now()+9*3600000).toISOString().slice(0,10);
    const headers = [...document.querySelectorAll('#panel-4 th')].map(h => ({field:h.dataset.field || h.textContent.trim(),label:h.textContent.trim()}));
    const date = text => {
      const m = String(text).match(/^(\d{4})\D*(\d{1,2})\D*(\d{1,2})/);
      return m ? m[1]+'-'+m[2].padStart(2,'0')+'-'+m[3].padStart(2,'0') : '';
    };
    const badge = (text, cls) => '<span class="st-badge st-'+cls+'">'+escaped(text)+'</span>';
    const safe = u => /^https?:\/\//i.test(u) ? u : '';
    const bids = new Map();
    for (const row of document.querySelectorAll('#panel-2 tr[data-key]')) {
      const link = row.querySelector('a.bid-link');
      if (link) bids.set(row.dataset.key, link);
    }
    const entries = data.records.map(r => {
      const title = r['사업명'], org = r['발주/수요기관'], status = normalizeProgress(r['발굴 진행상태']);
      const stage = r['원본시트'].slice(3), no = r['공고/등록번호'].trim();
      const id = no && /^[123]\. /.test(r['원본시트']) ? r['원본시트'][0]+':'+no : '';
      const star = '<button disabled type="button" class="home-star registered" data-star="'+escaped(id)+'">★</button>';
      const amount = Number(r['예산/추정가격'].replace(/[^0-9]/g,'')) || 0;
      const money = amount ? amount.toLocaleString('ko-KR')+'원' : '금액 미확인';
      const files = [1,2,3].map(n=>safe(r['규격서링크'+n])).filter(Boolean);
      const bid = stage === '본규격' && bids.get('NO:' + no);
      const directLink = bid?.href || r['링크'];
      const url = stage==='본규격' && /^https?:\/\/(www\.)?g2b\.go\.kr\/link\//i.test(directLink) ? directLink : '';
      const link = (url, label, cls) => `<a class="${cls}" href="${escaped(url)}" target="_blank" rel="noopener">${escaped(label)}</a>`;
      const detail = escaped(JSON.stringify({stage,title,files,fields:Object.entries(r).filter(([k])=>!k.includes('링크')).map(([k,v])=>[k==='발주/수요기관'?'발주기관':k,k==='발굴 진행상태'?normalizeProgress(v):v])}));
      const homeTitle = url ? link(url,title,'home-title-link') :
        `<button class="home-title-link" data-detail="${detail}" onclick="showHomeDetail(this)">${escaped(title)}</button>`;
      const statusHtml = '<span class="st-badge progress-read '+(progressClass[status]||'progress-hold')+'">'+escaped(status||'미지정')+'</span>';
      const statusChoices = (progressOptions.includes(status) ? '' : '<option value="'+escaped(status)+'" disabled>'+escaped(status||'상태 선택')+'</option>')+
        progressOptions.map(s=>'<option value="'+escaped(s)+'" class="'+progressClass[s]+'" '+(s===status?'selected':'')+'>'+escaped(s)+'</option>').join('');
      const statusControl = '<span class="progress-control" data-progress-id="'+escaped(id)+'" data-progress-value="'+escaped(status)+'">'+statusHtml+
        '<select hidden disabled class="progress-select '+(progressClass[status]||'progress-hold')+'" aria-label="발굴 진행상태 변경: '+escaped(title)+'">'+statusChoices+'</select></span>';
      const deadline = stage==='발주계획' ? '' : date(r['마감/발주시기']);
      const days = (Date.parse(deadline)-Date.parse(today))/86400000;
      const due = !Number.isFinite(days) ? '' : `<span class="dday ${days<0?'d-end':days<=3?'d-urgent':'d-normal'}">${days<0?'마감':days===0?'D-Day':'D-'+days}</span>`;
      const card = `<div class="home-item home-action-item">${star}<div class="home-item-body">
        <div class="home-item-meta">${statusHtml}</div>
        <div class="home-fav-title">${homeTitle}</div><div class="home-item-sub">${escaped(org)}</div>
        <div class="home-item-foot"><strong>${money}</strong><span>${escaped(r['등록일시'].slice(0,16))}</span></div></div></div>`;
      const cells = headers.map(({field:k,label}) => {
        let content = escaped(r[k] || ''), cls = 'ctr';
        if (k==='발굴 등록') content = star;
        if (k==='발굴 진행상태') content = statusControl;
        if (['발주기관','수요기관','발주/수요기관'].includes(k)) { cls='org-cell'; content = '<span class="org-val">'+escaped(org)+'</span>'; }
        if (k==='사업명') {
          cls = 'card-title';
          const attr = 'data-rid="NO:'+escaped(no)+'"';
          if (url) {
            const share = bid?.closest('tr').querySelector('[data-label="공유"] button');
            content = `<a class="bid-link read-target" ${attr} href="${escaped(url)}" target="_blank" rel="noopener" onclick="markRead(this)">${escaped(title)}↗</a>`;
            content += share ? share.outerHTML : `<button class="copy-btn" data-title="${escaped(title)}" data-cat="${escaped(r['사업분야'])}" data-org="${escaped(org)}" data-amt="${money}" data-dt="${escaped(r['마감/발주시기'])}" data-url="${escaped(url)}" onclick="shareNotice(this)">공유</button>`;
          } else {
            content = `<span class="read-target" ${attr}>${escaped(title)}</span>`;
            if (stage !== '본규격') content += `<button class="copy-btn" data-copy="${escaped(title)}" onclick="copyText(this)">복사</button>`;
          }
        }
        if (k==='규격서첨부') content = files.length ?
          '<div class="spec-links">'+files.map((u,i)=>link(u,'규격서'+(i+1),'dl-btn')).join(' ')+'</div>' : '-';
        if (k==='마감/발주시기') content += ' '+due;
        if (k==='예산/추정가격') { cls='num'; if(amount) content=amount.toLocaleString('ko-KR'); }
        return `<td class="${cls}" data-label="${escaped(label)}" data-field="${escaped(k)}">${content}</td>`;
      });
      const row = `<tr data-key="NO:${escaped(no)}" data-cat="${escaped(r['사업분야'])}" data-amt="${amount}" data-home-due="${escaped(status==='포기'?'':deadline)}" data-progress-status="${escaped(status)}" data-progress-deadline="${escaped(deadline)}">${cells.join('')}</tr>`;
      return {id, row, card, title, org, status, date:deadline, stamp:r['등록일시'], days:status==='포기'?NaN:days};
    }).sort((a,b)=>b.stamp.localeCompare(a.stamp));
    const sorted = [...entries].sort((a,b)=>(a.days??NaN)-(b.days??NaN) || Number(!isFinite(a.days))-Number(!isFinite(b.days)));
    const soon = sorted.filter(e=>e.days>=0 && e.days<=7);
    function cards(items,empty) {
      const list = items.map(e=>e.card);
      if (!list.length) return '<div class="muted home-empty">'+empty+'</div>';
      return '<div class="home-page-list">'+list.join('')+'</div><div class="home-pagination" hidden><button type="button" data-home-page="-1" aria-label="이전 페이지">‹</button><span class="home-page-number" aria-live="polite"></span><button type="button" data-home-page="1" aria-label="다음 페이지">›</button></div>';
    }
    const lines = entries.slice(0,10).map(e=>`- [${e.status}] ${e.title} (${e.org})`);
    return {...data,ids:entries.map(e=>e.id), count:entries.length,
      check:entries.filter(e=>e.status==='확인중').length, quote:entries.filter(e=>e.status==='견적중').length,
      dueCount:soon.length, calendar:entries.filter(e=>e.date),
      rows:entries.map(e=>e.row).join('')||`<tr><td colspan="${headers.length}" class="empty">표시할 데이터가 없습니다.</td></tr>`,
      home:cards(sorted,'등록된 발굴대상 사업이 없습니다.'),
      summary:`[주간 활동 현황 - ${today}]\n\n1. 발굴대상 사업 진행 현황\n`+(lines.join('\n')||'- 등록된 발굴대상 사업 없음')};
  }

  function widget(id, html) {
    const box = byId(id);
    const page=Number(box.dataset.homePage||0);
    box.replaceChildren(box.querySelector('.widget-head'));
    box.insertAdjacentHTML('beforeend', html);
    renderHomePage(box,page);
  }
  function render(data) {
    state = data;
    widget('home-fav', data.home);
    document.querySelector('#panel-4 tbody').innerHTML = data.rows;
    setSpecTargets(byId('panel-4'));
    document.querySelector('#favMetric .metric-note').lastChild.nodeValue =
      '확인중 ' + data.check + ' · 견적중 ' + data.quote;
    CAL_EVENTS.splice(0, CAL_EVENTS.length, ...data.calendar);
    renderCalendar();
    byId('weeklySummaryBox').value = data.summary + weeklyTail;
    // Preserve the page's stage links and award history controls after a live update.
    const sources = new Map();
    for (const button of document.querySelectorAll('#panel-0 [data-star], #panel-1 [data-star]')) {
      const next = button.closest('tr').querySelector('.stage-next');
      if (next && button.dataset.star) sources.set(button.dataset.star, next);
    }
    for (const row of document.querySelectorAll('#panel-4 tr[data-key]')) {
      const id = row.querySelector('[data-star]')?.dataset.star;
      const next = sources.get(id);
      if (next) row.querySelector('.card-title')?.append(next.cloneNode(true));
      for (const text of row.querySelectorAll('.read-target, .org-val')) text.title = text.textContent.trim();
      const org = row.querySelector('.org-val');
      if (org && Object.hasOwn(ORG_HISTORY, org.textContent)) {
        const button = document.createElement('button');
        button.className = 'org-btn';
        button.textContent = '이력';
        button.dataset.org = org.textContent;
        button.onclick = () => showOrgHist(button);
        org.after(button);
      }
    }
    applyReadMarks();
    if (byId('panel-4').classList.contains('active')) applyFilter(false);
  }

  async function signed(change) {
    const wireChange = change.status ? {...change, status:apiProgress(change.status)} : change;
    const message = JSON.stringify({...wireChange, version:state.version,
      origin:location.origin, time:Math.floor(Date.now()/1000)});
    const bytes = await crypto.subtle.sign('HMAC', device.key,
      new TextEncoder().encode(message));
    return {method:'POST', headers:{'Content-Type':'text/plain'},
      body:JSON.stringify({message, signature:encode(bytes)})};
  }

  // Keyword settings use the existing administrator signing key.
  const keywordButton = byId('keywordAdmin');
  if (keywordButton) {
    const dialog = document.createElement('dialog');
    dialog.style.cssText = 'width:min(520px,90vw);max-height:80vh;overflow:auto;border:1px solid #aaa;border-radius:12px;padding:20px;background:var(--card);color:var(--text)';
    document.body.append(dialog);
    const heading = document.createElement('h3'); heading.textContent = '키워드 관리'; dialog.append(heading);
    const msg = document.createElement('p'); msg.setAttribute('role','status'); dialog.append(msg);
    const body = document.createElement('div'); dialog.append(body);
    const close = document.createElement('button'); close.textContent='닫기'; close.className='copy-btn'; close.onclick=()=>dialog.close(); dialog.append(close);
    let settings, saving=false;
    function applyExclusions() {
      const words=settings.exclude.map(x=>x.toUpperCase());
      for (const row of document.querySelectorAll('table.card-table tbody tr')) {
        const panel=row.closest('.panel');
        if (!panel || !['panel-0','panel-1','panel-2','panel-3'].includes(panel.id)) continue;
        const cell=row.querySelector('[data-field="사업명"],[data-field="공고명"],[data-field="품명/사업명"]');
        row.classList.toggle('keyword-excluded',!!cell && words.some(w=>cell.textContent.toUpperCase().includes(w)));
      }
    }
    const css=document.createElement('style'); css.textContent='.keyword-excluded{display:none!important}'; document.head.append(css);
    async function readSettings() {
      const res=await fetch(endpoint+'?action=keywords',{cache:'no-store',credentials:'omit'});
      const data=await res.json();
      if (!Array.isArray(data.watch)||!Array.isArray(data.exclude)) throw Error('키워드 연결 실패 · Apps Script 업데이트 확인');
      settings=data; applyExclusions();
    }
    function renderSettings() {
      body.replaceChildren();
      for (const [kind,label] of [['watch','모니터링 키워드'],['exclude','제외 키워드']]) {
        const h=document.createElement('h4'); h.textContent=label+' ('+settings[kind].length+'개)'; body.append(h);
        const input=document.createElement('input'); input.placeholder='키워드 입력'; input.maxLength=100;
        const add=document.createElement('button'); add.className='copy-btn'; add.textContent='등록'; add.onclick=()=>save(kind,input.value,true);
        body.append(input,add);
        for(const word of settings[kind]) {
          const row=document.createElement('div'); row.style.cssText='display:flex;justify-content:space-between;gap:8px;padding:5px';
          const name=document.createElement('span'); name.textContent=word;
          const del=document.createElement('button'); del.className='copy-btn'; del.textContent='삭제'; del.onclick=()=>save(kind,word,false); row.append(name,del); body.append(row);
        }
      }
    }
    async function save(kind,word,active) {
      word=word.trim(); if (!word||saving||!isAdmin()) return;
      saving=true; msg.textContent='저장 중…';
      try {
        const options=await signed({id:'1:keywords',kind,word,active});
        const res=await fetch(endpoint+'?action=keywords',{...options,credentials:'omit'});
        const data=await res.json();
        if (!Array.isArray(data.watch)||!Array.isArray(data.exclude)) throw Error('저장 실패');
        settings=data; applyExclusions(); renderSettings();
        msg.textContent='저장 완료 · 누락된 공고 복원 및 모니터링 결과는 다음 나라장터 갱신 후 반영됩니다.';
      } catch(e) {msg.textContent=e.message;} finally {saving=false;}
    }
    keywordButton.onclick=async()=>{if(!isAdmin())return; dialog.showModal(); body.replaceChildren(); msg.textContent='불러오는 중…'; try{await readSettings();renderSettings();msg.textContent='';}catch(e){msg.textContent=e.message;}};
    readSettings().catch(()=>{});
  }


  // Product settings use the existing administrator signing key.
  const ictProductButton = byId('ictProductAdmin');
  if (ictProductButton) {
    const dialog = document.createElement('dialog');
    dialog.className='ict-product-dialog';
    dialog.setAttribute('aria-labelledby','ictProductHeading');
    dialog.innerHTML='<div class="ict-product-head"><h3 id="ictProductHeading">모니터링 품목코드</h3><button type="button" class="copy-btn" data-ict-close>닫기</button></div>'+
      '<p class="ict-product-desc">등록된 세부품명번호와 일치하는 공고를 기존 공고 목록에 추가합니다. 유지보수 사업 및 기존 제외키워드는 수집하지 않습니다.</p>'+
      '<p class="ict-product-status" role="status"></p>'+
      '<form class="ict-product-add"><label><span>세부품명번호</span><input name="code" inputmode="numeric" pattern="[0-9]{10}" maxlength="10" required placeholder="10자리 코드"></label><label><span>세부품명</span><input name="name" maxlength="80" required placeholder="품목명"></label><button type="submit" class="admin-btn primary">등록</button></form>'+
      '<div class="ict-product-search"><strong data-ict-count></strong><input type="search" aria-label="품목 검색" placeholder="품목명 또는 코드 검색"></div>'+
      '<div class="ict-product-list" role="region" aria-label="등록된 품목"></div>';
    document.body.append(dialog);
    const status=dialog.querySelector('.ict-product-status'),list=dialog.querySelector('.ict-product-list');
    const form=dialog.querySelector('form'),search=dialog.querySelector('input[type=search]');
    let products=[],saving=false,loaded=false;
    function setBusy(value) {
      saving=value;
      for(const el of dialog.querySelectorAll('input,button:not([data-ict-close])')) el.disabled=value||!loaded;
    }
    function render() {
      list.replaceChildren();
      dialog.querySelector('[data-ict-count]').textContent='등록 '+products.length+'개';
      const q=search.value.trim().toLowerCase();
      for(const item of products.filter(x=>(x.code+' '+x.name).toLowerCase().includes(q))) {
        const row=document.createElement('div');row.className='ict-product-row';
        const body=document.createElement('div'),name=document.createElement('strong'),code=document.createElement('small');
        name.textContent=item.name;code.textContent=item.code;body.append(name,code);
        if(['8111189901','8111229901'].includes(item.code)){
          const note=document.createElement('small');note.textContent='유지보수 단독 매칭 제외';body.append(note);
        }
        const del=document.createElement('button');del.type='button';del.className='copy-btn';del.textContent='삭제';
        del.setAttribute('aria-label',item.name+' 삭제');del.onclick=()=>save(item.code,item.name,false);
        row.append(body,del);list.append(row);
      }
      if(!list.children.length)list.textContent='등록된 품목이 없습니다.';
    }
    async function response(res) {
      if(!res.ok)throw Error('품목코드 연결 실패');
      const data=await res.json();
      if(!Array.isArray(data.products)||!data.products.every(x=>typeof x.code==='string'&&/^[0-9]{10}$/.test(x.code)&&typeof x.name==='string'))throw Error('품목코드 연결 실패 · Apps Script 업데이트 확인');
      products=data.products;loaded=true;render();
    }
    async function save(code,name,active){
      if(saving||!loaded||!isAdmin())return;
      if(!/^[0-9]{10}$/.test(code)||!name.trim())return;
      if(active&&products.some(x=>x.code===code)){status.textContent='이미 등록된 품목코드입니다.';return;}
      setBusy(true);status.textContent='저장 중…';
      try{
        const options=await signed({id:'1:ict-products',code,name:name.trim(),active});
        await response(await fetch(endpoint+'?action=ictProducts',{...options,credentials:'omit'}));
        status.textContent='저장 완료 · 다음 나라장터 전체 갱신부터 적용';if(active)form.reset();
      }catch(e){status.textContent=e.message;}finally{setBusy(false);}
    }
    form.addEventListener('submit',e=>{e.preventDefault();save(form.elements.code.value.trim(),form.elements.name.value.trim(),true);});
    search.addEventListener('input',render);
    dialog.querySelector('[data-ict-close]').onclick=()=>dialog.close();
    ictProductButton.onclick=async()=>{
      if(!isAdmin()||saving)return;
      loaded=false;products=[];search.value='';render();setBusy(true);dialog.showModal();status.textContent='불러오는 중…';
      try{
        const options=await signed({id:'1:ict-products',active:true,read:true});
        await response(await fetch(endpoint+'?action=ictProducts',{...options,credentials:'omit'}));status.textContent='';
      }catch(e){status.textContent=e.message;}finally{setBusy(false);}
    };
  }

  // Manual collection uses the same signed administrator protocol as stars.
  const refreshControl = document.querySelector('.admin-refresh');
  if (refreshControl) {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'manual-refresh-button';
    button.title = '나라장터 즉시 갱신';
    button.setAttribute('aria-label', button.title);
    button.innerHTML = '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20 11a8 8 0 0 0-14-5L3 9m0-5v5h5M4 13a8 8 0 0 0 14 5l3-3m0 5v-5h-5"/></svg>';
    button.style.cssText = 'display:grid;place-items:center;width:36px;height:36px;border:1px solid var(--border,#dce2e8);border-radius:10px;background:transparent;color:inherit;cursor:pointer;padding:0';
    refreshControl.replaceChildren(button);
    const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
    async function followRun(runId, started) {
      // Only public run metadata is read here. Credentials stay in Apps Script.
      let complete = false;
      for (let i = 0; i < 42; i++) {
        await wait(complete ? 8000 : i < 8 ? 15000 : 45000);
        try {
          if (!complete && Number.isSafeInteger(runId)) {
            const r = await fetch('https://api.github.com/repos/pumpit700/b2g-auto/actions/runs/'+runId,
              {cache:'no-store', credentials:'omit', signal:AbortSignal.timeout(12000)});
            if (r.ok) {
              const run = await r.json();
              if (run.status !== 'completed') {
                notify(run.status === 'in_progress' ? '나라장터 수집·게시 중…' : '나라장터 수집 대기 중…');
                continue;
              }
              if (run.conclusion !== 'success') return '나라장터 수집 또는 게시 실패 · 실행 번호 '+runId;
              started = Date.parse(run.created_at) || started;
              complete = true;
            }
          }
          if (!complete && i % 3 !== 2) continue;
          const page = new URL(location.href);
          page.searchParams.set('_g2b', String(Date.now()));
          const res = await fetch(page, {cache:'no-store', signal:AbortSignal.timeout(30000)});
          if (!res.ok) continue;
          const match = (await res.text()).match(/const REFRESH_DATA\s*=\s*(\{[^\n]+\});/);
          if (!match) continue;
          const next = JSON.parse(match[1]);
          if (!(Date.parse(next.attempt) >= started)) continue;
          if (!next.complete || !(Date.parse(next.last) >= started))
            return '일부 나라장터 자료를 수집하지 못해 이전 완료 시각을 유지합니다.';
          notify('나라장터 갱신 완료 · 새 화면을 불러옵니다.');
          location.replace(page.href);
          return '';
        } catch (_) { /* A status check can be retried without dispatching again. */ }
      }
      return '나라장터 게시 확인이 지연되고 있습니다. 잠시 뒤 수집 시각을 확인하세요.';
    }
    button.onclick = async () => {
      if (!isAdmin() || button.disabled) return;
      button.disabled = true;
      button.setAttribute('aria-busy','true');
      const spin = button.querySelector('svg').animate([{transform:'rotate(0deg)'},{transform:'rotate(360deg)'}],{duration:1000,iterations:Infinity});
      notify('나라장터 즉시 수집 요청 중…');
      try {
        const started = Math.floor(Date.now()/1000)*1000;
        const options = await signed({id:'1:manual-g2b',active:true});
        const response = await fetch(endpoint+'?action=g2bRefresh', {...options,credentials:'omit',redirect:'follow',signal:AbortSignal.timeout(45000)});
        const data = await response.json();
        if (data.ok && data.status === 'queued') {
          notify('나라장터 요청 접수 · 게시 후 자동으로 화면이 바뀝니다.');
          const message = await followRun(data.runId, started);
          if (message) notify(message,12000);
          return;
        }
        if (data.error===409) sync();
        const reasons = {
          403:'이 브라우저의 관리자 등록을 확인하세요.',
          409:'관리자 정보가 바뀌었습니다. 동기화 후 다시 눌러주세요.',
          429:'이미 갱신을 요청했습니다. 잠시 뒤 다시 시도하세요.',
          503:'관리자 웹 앱 연결 또는 실행 권한을 확인하세요.',
          missing_token:'관리자 웹 앱에 GitHub 토큰이 설정되지 않았습니다.',
          dispatch:'나라장터 실행 요청이 거부됐습니다. HTTP '+data.status
        };
        notify(reasons[data.error] || '나라장터 수동 갱신용 Apps Script 배포를 확인하세요.',10000);
      } catch (_) {
        notify('수집 요청 결과를 확인하지 못했습니다. 잠시 뒤 수집 시각을 확인하세요.',10000);
      } finally {
        spin.cancel();
        button.removeAttribute('aria-busy');
        button.disabled=false;
      }
    };
  }

  function schedule(delay) {
    clearTimeout(timer);
    if (!document.hidden) timer = setTimeout(() => sync(), delay);
  }
  async function sync(change = null) {
    if (!change && (busy || document.hidden)) return;
    // A click takes priority over a background read, even on a slow connection.
    if (change) readController?.abort();
    const controller = new AbortController();
    if (!change) readController = controller;
    const timeout = setTimeout(() => controller.abort(), 15000);
    busy = true;
    retry.disabled = true;
    let refresh = false;
    const previous = state;
    try {
      if (change) {
        pending = change;
        paint();
        notify(change.status ? '진행상태 저장 중…' : '별표 저장 중…');
      }
      const options = change ? await signed(change) : {};
      const url = change ? endpoint : endpoint+'?tag='+encodeURIComponent(etag||'')+'&t='+Date.now();
      const response = await fetch(url, {...options, credentials:'omit', redirect:'follow', signal:controller.signal});
      if (!response.ok) throw new Error();
      const data = await response.json().catch(() => { throw Error('format'); });
      if (!change && pending) return;
      if (change && (data.error===409 || data.error===403)) {
        refresh = true;
        notify(data.error===403 ? '이 기기의 변경 권한을 확인해 주세요.' :
          '공고 또는 목록이 변경됐습니다. 최신 상태를 확인하고 다시 눌러 주세요.', 6000);
        return;
      }
      if (data.error) throw Error('service');
      connectionError = '';
      if (!data.unchanged) {
        if (!change && document.activeElement?.matches('.progress-select')) return;
        if(change?.status && typeof revealProgressGroup==='function') revealProgressGroup(change.status);
        render(project(data));
        etag = data.tag;
      }
      if (change) notify(change.status ? '진행상태를 저장했습니다.' : '별표를 저장했습니다.', 1800);
      else if (failures >= 3) notify('최신 별표를 확인했습니다.', 2800);
      failures = 0;
    } catch (error) {
      if (!change && pending) return;
      if (!change) {
        connectionError = error.message === 'format' ? '구글 웹 앱 응답을 읽을 수 없습니다. 배포 권한을 확인하세요.' :
          error.message === 'service' ? '구글 웹 앱이 별표 목록을 불러오지 못했습니다.' :
          '별표 서버에 연결하지 못했습니다. 잠시 후 다시 확인하세요.';
      }
      failures++;
      if (change) notify('저장을 확인하지 못했습니다. 다시 조회 후 변경 상태를 확인해 주세요.');
      else if (failures === 3) notify('별표 연결이 끊겼습니다. 자동으로 다시 확인합니다.');
    } finally {
      clearTimeout(timeout);
      if (!change) readController = null;
      if (!change && pending) return;
      busy = false;
      retry.disabled = false;
      pending = null;
      if (change || previous !== state) paint();
      else showAccess();
      schedule(refresh && change ? 50 : Math.min(60000, 5000 * 2 ** Math.min(failures,4)));
    }
  }
  document.addEventListener('change', event => {
    const select=event.target.closest('#panel-4 .progress-select');
    if (!select) return;
    const control=select.closest('[data-progress-id]');
    const value=select.value;
    if (!isAdmin() || !supportsProgress() || pending || !control?.dataset.progressId || !progressOptions.includes(value)) { paint(); return; }
    if (value!==control.dataset.progressValue) sync({id:control.dataset.progressId,status:value});
  });
  document.addEventListener('click', event => {
    const button = event.target.closest('table.card-table [data-star]');
    if (!button || button.disabled || !isAdmin()) return;
    if (pending) return;
    const id = button.dataset.star;
    if (id.startsWith('K:')) {
      if (Array.isArray(state.koicaIds)) {
        sync({id, active:!state.koicaIds.includes(id), plan:JSON.parse(button.dataset.plan)});
      }
    } else sync({id, active:!state.ids.includes(id)});
  });
  document.addEventListener('pointerup', event => {
    const button = event.target.closest('table.card-table [data-star]:disabled');
    if (!button || pending) return;
    const reason = !isAdmin() || !state ? role.textContent : button.title;
    notify(reason, 5500);
    if (!isAdmin()) readDevice();
  }, true);
  document.addEventListener('visibilitychange', () => document.hidden ? clearTimeout(timer) : checkAccess());
  window.addEventListener('pageshow', e => { if (e.persisted) checkAccess(); });
  window.addEventListener('focus', checkAccess);
  window.addEventListener('online', checkAccess);
  checkAccess();
})();
