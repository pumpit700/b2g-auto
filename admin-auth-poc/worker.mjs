// Zero-billing administrator identity proof of concept. NOT connected to live Apps Script.
// Worker Free only; if the free tier is exhausted Cloudflare rejects new requests.
// Google credentials and private keys are never stored. Optional server sessions
// store only a hash of an opaque random session ID, approved sub, origin and expiry.
const JWKS_URL = "https://www.googleapis.com/oauth2/v3/certs";
const encoder = new TextEncoder();
let publicKeys = null;
let keysExpireAt = 0;
let lastKidMissRefreshAt = 0;
let importedSigningKeys = new Map();

function toJson(body, status = 200, cors = {}) {
  return new Response(JSON.stringify(body), {
    status,
    headers: {
      "Content-Type": "application/json; charset=utf-8",
      "Cache-Control": "no-store",
      "X-Content-Type-Options": "nosniff",
      "Referrer-Policy": "no-referrer",
      ...cors
    }
  });
}

function allowedOrigin(request, env) {
  const actual = request.headers.get("Origin");
  const list = String(env.ALLOWED_ORIGINS || "").split(",").map(v => v.trim()).filter(Boolean);
  // Allow this Worker's own /setup login page to authenticate without public CORS delegation.
  const sameOrigin = actual === new URL(request.url).origin;
  return !!actual && (list.includes(actual) || sameOrigin) ? actual : "";
}

function corsHeaders(origin) {
  return origin ? {
    "Access-Control-Allow-Origin": origin,
    "Access-Control-Allow-Credentials": "true",
    "Access-Control-Allow-Methods": "POST, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type",
    "Access-Control-Max-Age": "300",
    "Vary": "Origin"
  } : {};
}

function decodeBase64Url(part) {
  if (!/^[A-Za-z0-9_-]+$/.test(part) || part.length > 12000) throw Error("invalid_token");
  const base64 = part.replace(/-/g, "+").replace(/_/g, "/");
  const bytes = atob(base64.padEnd(Math.ceil(base64.length / 4) * 4, "="));
  return Uint8Array.from(bytes, c => c.charCodeAt(0));
}

function claimsFromToken(token) {
  if (typeof token !== "string" || token.length < 100 || token.length > 8192) throw Error("invalid_token");
  const parts = token.split(".");
  if (parts.length !== 3) throw Error("invalid_token");
  const header = JSON.parse(new TextDecoder().decode(decodeBase64Url(parts[0])));
  const claims = JSON.parse(new TextDecoder().decode(decodeBase64Url(parts[1])));
  if (header.alg !== "RS256" || typeof header.kid !== "string" || header.kid.length > 256)
    throw Error("unsupported_token");
  return {parts, header, claims};
}

async function getPublicKeys(fetcher, nowMs) {
  if (publicKeys && nowMs < keysExpireAt) return publicKeys;
  const response = await fetcher(JWKS_URL, {headers: {Accept: "application/json"}});
  if (!response.ok) throw Error("google_keys_unavailable");
  const data = await response.json();
  if (!Array.isArray(data.keys) || data.keys.length < 1) throw Error("google_keys_unavailable");
  const cache = response.headers.get("Cache-Control") || "";
  const maxAge = Number(/max-age=(\d+)/i.exec(cache)?.[1] || 300);
  publicKeys = data.keys;
  keysExpireAt = nowMs + Math.max(30, Math.min(3600, Number.isFinite(maxAge) ? maxAge : 300)) * 1000;
  return publicKeys;
}

