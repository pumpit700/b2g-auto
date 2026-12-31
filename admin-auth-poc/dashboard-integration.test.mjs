import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";

const src=fs.readFileSync(new URL("./dashboard-auth.js",import.meta.url),"utf8");
const root=new URL("../",import.meta.url);
const read=(name)=>fs.readFileSync(new URL(name,root),"utf8");

function setupUI(compact=false,restoreGate=null){
  const elements=new Map();
  class Element {
    constructor(tag){this.tagName=tag;this.events={};this.children=[];this.hidden=false;this.style={};this.open=false;this.selectors=new Map();}
    querySelector(s){if(!this.selectors.has(s))this.selectors.set(s,new Element("div"));return this.selectors.get(s);}
    showModal(){this.open=true;}
    close(){this.open=false;}
    setAttribute(name,value){this[name]=value;}
    append(...children){this.children.push(...children);}
    after(el){this.following=el;}
    addEventListener(name,cb){this.events[name]=cb;}
    set id(name){this._id=name;elements.set(name,this);}
    get id(){return this._id;}
  }
  const role=new Element("p");role.id="starRole";
  const header=new Element("header");
  const document={
    head:new Element("head"),
    body:new Element("body"),
    createElement:tag=>new Element(tag),
    getElementById:id=>elements.get(id),
    querySelector:selector=>selector==="header.home-header"?header:null
  };
  const events=[],pageEvents={};
  let callback;
  const gis={
    initialize(opts){callback=opts.callback;},
    renderButton(el,config){el.googleButtonRendered=true;el.googleConfig=config;},
    disableAutoSelect(){gis.disabled=true;}
  };
  const window={
    __g2bGoogleAdminConfig:{clientId:"1234-test.apps.googleusercontent.com",workerUrl:"https://example.auth.workers.dev"},
    google:{accounts:{id:gis}},
    matchMedia:()=>({matches:compact}),
    dispatchEvent(ev){events.push(ev);},
    addEventListener(name,handler){pageEvents[name]=handler;}
  };
  let state={phase:"signed_out",authorized:false,email:"",expiresAt:0},onChange;
  const proxyCalls=[];
  const makeClient=({onChange:cb})=>{
    onChange=cb;
    return {
      async restore(){if(restoreGate)await restoreGate;return {...state};},
      snapshot:()=>({...state}),
      signedIn:()=>state.authorized,
      async authenticate(token){assert.ok(token);state={phase:"administrator",authorized:true,email:"owner@example.com",expiresAt:Math.floor(Date.now()/1000)+3600};onChange();return {...state};},
      async post(route,operation){proxyCalls.push({route,operation});return {ok:true};},
      async postRaw(route,operation){proxyCalls.push({route,operation});return {ok:true};},
      logout(){state={phase:"signed_out",authorized:false,email:"",expiresAt:0};onChange();}
    };
  };
  vm.runInNewContext(src,{window,document,google:window.google,createAdminAuthClient:makeClient,CustomEvent:class{constructor(type,opts){this.type=type;this.detail=opts.detail;}},setTimeout:()=>1,clearTimeout:()=>{},Date,console});
  return {window,document,events,role,header,elements,gis,proxyCalls,pageEvents,callback:()=>callback,loggedIn:()=>state.authorized};
}

test("dashboard adapter renders official Google control only inside the opened login dialog",async()=>{
  const h=setupUI();await new Promise(setImmediate);
  assert.equal(h.elements.has("g2bGoogleButton"),false);
  const login=h.elements.get("g2bMobileLogin");
  assert.equal(login.textContent,"로그인");
  const dialog=h.elements.get("mobileGoogleLoginDialog");
  const official=dialog.querySelector("#mobileGoogleOfficialButton");
  assert.equal(official.googleButtonRendered,undefined);
  login.events.click();
  assert.equal(dialog.open,true);
  assert.equal(official.googleButtonRendered,true);
  assert.equal(official.googleConfig.locale,"ko");
  assert.equal(official.googleConfig.type,"standard");
  assert.equal(official.googleConfig.text,"signin_with");
  assert.equal(official.googleConfig.logo_alignment,"left");
  assert.equal(official.googleConfig.size,"medium");
  assert.equal(h.elements.get("g2bGoogleLoginStatus")["aria-live"],"polite");
  assert.equal(h.window.g2bGoogleAdmin.isAdmin(),false);
  assert.ok(h.events.some(e=>e.type==="g2b-google-admin-updated"));
});

test("official Google callback grants role only after verified client response",async()=>{
  const h=setupUI();
  await h.callback()({credential:"mock-signed-token"});
  assert.equal(h.window.g2bGoogleAdmin.isAdmin(),true);
  assert.equal(h.elements.get("g2bGoogleLoginStatus").title,"");
  assert.equal(h.elements.get("g2bGoogleLogout").hidden,false);
  assert.match(h.elements.get("g2bGoogleLoginStatus").textContent,/관리자 인증됨/);
  assert.ok(h.events.some(e=>e.detail.authorized===true));
  await h.window.g2bGoogleAdmin.post("stars",{id:"1:foo",active:true});
  assert.equal(h.proxyCalls[0].route,"stars");
});

test("dashboard sign-out hides administration and blocks re-entry",async()=>{
  const h=setupUI();
  await h.callback()({credential:"mock-signed-token"});
  h.elements.get("g2bGoogleLogout").events.click();
  assert.equal(h.window.g2bGoogleAdmin.isAdmin(),false);
  assert.equal(h.elements.get("g2bGoogleLogout").hidden,true);
  assert.equal(h.gis.disabled,true);
});

