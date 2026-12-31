import test from "node:test";
import assert from "node:assert/strict";
import {createAdminAuthClient} from "./admin-client.mjs";

const url="https://admin-test.example.workers.dev";
const credibleToken="t".repeat(180);
const now=()=>Date.now();

function harness(replies=[]){
  const calls=[],events=[];
  const mock=async(u,init)=>{
    const body=JSON.parse(init.body);
    calls.push({url:u,body,opts:init});
    const next=replies.shift()||{code:200,body:{ok:true,authorized:true,email:"owner@example.com",expiresAt:Math.floor(Date.now()/1000)+3600}};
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
  const identity=await admin.authenticate(credibleToken);
  assert.equal(identity.phase,"administrator");
  assert.equal(identity.authorized,true);
  const result=await admin.post("stars",{id:"3:R26BK01910001-000",active:true,version:"revision"});
  assert.equal(result.ok,true);
  assert.equal(calls.length,2);
  assert.equal(calls[0].url,url+"/v1/identity");
  assert.equal(calls[1].url,url+"/v1/proxy");
  assert.equal(calls[1].body.credential,credibleToken);
  assert.equal(calls[1].body.route,"stars");
  assert.equal(calls[1].opts.credentials,"omit");
  assert.equal(events.some(s=>s.phase==="administrator"),true);
  await assert.rejects(admin.post("deleteAll",{}),/unsupported_admin_operation/);
  assert.equal(calls.length,2);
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
  admin.logout();
  assert.equal(admin.signedIn(),false);
  assert.equal(admin.snapshot().phase,"signed_out");
  assert.equal(admin.snapshot().email,"");
  assert.equal(Object.keys(admin).includes("token"),false);
  await assert.rejects(admin.post("webNotes",{id:"1:web-notes"}),/administrator_required/);
  assert.equal(calls.length,1);
});

test("expired token disables local administration before server request",async()=>{
  let fakeNow=Date.now();
  const mock=async()=>new Response(JSON.stringify({ok:true,authorized:true,email:"owner@example.com",expiresAt:Math.floor(fakeNow/1000)+38}),{status:200});
  const admin=createAdminAuthClient({workerUrl:url,now:()=>fakeNow,fetchImpl:mock});
  await admin.authenticate(credibleToken);
  assert.equal(admin.signedIn(),true);
  fakeNow+=11000;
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
    {code:200,body:{ok:true,authorized:true,email:"owner@example.com",expiresAt:Math.floor(Date.now()/1000)+3600}},
    {code:200,body:{error:409}}
  ]);
  await admin.authenticate(credibleToken);
  await assert.rejects(admin.post("stars",{id:"3:R26BK01910001-000",active:true,version:"old"}),/server_rejected:409/);
  assert.equal(calls.length,2);
});