export async function verifyGoogleCredential(credential, env, options = {}) {
  if (!env.GOOGLE_CLIENT_ID) throw Error("not_configured");
  const nowMs = options.nowMs ?? Date.now();
  const fetcher = options.fetcher || fetch;
  const {parts, header, claims} = claimsFromToken(credential);
  const jwks = await getPublicKeys(fetcher, nowMs);
  const jwk = jwks.find(key => key.kid === header.kid && key.kty === "RSA" &&
    (!key.alg || key.alg === "RS256") && (!key.use || key.use === "sig"));
  // A newly issued Google signing key may appear before the cached JWKS expires.
  // Refresh once on kid miss, without trusting anything from the unsigned header.
  let signingKey = jwk;
  if (!signingKey && nowMs - lastKidMissRefreshAt > 60000) {
    lastKidMissRefreshAt = nowMs;
    publicKeys = null;
    const refreshed = await getPublicKeys(fetcher, nowMs);
    signingKey = refreshed.find(key => key.kid === header.kid && key.kty === "RSA" &&
      (!key.alg || key.alg === "RS256") && (!key.use || key.use === "sig"));
  }
  if (!signingKey) throw Error("invalid_token");
  // Cache imported CryptoKeys inside the Worker isolate to stay within the
  // strict Workers Free CPU budget without caching any user's identity token.
  const cacheId=signingKey.kid+":"+signingKey.n+":"+signingKey.e;
  let key=importedSigningKeys.get(cacheId);
  if (!key) {
    key=await crypto.subtle.importKey("jwk", signingKey,
      {name: "RSASSA-PKCS1-v1_5", hash: "SHA-256"}, false, ["verify"]);
    if(importedSigningKeys.size>=8)importedSigningKeys.clear();
    importedSigningKeys.set(cacheId,key);
  }
  const good = await crypto.subtle.verify(
    {name: "RSASSA-PKCS1-v1_5"}, key, decodeBase64Url(parts[2]),
    encoder.encode(parts[0] + "." + parts[1]));
  if (!good) throw Error("invalid_token");
  const now = Math.floor(nowMs / 1000);
  if (!["accounts.google.com", "https://accounts.google.com"].includes(claims.iss) ||
      claims.aud !== env.GOOGLE_CLIENT_ID ||
      !Number.isInteger(claims.exp) || claims.exp <= now ||
      !Number.isInteger(claims.iat) || claims.iat > now + 60 ||
      now - claims.iat > 7200 ||
      typeof claims.sub !== "string" || !claims.sub ||
      claims.email_verified !== true ||
      (claims.nbf !== undefined && (!Number.isInteger(claims.nbf) || claims.nbf > now + 60)) ||
      (claims.azp !== undefined && claims.azp !== env.GOOGLE_CLIENT_ID)) throw Error("invalid_token");
  return {sub: claims.sub, email: typeof claims.email === "string" ? claims.email : "", expiresAt: claims.exp, issuedAt: claims.iat};
}

export function isAllowedAdmin(sub, env) {
  const ids = String(env.ADMIN_GOOGLE_SUBS || "").split(",").map(s => s.trim()).filter(Boolean);
  return ids.length > 0 && ids.includes(sub);
}

