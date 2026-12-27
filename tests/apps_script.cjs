// Emulate only the Google services used by Stars.gs. All records stay in this process.
const crypto = require('node:crypto');
const fs = require('node:fs');
const vm = require('node:vm');
const props = {book:'test',key:crypto.randomUUID()+crypto.randomUUID(),revision:'first'};
let tabs, cached, writes=0;
const book = {
  getRangeByName:()=>true,
  insertSheet(name) { tabs[name]=[]; return this.getSheetByName(name); },
  getSheetByName(name) {
    const tab=tabs[name];
    if (!tab) return null;
    return {getName:()=>name,getDataRange:()=>({getDisplayValues:()=>tab.map(r=>r.map(String))}),
      appendRow:r=>{tab.push(r);writes++},
      getRange:(i,j)=>({setValue:v=>{tab[i-1][j-1]=v;writes++}})};
  }
};
const context=vm.createContext({
  Utilities:{Charset:{UTF_8:'utf8'},DigestAlgorithm:{SHA_256:'sha256'},getUuid:crypto.randomUUID,
    base64Encode:v=>v.toString('base64'), computeDigest:(alg,v)=>crypto.createHash(alg).update(v).digest(),
    computeHmacSha256Signature:(v,k)=>crypto.createHmac('sha256',k).update(v).digest(),
    formatDate:()=> '2026-12-20 11:00'},
  SpreadsheetApp:{openById:()=>book,flush:()=>{}},
  CacheService:{getScriptCache:()=>({get:()=>cached,put:(_,v)=>cached=v,remove:()=>cached=null})},
  LockService:{getScriptLock:()=>({tryLock:()=>true,hasLock:()=>true,releaseLock:()=>{}})},
  PropertiesService:{getScriptProperties:()=>({getProperties:()=>({...props}),setProperty:(k,v)=>props[k]=v})},
  ContentService:{createTextOutput:v=>({setMimeType:()=>JSON.parse(v)}),MimeType:{JSON:'json'}}
});
vm.runInContext(fs.readFileSync('Stars.gs','utf8'),context);
require('node:readline').createInterface({input:process.stdin}).on('line',s=>{
  const op=JSON.parse(s);
  if(op.tabs){tabs=op.tabs;console.log(JSON.stringify(props.key));return}
  if(op.stats){console.log(JSON.stringify({writes,tabs}));return}
  console.log(JSON.stringify(op.post?context.doPost({postData:{contents:op.post}}):context.doGet({parameter:op})));
});
