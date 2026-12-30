// Reusable browser-side adapter for Google Identity Services -> Worker auth.
// Does not write to localStorage, IndexedDB, sessionStorage or Cookies.
// Server MUST still verify the Google token and authorized account on every write.
export function createAdminAuthClient({workerUrl, fetchImpl=fetch, now=()=>Date.now(), onChange=()=>{}}) {
  if(typeof workerUrl!=="string"||!/^https:\/\/[a-zA-Z0-9.-]+(?:\/)?$/.test(workerUrl))
    throw Error("Valid HTTPS Worker URL required");
  const root=workerUrl.replace(/\/$/,"");
  let token="", state={phase:"signed_out",authorized:false,email:"",sub:"",expiresAt:0},generation=0;
  let controller=null;
  const current=()=>{const active=state.authorized && state.expiresAt*1000>now()+30000;return {...state,phase:state.phase==='administrator'&&!active?'expired':state.phase,authorized:active};};
  function notify(){onChange(current());}
  function forget(phase="signed_out"){
    generation++;
    if(controller){controller.abort();controller=null;}
    token="";state={phase,authorized:false,email:"",sub:"",expiresAt:0};notify();
  }
  async function request(path,body,signal) {
    const response=await fetchImpl(root+path,{
      method:"POST",
      headers:{"Content-Type":"application/json"},
      body:JSON.stringify(body),
      credentials:"omit",
      cache:"no-store",
      referrerPolicy:"no-referrer",
      redirect:"follow",
      signal
    });
    let payload={};
    try{payload=await response.json();}catch(_){throw Error("server_invalid_reply");}
    if(!response.ok)throw Error(payload?.error||"request_failed");
    return payload;
  }
  async function authenticate(credential){
    forget("checking");
    const id=++generation;
    if(typeof credential!=="string"||credential.length<100||credential.length>8192){
      forget("failed");
      throw Error("invalid_google_token");
    }
    const pending=new AbortController();
    controller=pending;
    try{
      const verified=await request("/v1/identity",{credential},pending.signal);
      if(generation!==id)return current();
      if(!verified?.ok||typeof verified.expiresAt!=="number"||verified.expiresAt*1000<=now())
        throw Error("server_invalid_reply");
      token=credential;
      state={phase:verified.authorized?"administrator":"read_only",authorized:verified.authorized===true,
        email:typeof verified.email==="string"?verified.email:"",sub:typeof verified.sub==="string"?verified.sub:"",expiresAt:verified.expiresAt};
      controller=null;notify();
      return current();
    }catch(e){
      if(generation===id)forget("failed");
      throw e;
    }
  }
  const supportedRoutes=["stars","webNotes","g2bRefresh","quoteLink","keywords"];
  async function postRaw(route,operation,{signal}={}){
    const snapshot=current();
    if(!snapshot.authorized||!token)throw Error("administrator_required");
    if(!supportedRoutes.includes(route)||!operation||typeof operation!=="object"||Array.isArray(operation))
      throw Error("unsupported_admin_operation");
    const session=generation;
    const copied=token; // Only in-memory, only during this call.
    const payload=await request("/v1/proxy",{credential:copied,route,operation},signal);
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
  return Object.freeze({
    snapshot:current,
    authenticate,
    post,
    postRaw,
    logout:()=>forget(),
    signedIn:()=>current().authorized,
    getWorkerUrl:()=>root
  });
}