function validOperation(route, op) {
  // Explicit allow-list; never let a browser determine the target API or request metadata.
  if (!op || typeof op !== "object" || Array.isArray(op) ||
      typeof op.id !== "string" || Object.keys(op).length > 15 ||
      ["origin", "time", "__proto__", "constructor", "prototype"].some(key => Object.hasOwn(op, key)))
    return false;
  const keys = Object.keys(op);
  const only = (allowed) => keys.every(key => allowed.includes(key));
  if (route === "quoteLink")
    return op.id === "quote-link" && keys.length === 1;
  if (route === "g2bRefresh")
    return op.id === "1:manual-g2b" && op.active === true &&
      only(["id","active","version"]) && (op.version === undefined ||
      (typeof op.version === "string" && op.version.length <= 150));
  if (route === "webNotes")
    return op.id === "1:web-notes" && op.active === true &&
      only(["id","active","version","notesRevision","edits"]) &&
      typeof op.notesRevision === "string" && op.notesRevision.length <= 200 &&
      Array.isArray(op.edits) && op.edits.length > 0 && op.edits.length <= 300 &&
      op.edits.every(edit => edit && typeof edit === "object" && !Array.isArray(edit) &&
        Object.keys(edit).every(key => ["kind","id","title","value"].includes(key)) &&
        ["hide","pmc"].includes(edit.kind) &&
        typeof edit.id === "string" && edit.id.length <= 180 &&
        typeof edit.title === "string" && edit.title.length <= 400 &&
        typeof edit.value === "string" && edit.value.length <= 200 &&
        (edit.kind !== "hide" || ["","1"].includes(edit.value)));
  if (route === "keywords") {
    return op.id === "1:keywords" && ["watch","exclude"].includes(op.kind) &&
      typeof op.word === "string" && op.word.trim().length > 0 &&
      op.word.length <= 100 && typeof op.active === "boolean" &&
      typeof op.version === "string" && op.version.length <= 150 &&
      only(["id","kind","word","active","version"]);
  }
  if (route === "stars") {
    const validId=/^(?:[123]:[^\r\n]{1,148}|K:[0-9a-f]{64})$/.test(op.id);
    if (!validId || typeof op.version !== "string" || op.version.length > 150) return false;
    if (Object.hasOwn(op,"status")) return only(["id","version","status"]) &&
      /^[123]:/.test(op.id) && ["확인중","견적중","영업보호걸림","투찰예정","보류","포기","입찰완료","결과대기중"].includes(op.status);
    if (typeof op.active !== "boolean") return false;
    if (op.id.startsWith("K:")) return only(["id","version","active","plan"]) &&
      Array.isArray(op.plan) && op.plan.length === 4 &&
      op.plan.every(x=>typeof x === "string" && x.length <= 512);
    return only(["id","version","active"]);
  }
  return false; // No silent authorization for unverified keyword or miscellaneous routes.
}
async function proxyToAppsScript(env, origin, route, operation, fetcher) {
  if (env.ENABLE_WRITE_PROXY !== "true") return {status: 503, body: {error: "proxy_disabled"}};
  const base = String(env.GAS_API_URL || "");
  if (!/^https:\/\/script\.google\.com\/macros\/s\/[A-Za-z0-9_-]+\/exec$/.test(base) ||
      !env.HMAC_KEY || String(env.HMAC_KEY).length < 48)
    return {status: 503, body: {error: "proxy_not_configured"}};
  // The live keyword Apps Script handler is not version-controlled here. Do
  // not forward keyword writes until its actual deployed server contract is
  // independently verified, even if the general admin proxy is enabled.
  if (route === "keywords" && env.ENABLE_KEYWORDS_PROXY !== "true")
    return {status: 503, body: {error: "keywords_proxy_unverified"}};
  if (!validOperation(route, operation)) return {status: 400, body: {error: "invalid_operation"}};
  const routes = {stars: "", webNotes: "?action=webNotes", quoteLink: "?action=quoteLink", g2bRefresh: "?action=g2bRefresh", keywords: "?action=keywords"};
  if (!Object.prototype.hasOwnProperty.call(routes, route))
    return {status: 400, body: {error: "unsupported_route"}};
  // Require the new Google-only server protocol, not the old registered-device origin.
  // The browser Origin is verified independently and never enters the signed request.
  const serverOrigin = String(env.GAS_EXPECTED_ORIGIN || "");
  if (serverOrigin !== "google-admin-worker-v1")
    return {status: 503, body: {error: "gas_origin_not_configured"}};
  const message = JSON.stringify({...operation, origin: serverOrigin, time: Math.floor(Date.now() / 1000)});
  const key = await crypto.subtle.importKey("raw", encoder.encode(String(env.HMAC_KEY)),
    {name: "HMAC", hash: "SHA-256"}, false, ["sign"]);
  const sigBytes = new Uint8Array(await crypto.subtle.sign("HMAC", key, encoder.encode(message)));
  const signature = btoa(Array.from(sigBytes, b => String.fromCharCode(b)).join(""));
  const upstream = await fetcher(base + routes[route], {
    method: "POST", headers: {"Content-Type": "text/plain;charset=UTF-8"},
    body: JSON.stringify({message, signature}), redirect: "follow"
  });
  if (!upstream.ok) return {status: 502, body: {error: "upstream_unavailable"}};
  const result = await upstream.json();
  if (!result || typeof result !== "object") return {status: 502, body: {error: "invalid_upstream"}};
  return {status: 200, body: result};
}

