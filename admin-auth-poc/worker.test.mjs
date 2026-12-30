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
  ENABLE_WRITE_PROXY: "false"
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
function request(path,body,origin=trustedOrigin,method="POST") {
  return new Request("https://poc.example.workers.dev"+path,{
    method,headers:{"Origin":origin,"Content-Type":"application/json"},
    body:method==="POST"?JSON.stringify(body):undefined
  });
}
async function check(path,body,environment=env,extra={}) {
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

test("Google-signed owner credential receives administrator status",async()=>{
  const res=await check("/v1/identity",{credential:credential()});
  assert.equal(res.status,200);
  assert.equal(res.data.ok,true);
  assert.equal(res.data.authorized,true);
  assert.equal(res.data.email,"owner@example.com");
  assert.equal(res.data.sub,"owner-sub");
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
    assert.equal(op.origin,trustedOrigin);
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
  assert.equal(r.status,400);
});
