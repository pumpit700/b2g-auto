import {DatabaseSync} from "node:sqlite";
import test, {beforeEach} from "node:test";
import assert from "node:assert/strict";
import {generateKeyPairSync, createSign, createHmac} from "node:crypto";
import {handleRequest, verifyGoogleCredential, clearKeyCacheForTests} from "./worker.mjs";

const {privateKey, publicKey} = generateKeyPairSync("rsa", {modulusLength: 2048});
const jwk = {...publicKey.export({format: "jwk"}), kid: "unit-test-google-rsa-key", use: "sig", alg: "RS256"};
const client = "123456789-test.apps.googleusercontent.com";
const trustedOrigin = "https://bidradar.pages.dev";
const env = Object.freeze({
  GOOGLE_CLIENT_ID: client, ADMIN_GOOGLE_SUBS: "owner-sub",
  ALLOWED_ORIGINS: "https://pumpit700.github.io,https://bidradar.pages.dev",
  ENABLE_WRITE_PROXY: "false", GAS_EXPECTED_ORIGIN: "google-admin-worker-v1"
});
beforeEach(() => clearKeyCacheForTests());

function b64url(value) {
  const bytes=Buffer.isBuffer(value)?value:typeof value==="string"?Buffer.from(value):Buffer.from(JSON.stringify(value));
  return bytes.toString("base64url");
}
function credential(overrides={}) {
  const now=Math.floor(Date.now()/1000);
  const claims={iss:"https://accounts.google.com",aud:client,sub:"owner-sub",
    email:"owner@example.com",email_verified:true,iat:now-2,exp:now+3500,...overrides};
  const head=b64url({alg:"RS256",kid:jwk.kid,typ:"JWT"});
  const body=b64url(claims),content=head+"."+body;
  const sign=createSign("RSA-SHA256");
  sign.update(content);sign.end();
  return content+"."+b64url(sign.sign(privateKey));
}
const googleKeys = async () => new Response(JSON.stringify({keys:[jwk]}),
  {status:200,headers:{"Cache-Control":"public, max-age=120"}});
const options={fetcher:googleKeys};
const password="unit-test-password";
function request(path,body,origin=trustedOrigin,method="POST") {
  return new Request("https://poc.example.workers.dev"+path,{
    method,headers:{"Origin":origin,"Content-Type":"application/json"},
    body:method==="POST"?JSON.stringify(body):undefined
  });
}
async function check(path,body,environment=env,extra={}) {
  if(path==="/v1/proxy"){
    const {db,sqlite}=sessionDatabase();
    const settings={...environment,ADMIN_SESSIONS:db,ADMIN_PASSWORD:password};
    try {
      const {credential,...operation}=body;
      const signed=await sessionCall("/v1/session/login",{credential,password,remember:true},settings);
      if(signed.data.authorized)
        return await sessionCall(path,operation,settings,signed.cookie.split(";")[0],trustedOrigin,extra);
    }finally{sqlite.close();}
  }
  const r=await handleRequest(request(path,body),environment,{...options,...extra});
  return {status:r.status,data:await r.json(),response:r};
}

test("health returns no identities, tokens or secrets",async()=>{
  const r=await handleRequest(new Request("https://poc.example.workers.dev/health"),env,options);
  assert.equal(r.status,200);
  const data=await r.json();assert.equal(data.writes,false);
  assert.ok(!JSON.stringify(data).includes("owner"));
});

test("CORS accepts only configured origins and preflight is non-mutating",async()=>{
  const opts=request("/v1/identity",null,trustedOrigin,"OPTIONS");
  const r=await handleRequest(opts,env,options);
  assert.equal(r.status,204);
  assert.equal(r.headers.get("Access-Control-Allow-Origin"),trustedOrigin);
  const denied=await handleRequest(request("/v1/identity",{credential:credential()},"https://attacker.example"),env,options);
  assert.equal(denied.status,403);
  assert.equal(denied.headers.get("Access-Control-Allow-Origin"),null);
});

test("Google alone identifies the owner without granting administrator access",async()=>{
  const res=await check("/v1/identity",{credential:credential()});
  assert.equal(res.status,200);
  assert.equal(res.data.ok,true);
  assert.equal(res.data.authorized,false);assert.equal(res.data.approved,true);
  assert.equal(res.data.email,"owner@example.com");
  assert.equal(res.data.sub,"owner-sub");
  assert.ok(res.data.expiresAt>Math.floor(Date.now()/1000));
  assert.equal(res.response.headers.get("Cache-Control"),"no-store");
});