function setupPage(clientId){
  const publicClientId=JSON.stringify(String(clientId||"")).replace(/</g,"\\u003c");
  const html=[
    '<!doctype html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Google 관리자 인증 설정</title>',
    '<style>*{box-sizing:border-box}body{margin:0;min-height:100dvh;display:grid;place-items:center;padding:18px;background:#f5f7fb;color:#223449;font:14px/1.55 system-ui,"Malgun Gothic",sans-serif}.box{width:min(100%,430px);padding:24px;background:#fff;border:1px solid #dee5ee;border-radius:14px;box-shadow:0 12px 32px #1e2d4312}h1{font-size:18px;margin:0 0 10px}p{font-size:13px;color:#64748b;margin:8px 0}#login{display:flex;justify-content:center;margin:18px 0}#result{margin-top:14px;padding:12px;border:1px solid #e4e8ef;border-radius:9px;display:none;background:#f8fafc;overflow-wrap:anywhere}#result.active{display:block}code{display:block;margin:8px 0;font-size:12px;overflow-wrap:anywhere}button.copy{width:100%;padding:10px;border:1px solid #cbd5e1;border-radius:8px;background:#fff;color:#26435e;cursor:pointer}.hint{font-size:12px}#status{min-height:20px;font-size:13px}</style>',
    '</head><body><main class="box"><h1>Google 관리자 로그인 확인</h1><p>계정 로그인과 관리자 승인 ID를 확인하는 독립 테스트 화면입니다. 운영 데이터는 변경하지 않습니다.</p>',
    '<div id="login"></div><div id="status" role="status" aria-live="polite"></div>',
    '<section id="result"><b id="email"></b><p id="role"></p><p class="hint">Google 계정 식별 ID · Cloudflare의 ADMIN_GOOGLE_SUBS에 등록</p><code id="sub"></code><button type="button" class="copy" id="copy">식별 ID 복사</button></section>',
    '<p class="hint">관리자 계정 정보는 Google 서명 검증 후에만 표시됩니다. ID 토큰은 이 화면의 저장소에 보관하지 않습니다.</p></main>',
    '<script src="https://accounts.google.com/gsi/client" async defer></script>',
    '<script>const CLIENT_ID='+publicClientId+';',
    'const status=document.getElementById("status"),result=document.getElementById("result"),copy=document.getElementById("copy");',
    'async function signedIn(response){status.textContent="Google 인증정보를 검증 중입니다.";result.classList.remove("active");try{const r=await fetch("/v1/identity",{method:"POST",headers:{"Content-Type":"application/json"},credentials:"omit",cache:"no-store",body:JSON.stringify({credential:response.credential})});const data=await r.json();if(!r.ok||!data.ok)throw Error("인증 서버 오류");document.getElementById("email").textContent=data.email||"Google 계정";document.getElementById("role").textContent=data.approved?"관리자 계정 승인됨":"계정 확인 완료 · 관리자 승인 ID 미등록";document.getElementById("sub").textContent=data.sub||"";result.classList.add("active");status.textContent="서명·유효기간 검증 완료.";}catch(_){status.textContent="Google 로그인 검증에 실패했습니다. 계정과 Worker 설정을 확인하세요.";}}',
    'copy.addEventListener("click",async()=>{const sub=document.getElementById("sub").textContent;if(!sub)return;try{await navigator.clipboard.writeText(sub);status.textContent="식별 ID가 복사되었습니다. Cloudflare 관리자 승인 설정에 붙여넣으세요.";}catch(_){status.textContent="복사가 차단되었습니다. 식별 ID를 직접 선택해 복사하세요.";}});',
    'window.addEventListener("load",()=>{if(!CLIENT_ID||!CLIENT_ID.endsWith(".apps.googleusercontent.com")){status.textContent="Google OAuth Client ID 미설정 상태입니다.";return;}const load=()=>{if(!window.google?.accounts?.id){status.textContent="Google 로그인 서비스에 연결할 수 없습니다.";return;}google.accounts.id.initialize({client_id:CLIENT_ID,callback:signedIn,auto_select:false,ux_mode:"popup"});google.accounts.id.renderButton(document.getElementById("login"),{theme:"outline",size:"large",text:"signin_with",width:285,locale:"ko"});status.textContent="Google 계정으로 로그인하세요.";};if(window.google?.accounts?.id)load();else{let c=0;const check=setInterval(()=>{if(window.google?.accounts?.id){clearInterval(check);load();}else if(++c>40){clearInterval(check);status.textContent="Google 로그인 스크립트 로딩 실패";}},100);}});',
    '</script></body></html>'
  ].join("\n");
  return new Response(html,{status:200,headers:{"Content-Type":"text/html; charset=utf-8","Cache-Control":"no-store","X-Content-Type-Options":"nosniff","Referrer-Policy":"no-referrer","Content-Security-Policy":"default-src 'none'; script-src 'self' 'unsafe-inline' https://accounts.google.com https://*.gstatic.com; style-src 'unsafe-inline' https://accounts.google.com; frame-src https://accounts.google.com; connect-src 'self' https://accounts.google.com https://*.googleapis.com https://*.gstatic.com; img-src data: https://*.googleusercontent.com https://*.gstatic.com; frame-ancestors 'none'; base-uri 'none'"}});
}

