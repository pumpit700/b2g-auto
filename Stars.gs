// 관리자 스프레드시트에 연결된 Google Apps Script 전용
const FAV = '5. 발굴대상 사업';
const SOURCE = ['1. 발주계획', '2. 사전규격', '3. 본규격'];
const MATCH = '4. 키워드 매칭 공고';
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
    CacheService.getScriptCache().remove('favorites');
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
function state_(rows, config) {
  const records = rows.filter(r => checked_(r) && (r['공고/등록번호'] || r['사업명'])).map(r => {
    const out = {};
    HEAD.forEach(k => { if (k !== '발굴 등록') out[k] = r[k]; });
    return out;
  });
  return {records, version:config.revision, device:hash_(config.key), tag:hash_(JSON.stringify([config.revision,records]))};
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
    if (typeof op.id !== 'string' || !/^[123]:.{1,148}$/.test(op.id) || typeof op.active !== 'boolean' ||
        !Number.isInteger(op.time) || Math.abs(Date.now()/1000-op.time)>90) return null;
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
    const cached = !write && cache.get('favorites');
    let data;
    if (cached) data = JSON.parse(cached);
    else {
      const book = SpreadsheetApp.openById(config.book);
      const sheet = book.getSheetByName(FAV);
      const rows = read_(sheet);
      if (write) {
        const found = rows.filter(r => r['원본시트'] === SOURCE[Number(op.id[0])-1] && r['공고/등록번호'].trim() === op.id.slice(2));
        if (found.length>1) return json_({error:409});
        const row = found[0];
        if (!!(row && checked_(row)) !== op.active) {
          const values = !row && lookup_(book, op.id);
          if (!row && !values) return json_({error:409});
          cache.remove('favorites');
          config.revision = Utilities.getUuid();
          properties.setProperty('revision',config.revision);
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
      data = state_(write ? read_(sheet) : rows,config);
      const value = JSON.stringify(data);
      if (value.length < 24000) cache.put('favorites',value,10);
    }
    return json_(!write && event.parameter.tag === data.tag ? {unchanged:true} : data);
  } catch (_) { return json_({error:503}); }
  finally { if (lock.hasLock()) lock.releaseLock(); }
}
function doGet(e) { return serve_(e,false); }
function doPost(e) { return serve_(e,true); }