test("valid different Google account is read-only",async()=>{
  const r=await check("/v1/identity",{credential:credential({sub:"another-google-user",email:"else@example.com"})});
  assert.equal(r.status,200);assert.equal(r.data.authorized,false);
});

test("tampered Google token is rejected before account check",async()=>{
  const original=credential(),chunks=original.split(".");
  const otherPayload={...JSON.parse(Buffer.from(chunks[1],"base64url").toString()),sub:"another-google-user"};
  const changed=chunks[0]+"."+b64url(otherPayload)+"."+chunks[2];
  const r=await check("/v1/identity",{credential:changed});
  assert.equal(r.status,401);assert.equal(r.data.error,"invalid_google_token");
});

test("incorrect OAuth audience is denied",async()=>{
  const r=await check("/v1/identity",{credential:credential({aud:"malicious-client.apps.googleusercontent.com"})});
  assert.equal(r.status,401);
});

test("expired ID token and unverified email are denied",async()=>{
  const now=Math.floor(Date.now()/1000);
  const expired=await check("/v1/identity",{credential:credential({iat:now-1000,exp:now-1})});
  const unverified=await check("/v1/identity",{credential:credential({email_verified:false})});
  assert.equal(expired.status,401);assert.equal(unverified.status,401);
});

test("missing admin allow-list grants no privilege",async()=>{
  const r=await check("/v1/identity",{credential:credential()},{...env,ADMIN_GOOGLE_SUBS:""});
  assert.equal(r.status,200);assert.equal(r.data.authorized,false);
});

test("production writes are disabled by default even for owner",async()=>{
  const r=await check("/v1/proxy",{credential:credential(),route:"quoteLink",operation:{id:"quote-link"}});
  assert.equal(r.status,503);assert.equal(r.data.error,"proxy_disabled");
});

test("non-admin never reaches Apps Script proxy",async()=>{
  let called=0;
  const r=await check("/v1/proxy",{credential:credential({sub:"not-owner"}),route:"quoteLink",operation:{id:"quote-link"}},
    {...env,ENABLE_WRITE_PROXY:"true"}, {fetchUpstream:async()=>{called++;throw Error("should not run");}});
  assert.equal(r.status,403);assert.equal(called,0);
});

test("enabled proxy signs only a fixed command with server-held HMAC key",async()=>{
  const secret="random-unit-test-".repeat(5);
  const settings={...env,ENABLE_WRITE_PROXY:"true",
    HMAC_KEY:secret,GAS_API_URL:"https://script.google.com/macros/s/AKfycb123mock/exec"};
  let called=0;
  const upstream=async(url,init)=>{
    called++;
    assert.equal(url,settings.GAS_API_URL+"?action=quoteLink");
    assert.equal(init.method,"POST");
    assert.match(init.headers["Content-Type"],/^text\/plain/);
    const parsed=JSON.parse(init.body);
    const op=JSON.parse(parsed.message);
    assert.equal(op.id,"quote-link");
    assert.equal(op.origin,"google-admin-worker-v1");
    assert.ok(Math.abs(Date.now()/1000-op.time)<3);
    const expected=createHmac("sha256",secret).update(parsed.message).digest("base64");
    assert.equal(parsed.signature,expected);
    assert.ok(!init.body.includes("credential"));
    return new Response(JSON.stringify({ok:true,url:"test-only"}),{status:200});
  };
  const r=await check("/v1/proxy",{credential:credential(),route:"quoteLink",operation:{id:"quote-link"}},
    settings,{fetchUpstream:upstream});
  assert.equal(r.status,200);assert.equal(r.data.ok,true);assert.equal(called,1);
});

test("browser cannot spoof operation origin or time",async()=>{
  const secret="random-unit-test-".repeat(5);
  const settings={...env,ENABLE_WRITE_PROXY:"true",
    HMAC_KEY:secret,GAS_API_URL:"https://script.google.com/macros/s/AKfycb123mock/exec"};
  for(const operation of [{id:"quote-link",origin:"https://attacker.example"},
                          {id:"quote-link",time:123},
                          {id:"delete-all"},
                          {id:"1:manual-g2b",active:false}]){
    const r=await check("/v1/proxy",{credential:credential(),route:"quoteLink",operation},settings,
      {fetchUpstream:async()=>{throw Error("must not execute");}});
    assert.equal(r.status,400);
  }
});

