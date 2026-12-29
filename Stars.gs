// 관리자 스프레드시트에 연결된 Google Apps Script 전용
const FAV = '5. 발굴대상 사업';
const SOURCE = ['1. 발주계획', '2. 사전규격', '3. 본규격'];
const MATCH = '4. 키워드 매칭 공고';
const PROGRESS = ["확인중","견적중","영업보호걸림","투찰예정","보류","포기","입찰완료","결과대기중"];
const HEAD = ['발굴 등록','발굴 진행상태','사업분야','세부분류','업무구분','공고/등록번호','사업명','핵심키워드','발주/수요기관','담당자','예산/추정가격','등록일시','마감/발주시기','규격서링크1','규격서링크2','규격서링크3','발굴 등록일','원본시트','링크'];

function onOpen() {
  SpreadsheetApp.getUi().createMenu('별표 관리').addItem('브라우저 등록 코드 발급', 'issueCode').addToUi();
}

function issueCode() {
  const ui = SpreadsheetApp.getUi();
  const book = SpreadsheetApp.getActiveSpreadsheet();
  const owner = book.getOwner();
  if (!owner || !owner.getEmail() || Session.getEffectiveUser().getEmail() !== owner.getEmail()) {
    throw Error('관리자 시트 소유자만 코드를 발급할 수 있습니다.');
  }
  const sheet = book.getSheetByName(FAV);
  if (!sheet) throw Error('5번 시트를 확인하세요.');
  if (ui.alert('브라우저 등록', '새 코드를 발급하면 이전 브라우저의 변경 권한이 사라집니다. 계속할까요?', ui.ButtonSet.YES_NO) !== ui.Button.YES) return;
  const code = Utilities.getUuid() + Utilities.getUuid();
  const lock = LockService.getScriptLock();
  lock.waitLock(10000);
  try {
    PropertiesService.getScriptProperties().setProperties({book:book.getId(), key:code, revision:Utilities.getUuid()});
    CacheService.getScriptCache().remove('favorites-v2');
  } finally { lock.releaseLock(); }
  ui.showModalDialog(HtmlService.createHtmlOutput(
    '<p>홈페이지 관리자 메뉴에만 입력하세요. 채팅이나 캡처로 공유하지 마세요.</p>' +
    '<input readonly type="password" style="width:95%" value="' + code + '">' +
    '<button onclick="const i=document.querySelector(\'input\');i.type=\'text\';i.select();const ok=document.execCommand(\'copy\');i.type=\'password\';this.innerText=ok?\'복사 완료\':\'다시 시도\'">등록 코드 복사</button>'
  ).setHeight(155),'관리자 브라우저 등록');
}

