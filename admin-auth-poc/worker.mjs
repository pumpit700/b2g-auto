// Zero-billing administrator identity proof of concept. NOT connected to live Apps Script.
// Worker Free only; if the free tier is exhausted Cloudflare rejects new requests.
// No Google token, email, or private key is written to GitHub or persistent storage.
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
  return !!actual && list.includes(actual) ? actual : "";
}

function corsHeaders(origin) {
  return origin ? {
    "Access-Control-Allow-Origin": origin,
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
  return {sub: claims.sub, email: typeof claims.email === "string" ? claims.email : "", expiresAt: claims.exp};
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
  // GAS currently pins its origin to the legacy GitHub Pages origin. The Google
  // authenticator validates the browser origin separately; never use the client
  // supplied origin for signing the Apps Script contract.
  const serverOrigin = String(env.GAS_EXPECTED_ORIGIN || "");
  if (serverOrigin !== "https://pumpit700.github.io")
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

export async function handleRequest(request, env, options = {}) {
  const path = new URL(request.url).pathname;
  if (path === "/health" && request.method === "GET")
    return toJson({ok: true, service: "google-admin-auth-poc", writes: env.ENABLE_WRITE_PROXY==="true"});
  const origin = allowedOrigin(request, env);
  if (!origin) return toJson({error: "origin_denied"}, 403);
  const headers = corsHeaders(origin);
  if (request.method === "OPTIONS")
    return new Response(null, {status: 204, headers});
  if (request.method !== "POST" || !["/v1/identity", "/v1/proxy"].includes(path))
    return toJson({error: "not_found"}, 404, headers);
  if (!String(request.headers.get("Content-Type") || "").startsWith("application/json"))
    return toJson({error: "content_type"}, 415, headers);
  if (Number(request.headers.get("Content-Length") || "0") > 20000)
    return toJson({error: "request_too_large"}, 413, headers);
  let data;
  try {
    const body = await request.text();
    if (body.length > 20000) return toJson({error: "request_too_large"}, 413, headers);
    data = JSON.parse(body);
  } catch (_) { return toJson({error: "invalid_json"}, 400, headers); }
  if (!data || typeof data !== "object" || Array.isArray(data))
    return toJson({error: "invalid_json"}, 400, headers);
  let identity;
  try {
    identity = await verifyGoogleCredential(data.credential, env, options);
  } catch (error) {
    const unavailable = ["not_configured", "google_keys_unavailable"].includes(error.message);
    return toJson({error: unavailable ? "auth_unavailable" : "invalid_google_token"},
      unavailable ? 503 : 401, headers);
  }
  const authorized = isAllowedAdmin(identity.sub, env);
  if (path === "/v1/identity")
    return toJson({ok: true, authorized, email: identity.email, sub: identity.sub, expiresAt: identity.expiresAt}, 200, headers);
  if (!authorized) return toJson({error: "not_admin"}, 403, headers);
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
