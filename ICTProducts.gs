// Add as a separate file in the existing Apps Script project. Do not replace the deployed Stars.gs.
const ICT_PRODUCTS_DEFAULT = [{"code":"4321150102","name":"컴퓨터서버"},{"code":"4321159201","name":"AI서버"},{"code":"4320180201","name":"디스크어레이"},{"code":"4322261201","name":"네트워크스위치"},{"code":"4322250101","name":"방화벽장치"},{"code":"4322260901","name":"라우터"},{"code":"4322264001","name":"무선랜액세스포인트"},{"code":"4322261501","name":"컴퓨터망전환장치"},{"code":"4322330801","name":"네트워크시스템장비용랙"},{"code":"3912101101","name":"무정전전원장치"},{"code":"4322189601","name":"광송수신모듈"},{"code":"3912100402","name":"전원공급장치"},{"code":"4320180301","name":"하드디스크드라이브"},{"code":"4320140201","name":"기억유닛"},{"code":"4323300101","name":"시스템관리소프트웨어"},{"code":"4323349901","name":"유틸리티소프트웨어"},{"code":"4323320501","name":"보안소프트웨어"},{"code":"4323300401","name":"운영체제"},{"code":"8111179901","name":"정보인프라구축서비스"},{"code":"8111189901","name":"정보시스템유지관리서비스"},{"code":"8111159901","name":"정보시스템개발서비스"},{"code":"8111229901","name":"소프트웨어유지및지원서비스"},{"code":"8111181101","name":"운영위탁서비스"},{"code":"8111219901","name":"인터넷지원개발서비스"},{"code":"8111200202","name":"빅데이터분석서비스"},{"code":"8111159801","name":"패키지소프트웨어개발및도입서비스"}];
const ICT_PRODUCTS_SHEET = '모니터링 품목코드';
const ICT_PRODUCTS_HEAD = ['세부품명번호','세부품명'];
function ictProductRows_(book) {
  const sheet=book.getSheetByName(ICT_PRODUCTS_SHEET);
  if (!sheet) return ICT_PRODUCTS_DEFAULT.map(x=>({...x}));
  const [head,...rows]=sheet.getDataRange().getDisplayValues();
  if (!head || head.slice(0,2).join('|')!==ICT_PRODUCTS_HEAD.join('|')) throw Error('invalid headers');
  const products=rows.filter(r=>r[0]).map(r=>({code:r[0].trim(),name:r[1].trim()}));
  if (products.some(x=>!/^\d{10}$/.test(x.code)||!x.name)||new Set(products.map(x=>x.code)).size!==products.length)throw Error('invalid products');
  return products;
}
function ictProductRequest_(e) {
  const lock=LockService.getScriptLock();
  try {
    if (!lock.tryLock(8000)) return json_({error:503});
    const config=PropertiesService.getScriptProperties().getProperties();
    if(!config.book||!config.key)return json_({error:503});
    const op=verify_(e.postData&&e.postData.contents,config);
    if(!op||op.id!=='1:ict-products'||op.origin!=='https://pumpit700.github.io'||op.version!==config.revision||typeof op.active!=='boolean')return json_({error:403});
    const book=SpreadsheetApp.openById(config.book), products=ictProductRows_(book);
    if(op.read===true)return json_({products});
    if(typeof op.code!=='string'||!/^\d{10}$/.test(op.code)||typeof op.name!=='string'||!op.name.trim()||op.name.length>80||/^[=+@-]/.test(op.name.trim()))return json_({error:400});
    const i=products.findIndex(x=>x.code===op.code);
    if(op.active&&i<0)products.push({code:op.code,name:op.name.trim()});
    if(!op.active&&i>=0)products.splice(i,1);
    let sheet=book.getSheetByName(ICT_PRODUCTS_SHEET);
    if(!sheet)sheet=book.insertSheet(ICT_PRODUCTS_SHEET);
    const values=[ICT_PRODUCTS_HEAD,...products.map(x=>[x.code,x.name])];
    const oldLast=sheet.getLastRow();
    if(sheet.getMaxRows()<values.length)sheet.insertRowsAfter(sheet.getMaxRows(),values.length-sheet.getMaxRows());
    sheet.getRange(1,1,values.length,2).setNumberFormat('@').setValues(values);
    if(oldLast>values.length)sheet.getRange(values.length+1,1,oldLast-values.length,2).clearContent();
    SpreadsheetApp.flush();return json_({products});
  }catch(_){return json_({error:503});}finally{if(lock.hasLock())lock.releaseLock();}
}