function json_(data) {
  return ContentService.createTextOutput(JSON.stringify(data)).setMimeType(ContentService.MimeType.JSON);
}
function hash_(value) {
  return Utilities.base64Encode(Utilities.computeDigest(Utilities.DigestAlgorithm.SHA_256, value, Utilities.Charset.UTF_8));
}
function read_(sheet, accept) {
  const range = sheet.getDataRange();
  const [headers, ...rows] = range.getDisplayValues();
  if (sheet.getName() === FAV && headers.join('|') !== HEAD.join('|')) throw Error('열 확인 필요');
  const result = [];
  rows.forEach((values,i) => {
    const row = {_row:i+2};
    headers.forEach((key,j) => { row[key] = values[j]; });
    if (accept && !accept(row)) return;
    if (accept || checked_(row)) {
      headers.forEach((key,j) => {
        if (key.includes('링크') && values[j] && !/^https?:\/\//i.test(values[j])) {
          const rich = sheet.getRange(i+2,j+1).getRichTextValue();
          row[key] = rich && rich.getLinkUrl() || '';
        }
      });
    }
    result.push(row);
  });
  return result;
}
function checked_(r) { return /^(true|★|1|y|yes|ㅇ)$/i.test(r['발굴 등록'].trim()); }
// KOICA annual plans do not belong to the G2B pipeline or its deadline calendar.
const KOICA_FAV = 'KOICA 관심사업';
const KOICA_HEAD = ['사업ID','관심','연도','수원국','입찰구분','발주명','최초 등록일'];
function koicaRows_(book) {
  const sheet = book.getSheetByName(KOICA_FAV);
  if (!sheet) return [];
  const [headers,...rows] = sheet.getDataRange().getDisplayValues();
  if (headers.join('|') !== KOICA_HEAD.join('|')) throw Error('KOICA 열 확인 필요');
  return rows.map(([id,flag],i)=>({id,active:/^true$/i.test(flag),row:i+2}));
}
function revise_(config, cache, properties) {
  cache.remove('favorites-v2');
  config.revision = Utilities.getUuid();
  properties.setProperty('revision',config.revision);
}
function state_(rows, config, koicaRows) {
  const records = rows.filter(r => checked_(r) && (r['공고/등록번호'] || r['사업명'])).map(r => {
    const out = {};
    HEAD.forEach(k => { if (k !== '발굴 등록') out[k] = r[k]; });
    return out;
  });
  const koicaIds = koicaRows.filter(r=>r.active).map(r=>r.id);
  return {records, koicaIds, statusOptions:PROGRESS, version:config.revision, device:hash_(config.key),
    tag:hash_(JSON.stringify([config.revision,records,koicaIds]))};
}
function lookup_(book, id) {
  const name = SOURCE[Number(id[0])-1], no = id.slice(2);
  const number = ['발주계획번호','사전규격등록번호','공고번호'][Number(id[0])-1];
  let found = read_(book.getSheetByName(name), r => (r[number] || '').trim() === no);
  if (!found.length) found = read_(book.getSheetByName(MATCH), r =>
    r['현재단계'] === name.slice(3) && (r['공고/등록번호'] || '').trim() === no);
  if (found.length !== 1) return null;
  const r = found[0];
  const title = r['공고명'] || r['품명/사업명'] || r['사업명'];
  if (!title) return null;
  const out = {...r, '발굴 등록':true, '발굴 진행상태':'확인중', '원본시트':name,
    '사업명':title, '공고/등록번호':no, '발주/수요기관':r['발주/수요기관'] || r['발주기관'] || r['수요기관'],
    '예산/추정가격':r['추정가격'] || r['배정예산액'] || r['예산금액'] || r['예산/추정가격'],
    '등록일시':r['공고일시'] || r['규격공개일시'] || r['진행일자'] || r['등록일시'],
    '마감/발주시기':r['마감일시'] || r['의견등록마감일'] || r['발주시기'],
    '링크':r['공고링크'] || r['바로가기링크'],
    '발굴 등록일':Utilities.formatDate(new Date(),'Asia/Seoul','yyyy-MM-dd HH:mm')};
  return HEAD.map(k => out[k] || '');
}
function verify_(body, config) {
  if (!config.key || !body || body.length > 4096) return null;
  try {
    const {message,signature} = JSON.parse(body);
    if (typeof message !== 'string' || typeof signature !== 'string') return null;
    const mac = Utilities.base64Encode(Utilities.computeHmacSha256Signature(message, config.key, Utilities.Charset.UTF_8));
    if (signature.length !== mac.length) return null;
    let mismatch = 0;
    for (let i=0;i<mac.length;i++) mismatch |= signature.charCodeAt(i) ^ mac.charCodeAt(i);
    if (mismatch) return null;
    const op = JSON.parse(message);
    if (typeof op.id !== 'string' ||
        !Number.isInteger(op.time) || Math.abs(Date.now()/1000-op.time)>90) return null;
    if (Object.prototype.hasOwnProperty.call(op,'status')) {
      if (!/^[123]:.{1,148}$/.test(op.id) || !PROGRESS.includes(op.status) ||
          Object.prototype.hasOwnProperty.call(op,'active')) return null;
      return op;
    }
    if (typeof op.active !== 'boolean') return null;
    if (/^K:[0-9a-f]{64}$/.test(op.id)) {
      if (!Array.isArray(op.plan) || op.plan.length !== 4 ||
          !op.plan.every(v=>typeof v === 'string' && v.length <= 512) ||
          !/^\d{4}$/.test(op.plan[0]) || !op.plan[3].trim()) return null;
    } else if (!/^[123]:.{1,148}$/.test(op.id)) return null;
    return op;
  } catch (_) { return null; }
}
function serve_(event, write) {
  const lock = LockService.getScriptLock();
  const cache = CacheService.getScriptCache();
  const properties = PropertiesService.getScriptProperties();
  try {
    if (!lock.tryLock(8000)) return json_({error:503});
    const config = properties.getProperties();
    if (!config.book || !config.key) return json_({error:503});
    const op = write && verify_(event.postData && event.postData.contents, config);
    if (write && !op) return json_({error:403});
    if (write && op.version !== config.revision) return json_({error:409});
    const cached = !write && cache.get('favorites-v2');
    let data;
    if (cached) data = JSON.parse(cached);
    else {
      const book = SpreadsheetApp.openById(config.book);
      const sheet = book.getSheetByName(FAV);
      const rows = read_(sheet);
      let koicaRows = koicaRows_(book);
      if (write && op.id.startsWith('K:')) {
        const matches = koicaRows.filter(r=>r.id===op.id);
        if (matches.length > 1) return json_({error:409});
        const row = matches[0];
        if (Boolean(row && row.active) !== op.active) {
          revise_(config, cache, properties);
          let plans = book.getSheetByName(KOICA_FAV);
          if (!plans) {
            plans = book.insertSheet(KOICA_FAV);
            plans.appendRow(KOICA_HEAD);
          }
          if (row) plans.getRange(row.row,2).setValue(op.active);
          else plans.appendRow([op.id,true,...op.plan.map(v=>v.startsWith('=') ? "'"+v : v),
            Utilities.formatDate(new Date(),'Asia/Seoul','yyyy-MM-dd HH:mm')]);
          SpreadsheetApp.flush();
          koicaRows = koicaRows_(book);
        }
      } else if (write) {
        const found = rows.filter(r => r['원본시트'] === SOURCE[Number(op.id[0])-1] && r['공고/등록번호'].trim() === op.id.slice(2));
        if (found.length>1) return json_({error:409});
        const row = found[0];
        if (Object.prototype.hasOwnProperty.call(op,'status')) {
          if (!row || !checked_(row)) return json_({error:409});
          if (row['발굴 진행상태'] !== op.status) {
            revise_(config, cache, properties);
            sheet.getRange(row._row, HEAD.indexOf('발굴 진행상태')+1).setValue(op.status);
            SpreadsheetApp.flush();
          }
        } else if (!!(row && checked_(row)) !== op.active) {
          const values = !row && lookup_(book, op.id);
          if (!row && !values) return json_({error:409});
          revise_(config, cache, properties);
          if (!book.getRangeByName('G2B_STAR_VERSION')) book.setNamedRange('G2B_STAR_VERSION',sheet.getRange('A1'));
          if (row) {
            sheet.getRange(row._row,1).setValue(op.active);
            row['발굴 등록'] = String(op.active);
          } else {
            sheet.appendRow(values.map(v => typeof v==='string' && v.startsWith('=') ? "'"+v : v));
            rows.push(Object.fromEntries(HEAD.map((k,i) => [k,String(values[i])])));
          }
          SpreadsheetApp.flush();
        }
      }
      data = state_(write && !op.id.startsWith('K:') ? read_(sheet) : rows,config,koicaRows);
      const value = JSON.stringify(data);
      if (value.length < 24000) cache.put('favorites-v2',value,10);
    }
    return json_(!write && event.parameter.tag === data.tag ? {unchanged:true} : data);
  } catch (_) { return json_({error:503}); }
  finally { if (lock.hasLock()) lock.releaseLock(); }
}
// Keep file reads outside the star lock. Only fetch an exact public G2B link
// already listed in an attachment column. Never follow redirects or store files.
function listedSpec_(book, url, number, isPre) {
  for (const name of [SOURCE[isPre ? 1 : 2], MATCH, FAV]) {
    const sheet = book.getSheetByName(name);
    if (!sheet) continue;
    const [headers,...rows] = sheet.getDataRange().getDisplayValues();
    const id = headers.indexOf(name === MATCH || name === FAV ? '공고/등록번호' :
      isPre ? '사전규격등록번호' : '공고번호');
    if (id < 0) continue;
    const cols = [1,2,3].map(n=>headers.indexOf('규격서링크'+n)).filter(i=>i>=0);
    for (let i=0; i<rows.length; i++) {
      const row = rows[i];
      if (row[id].trim() !== number) continue;
      for (const col of cols) {
        if (!row[col]) continue;
        if (row[col] === url) return true;
        const rich = sheet.getRange(i+2,col+1).getRichTextValue();
        if (rich && rich.getLinkUrl() === url) return true;
      }
    }
  }
  return false;
}