// The database is optional so an existing Worker can continue in its original
// token-only mode until the free D1 binding and schema are installed.
const SESSION_COOKIE = "__Host-g2b_session";
const SESSION_LIFETIME = 8 * 60 * 60;
const REMEMBER_LIFETIME = 14 * 24 * 60 * 60;
const SESSION_PATHS = ["/v1/session/status", "/v1/session/login", "/v1/session/logout"];

const schemas=new WeakMap();
async function ensureTables(db){
  if(!schemas.has(db)){
    schemas.set(db,db.batch([
      db.prepare("CREATE TABLE IF NOT EXISTS g2b_admin_sessions (   token_hash TEXT PRIMARY KEY,   sub TEXT NOT NULL,   origin TEXT NOT NULL,   expires_at INTEGER NOT NULL,   persistent INTEGER NOT NULL CHECK (persistent IN (0,1)) )"),
      db.prepare("CREATE INDEX IF NOT EXISTS g2b_admin_sessions_expiry ON g2b_admin_sessions(expires_at)"),
      db.prepare("CREATE TABLE IF NOT EXISTS g2b_login_checks (   sub TEXT PRIMARY KEY,   window INTEGER NOT NULL,   attempts INTEGER NOT NULL,   last_step INTEGER NOT NULL DEFAULT -1 )"),
    ]).catch(error=>{schemas.delete(db);throw error;}));
  }
  return schemas.get(db);
}

function passwordConfigured(env) {
  return typeof env.ADMIN_PASSWORD==="string" && env.ADMIN_PASSWORD.trim().length>=12;
}

// Compare with Web Crypto. The password stays in the Worker secret store, never D1.
async function passwordKey(env) {
  if(!passwordConfigured(env))throw Error("password_not_configured");
  return crypto.subtle.importKey("raw",encoder.encode(env.ADMIN_PASSWORD),
    {name:"HMAC",hash:"SHA-256"},false,["sign","verify"]);
}

async function verifyPassword(env,sub,password,now) {
  if(!passwordConfigured(env))return "password_not_configured";
  if(typeof password!=="string" || !password)return "password_required";
  const db=env.ADMIN_SESSIONS;
  const attempt=await db.prepare(`INSERT INTO g2b_login_checks(sub,window,attempts)
    VALUES(?,?,1) ON CONFLICT(sub) DO UPDATE SET
    attempts=CASE WHEN window=excluded.window THEN attempts+1 ELSE 1 END,
    window=excluded.window RETURNING attempts`).bind(sub,Math.floor(now/300)).first();
  if(attempt.attempts>5)return "password_limited";
  const key=await passwordKey(env);
  const expected=await crypto.subtle.sign("HMAC",key,encoder.encode("password:"+env.ADMIN_PASSWORD));
  if(!await crypto.subtle.verify("HMAC",key,expected,encoder.encode("password:"+password)))
    return "invalid_password";
  await db.prepare("UPDATE g2b_login_checks SET attempts=0 WHERE sub=?").bind(sub).run();
  return "";
}

function sessionId(request) {
  const raw = request.headers.get("Cookie") || "";
  const entries = raw.split(";").map(x => x.trim()).filter(x => x.startsWith(SESSION_COOKIE+"="));
  if (entries.length !== 1) return "";
  const value = entries[0].slice(SESSION_COOKIE.length+1);
  return /^[a-f0-9]{64}$/.test(value) ? value : "";
}
function hex(bytes) {
  return Array.from(bytes, b => b.toString(16).padStart(2,"0")).join("");
}
async function sessionHash(value,env,tab) {
  // Shared PCs need a second, memory-only value that disappears when the page closes.
  value="session:"+value+(value.startsWith("0")?":"+String(tab):"");
  return hex(new Uint8Array(await crypto.subtle.sign("HMAC",await passwordKey(env),encoder.encode(value))));
}
function sessionCookie(value, maxAge = null) {
  // CHIPS isolates this cross-site cookie per top-level site. No JS-readable token.
  return SESSION_COOKIE+"="+value+"; Path=/; Secure; HttpOnly; SameSite=None; Partitioned"+
    (maxAge === null ? "" : "; Max-Age="+maxAge);
}
const clearSessionCookie = () => sessionCookie("",0);

