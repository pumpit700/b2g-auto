// Emulate only the Google services used by Stars.gs. All records stay in this process.
const crypto = require('node:crypto');
const fs = require('node:fs');
const vm = require('node:vm');
const props = {book:'test',key:crypto.randomUUID()+crypto.randomUUID(),revision:'first'};
let tabs, cached, writes=0, file, fetches=[];
const book = {
  getRangeByName:()=>true,
  insertSheet(name) { tabs[name]=[]; return this.getSheetByName(name); },
  getSheetByName(name) {
    const tab=tabs[name];
    if (!tab) return null;
    return {getName:()=>name,getDataRange:()=>({getDisplayValues:()=>tab.map(r=>r.map(String))}),
      getLastRow:()=>tab.length,
      appendRow:r=>{tab.push(r);writes++},
      getRange:(i,j)=>({getRichTextValue:()=>null,setValue:v=>{tab[i-1][j-1]=v;writes++}})};
  }
};
const context=vm.createContext({
  Utilities:{Charset:{UTF_8:'utf8'},DigestAlgorithm:{SHA_256:'sha256'},getUuid:crypto.randomUUID,
    base64Encode:v=>v.toString('base64'), computeDigest:(alg,v)=>crypto.createHash(alg).update(v).digest(),
    computeHmacSha256Signature:(v,k)=>crypto.createHmac('sha256',k).update(v).digest(),
    formatDate:()=> '2026-12-20 11:00'},
  UrlFetchApp:{fetch:(url,options)=>{
    if(options.followRedirects!==false) throw Error();
    fetches.push(url);
    return {getContent:()=>Buffer.from(file,'base64'),getResponseCode:()=>200,getHeaders:()=>({})};
  }},
  SpreadsheetApp:{openById:()=>book,flush:()=>{}},
  CacheService:{getScriptCache:()=>({get:()=>cached,put:(_,v)=>cached=v,remove:()=>cached=null})},
  LockService:{getScriptLock:()=>({tryLock:()=>true,hasLock:()=>true,releaseLock:()=>{}})},
  PropertiesService:{getScriptProperties:()=>({getProperties:()=>({...props}),setProperty:(k,v)=>props[k]=v})},
  ContentService:{createTextOutput:v=>({setMimeType:()=>JSON.parse(v)}),MimeType:{JSON:'json'}}
});
vm.runInContext(fs.readFileSync('Stars.gs','utf8'),context);
if (fs.existsSync('WebNotes.gs')) vm.runInContext(fs.readFileSync('WebNotes.gs','utf8'),context);
if (fs.existsSync('KeywordAuth.gs')) vm.runInContext(fs.readFileSync('KeywordAuth.gs','utf8'),context);
require('node:readline').createInterface({input:process.stdin}).on('line',s=>{
  const op=JSON.parse(s);
  if(op.tabs){tabs=op.tabs;tabs['모니터링 키워드'] ||= [['키워드']];tabs['제외키워드'] ||= [['키워드']];file=op.file;console.log(JSON.stringify(props.key));return}
  if(op.stats){console.log(JSON.stringify({writes,tabs,fetches}));return}
  console.log(JSON.stringify(op.post?context.doPost({postData:{contents:op.post}}):context.doGet({parameter:op})));
});