function specResponse_(url) {
  if (typeof url !== 'string' || url.length>240) return json_({error:400});
  const pre = /^https:\/\/www\.g2b\.go\.kr\/pn\/pnz\/pnza\/UntyAtchFile\/downloadFile\.do\?bfSpecRegNo=([A-Z0-9]{6,24})&fileType=BFDTL&fileSeq=\d{1,3}$/.exec(url);
  const bid = /^https:\/\/www\.g2b\.go\.kr\/pn\/pnp\/pnpe\/UntyAtchFile\/downloadFile\.do\?bidPbancNo=([A-Z0-9]{6,24})&bidPbancOrd=(\d{3})&fileType=&fileSeq=\d{1,3}&prcmBsneSeCd=\d{2}$/.exec(url);
  if (!pre && !bid) return json_({error:400});
  try {
    const config = PropertiesService.getScriptProperties().getProperties();
    const number = pre ? pre[1] : bid[1]+'-'+bid[2];
    if (!listedSpec_(SpreadsheetApp.openById(config.book),url,number,!!pre)) return json_({error:404});
    const response = UrlFetchApp.fetch(url,{followRedirects:false,muteHttpExceptions:true});
    if (response.getResponseCode() !== 200) return json_({error:502});
    const bytes = response.getContent();
    if (bytes.length > 6*1024*1024) return json_({error:413});
    const headers = response.getHeaders();
    const type = String(headers['Content-Type'] || headers['content-type'] || '');
    if (!bytes.length || /^(?:text\/|application\/(?:json|xml|xhtml))/i.test(type)) return json_({error:502});
    return json_({file:Utilities.base64Encode(bytes)});
  } catch (_) { return json_({error:503}); }
}
function doGet(e) {
  if (e.parameter && e.parameter.action === 'webNotes') return webNotesRoute_(e, false);
  return e.parameter.spec !== undefined ? specResponse_(e.parameter.spec) : serve_(e,false);
}
function doPost(e) {
  if (e.parameter && e.parameter.action === 'quoteLink') return quoteLinkResponse_(e);
  const action = e.parameter && e.parameter.action;
  if (action === 'webNotes') return webNotesRoute_(e, true);
  if (action !== 'g2bRefresh' && action !== 'refresh') return serve_(e, true);
  const lock = LockService.getScriptLock();
  try {
    if (!lock.tryLock(8000)) return json_({error:503});
    const properties = PropertiesService.getScriptProperties();
    const config = properties.getProperties();
    const op = verify_(e.postData && e.postData.contents, config);
    const expected = action === 'g2bRefresh' ? '1:manual-g2b' : '1:manual-refresh';
    if (!op || op.id !== expected || op.active !== true || op.origin !== 'https://pumpit700.github.io')
      return json_({error:403});
    return requestG2b_(op, config, properties);
  } catch (_) { return json_({error:503}); }
  finally { if (lock.hasLock()) lock.releaseLock(); }
}