test("unapproved routes (including keywords) cannot silently gain admin write rights",async()=>{
  const settings={...env,ENABLE_WRITE_PROXY:"true",
    HMAC_KEY:"random-unit-test-".repeat(5),
    GAS_API_URL:"https://script.google.com/macros/s/AKfycb123mock/exec"};
  const r=await check("/v1/proxy",{credential:credential(),route:"keywords",
    operation:{id:"1:keywords",active:true}},settings);
  assert.equal(r.status,503);
  assert.equal(r.data.error,"keywords_proxy_unverified");
});


test("Google authorized-party and not-before claims are enforced",async()=>{
  const now=Math.floor(Date.now()/1000);
  const wrongParty=await check("/v1/identity",{credential:credential({azp:"another-client.apps.googleusercontent.com"})});
  const future=await check("/v1/identity",{credential:credential({nbf:now+800})});
  assert.equal(wrongParty.status,401);
  assert.equal(future.status,401);
});

test("Worker never trusts a user-provided origin in server-to-server signatures",async()=>{
  const settings={...env,ENABLE_WRITE_PROXY:"true",
    HMAC_KEY:"random-unit-test-".repeat(5),
    GAS_API_URL:"https://script.google.com/macros/s/AKfycb123mock/exec"};
  const calls=[];
  const upstream=async(url,init)=>{
    const msg=JSON.parse(JSON.parse(init.body).message);
    calls.push(msg);
    return new Response(JSON.stringify({ok:true}),{status:200});
  };
  const r=await check("/v1/proxy",{credential:credential(),route:"quoteLink",
    operation:{id:"quote-link"}},settings,{fetchUpstream:upstream});
  assert.equal(r.status,200);
  assert.equal(calls.length,1);
  assert.equal(calls[0].origin,"google-admin-worker-v1");
  assert.equal(calls[0].id,"quote-link");
  assert.equal(Object.hasOwn(calls[0],"credential"),false);
});

test("missing fixed GAS signing origin fails closed",async()=>{
  const settings={...env,GAS_EXPECTED_ORIGIN:"",ENABLE_WRITE_PROXY:"true",
    HMAC_KEY:"random-unit-test-".repeat(5),
    GAS_API_URL:"https://script.google.com/macros/s/AKfycb123mock/exec"};
  let calls=0;
  const r=await check("/v1/proxy",{credential:credential(),route:"quoteLink",
    operation:{id:"quote-link"}},settings,{fetchUpstream:async()=>{calls++;}});
  assert.equal(r.status,503);
  assert.equal(r.data.error,"gas_origin_not_configured");
  assert.equal(calls,0);
});

test("administrator role does not allow bypass of operation restrictions",async()=>{
  const settings={...env,ENABLE_WRITE_PROXY:"true",
    HMAC_KEY:"random-unit-test-".repeat(5),
    GAS_API_URL:"https://script.google.com/macros/s/AKfycb123mock/exec"};
  let calls=0;
  const upstream=async()=>{calls++;throw Error("must not execute");};
  for(const [route,operation] of [
    ["stars",{id:"3:R26BK01910001-000",active:true,status:"확인중",version:"v1"}],
    ["stars",{id:"3:R26BK01910001-000",status:"서버삭제",version:"v1"}],
    ["stars",{id:"3:foo\nbar",active:true,version:"v1"}],
    ["stars",{id:"K:"+"a".repeat(64),active:true,version:"v1",plan:["x"]}],
    ["g2bRefresh",{id:"1:manual-g2b",active:true,url:"https://attacker.invalid"}],
    ["webNotes",{id:"1:web-notes",active:true,notesRevision:"v1",edits:[{kind:"hide",id:"3:R26BK01910001-000",value:"delete",title:"a"}]}],
    ["webNotes",{id:"1:web-notes",active:true,notesRevision:"v1",edits:[{kind:"delete",id:"3:R26BK01910001-000",value:"1",title:"a"}]}],
    ["keywords",{id:"1:keywords",active:true}]
  ]){
    const r=await check("/v1/proxy",{credential:credential(),route,operation},settings,{fetchUpstream:upstream});
    assert.equal(r.status,route==="keywords"?503:400,route+" "+JSON.stringify(operation));
  }
  assert.equal(calls,0);
});