test("session restoration after reload uses cookies only; logout revokes across new instances",async()=>{
  const expiry=Math.floor(Date.now()/1000)+1209600;
  let logged=false;const calls=[];
  const sessionFetch=async(url,opts)=>{
    const path=new URL(url).pathname,body=JSON.parse(opts.body);
    calls.push({path,body,credentials:opts.credentials});
    let reply={ok:true,passwordRequired:true,sessionSupported:true,authorized:logged,sub:"owner-sub",expiresAt:expiry,persistent:true};
    if(path.endsWith("/session/login")){assert.equal(body.credential,credibleToken);assert.equal(body.remember,true);logged=true;reply.authorized=true;}
    if(path.endsWith("/session/logout")){logged=false;reply.authorized=false;}
    if(path.endsWith("/proxy")){assert.equal(logged,true);assert.equal(Object.hasOwn(body,"credential"),false);reply={ok:true};}
    return new Response(JSON.stringify(reply),{status:200});
  };
  const make=()=>createAdminAuthClient({workerUrl:url,fetchImpl:sessionFetch,enableSessions:true});
  const first=make();await first.restore();assert.equal(first.snapshot().sessionSupported,true);
  await first.authenticate(credibleToken,{remember:true});assert.equal(first.snapshot().persistent,true);
  const second=make();await second.restore();assert.equal(second.signedIn(),true);
  await second.post("stars",{id:"test"});assert.ok(calls.every(x=>x.credentials==="include"));
  await second.logout();assert.equal(second.signedIn(),false);
  const third=make();await third.restore();assert.equal(third.signedIn(),false);
  await assert.rejects(third.post("stars",{id:"test"}),/administrator_required/);
});
test("no credential fallback to a server without password sessions",async()=>{
  const calls=[];const mock=async(u,opts)=>{
    calls.push({u,credentials:opts.credentials});
    if(u.endsWith("/session/status"))return new Response(JSON.stringify({error:"not_found"}),{status:404});
    return new Response(JSON.stringify({ok:true,authorized:true,expiresAt:Math.floor(Date.now()/1000)+3600}),{status:200});
  };
  const client=createAdminAuthClient({workerUrl:url,enableSessions:true,fetchImpl:mock});
  await client.restore();assert.equal(client.snapshot().sessionSupported,false);
  await assert.rejects(client.authenticate(credibleToken),/session_unavailable/);
  assert.equal(client.signedIn(),false);
  assert.equal(calls.length,1);
});
test("blocked cookies never falsely report persistent login",async()=>{
  let statusCalls=0;
  const mock=async(u,opts)=>{
    const expiresAt=Math.floor(Date.now()/1000)+3600;
    if(u.endsWith("/session/status")){statusCalls++;return new Response(JSON.stringify({ok:true,passwordRequired:true,sessionSupported:true,authorized:false}),{status:200});}
    if(u.endsWith("/session/login"))return new Response(JSON.stringify({ok:true,passwordRequired:true,sessionSupported:true,authorized:true,sub:"owner",expiresAt,persistent:true}),{status:200});
    return new Response(JSON.stringify({ok:true,authorized:true,expiresAt}),{status:200});
  };
  const client=createAdminAuthClient({workerUrl:url,enableSessions:true,fetchImpl:mock});
  await client.restore();
  await assert.rejects(client.authenticate(credibleToken,{remember:true}),/session_cookie_unavailable/);
  assert.equal(client.signedIn(),false);assert.equal(statusCalls,2);
});

test("reload keeps same-tab binding but a new tab must verify independently",async()=>{const old=Object.getOwnPropertyDescriptor(globalThis,"sessionStorage");let stored=new Map();Object.defineProperty(globalThis,"sessionStorage",{configurable:true,value:{getItem:k=>stored.get(k),setItem:(k,v)=>stored.set(k,v)}});let bound="";const mock=async(u,opts)=>{const b=JSON.parse(opts.body);if(u.endsWith("/session/login"))bound=b.tab;return new Response(JSON.stringify({ok:true,passwordRequired:true,sessionSupported:true,authorized:!!bound&&bound===b.tab,sub:"owner",expiresAt:Math.floor(Date.now()/1000)+3600,persistent:false}));};try{const make=()=>createAdminAuthClient({workerUrl:url,enableSessions:true,fetchImpl:mock});const first=make();await first.restore();await first.authenticate(credibleToken);const reload=make();await reload.restore();assert.equal(reload.signedIn(),true);stored=new Map();const next=make();await next.restore();assert.equal(next.signedIn(),false);}finally{if(old)Object.defineProperty(globalThis,"sessionStorage",old);else delete globalThis.sessionStorage;}});
test("temporary connection failure is not a confirmed signed-out state",async()=>{let offline=true;const client=createAdminAuthClient({workerUrl:url,enableSessions:true,fetchImpl:async()=>{if(offline)throw Error("offline");return new Response(JSON.stringify({ok:true,passwordRequired:true,sessionSupported:true,authorized:true,sub:"owner",expiresAt:Math.floor(Date.now()/1000)+3600}));}});await client.restore();assert.equal(client.snapshot().phase,"unavailable");assert.equal(client.signedIn(),false);offline=false;await client.restore();assert.equal(client.signedIn(),true);});
