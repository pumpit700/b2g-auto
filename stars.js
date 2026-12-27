// Browser enrollment shares only the public half of a non-exportable device key.
(() => {
  const endpoint = '__STAR_API__/stars';
  const byId = id => document.getElementById(id);
  const role = byId('starRole');
  const setup = byId('starSetup');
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
      const open = indexedDB.open('g2b-auto-stars', 1);
      open.onupgradeneeded = () => open.result.createObjectStore('device');
      open.onerror = () => reject(open.error);
      open.onsuccess = () => {
        const db = open.result;
        const tx = db.transaction('device', create ? 'readwrite' : 'readonly');
        const store = tx.objectStore('device');
        const request = store.get('key');
        let keys;
        request.onsuccess = () => {
          keys = request.result || create;
          if (!request.result && create) store.add(create, 'key');
        };
        tx.oncomplete = () => { db.close(); resolve(keys); };
        tx.onabort = () => { db.close(); reject(tx.error); };
      };
    });
  }

  async function loadDevice(create = false) {
    const keys = await keyStore(create && await crypto.subtle.generateKey(
      {name:'ECDSA', namedCurve:'P-256'}, false, ['sign','verify']));
    if (!keys) return;
    const bytes = await crypto.subtle.exportKey('spki', keys.publicKey);
    const digest = await crypto.subtle.digest('SHA-256', bytes);
    device = {key:keys.privateKey, code:encode(bytes),
      fingerprint:Array.from(new Uint8Array(digest), n => n.toString(16).padStart(2,'0')).join('')};
  }
  const isAdmin = () => Boolean(device && state && device.fingerprint === state.device);
  setup.onclick = async () => {
    try {
      await loadDevice(true);
      const code = byId('starCode');
      code.hidden = false;
      code.value = device.code;
      code.select();
      setup.textContent = '등록 코드 다시 선택';
      paint();
    } catch {
      notify('이 브라우저에서는 기기 등록 정보를 저장할 수 없습니다.', 6000);
    }
  };

  function paint() {
    if (!state) return;
    const admin = isAdmin();
    role.textContent = admin ? '이 브라우저에서 별표를 관리할 수 있습니다.' : '보기 전용';
    setup.hidden = admin;
    if (admin) byId('starCode').hidden = true;
    const selected = new Set(state.ids);
    if (pending) {
      if (pending.active) selected.add(pending.id);
      else selected.delete(pending.id);
    }
    for (const button of document.querySelectorAll('[data-star]')) {
      const id = button.dataset.star;
      const active = id ? selected.has(id) : button.classList.contains('registered');
      const label = active ? '발굴 등록 해제' : '발굴 등록';
      button.disabled = !admin || !id || Boolean(pending);
      button.title = !id ? '공고번호 확인 필요' : admin ? label : '보기 전용';
      button.setAttribute('aria-label', admin ? label : (active ? '발굴 등록됨' : '미등록'));
      button.setAttribute('aria-pressed', String(active));
      button.classList.toggle('registered', active);
      button.textContent = active ? '★' : '☆';
    }
    const count = state.count + (pending ? (pending.active ? 1 : -1) : 0);
    document.querySelector('#favMetric .metric-value').firstChild.nodeValue = count;
    document.querySelectorAll('.tab-btn .cnt')[4].textContent = count;
    document.querySelector('#panel-4 .current-tab-cap').lastChild.nodeValue = ' (총 ' + count + '건)';
  }

  function widget(id, html) {
    const box = byId(id);
    const expanded = box.querySelector('details[open]');
    box.replaceChildren(box.querySelector('.widget-head'));
    box.insertAdjacentHTML('beforeend', html);
    if (expanded && box.querySelector('details')) box.querySelector('details').open = true;
  }
  function render(data) {
    state = data;
    widget('home-fav', data.home);
    widget('home-due', data.due);
    document.querySelector('#panel-4 tbody').innerHTML = data.rows;
    document.querySelector('#favMetric .metric-note').lastChild.nodeValue =
      '확인중 ' + data.check + ' · 견적중 ' + data.quote;
    document.querySelector('#dueMetric .metric-value').firstChild.nodeValue = data.dueCount;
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
      const next = sources.get(row.querySelector('[data-star]')?.dataset.star);
      if (next) row.querySelector('.card-title')?.append(next.cloneNode(true));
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
    const message = JSON.stringify({...change, version:state.version,
      origin:location.origin, time:Math.floor(Date.now()/1000)});
    const bytes = await crypto.subtle.sign({name:'ECDSA', hash:'SHA-256'}, device.key,
      new TextEncoder().encode(message));
    return {method:'POST', headers:{'Content-Type':'application/json'},
      body:JSON.stringify({message, signature:encode(bytes)})};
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
    let refresh = false;
    const previous = state;
    try {
      if (change) {
        pending = change;
        paint();
        notify('별표 저장 중…');
      }
      const options = change ? await signed(change) : {headers:etag ? {'If-None-Match':etag} : {}};
      const response = await fetch(endpoint, {...options, credentials:'omit', redirect:'error',
        signal:controller.signal});
      if (change && (response.status === 409 || response.status === 403)) {
        refresh = true;
        notify(response.status === 403 ? '이 기기의 변경 권한을 확인해 주세요.' :
          '공고 또는 목록이 변경됐습니다. 최신 상태를 확인하고 다시 눌러 주세요.', 6000);
        return;
      }
      if (response.status !== 304) {
        if (!response.ok) throw new Error();
        const data = await response.json();
        if (!change && pending) return;
        render(data);
        etag = response.headers.get('ETag');
      }
      if (change) notify('별표를 저장했습니다.', 1800);
      else if (failures) notify('최신 별표를 확인했습니다.', 2800);
      failures = 0;
    } catch {
      if (!change && pending) return;
      failures++;
      notify(change ? '저장을 확인하지 못했습니다. 다시 조회 후 별표를 확인해 주세요.' :
        '별표 연결이 끊겼습니다. 자동으로 다시 확인합니다.');
    } finally {
      clearTimeout(timeout);
      if (!change) readController = null;
      if (!change && pending) return;
      busy = false;
      pending = null;
      if (change || previous !== state) paint();
      schedule(refresh && change ? 50 : Math.min(60000, 5000 * 2 ** Math.min(failures,4)));
    }
  }
  document.addEventListener('click', event => {
    const button = event.target.closest('[data-star]');
    if (!button || button.disabled || !isAdmin()) return;
    if (pending) return;
    const id = button.dataset.star;
    sync({id, active:!state.ids.includes(id)});
  });
  document.addEventListener('visibilitychange', () => document.hidden ? clearTimeout(timer) : sync());
  window.addEventListener('online', () => sync());
  loadDevice().catch(() => { role.textContent = '이 브라우저는 보기 전용입니다.'; }).finally(() => sync());
})();
