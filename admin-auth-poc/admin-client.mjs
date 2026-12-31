// Google credential stays in memory. Optional remembered sessions use only
// a revocable, opaque HttpOnly cookie issued by the Worker (no JS token storage).
export function createAdminAuthClient({workerUrl, fetchImpl=fetch, now=()=>Date.now(), onChange=()=>{}, enableSessions=false, sessionUrl=""}) {
  if(typeof workerUrl!=="string"||!/^https:\/\/[a-zA-Z0-9.-]+(?:\/)?$/.test(workerUrl))
    throw Error("Valid HTTPS Worker URL required");
  const root=workerUrl.replace(/\/$/,"");
  if(sessionUrl && !/^https:\/\/[a-zA-Z0-9.-]+\/api\/admin$/.test(sessionUrl))
    throw Error("Valid HTTPS session endpoint required");
  // The tab binding is retained across refresh; authorization still requires the
  // HttpOnly cookie and live server verification. No token or admin flag is saved.
  const tab=enableSessions?(()=>{const key="g2b-admin-tab-binding-v1";const fresh=crypto.randomUUID();try{const store=globalThis.sessionStorage;const saved=store?.getItem(key);if(/^[a-f0-9-]{36}$/.test(saved||""))return saved;store?.setItem(key,fresh);}catch(_){}return fresh;})():undefined;
  const sessionRoot=sessionUrl||root;
  let token="", state={phase:"signed_out",authorized:false,email:"",sub:"",expiresAt:0},generation=0;
  let controller=null, sessionSupported=false, sessionMode=false, persistent=false, warning="";
  let logoutPending=null,restorePending=null;
  const current=()=>{
    const active=state.authorized && state.expiresAt*1000>now()+30000;
    return {...state,phase:state.phase==='administrator'&&!active?'expired':state.phase,authorized:active,
      sessionSupported,sessionMode:sessionMode&&active,persistent:persistent&&active,warning};
  };
  function notify(){onChange(current());}
  function forget(phase="signed_out"){
    generation++;
    if(controller){controller.abort();controller=null;}
    token="";sessionMode=false;persistent=false;warning="";
    state={phase,authorized:false,email:"",sub:"",expiresAt:0};notify();
  }
  async function request(path,body,signal,cookie=false) {
    const response=await fetchImpl((cookie?sessionRoot:root)+path,{
      method:"POST",
      headers:{"Content-Type":"application/json"},
      body:JSON.stringify(cookie?{...body,tab}:body),
      credentials:cookie?"include":"omit",
      cache:"no-store",
      referrerPolicy:"no-referrer",
      redirect:"error",
      signal
    });
    let payload={};
    try{payload=await response.json();}catch(_){throw Error("server_invalid_reply");}
    if(!response.ok)throw Error(payload?.error||"request_failed");
    return payload;
  }
  function accept(verified,credential="",cookie=false,notice=""){
    if(!verified?.ok||typeof verified.expiresAt!=="number"||verified.expiresAt*1000<=now()||
       typeof verified.authorized!=="boolean")throw Error("server_invalid_reply");
    token=verified.authorized&&!cookie?credential:"";
    sessionMode=cookie&&verified.authorized;persistent=sessionMode&&verified.persistent===true;
    warning=notice;
    state={phase:verified.authorized?"administrator":"read_only",authorized:verified.authorized===true,
      email:typeof verified.email==="string"?verified.email:"",sub:typeof verified.sub==="string"?verified.sub:"",expiresAt:verified.expiresAt};
    controller=null;notify();return current();
  }
  function restore(){
    if(restorePending)return restorePending;
    if(!enableSessions||state.phase==="checking"||(current().authorized&&!sessionMode))return Promise.resolve(current());
    if(logoutPending)return logoutPending.then(current, current);
    const active=current().authorized&&sessionMode;
    // A focus recheck must not momentarily drop existing authorization or
    // invalidate an unrelated pending write. The server still checks every write.
    if(!active)forget("checking");
    const id=generation,pending=new AbortController();
    if(!active)controller=pending;
    const timeout=setTimeout(()=>pending.abort(),8000);
    const job=(async()=>{
      try{
        const reply=await request("/v1/session/status",{},pending.signal,true);
        if(generation!==id)return current();
        if(!reply?.ok||reply.passwordRequired!==true||reply.sessionSupported!==true||typeof reply.authorized!=="boolean")
          throw Error("session_not_enabled");
        sessionSupported=true;
        if(!reply.authorized){forget();return current();}
        if(typeof reply.sub!=="string"||!reply.sub)throw Error("server_invalid_reply");
        if(active&&reply.sub!==state.sub){forget("failed");return current();}
        return accept(reply,"",true);
      }catch(_){
        if(generation===id&&!active){sessionSupported=false;forget("unavailable");}
        return current();
      }finally{clearTimeout(timeout);}
    })();
    restorePending=job;
    job.finally(()=>{if(restorePending===job)restorePending=null;});
    return job;
  }
  async function authenticate(credential,{remember=false,password}={}){
    if(logoutPending)await logoutPending.catch(()=>{});
    forget("checking");
    const id=++generation;
    if(typeof credential!=="string"||credential.length<100||credential.length>8192){
      forget("failed");
      throw Error("invalid_google_token");
    }
    const pending=new AbortController();
    controller=pending;
    try{
      if(enableSessions&&!sessionSupported)throw Error("session_unavailable");
      if(enableSessions){
        const issued=await request("/v1/session/login",{credential,remember:remember===true,password},pending.signal,true);
        if(generation!==id)return current();
        if(!issued?.ok||issued.sessionSupported!==true||typeof issued.authorized!=="boolean")
          throw Error("server_invalid_reply");
        if(!issued.authorized)return accept(issued);
        // Verify the browser really accepted the HttpOnly cookie before claiming persistence.
        const confirmed=await request("/v1/session/status",{},pending.signal,true);
        if(generation!==id)return current();
        if(!confirmed?.ok||confirmed.sessionSupported!==true||typeof confirmed.authorized!=="boolean")
          throw Error("server_invalid_reply");
        if(confirmed.authorized){
          if(!issued.sub||confirmed.sub!==issued.sub)throw Error("session_identity_mismatch");
          return accept(confirmed,"",true);
        }
        throw Error("session_cookie_unavailable");
      }
      const verified=await request("/v1/identity",{credential},pending.signal);
      if(generation!==id)return current();
      return accept(verified,credential);
    }catch(e){
      if(generation===id)forget("failed");
      throw e;
    }
  }
  const supportedRoutes=["stars","webNotes","g2bRefresh","quoteLink","keywords"];
  async function postRaw(route,operation,{signal}={}){
    const snapshot=current();
    if(!snapshot.authorized||(!token&&!sessionMode))throw Error("administrator_required");
    if(!supportedRoutes.includes(route)||!operation||typeof operation!=="object"||Array.isArray(operation))
      throw Error("unsupported_admin_operation");
    const session=generation, cookie=sessionMode;
    const body=cookie?{route,operation}:{credential:token,route,operation};
    let payload;
    try{payload=await request("/v1/proxy",body,signal,cookie);}
    catch(e){
      if(session===generation&&cookie&&["session_expired","not_admin"].includes(e?.message))forget("expired");
      throw e;
    }
    if(session!==generation||!current().authorized)throw Error("administrator_signed_out");
    if(!payload||typeof payload!=="object"||Array.isArray(payload))
      throw Error("server_invalid_reply");
    return payload;
  }
  async function post(route,operation){
    const payload=await postRaw(route,operation);
    if(payload.error!==undefined||payload.ok===false)
      throw Error("server_rejected:" + String(payload.error ?? "unknown"));
    return payload;
  }
  function logout({force=false}={}){
    const revoke=enableSessions&&(force||sessionSupported||sessionMode);
    forget();
    if(logoutPending)return logoutPending;
    if(!revoke)return Promise.resolve(true);
    const abort=new AbortController(),timeout=setTimeout(()=>abort.abort(),8000);
    const job=request("/v1/session/logout",{},abort.signal,true).then(reply=>{
      if(!reply?.ok||reply.sessionSupported!==true||reply.authorized!==false)throw Error("logout_not_confirmed");
      return true;
    }).finally(()=>{clearTimeout(timeout);if(logoutPending===job)logoutPending=null;});
    logoutPending=job;
    return job;
  }
  return Object.freeze({
    snapshot:current,
    authenticate,
    restore,
    post,
    postRaw,
    logout,
    clearLocal:()=>forget(),
    signedIn:()=>current().authorized,
    getWorkerUrl:()=>root
  });
}
