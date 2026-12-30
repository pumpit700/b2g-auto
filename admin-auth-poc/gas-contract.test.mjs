import test from "node:test";
import assert from "node:assert/strict";
import vm from "node:vm";
import fs from "node:fs";
import {createHmac, createHash} from "node:crypto";

const origin="google-admin-worker-v1";
const key="integration-test-new-worker-only-secret-".repeat(2);
const byteArray=(buffer)=>[...buffer].map(v=>v>127?v-256:v);
const context={
  Utilities:{
    Charset:{UTF_8:"utf8"},
    DigestAlgorithm:{SHA_256:"SHA_256"},
    base64Encode:bytes=>Buffer.from(bytes.map(x=>(x+256)%256)).toString("base64"),
    computeDigest:(algorithm,value)=>byteArray(createHash("sha256").update(value).digest()),
    computeHmacSha256Signature:(message,secret)=>byteArray(createHmac("sha256",secret).update(message,"utf8").digest())
  },
  ContentService:{
    MimeType:{JSON:"json"},
    createTextOutput:(body)=>({
      data:body,
      setMimeType(){return this;}
    })
  },
  PropertiesService:{
    getScriptProperties:()=>({
      getProperty:(name)=>({key,QUOTE_WEBAPP_URL:"https://script.google.com/macros/s/AKfycb123TEST/exec"})[name]
    })
  }
};
vm.createContext(context);
for(const path of ["Stars.gs","WebNotes.gs","QuoteLink.gs"]){
  vm.runInContext(fs.readFileSync(new URL("../"+path,import.meta.url),"utf8"),context,{filename:path});
}
const now=Math.floor(Date.now()/1000);
const pack=(operation,secret=key)=>{
  const message=JSON.stringify(operation);
  const signature=createHmac("sha256",secret).update(message).digest("base64");
  return JSON.stringify({message,signature});
};
const event=(payload)=>({postData:{contents:payload}});
const op=(custom={})=>({id:"3:R26BK01910001-000",active:true,version:"revision",time:now,origin,...custom});

test("all Apps Script modules share Google-only origin constant",()=>{
  assert.equal(vm.runInContext("GOOGLE_ADMIN_ORIGIN",context),origin);
  const files=["Stars.gs","WebNotes.gs","QuoteLink.gs"].map(p=>fs.readFileSync(new URL("../"+p,import.meta.url),"utf8"));
  for(const source of files) assert.ok(source.includes("GOOGLE_ADMIN_ORIGIN"));
});

test("Google-only HMAC command is accepted by favorites API verifier",()=>{
  const val=context.verify_(pack(op()),{key});
  assert.ok(val);
  assert.equal(val.origin,origin);
});

test("registered-browser legacy origin, wrong secret and stale time are rejected",()=>{
  for(const value of [
    {operation:op({origin:"https://pumpit700.github.io"}),secret:key},
    {operation:op(),secret:"old-registration-secret"},
    {operation:op({time:now-500}),secret:key},
    {operation:op({origin:"https://some-malicious.example"}),secret:key}
  ]){
    assert.equal(context.verify_(pack(value.operation,value.secret),{key}),null);
  }
});

test("Google-only KOICA favorite and progress are accepted but forged variants fail",()=>{
  const koica=op({id:"K:"+"a".repeat(64),plan:["2027","Tunisia","International","Hospital"],active:true});
  assert.ok(context.verify_(pack(koica),{key}));
  const progress=op({id:"3:R26BK01910001-000",status:"확인중"});
  delete progress.active;
  assert.ok(context.verify_(pack(progress),{key}));
  assert.equal(context.verify_(pack(op({id:"3:R26BK01910001-000",status:"삭제"})),{key}),null);
});

test("WebNotes accepts Google-only signed PMC edit and rejects old browser signature",()=>{
  const cmd={id:"1:web-notes",active:true,notesRevision:"v1",origin,time:now,
    edits:[{kind:"pmc",id:"K:"+"a".repeat(64),title:"Hospital project",value:"supplier"}]};
  assert.ok(context.webNotesVerify_(event(pack(cmd)),{key}));
  assert.equal(context.webNotesVerify_(event(pack({...cmd,origin:"https://pumpit700.github.io"})),{key}),null);
  assert.equal(context.webNotesVerify_(event(pack(cmd,"old-registration-secret")),{key}),null);
});

test("private quotation shortcut requires Worker identity and hides URL on old credential",()=>{
  const valid=context.quoteLinkResponse_(event(pack({id:"quote-link",origin,time:now})));
  assert.equal(JSON.parse(valid.data).ok,true);
  assert.ok(JSON.parse(valid.data).url.endsWith("/exec"));
  const old=context.quoteLinkResponse_(event(pack({id:"quote-link",origin:"https://pumpit700.github.io",time:now})));
  assert.equal(JSON.parse(old.data).error,403);
  const guessed=context.quoteLinkResponse_(event(pack({id:"quote-link",origin,time:now},"invalid-old-key")));
  assert.equal(JSON.parse(guessed.data).error,403);
});

test("public favorite read state no longer exposes legacy registration fingerprint",()=>{
  const state=context.state_([], {key,revision:"test-revision"},[]);
  assert.equal(Object.hasOwn(state,"device"),false);
  assert.equal(typeof state.version,"string");
  assert.equal(typeof state.tag,"string");
});
