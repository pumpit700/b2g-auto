// Only the optional, non-exportable personal device key survives page closure.
export function createAdminAuthClient({workerUrl,fetchImpl=fetch,now=()=>Date.now(),onChange=()=>{}}) {
  if(typeof workerUrl!=="string"||!/^https:\/\/[a-zA-Z0-9.-]+(?:\/)?$/.test(workerUrl))
    throw Error("Valid HTTPS Worker URL required");
  const root=workerUrl.replace(/\/$/,"");
  const idleMs=2*3600000;
  let token="",session="",phase="signed_out",expiresAt=0,deadline=0,generation=0;
  let controller=null,trusted=false,lastActivity=0;
  const base64=buf=>btoa(String.fromCharCode(...new Uint8Array(buf)));
  async function deviceStore(action,value){
    if(typeof indexedDB==="undefined")return;
    return new Promise((resolve,reject)=>{
      const open=indexedDB.open("bidradar-personal-v1",1);
      open.onupgradeneeded=()=>open.result.createObjectStore("keys");
      open.onerror=open.onblocked=()=>reject(Error("device_storage"));
      open.onsuccess=()=>{
        const db=open.result;
        const tx=db.transaction("keys",action==="get"?"readonly":"readwrite");
        const store=tx.objectStore("keys");
        tx.onabort=()=>reject(Error("device_storage"));
        const req=action==="put"?store.put(value,root):store[action](root);
        tx.oncomplete=()=>resolve(req.result);
        db.close();
      };
    });
  }
  function current(){
    const expired=!!deadline&&(now()>=deadline||now()>=expiresAt*1000);
    return {phase:expired?"expired":phase,authorized:!!session&&!expired,
      expiresAt,deadline,trusted,email:"",sub:""};
  }
  function notify(){onChange(current());}
  function forget(next){
    generation++;controller?.abort();controller=null;
    token=session="";trusted=false;deadline=expiresAt=0;phase=next;notify();
  }
  async function request(path,body,signal){
    const response=await fetchImpl(root+path,{
      method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body),
      credentials:"omit",cache:"no-store",referrerPolicy:"no-referrer",redirect:"error",
      keepalive:path==="/v1/logout",signal
    });
    let payload;
    try{payload=await response.json();}catch{throw Error("server_invalid_reply");}
    if(!response.ok)throw Error(payload?.error||"request_failed");
    return payload;
  }
  async function logout(next="signed_out",removeDevice=false){
    const body=session?{session,forget:removeDevice}:null;
    forget(next);
    const id=generation;
    try{
      await Promise.all([
        body&&request("/v1/logout",body).then(r=>{if(!r?.ok)throw Error("logout_failed");}),
        removeDevice&&deviceStore("delete")
      ]);
    }catch(e){
      if(id===generation&&e.message!=="session_expired")forget("logout_failed");
      return false;
    }
    return true;
  }
  async function complete(result,id,key){
    if(result?.ok!==true||typeof result.session!=="string"||result.session.length!==72||
        !Number.isSafeInteger(result.expiresAt)||result.expiresAt*1000<=now())
      throw Error("server_invalid_reply");
    if(id!==generation||now()>=deadline){
      await request("/v1/logout",{session:result.session,forget:!!key}).catch(()=>{});
      return current();
    }
    if(key && result.device){
      try{await deviceStore("put",{id:result.device,key,until:result.trustUntil});}
      catch{result.device=null;}
    }
    if(id!==generation){
      await request("/v1/logout",{session:result.session,forget:!!key}).catch(()=>{});
      return current();
    }
    trusted=!!result.device;token="";session=result.session;expiresAt=result.expiresAt;
    phase="administrator";lastActivity=now();deadline=lastActivity+idleMs;
    notify();return current();
  }
  async function authenticate(credential){
    if(session)throw Error("already_authenticated");
    forget("checking");
    const id=generation;
    if(typeof credential!=="string"||credential.length<100||credential.length>8192){
      forget("failed");throw Error("invalid_google_token");
    }
    controller=new AbortController();
    try{
      const saved=await deviceStore("get").catch(()=>null);
      if(id!==generation)return current();
      const device=saved?.until>now()?saved.id:undefined;
      const verified=await request("/v1/identity",{credential,device},controller.signal);
      if(generation!==id)return current();
      if(verified?.ok!==true||!Number.isSafeInteger(verified.expiresAt)||
          verified.expiresAt*1000<=now()||verified.authorized!==false)
        throw Error("server_invalid_reply");
      if(verified.mfaRequired===true){
        token=credential;expiresAt=verified.expiresAt;deadline=now()+180000;
        if(device&&verified.challenge){
          try{
            const proof=base64(await crypto.subtle.sign({name:"ECDSA",hash:"SHA-256"},
              saved.key,new TextEncoder().encode(verified.challenge)));
            if(id!==generation)return current();
            const result=await request("/v1/verify",{credential,device,proof},controller.signal);
            return await complete(result,id);
          }catch(e){if(id!==generation)return current();}
        }
        phase="mfa_required";
      }else phase="read_only";
      controller=null;notify();return current();
    }catch(e){
      if(generation===id)forget("failed");
      throw e;
    }finally{if(generation===id)controller=null;}
  }
  async function verify(code,remember=false){
    if(current().phase!=="mfa_required"||controller)throw Error("google_required");
    if(typeof code!=="string"||!/^\d{6}$/.test(code))throw Error("invalid_code");
    const id=generation,credential=token;
    controller=new AbortController();
    try{
      let pair,publicKey;
      if(remember===true&&typeof indexedDB!=="undefined"){
        pair=await crypto.subtle.generateKey({name:"ECDSA",namedCurve:"P-256"},false,["sign","verify"]);
        publicKey=base64(await crypto.subtle.exportKey("raw",pair.publicKey));
      }
      if(id!==generation)return current();
      const result=await request("/v1/verify",{credential,code,publicKey},controller.signal);
      return await complete(result,id,pair?.privateKey);
    }catch(e){
      if(id===generation&&e.message!=="invalid_code")forget(e.message==="too_many_attempts"?"locked":"failed");
      throw e;
    }finally{if(id===generation)controller=null;}
  }
  const supportedRoutes=["stars","webNotes","g2bRefresh","quoteLink","keywords"];
  async function authorizedRequest(path,body,signal){
    if(!current().authorized)throw Error("administrator_required");
    const id=generation,started=now();
    let payload;
    try{
      payload=await request(path,{session,...body},signal);
    }catch(e){
      if(id===generation&&["session_expired","session_required","not_admin","invalid_google_token","mfa_unavailable"].includes(e.message))
        forget("expired");
      throw e;
    }
    if(id!==generation||!current().authorized)throw Error("administrator_signed_out");
    if(!payload||typeof payload!=="object"||Array.isArray(payload))throw Error("server_invalid_reply");
    lastActivity=Math.max(lastActivity,started);deadline=lastActivity+idleMs;
    return payload;
  }
  async function activity(){
    if(current().authorized&&now()-lastActivity>=60000){
      lastActivity=now();
      await authorizedRequest("/v1/activity",{});
    }
  }
  async function postRaw(route,operation,{signal}={}){
    if(!supportedRoutes.includes(route)||!operation||typeof operation!=="object"||Array.isArray(operation))
      throw Error("unsupported_admin_operation");
    return authorizedRequest("/v1/proxy",{route,operation},signal);
  }
  async function post(route,operation){
    const payload=await postRaw(route,operation);
    if(payload.error!==undefined||payload.ok===false)
      throw Error("server_rejected:" + String(payload.error ?? "unknown"));
    return payload;
  }
  return Object.freeze({snapshot:current,authenticate,verify,activity,post,postRaw,logout,
    signedIn:()=>current().authorized,getWorkerUrl:()=>root});
}
