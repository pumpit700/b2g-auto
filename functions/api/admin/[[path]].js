// The public Pages site proxies only approved administrator session endpoints.
// No credentials, database keys or Google tokens are stored here.
const WORKER="https://g2b-admin-auth-poc.pumpit700.workers.dev";
const SITES=new Set(["https://bidradar365.pages.dev","https://bidradar.pages.dev"]);
const PREFIX="/api/admin";
const PATHS=new Set(["/v1/session/status","/v1/session/login","/v1/session/logout","/v1/proxy"]);
const NAME="__Host-g2b_session";
const outputHeaders=()=>new Headers({
  "Content-Type":"application/json; charset=utf-8",
  "Cache-Control":"no-store",
  "X-Content-Type-Options":"nosniff",
  "Referrer-Policy":"no-referrer"
});
function error(reason,status){
  return new Response(JSON.stringify({error:reason}),{status,headers:outputHeaders()});
}
export async function onRequest({request}) {
  const url=new URL(request.url);
  const path=url.pathname.slice(PREFIX.length);
  const SITE=url.origin;
  if(!SITES.has(SITE)||request.headers.get("Origin")!==SITE)return error("origin_denied",403);
  if(request.method!=="POST"||!PATHS.has(path))return error("not_found",404);
  if(!String(request.headers.get("Content-Type")||"").startsWith("application/json"))return error("content_type",415);
  if(Number(request.headers.get("Content-Length")||"0")>96000)return error("request_too_large",413);
  const body=await request.text();
  if(body.length>96000)return error("request_too_large",413);
  const headers=new Headers({"Content-Type":"application/json","Origin":SITE});
  const matches=String(request.headers.get("Cookie")||"").split(";").map(x=>x.trim()).filter(x=>x.startsWith(NAME+"="));
  if(matches.length===1&&/^__Host-g2b_session=[a-f0-9]{64}$/.test(matches[0]))headers.set("Cookie",matches[0]);
  try {
    const upstream=await fetch(WORKER+path,{method:"POST",headers,body,redirect:"error"});
    const out=outputHeaders();
    const cookie=upstream.headers.get("Set-Cookie")||"";
    // Reissue the Worker's opaque cookie as a first-party, host-only cookie.
    // Only the precise expected cookie attributes are accepted.
    const m=cookie.match(/^__Host-g2b_session=([a-f0-9]{64}|); Path=\/; Secure; HttpOnly; SameSite=None; Partitioned(?:; Max-Age=(0|1209600))?$/);
    if(m)out.set("Set-Cookie",NAME+"="+m[1]+"; Path=/; Secure; HttpOnly; SameSite=Strict"+(m[2]===undefined?"":"; Max-Age="+m[2]));
    return new Response(upstream.body,{status:upstream.status,headers:out});
  } catch (_) {
    return error("session_unavailable",503);
  }
}
