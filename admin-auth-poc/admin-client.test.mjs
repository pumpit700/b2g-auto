import test from "node:test";
import assert from "node:assert/strict";
import {createAdminAuthClient} from "./admin-client.mjs";

const url="https://admin-test.example.workers.dev";
const credibleToken="t".repeat(180);
const now=()=>Date.now();
const challenge=()=>({ok:true,authorized:false,mfaRequired:true,expiresAt:Math.floor(now()/1000)+3600});
const granted=()=>({ok:true,session:"s".repeat(72),expiresAt:Math.floor(now()/1000)+43200});

function harness(replies=[]){
  const calls=[],events=[];
  const mock=async(u,init)=>{
    const body=JSON.parse(init.body);
    calls.push({url:u,body,opts:init});
    const next=replies.shift()||{body:u.endsWith("/identity")?challenge():u.endsWith("/verify")?granted():{ok:true}};
    if(next.wait)await next.wait;
    return new Response(JSON.stringify(next.body),{status:next.code||200});
  };
  const admin=createAdminAuthClient({workerUrl:url,fetchImpl:mock,onChange:s=>events.push(s)});
  return {admin,calls,events};
}

test("new instance is read-only; cannot write without Google verification",async()=>{
  const {admin,calls}=harness();
  assert.equal(admin.signedIn(),false);
  assert.equal(admin.snapshot().phase,"signed_out");
  await assert.rejects(admin.post("stars",{id:"1:foo"}),/administrator_required/);
  assert.equal(calls.length,0);
});

test("verified administrator can invoke only allowlisted server routes",async()=>{
  const {admin,calls,events}=harness();
  const pending=await admin.authenticate(credibleToken);
  assert.equal(pending.authorized,false);
  assert.equal(pending.phase,"mfa_required");
  await assert.rejects(admin.post("stars",{}),/administrator_required/);
  const identity=await admin.verify("123456");
  assert.equal(identity.phase,"administrator");
  assert.equal(identity.authorized,true);
  const result=await admin.post("stars",{id:"3:R26BK01910001-000",active:true,version:"revision"});
  assert.equal(result.ok,true);
  assert.equal(calls.length,3);
  assert.equal(calls[0].url,url+"/v1/identity");
  assert.equal(calls[2].url,url+"/v1/proxy");
  assert.equal(calls[2].body.credential,undefined);assert.equal(calls[2].body.session,granted().session);
  assert.equal(calls[2].body.route,"stars");
  assert.equal(calls[2].opts.credentials,"omit");
  assert.equal(events.some(s=>s.phase==="administrator"),true);
  await assert.rejects(admin.post("deleteAll",{}),/unsupported_admin_operation/);
  assert.equal(calls.length,3);
});

test("different Google account stays read-only without any write requests",async()=>{
  const {admin,calls}=harness([{code:200,body:{ok:true,authorized:false,email:"other@example.com",expiresAt:Math.floor(Date.now()/1000)+3600}}]);
  const result=await admin.authenticate(credibleToken);
  assert.equal(result.phase,"read_only");
  assert.equal(result.authorized,false);
  await assert.rejects(admin.post("quoteLink",{id:"quote-link"}),/administrator_required/);
  assert.equal(calls.length,1);
});

test("network error and identity API failure always fail closed",async()=>{
  const {admin,calls}=harness([{code:503,body:{error:"auth_unavailable"}}]);
  await assert.rejects(admin.authenticate(credibleToken),/auth_unavailable/);
  assert.equal(admin.snapshot().authorized,false);
  assert.equal(admin.signedIn(),false);
  assert.equal(calls.length,1);
});

test("logout clears all access and never stores credentials in browser storage",async()=>{
  const {admin,calls}=harness();
  await admin.authenticate(credibleToken);
  await admin.verify("123456");
  await admin.logout();
  assert.equal(admin.signedIn(),false);
  assert.equal(admin.snapshot().phase,"signed_out");
  assert.equal(admin.snapshot().email,"");
  assert.equal(Object.keys(admin).includes("token"),false);
  await assert.rejects(admin.post("webNotes",{id:"1:web-notes"}),/administrator_required/);
  assert.equal(calls.length,3);assert.equal(calls[2].url,url+"/v1/logout");
});

test("expired token disables local administration before server request",async()=>{
  let fakeNow=Date.now();
  const mock=async u=>Response.json(u.endsWith("/identity")?challenge():granted());
  const admin=createAdminAuthClient({workerUrl:url,now:()=>fakeNow,fetchImpl:mock});
  await admin.authenticate(credibleToken);
  await admin.verify("123456");
  assert.equal(admin.signedIn(),true);
  fakeNow+=7200000;
  assert.equal(admin.signedIn(),false);
  await assert.rejects(admin.post("stars",{id:"1:foo"}),/administrator_required/);
});

test("late identity reply after logout can never grant administrator state",async()=>{
  let release;
  const pause=new Promise(r=>{release=r;});
  const {admin}=harness([{wait:pause,code:200,body:{ok:true,authorized:true,email:"owner@example.com",expiresAt:Math.floor(Date.now()/1000)+3600}}]);
  const pending=admin.authenticate(credibleToken);
  admin.logout();
  release();
  await pending;
  assert.equal(admin.signedIn(),false);
  assert.equal(admin.snapshot().phase,"signed_out");
});

test("reject malformed URLs and too-short fake credentials",async()=>{
  assert.throws(()=>createAdminAuthClient({workerUrl:"http://auth.example"}),/HTTPS/);
  const {admin,calls}=harness();
  await assert.rejects(admin.authenticate("not-a-token"),/invalid_google_token/);
  assert.equal(calls.length,0);
  assert.equal(admin.snapshot().phase,"failed");
});

test("identity response without expiry is not trusted",async()=>{
  const {admin}=harness([{body:{ok:true,authorized:true,email:"owner@example.com"}}]);
  await assert.rejects(admin.authenticate(credibleToken),/server_invalid_reply/);
  assert.equal(admin.snapshot().authorized,false);
});


test("Apps Script error response (HTTP 200) is never reported as saved",async()=>{
  const {admin,calls}=harness([
    {body:challenge()},{body:granted()},
    {code:200,body:{error:409}}
  ]);
  await admin.authenticate(credibleToken);
  await admin.verify("123456");
  await assert.rejects(admin.post("stars",{id:"3:R26BK01910001-000",active:true,version:"old"}),/server_rejected:409/);
  assert.equal(calls.length,3);
});
