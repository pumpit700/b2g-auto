// Separate from existing favorites and keyword routes. Public read, signed admin write.
const WEB_NOTES_SHEET = '웹 관리 기록';
const WEB_NOTES_HEADERS = ['구분','사업ID','사업명','값','수정일시'];
function webNotesId_(id, kind) {
  return typeof id === 'string' && (kind === 'pmc' ? /^K:[a-f0-9]{64}$/.test(id) : /^(?:K:[a-f0-9]{64}|[123]:[A-Za-z0-9-]{1,120}|C:[A-Za-z0-9-]{1,120})$/.test(id));
}
function webNotesRead_(book) {
  const sheet = book.getSheetByName(WEB_NOTES_SHEET), rows = sheet ? sheet.getDataRange().getDisplayValues() : [WEB_NOTES_HEADERS];
  if (rows[0].join('|') !== WEB_NOTES_HEADERS.join('|')) throw Error('웹 관리 기록 열 확인 필요');
  const entries = new Map();
  for (const [kind,id,title,value,stamp] of rows.slice(1)) {
    if (!kind && !id && !value) continue;
    if (!['hide','pmc'].includes(kind) || !webNotesId_(id,kind) || entries.has(kind+'|'+id)) throw Error('웹 관리 기록 확인 필요');
    if (value) entries.set(kind+'|'+id,{kind,id,title,value,stamp});
  }
  return {sheet,entries};
}
function webNotesState_(entries) {
  const rows = [...entries.values()].sort((a,b)=>(a.kind+'|'+a.id).localeCompare(b.kind+'|'+b.id));
  return {webNotes:1, revision:hash_(JSON.stringify(rows)), entries:rows};
}
function webNotesVerify_(e, config) {
  try {
    const body = e.postData.contents;
    if (!config.key || body.length>100000) return null;
    const {message,signature}=JSON.parse(body);
    if (typeof message!=='string'||typeof signature!=='string') return null;
    const expected=Utilities.base64Encode(Utilities.computeHmacSha256Signature(message,config.key,Utilities.Charset.UTF_8));
    if (signature.length!==expected.length) return null;
    let diff=0;for(let i=0;i<expected.length;i++) diff|=expected.charCodeAt(i)^signature.charCodeAt(i);
    if(diff) return null;
    const op=JSON.parse(message);
    if(op.id!=='1:web-notes'||op.active!==true||op.origin!=='https://pumpit700.github.io'||!Number.isInteger(op.time)||Math.abs(Date.now()/1000-op.time)>90||typeof op.notesRevision!=='string'||!Array.isArray(op.edits)||!op.edits.length||op.edits.length>300) return null;
    const unique=new Set();
    for(const v of op.edits){
      if(!v||!['hide','pmc'].includes(v.kind)||!webNotesId_(v.id,v.kind)||typeof v.title!=='string'||v.title.length>400||typeof v.value!=='string'||v.value.length>200||v.kind==='hide'&&!['','1'].includes(v.value)||unique.has(v.kind+'|'+v.id))return null;
      unique.add(v.kind+'|'+v.id);
    }
    return op;
  }catch(_){return null;}
}
function webNotesProtected_(book) {
  const sheet=book.getSheetByName(FAV), protectedIds=new Set();
  for(const row of read_(sheet).filter(checked_)) {
    const i=SOURCE.indexOf(row['원본시트']), no=String(row['공고/등록번호']||'').trim();
    if(i>=0&&no) protectedIds.add((i+1)+':'+no);
    if(i===2&&no) protectedIds.add('C:'+no.replace(/-\d+$/,''));
  }
  for(const row of koicaRows_(book))if(row.active)protectedIds.add(row.id);
  return protectedIds;
}
function webNotesRoute_(e, write) {
  const lock=LockService.getScriptLock();
  try {
    if(!lock.tryLock(8000))return json_({error:503});
    const config=PropertiesService.getScriptProperties().getProperties();
    if(!config.book||!config.key)return json_({error:503});
    const op=write?webNotesVerify_(e,config):null;
    if(write&&!op)return json_({error:403});
    const book=SpreadsheetApp.openById(config.book), data=webNotesRead_(book), before=webNotesState_(data.entries);
    if(!write)return json_(before);
    if(op.notesRevision!==before.revision)return json_({error:409});
    const protect=op.edits.some(v=>v.kind==='hide'&&v.value)?webNotesProtected_(book):new Set();
    if(op.edits.some(v=>v.kind==='hide'&&v.value&&(protect.has(v.id)||(v.id.startsWith('C:')&&protect.has(v.id.replace(/-\d+$/,''))))))return json_({error:422});
    const stamp=Utilities.formatDate(new Date(),'Asia/Seoul','yyyy-MM-dd HH:mm:ss');
    for(const v of op.edits){const k=v.kind+'|'+v.id;if(v.value)data.entries.set(k,{kind:v.kind,id:v.id,title:v.title.trim(),value:v.value.trim(),stamp});else data.entries.delete(k);}
    let sheet=data.sheet;
    if(!sheet){sheet=book.insertSheet(WEB_NOTES_SHEET);sheet.setFrozenRows(1);}
    // Replace only our own table, with a single range write (including cleared trailing rows).
    const safe=v=>/^[=+\-@']/.test(v)?"'"+v:v;
    const values=[WEB_NOTES_HEADERS,...[...data.entries.values()].map(v=>[v.kind,v.id,safe(v.title),safe(v.value),v.stamp])];
    const size=Math.max(sheet.getLastRow(),values.length);
    while(values.length<size)values.push(['','','','','']);
    if(size>sheet.getMaxRows())sheet.insertRowsAfter(sheet.getMaxRows(),size-sheet.getMaxRows());
    const range=sheet.getRange(1,1,size,5);range.setNumberFormat('@');range.setValues(values);SpreadsheetApp.flush();
    return json_(webNotesState_(webNotesRead_(book).entries));
  }catch(_){return json_({error:503});}
  finally{if(lock.hasLock())lock.releaseLock();}
}