test("valid status update and KOICA edit use the existing GAS signing protocol",async()=>{
  const settings={...env,ENABLE_WRITE_PROXY:"true",
    HMAC_KEY:"random-unit-test-".repeat(5),
    GAS_API_URL:"https://script.google.com/macros/s/AKfycb123mock/exec"};
  const paths=[];
  const upstream=async(url,init)=>{
    paths.push(url);
    const op=JSON.parse(JSON.parse(init.body).message);
    assert.ok(["1:web-notes","3:R26BK01910001-000"].includes(op.id));
    return new Response(JSON.stringify({ok:true}),{status:200});
  };
  const status=await check("/v1/proxy",{credential:credential(),route:"stars",
    operation:{id:"3:R26BK01910001-000",version:"v1",status:"확인중"}},settings,{fetchUpstream:upstream});
  const pmc=await check("/v1/proxy",{credential:credential(),route:"webNotes",
    operation:{id:"1:web-notes",active:true,notesRevision:"v1",edits:[{kind:"pmc",id:"K:"+"a".repeat(64),title:"사업명",value:"수행기관"}]}},
    settings,{fetchUpstream:upstream});
  assert.equal(status.status,200);
  assert.equal(pmc.status,200);
  assert.ok(paths[0].endsWith("/exec"));
  assert.ok(paths[1].endsWith("/exec?action=webNotes"));
});

test("Google verification cannot be bypassed by fake unsigned or HS256 JWT",async()=>{
  const unsigned=credential().split(".");
  const bad=unsigned[0]+"."+unsigned[1]+".";
  const fake=await check("/v1/identity",{credential:bad});
  assert.equal(fake.status,401);
  const wrongHeader=Buffer.from(JSON.stringify({alg:"HS256",kid:jwk.kid})).toString("base64url");
  const rogue=await check("/v1/identity",{credential:wrongHeader+"."+unsigned[1]+"."+unsigned[2]});
  assert.equal(rogue.status,401);
});

test("keyword writes are rejected by default, and malformed writes rejected even when enabled",async()=>{
  const settings={...env,ENABLE_WRITE_PROXY:"true",ENABLE_KEYWORDS_PROXY:"true",
    HMAC_KEY:"random-unit-test-".repeat(5),
    GAS_API_URL:"https://script.google.com/macros/s/AKfycb123mock/exec"};
  let called=0;
  const upstream=async()=>{called++;throw Error("must not execute");};
  for(const operation of [
    {id:"1:keywords",kind:"watch",word:"",active:true,version:"v1"},
    {id:"1:keywords",kind:"other",word:"example",active:true,version:"v1"},
    {id:"1:keywords",kind:"watch",word:"example",active:true,version:"v1",url:"https://bad.example"}
  ]){
    const r=await check("/v1/proxy",{credential:credential(),route:"keywords",operation},settings,{fetchUpstream:upstream});
    assert.equal(r.status,400);
  }
  assert.equal(called,0);
});


test("approved Google administrator can update keywords only through the newly verified route",async()=>{
  const settings={...env,ENABLE_WRITE_PROXY:"true",ENABLE_KEYWORDS_PROXY:"true",
    HMAC_KEY:"integration-key-".repeat(5),
    GAS_API_URL:"https://script.google.com/macros/s/AKfycb123mock/exec"};
  let calls=0;
  const upstream=async(url,request)=>{
    calls++;
    assert.ok(url.endsWith("/exec?action=keywords"));
    const envelope=JSON.parse(request.body);
    const cmd=JSON.parse(envelope.message);
    assert.equal(cmd.origin,"google-admin-worker-v1");
    assert.equal(cmd.id,"1:keywords");
    assert.equal(cmd.kind,"watch");
    assert.equal(cmd.word,"PACS");
    assert.equal(cmd.active,true);
    const mac=createHmac("sha256",settings.HMAC_KEY).update(envelope.message).digest("base64");
    assert.equal(mac,envelope.signature);
    return new Response(JSON.stringify({watch:["PACS"],exclude:[],version:"changed-version"}),{status:200});
  };
  const r=await check("/v1/proxy",{credential:credential(),route:"keywords",
    operation:{id:"1:keywords",kind:"watch",word:"PACS",active:true,version:"v1"}},
    settings,{fetchUpstream:upstream});
  assert.equal(r.status,200);assert.equal(r.data.version,"changed-version");
  assert.equal(calls,1);
});


