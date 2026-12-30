import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";

const html=fs.readFileSync("index.html","utf8");
const scripts=[...html.matchAll(/<script\b([^>]*)>([\s\S]*?)<\/script\s*>/gi)];
test("generated Google-auth preview includes official Google login and no browser registration path",()=>{
  assert.ok(html.includes("window.__g2bGoogleAdminConfig = "));
  assert.ok(html.includes("function createAdminAuthClient"));
  assert.ok(html.includes("function bootGoogleAdminDashboard"));
  assert.ok(html.includes("google.accounts.id.renderButton"));
  assert.ok(html.includes("g2bGoogleAdminBox"));
  for(const bad of ["g2b-star-device-v1","id=\"starSetup\"","id=\"starCode\"","관리자 브라우저 등록"]){
    assert.equal(html.includes(bad),false,bad);
  }
});

test("all inline scripts from the generated production-style HTML have valid JavaScript syntax",()=>{
  let parsed=0;
  for(const [index,match] of scripts.entries()){
    const attrs=match[1],code=match[2];
    if(!code.trim()||/src\s*=/i.test(attrs)||/type\s*=\s*["'](?:application\/json|module)["']/i.test(attrs))continue;
    assert.doesNotThrow(()=>new vm.Script(code,{filename:"dashboard-script-"+index+".js"}));
    parsed++;
  }
  assert.ok(parsed>=4,"Expected multiple generated inline scripts");
});

test("authentication bootstraps before stars and before any admin actions",()=>{
  const start=html.indexOf("window.__g2bGoogleAdminConfig = ");
  const init=html.indexOf("window.g2bGoogleAdmin=adapter");
  const star=html.indexOf("const googleAuth = window.g2bGoogleAdmin");
  assert.ok(start>=0 && init>start && star>init);
});

test("no fake Google login values are mistaken for an authorization to write",()=>{
  assert.ok(html.includes("12345-review.apps.googleusercontent.com"));
  assert.ok(html.includes("https://auth-review.workers.dev"));
  assert.ok(html.includes('if(!googleAuth?.isAdmin())'));
});

test("G2B, KOICA, UI-only and market backfill rebuilds preserve Google administrator config",()=>{
  for(const name of ["run_scan.yml","run_koica.yml","ui-only.yml","market-backfill.yml"]){
    const workflow=fs.readFileSync(".github/workflows/"+name,"utf8");
    assert.ok(workflow.includes('GOOGLE_ADMIN_CLIENT_ID: ${{ vars.GOOGLE_ADMIN_CLIENT_ID }}'),name);
    assert.ok(workflow.includes('GOOGLE_ADMIN_WORKER_URL: ${{ vars.GOOGLE_ADMIN_WORKER_URL }}'),name);
    assert.ok(workflow.includes("GOOGLE_ADMIN_REQUIRED: '1'"),name);
  }
});

test("keyword administrator button is initialized, not swallowed by a JavaScript comment",()=>{
  const stars=fs.readFileSync("stars.js","utf8");
  assert.ok(stars.includes("\n  const keywordButton = byId('keywordAdmin');"));
  assert.equal(stars.includes("Worker.\\n  const keywordButton"),false);
  assert.ok(html.includes("const keywordButton = byId('keywordAdmin');"));
});