async function findSession(request, env, origin, now, tab) {
  if (!env.ADMIN_SESSIONS || !passwordConfigured(env)) return null;
  const id=sessionId(request);
  // Even with no cookie, check the schema before advertising session support.
  const row=await env.ADMIN_SESSIONS.prepare(
    "SELECT sub, origin, expires_at, persistent FROM g2b_admin_sessions WHERE token_hash = ? AND origin = ?"
  ).bind(id ? await sessionHash(id,env,tab) : "", origin).first();
  if (!id || !row || !Number.isSafeInteger(row.expires_at) ||
      row.expires_at <= now || !isAllowedAdmin(row.sub,env)) return null;
  return {sub:row.sub,expiresAt:row.expires_at,persistent:row.persistent===1};
}

async function revokeSession(request,env,origin,tab) {
  const id=sessionId(request);
  if (id) await env.ADMIN_SESSIONS.prepare(
    "DELETE FROM g2b_admin_sessions WHERE token_hash = ? AND origin = ?"
  ).bind(await sessionHash(id,env,tab),origin).run();
}

async function issueSession(request,env,origin,identity,remember,now,tab) {
  const seconds=remember ? REMEMBER_LIFETIME : SESSION_LIFETIME;
  if(!remember && !/^[a-f0-9-]{36}$/.test(tab||""))throw Error("tab_required");
  const raw=(remember?"1":"0")+hex(crypto.getRandomValues(new Uint8Array(32))).slice(1);
  const digest=await sessionHash(raw,env,tab);
  const previous=sessionId(request);
  const db=env.ADMIN_SESSIONS;
  const statements=[db.prepare("DELETE FROM g2b_admin_sessions WHERE expires_at <= ?").bind(now)];
  // Only one personal browser may retain access for this administrator.
  if(remember)statements.push(db.prepare(
    "DELETE FROM g2b_admin_sessions WHERE sub = ? AND persistent = 1"
  ).bind(identity.sub));
  if(previous)statements.push(db.prepare(
    "DELETE FROM g2b_admin_sessions WHERE token_hash = ? AND origin = ?"
  ).bind(await sessionHash(previous,env,tab),origin));
  statements.push(db.prepare(
    "INSERT INTO g2b_admin_sessions(token_hash,sub,origin,expires_at,persistent) VALUES(?,?,?,?,?)"
  ).bind(digest,identity.sub,origin,now+seconds,remember?1:0));
  await db.batch(statements);
  return {cookie:sessionCookie(raw,remember?seconds:null),expiresAt:now+seconds,persistent:remember};
}