test("Worker serves a no-write Google login bootstrap at /setup",async()=>{
  const response=await handleRequest(new Request("https://poc.example.workers.dev/setup"),
    {...env,GOOGLE_CLIENT_ID:client,HMAC_KEY:"DO_NOT_EXPOSE"},options);
  assert.equal(response.status,200);
  assert.match(response.headers.get("Content-Type"),/text\/html/);
  assert.equal(response.headers.get("Cache-Control"),"no-store");
  assert.ok(response.headers.get("Content-Security-Policy").includes("frame-ancestors 'none'"));
  const html=await response.text();
  assert.ok(html.includes('id="copy"'));
  assert.ok(html.includes('google.accounts.id.initialize'));
  assert.ok(html.includes(client));
  assert.ok(!html.includes("DO_NOT_EXPOSE"));
  assert.ok(!html.includes("old-browser-registration"));
});

test("Google login setup page can verify same-origin tokens without opening CORS to strangers",async()=>{
  const r=await handleRequest(request("/v1/identity",{credential:credential()},
    "https://poc.example.workers.dev"),env,options);
  assert.equal(r.status,200);
  const data=await r.json();
  assert.equal(data.ok,true);
  assert.equal(data.authorized,false);assert.equal(data.approved,true);
  const other=await handleRequest(request("/v1/identity",{credential:credential()},
    "https://attacker.example"),env,options);
  assert.equal(other.status,403);
});


// A D1-shaped test store implements the exact statements used by the Worker.
// Real D1 schema and binding still require a live Cloudflare deployment.
function sessionDatabase(){
  const sqlite=new DatabaseSync(":memory:");
  const db={
    prepare(sql){
      const statement=(...args)=>({
        run:()=>sqlite.prepare(sql).run(...args),
        first:()=>sqlite.prepare(sql).get(...args)
      });
      return {...statement(),bind:statement};
    },
    batch(statements){return Promise.resolve(statements.map(s=>s.run()));}
  };
  return {db,sqlite,get rows(){
    return new Map(sqlite.prepare("SELECT * FROM g2b_admin_sessions").all().map(r=>[r.token_hash,r]));
  }};
}
async function sessionCall(path,body,settings,cookie="",origin=trustedOrigin,extra={}){
  const req=new Request("https://poc.example.workers.dev"+path,{
    method:"POST",headers:{Origin:origin,"Content-Type":"application/json",...(cookie?{Cookie:cookie}:{})},
    body:JSON.stringify(body)
  });
  const res=await handleRequest(req,settings,{...options,...extra});
  return {status:res.status,data:await res.json(),cookie:res.headers.get("Set-Cookie"),headers:res.headers};
}
test("remembered session survives fresh requests, authorizes existing proxy, and is revoked on logout",async()=>{
  const store=sessionDatabase(),{db}=store;
  const settings={...env,ADMIN_PASSWORD:password,ADMIN_SESSIONS:db,ENABLE_WRITE_PROXY:"true",
    HMAC_KEY:"test-secret-".repeat(6),GAS_API_URL:"https://script.google.com/macros/s/AKfycb123mock/exec"};
  const signed=credential();
  const login=await sessionCall("/v1/session/login",{credential:signed,password,remember:true},settings);
  assert.equal(login.status,200);
  assert.equal(login.data.authorized,true);
  assert.equal(login.data.persistent,true);
  assert.match(login.cookie,/^__Host-g2b_session=[a-f0-9]{64}; Path=\/; Secure; HttpOnly; SameSite=None; Partitioned; Max-Age=1209600$/);
  assert.equal(login.headers.get("Access-Control-Allow-Credentials"),"true");
  const cookie=login.cookie.split(";")[0],raw=cookie.split("=")[1];
  assert.equal(store.rows.size,1);
  assert.ok(!store.rows.has(raw));
  assert.ok(!JSON.stringify([...store.rows]).includes(signed));
  const restore=await sessionCall("/v1/session/status",{},settings,cookie);
  assert.equal(restore.data.authorized,true);
  assert.equal(restore.data.sub,"owner-sub");
  let writes=0;
  const proxy=await sessionCall("/v1/proxy",{route:"quoteLink",operation:{id:"quote-link"}},settings,cookie,trustedOrigin,
    {fetchUpstream:async()=>{writes++;return new Response(JSON.stringify({ok:true}),{status:200});}});
  assert.equal(proxy.status,200);assert.equal(writes,1);
  const logout=await sessionCall("/v1/session/logout",{},settings,cookie);
  assert.equal(logout.status,200);assert.match(logout.cookie,/Max-Age=0$/);
  assert.equal(store.rows.size,0);
  assert.equal((await sessionCall("/v1/session/status",{},settings,cookie)).data.authorized,false);
  assert.equal((await sessionCall("/v1/proxy",{route:"quoteLink",operation:{id:"quote-link"}},settings,cookie)).status,401);
});
test("sessions expire, are origin-bound, and recheck the approved administrator",async()=>{
  const {db}=sessionDatabase(),settings={...env,ADMIN_PASSWORD:password,ADMIN_SESSIONS:db};
  const login=await sessionCall("/v1/session/login",{credential:credential(),password,tab:crypto.randomUUID()},settings);
  assert.equal(login.status,200);assert.ok(!login.cookie.includes("Max-Age"));
  const cookie=login.cookie.split(";")[0];
  assert.equal((await sessionCall("/v1/session/status",{},settings,cookie,"https://pumpit700.github.io")).data.authorized,false);
  assert.equal((await sessionCall("/v1/session/status",{},settings,cookie,"https://attacker.example")).status,403);
  assert.equal((await sessionCall("/v1/session/status",{},{...settings,ADMIN_GOOGLE_SUBS:"other"},cookie)).data.authorized,false);
  assert.equal((await sessionCall("/v1/session/status",{},settings,cookie,trustedOrigin,
    {nowMs:(login.data.expiresAt+1)*1000})).data.authorized,false);
});
test("no binding preserves original verification; wrong account and old credential cannot create persistent sessions",async()=>{
  const store=sessionDatabase(),{db}=store,settings={...env,ADMIN_PASSWORD:password,ADMIN_SESSIONS:db};
  assert.equal((await sessionCall("/v1/session/status",{},env)).status,404);
  assert.equal((await sessionCall("/v1/identity",{credential:credential()},env)).data.authorized,false);
  const wrong=await sessionCall("/v1/session/login",{credential:credential({sub:"not-owner"}),remember:true},settings);
  assert.equal(wrong.data.authorized,false);assert.equal(store.rows.size,0);
  const old=await sessionCall("/v1/session/login",{credential:credential({iat:Math.floor(Date.now()/1000)-601}),remember:true},settings);
  assert.equal(old.status,401);assert.equal(store.rows.size,0);
});

