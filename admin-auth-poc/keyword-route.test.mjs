import test from "node:test";
import assert from "node:assert/strict";
import vm from "node:vm";
import fs from "node:fs";
import {createHmac,randomUUID} from "node:crypto";

const key="keyword-integration-secret-key-"+"Z".repeat(40);
const origin="google-admin-worker-v1",config={book:"test-book",key,revision:"rev1"};
let flushCount=0,revisionChanges=0;
class MockSheet{
  constructor(rows){this.rows=rows.map(row=>[row]);}
  getLastRow(){return this.rows.length;}
  getRange(row,col,count){return {getDisplayValues:()=>this.rows.slice(row-1,row-1+count).map(x=>[x[0]])};}
  appendRow(row){this.rows.push([row[0]]);}
  deleteRow(row){this.rows.splice(row-1,1);}
}
const sheets=new Map([
  ["모니터링 키워드",new MockSheet(["키워드","시스템 구축"])],
  ["제외키워드",new MockSheet(["제외키워드","유지보수"])]
]);
const context={
  Utilities:{
    Charset:{UTF_8:"utf8"},
    DigestAlgorithm:{SHA_256:"sha256"},
    base64Encode:bytes=>Buffer.from(bytes.map(v=>(v+256)%256)).toString("base64"),
    computeHmacSha256Signature:(message,k)=>[...createHmac("sha256",k).update(message).digest()].map(n=>n>127?n-256:n),
    getUuid:()=>randomUUID()
  },
  ContentService:{MimeType:{JSON:"json"},createTextOutput:s=>({body:s,setMimeType(){return this;}})},
  LockService:{getScriptLock:()=>({tryLock:()=>true,hasLock:()=>true,releaseLock(){}})},
  CacheService:{getScriptCache:()=>({remove(){}})},
  PropertiesService:{getScriptProperties:()=>({
    getProperties:()=>({...config}),
    setProperty:(k,v)=>{config[k]=v; if(k==="revision")revisionChanges++;}
  })},
  SpreadsheetApp:{openById:id=>{assert.equal(id,config.book);return {getSheetByName:name=>sheets.get(name)};},flush:()=>{flushCount++;}}
};
vm.createContext(context);
for(const name of ["Stars.gs","KeywordAuth.gs"])
  vm.runInContext(fs.readFileSync(new URL("../"+name,import.meta.url),"utf8"),context,{filename:name});

const pack=(op,signatureKey=key)=>{
  const message=JSON.stringify(op);
  return JSON.stringify({message,signature:createHmac("sha256",signatureKey).update(message).digest("base64")});
};
const post=(op,k=key)=>JSON.parse(context.doPost({
  parameter:{action:"keywords"},
  postData:{contents:pack(op,k)}
}).body);
const get=()=>JSON.parse(context.doGet({parameter:{action:"keywords"}}).body);
const command=(details={})=>({id:"1:keywords",kind:"watch",word:"PACS",active:true,
  origin,time:Math.floor(Date.now()/1000),version:config.revision,...details});

test("keyword sheets remain readable without administrator authentication",()=>{
  const result=get();
  assert.deepEqual(result.watch,["시스템 구축"]);
  assert.deepEqual(result.exclude,["유지보수"]);
});

test("valid Google-only signed keyword creates exactly one keyword",()=>{
  const before=revisionChanges;
  let result=post(command());
  assert.ok(result.watch.includes("PACS"));
  assert.deepEqual(result.exclude,["유지보수"]);
  assert.equal(revisionChanges,before+1);
  assert.ok(flushCount>0);
  const stamp=revisionChanges;
  result=post(command());
  assert.equal(result.watch.filter(x=>x==="PACS").length,1);
  assert.equal(revisionChanges,stamp);
});

test("old browser origin, invalid HMAC, and forged operation are denied without writes",()=>{
  const old=post(command({origin:"https://pumpit700.github.io",word:"old-device"}));
  const badSecret=post(command({word:"stolen-secret"}),"old-browser-registration-key");
  const wrongId=post(command({id:"2:keywords",word:"unsupported"}));
  const unexpected=post(command({extra:"delete-all",word:"unexpected"}));
  assert.equal(old.error,403);
  assert.equal(badSecret.error,403);
  assert.equal(wrongId.error,403);
  assert.equal(unexpected.error,403);
  assert.ok(!get().watch.some(x=>["old-device","stolen-secret","unsupported","unexpected"].includes(x)));
});

test("stale revision fails closed with 409",()=>{
  const result=post(command({version:"old-revision",word:"stale"}));
  assert.equal(result.error,409);
  assert.equal(get().watch.includes("stale"),false);
});

test("keyword delete updates only selected worksheet, preserving other category",()=>{
  let result=post(command({kind:"exclude",word:"유지보수",active:false}));
  assert.deepEqual(result.exclude,[]);
  assert.ok(result.watch.includes("시스템 구축"));
  result=post(command({kind:"watch",word:"PACS",active:false}));
  assert.equal(result.watch.includes("PACS"),false);
});

test("spreadsheet formula-looking keywords are stored escaped",()=>{
  const result=post(command({word:"=SUM(1,1)",active:true}));
  assert.ok(!result.error);
  assert.ok(sheets.get("모니터링 키워드").rows.some(r=>r[0]==="'=SUM(1,1)"));
});

test("unsupported kind, empty strings, oversized strings are blocked",()=>{
  for(const override of [{kind:"other"},{word:""},{word:"Q".repeat(101)},{active:"true"}]){
    const result=post(command(override));
    assert.equal(result.error,403,JSON.stringify(override));
  }
});
