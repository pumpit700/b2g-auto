// Google-only administrator keyword settings.
// Public read; all writes require Google Worker HMAC, strict origin and current revision.
// Existing monitoring and exclusion keyword worksheets remain the authoritative store.
const G2B_ADMIN_KEYWORD_NAMES = {watch:'모니터링 키워드',exclude:'제외키워드'};

function g2bAdminKeywordRows_(book, kind) {
  const name = G2B_ADMIN_KEYWORD_NAMES[kind];
  if (!name) throw Error('keyword kind');
  const sheet = book.getSheetByName(name);
  if (!sheet) throw Error('keyword sheet not found: '+name);
  const rows = sheet.getLastRow() > 1 ?
    sheet.getRange(2,1,sheet.getLastRow()-1,1).getDisplayValues() : [];
  return {sheet,values:rows.map(r=>String(r[0]||'').trim()).filter(Boolean)};
}

function g2bAdminKeywordVerify_(event, config) {
  const raw = event && event.postData && event.postData.contents;
  const op = verify_(raw, config);
  if (!op || op.id!=='1:keywords' || op.origin!==GOOGLE_ADMIN_ORIGIN ||
      !['watch','exclude'].includes(op.kind) || typeof op.word!=='string' ||
      !op.word.trim() || op.word.length>100 || typeof op.active!=='boolean' ||
      typeof op.version!=='string' || op.version.length>150 ||
      Object.keys(op).some(k=>!['id','kind','word','active','version','origin','time'].includes(k)))
    return null;
  return op;
}

function g2bAdminKeywordRoute_(event, write) {
  const lock=LockService.getScriptLock();
  try {
    if(!lock.tryLock(8000))return json_({error:503});
    const props=PropertiesService.getScriptProperties();
    const config=props.getProperties();
    if(!config.book || !config.key || !config.revision)return json_({error:503});
    const op=write ? g2bAdminKeywordVerify_(event,config):null;
    if(write && !op)return json_({error:403});
    if(write && op.version!==config.revision)return json_({error:409});
    const book=SpreadsheetApp.openById(config.book);
    const watch=g2bAdminKeywordRows_(book,'watch');
    const exclude=g2bAdminKeywordRows_(book,'exclude');
    if(write) {
      const target=op.kind==='watch'?watch:exclude;
      const needle=op.word.trim();
      const key=x=>x.normalize('NFKC').toUpperCase();
      const before=target.values.filter(x=>key(x)===key(needle));
      let changed=false;
      if(op.active && before.length===0) {
        // Block spreadsheet formula injection while preserving user-visible keyword.
        const safe=/^[=+\-@]/.test(needle)?"'"+needle:needle;
        target.sheet.appendRow([safe]);
        changed=true;
      } else if(!op.active && before.length) {
        const values=target.sheet.getLastRow()>1?
          target.sheet.getRange(2,1,target.sheet.getLastRow()-1,1).getDisplayValues():[];
        const indices=values.map((row,i)=>key(String(row[0]||'').trim())===key(needle)?i+2:null)
          .filter(v=>v!==null).reverse();
        for(const index of indices)target.sheet.deleteRow(index);
        changed=indices.length>0;
      }
      if(changed) {
        revise_(config,CacheService.getScriptCache(),props);
        SpreadsheetApp.flush();
      }
    }
    return json_({
      watch:g2bAdminKeywordRows_(book,'watch').values,
      exclude:g2bAdminKeywordRows_(book,'exclude').values,
      version:config.revision
    });
  } catch (_) {
    return json_({error:503});
  } finally {
    if(lock.hasLock())lock.releaseLock();
  }
}