test("password is mandatory, temporary access is page-bound, and personal browsers are independent",async()=>{
  const {db,sqlite}=sessionDatabase();
  const settings={...env,ADMIN_PASSWORD:password,ADMIN_SESSIONS:db};
  const tab=crypto.randomUUID(), body={credential:credential(),tab};
  const opts={nowMs:Date.now()};
  const login=(extra={},server=settings)=>sessionCall("/v1/session/login",{...body,...extra},server,"",trustedOrigin,opts);
  assert.equal((await login()).data.error,"password_required");
  assert.equal((await login({password},{...settings,ADMIN_PASSWORD:""})).status,503);
  assert.equal((await sessionCall("/v1/proxy",body,settings)).status,401);
  assert.equal((await sessionCall("/v1/proxy",body,env)).status,401);
  const signed=await login({password});
  assert.equal(signed.status,200);
  const check=async(reply,t=tab,server=settings)=> (await sessionCall("/v1/session/status",{tab:t},server,reply.cookie.split(";")[0])).data.authorized;
  assert.equal(await check(signed),true);
  assert.equal(await check(signed,crypto.randomUUID()),false);
  const home=await login({password,remember:true});
  assert.equal(await check(home,crypto.randomUUID()),true);
  assert.equal(await check(home,tab,{...settings,ADMIN_PASSWORD:password+"changed"}),false);
  const next=await login({password,remember:true});
  const tablet=await login({password,remember:true});
  assert.equal(await check(home),true);
  assert.equal(await check(next),true);
  assert.equal(await check(tablet),true);
  const homeCookie=home.cookie.split(";")[0];
  const renewed=await sessionCall("/v1/session/login",{...body,password,remember:true},settings,homeCookie,trustedOrigin,opts);
  assert.equal(renewed.status,200);
  assert.equal(await check(home),false);
  assert.equal(await check(renewed),true);
  assert.equal(await check(next),true);
  assert.equal(await check(tablet),true);
  const logout=await sessionCall("/v1/session/logout",{tab},settings,next.cookie.split(";")[0]);
  assert.equal(logout.status,200);
  assert.equal(await check(next),false);
  assert.equal(await check(renewed),true);
  assert.equal(await check(tablet),true);
  assert.equal((await login({remember:true})).status,401);
  for(let i=0;i<5;i++)assert.equal((await login({password:"bad"})).data.error,"invalid_password");
  assert.equal((await login({password})).status,429);
  sqlite.close();
});