test("Google integration branch preserves original mode when no build settings",()=>{
  const py=read("scan_g2b_sheet.py");
  assert.match(py,/GOOGLE_ADMIN_CLIENT_ID/);
  assert.match(py,/GOOGLE_ADMIN_WORKER_URL/);
  assert.match(py,/if admin_client_id:/);
  assert.match(py,/if bool\(admin_client_id\) != bool\(admin_worker_url\):/);
  assert.match(py,/client_js = client_js.replace\(marker, "function createAdminAuthClient", 1\)/);
  assert.match(py,/star_script = "window.__g2bGoogleAdminConfig = "/);
  assert.match(py,/stars\.js"\)\.read_text/);
  assert.match(py,/with open\("index\.html"/);
});

test("authenticated mutations reach Worker separately from public GAS reads",()=>{
  const stars=read("stars.js");
  const notes=read("web_notes.js");
  const quote=read("quote_embed.js");
  assert.match(stars,/googleAuth\.postRaw\('stars'/);
  assert.match(stars,/googleAuth\.postRaw\('g2bRefresh'/);
  assert.match(stars,/googleAuth\.postRaw\('keywords'/);
  assert.match(stars,/const googleAuth = window\.g2bGoogleAdmin/);
  assert.doesNotMatch(stars,/g2b-star-device-v1|starSetup|starCode|keyStore\(|readDevice\(|crypto\.subtle\.sign\('HMAC'/);
  assert.match(notes,/googleAuth\.postRaw\('webNotes'/);
  assert.match(quote,/googleAuth\.postRaw\('quoteLink'/);
  assert.ok(stars.includes("endpoint+\'?tag=\'"));
  assert.match(notes,/fetchWebNotes\(endpoint\)/);
});

test("unverified keyword route remains server-side disabled in Worker Free",()=>{
  const worker=read("admin-auth-poc/worker.mjs");
  assert.match(worker,/ENABLE_KEYWORDS_PROXY !== "true"/);
  assert.match(worker,/ENABLE_WRITE_PROXY !== "true"/);
  assert.match(worker,/GAS_EXPECTED_ORIGIN/);
});


test("Google-only branch has no device enrollment UI, secrets or server code issuer",()=>{
  const stars=read("stars.js"),notes=read("web_notes.js"),quote=read("quote_embed.js"),
    generator=read("scan_g2b_sheet.py"),server=read("Stars.gs");
  for(const [name,source] of [["stars",stars],["notes",notes],["quote",quote]]){
    for(const token of ["g2b-star-device-v1","keyStore(","readDevice(","starSetup","starCode",
      "crypto.subtle.sign('HMAC'","signed(","등록 코드","관리자 브라우저 등록"]){
      assert.ok(!source.includes(token),name+": unexpected old device credential "+token);
    }
  }
  for(const token of ['id="starSetup"','id="starCode"']){
    assert.ok(!generator.includes(token),"generator should not render "+token);
  }
  assert.ok(!server.includes("function issueCode("),"GAS must not issue browser enrollment codes");
  assert.ok(!server.includes("브라우저 등록 코드 발급"),"GAS must not show old enrollment menu");
  assert.ok(stars.includes("const isAdmin = () => Boolean(liveReady && googleAuth?.isAdmin());"));
});

test("Shared header has the same single plain login action on every screen",async()=>{
  const wide=setupUI(),phone=setupUI(true);await new Promise(setImmediate);
  for(const h of [wide,phone]){
    const box=h.elements.get("g2bGoogleAdminBox");
    assert.ok(h.header.children.includes(box));
    assert.equal(h.role.following,undefined);
    assert.equal(h.elements.has("g2bGoogleButton"),false);
    assert.equal(box.children.filter(el=>el.tagName==="button"&&!el.hidden).length,1);
    assert.equal(h.elements.get("g2bMobileLogin").hidden,false);
    assert.equal(h.elements.get("g2bGoogleLogout").hidden,true);
  }
});
test("admin menu cards remain visible; only actions are protected",()=>{
  const py=read("scan_g2b_sheet.py"),stars=read("stars.js");
  const admin=py.split('<section id="view-admin" class="view">')[1].split('</section>')[0];
  assert.ok(admin.includes('<div class="admin-grid">'));
  assert.doesNotMatch(admin,/<div class="admin-grid" data-admin-only/);
  assert.equal((admin.match(/data-admin-locked/g)||[]).length,4);
  assert.match(stars,/querySelectorAll\('#view-admin \[data-admin-locked\]'\)/);
});


test("page navigation is not a server logout; pageshow can revalidate",async()=>{
  const h=setupUI();
  await h.callback()({credential:"mock-signed-token"});
  assert.equal(h.window.g2bGoogleAdmin.isAdmin(),true);
  assert.equal(typeof h.pageEvents.pageshow,"function");
  h.pageEvents.pagehide?.({});
  assert.notEqual(h.gis.disabled,true);
});

test("restoration keeps both actions hidden until verified",async()=>{let release;const gate=new Promise(r=>release=r);const h=setupUI(false,gate);assert.equal(h.elements.get("g2bMobileLogin").hidden,true);assert.equal(h.elements.get("g2bGoogleLogout").hidden,true);release();await new Promise(setImmediate);assert.equal(h.elements.get("g2bMobileLogin").hidden,false);});