// Accept only the signed, fixed G2B command. Never forward a URL or inputs from the client.
function requestG2b_(op, config, properties) {
  const token = (config.GITHUB_TOKEN || '').trim();
  if (!token) return json_({error:'missing_token'});
  const now = Date.now();
  if (now - Number(config.g2bRequestedAt || 0) < 60000)
    return json_({error:429});
  if (op.time <= Number(config.g2bLastRequest || 0)) return json_({error:429});
  const response = UrlFetchApp.fetch('https://api.github.com/repos/pumpit700/b2g-auto/actions/workflows/run_scan.yml/dispatches', {
    method:'post', followRedirects:false, muteHttpExceptions:true, contentType:'application/json',
    headers:{Authorization:'Bearer '+token, Accept:'application/vnd.github+json', 'X-GitHub-Api-Version':'2026-03-10'},
    payload:JSON.stringify({ref:'main',inputs:{recovery:false,history_batch:'0',source:'dashboard'}})
  });
  const status = response.getResponseCode();
  if (status !== 200 && status !== 204) return json_({error:'dispatch',status:status});
  properties.setProperty('g2bRequestedAt', String(now));
  properties.setProperty('g2bLastRequest', String(op.time));
  let runId = null;
  if (status === 200) {
    try { runId = JSON.parse(response.getContentText()).workflow_run_id; } catch (_) {}
  }
  return json_({ok:true,status:'queued',runId:runId});
}