export async function handleRequest(request, env, options = {}) {
  const path = new URL(request.url).pathname;
  if (path === "/setup" && request.method === "GET")
    return setupPage(env.GOOGLE_CLIENT_ID);
  if (path === "/health" && request.method === "GET")
    return toJson({ok: true, service: "google-admin-auth-poc", writes: env.ENABLE_WRITE_PROXY==="true", passwordRequired:true, passwordConfigured:passwordConfigured(env), sessionBinding: !!env.ADMIN_SESSIONS});
  const origin = allowedOrigin(request, env);
  if (!origin) return toJson({error: "origin_denied"}, 403);
  const headers = corsHeaders(origin);
  if (request.method === "OPTIONS")
    return new Response(null, {status: 204, headers});
  if (request.method !== "POST" || !["/v1/identity", "/v1/proxy", ...SESSION_PATHS].includes(path))
    return toJson({error: "not_found"}, 404, headers);
  if (!String(request.headers.get("Content-Type") || "").startsWith("application/json"))
    return toJson({error: "content_type"}, 415, headers);
  if (Number(request.headers.get("Content-Length") || "0") > 96000)
    return toJson({error: "request_too_large"}, 413, headers);
  let data;
  try {
    const body = await request.text();
    if (body.length > 96000) return toJson({error: "request_too_large"}, 413, headers);
    data = JSON.parse(body);
  } catch (_) { return toJson({error: "invalid_json"}, 400, headers); }
  if (!data || typeof data !== "object" || Array.isArray(data))
    return toJson({error: "invalid_json"}, 400, headers);
  const now = Math.floor((options.nowMs ?? Date.now())/1000);
  if (SESSION_PATHS.includes(path) && !env.ADMIN_SESSIONS)
    return toJson({error:"session_not_enabled"},404,headers);

  if(env.ADMIN_SESSIONS && SESSION_PATHS.includes(path)){
    try {await ensureTables(env.ADMIN_SESSIONS);}
    catch(_){return toJson({error:"session_unavailable"},503,headers);}
  }
  if (path === "/v1/session/status" || path === "/v1/session/logout") {
    try {
      if(path === "/v1/session/logout") {
        await revokeSession(request,env,origin,data.tab);
        return toJson({ok:true,sessionSupported:true,authorized:false},200,
          {...headers,"Set-Cookie":clearSessionCookie()});
      }
      if(!passwordConfigured(env))return toJson({error:"password_not_configured"},503,headers);
      const session=await findSession(request,env,origin,now,data.tab);
      if (!session) return toJson({ok:true,passwordRequired:true,sessionSupported:true,authorized:false},200,
        sessionId(request)?{...headers,"Set-Cookie":clearSessionCookie()}:headers);
      return toJson({ok:true,passwordRequired:true,sessionSupported:true,authorized:true,...session},200,headers);
    } catch (_) {
      return toJson({error:"session_unavailable"},503,headers);
    }
  }


  let identity;
  if (path === "/v1/proxy" && data.credential === undefined) {
    try { identity=await findSession(request,env,origin,now,data.tab); }
    catch (_) { return toJson({error:"session_unavailable"},503,headers); }
    if(!identity) return toJson({error:"session_expired"},401,headers);
  } else {
    try {
      identity = await verifyGoogleCredential(data.credential, env, options);
    } catch (error) {
      const unavailable = ["not_configured", "google_keys_unavailable"].includes(error.message);
      return toJson({error: unavailable ? "auth_unavailable" : "invalid_google_token"},
        unavailable ? 503 : 401, headers);
    }
  }
  const authorized = isAllowedAdmin(identity.sub, env);
  if (path === "/v1/identity")
    return toJson({ok: true, authorized:false, approved:authorized, email: identity.email, sub: identity.sub, expiresAt: identity.expiresAt}, 200, headers);
  if (path === "/v1/session/login") {
    try {
      if (!authorized) {
        await revokeSession(request,env,origin,data.tab);
        return toJson({ok:true,sessionSupported:true,authorized:false,expiresAt:identity.expiresAt},200,
          {...headers,"Set-Cookie":clearSessionCookie()});
      }
      // A long-lived session must be issued from a recently signed Google credential.
      if (now-identity.issuedAt > 600)
        return toJson({error:"fresh_google_signin_required"},401,headers);
      const error=await verifyPassword(env,identity.sub,data.password,now);
      if(error)return toJson({error},error==="password_limited"?429:error==="password_not_configured"?503:401,headers);
      const session=await issueSession(request,env,origin,identity,data.remember===true,now,data.tab);
      return toJson({ok:true,sessionSupported:true,authorized:true,sub:identity.sub,
        expiresAt:session.expiresAt,persistent:session.persistent},200,
        {...headers,"Set-Cookie":session.cookie});
    } catch (_) {
      return toJson({error:"session_unavailable"},503,headers);
    }
  }
  if (!authorized) return toJson({error: "not_admin"}, 403, headers);
  if(data.credential!==undefined)return toJson({error:"session_required"},401,headers);
  try {
    const result = await proxyToAppsScript(env, origin, data.route, data.operation,
      options.fetchUpstream || fetch);
    return toJson(result.body, result.status, headers);
  } catch (_) {
    return toJson({error: "upstream_error"}, 502, headers);
  }
}

export default {
  fetch(request, env) { return handleRequest(request, env); }
};

export function clearKeyCacheForTests() { publicKeys = null; keysExpireAt = 0; lastKidMissRefreshAt = 0; importedSigningKeys.clear(); }
