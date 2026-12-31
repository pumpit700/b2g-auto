// Isolated Google-admin dashboard adapter, only injected when review config is explicitly enabled.
;(function bootGoogleAdminDashboard(config){
  'use strict';
  if(!config||typeof config.clientId!=='string'||typeof config.workerUrl!=='string')return;
  if(!config.clientId.endsWith('.apps.googleusercontent.com')||!/^https:\/\/[a-zA-Z0-9.-]+\.workers\.dev$/.test(config.workerUrl))return;
  if(typeof createAdminAuthClient!=='function'||window.g2bGoogleAdmin?.enabled)return;
  const role=document.getElementById('starRole');
  if(!role)return;
  const box=document.createElement('div');box.id='g2bGoogleAdminBox';box.className='g2b-google-auth-box';
  const note=document.createElement('div');note.id='g2bGoogleLoginStatus';note.setAttribute('role','status');note.setAttribute('aria-live','polite');
  const logout=document.createElement('button');logout.id='g2bGoogleLogout';logout.type='button';logout.className='copy-btn';logout.textContent='로그아웃';logout.hidden=true;
  const mobileLogin=document.createElement('button');mobileLogin.id='g2bMobileLogin';mobileLogin.className='g2b-google-mobile-login';mobileLogin.type='button';mobileLogin.textContent='로그인';mobileLogin.hidden=true;
  const checking=document.createElement('span');checking.id='g2bAdminChecking';checking.setAttribute('aria-hidden','true');
  box.append(note,checking,mobileLogin,logout);
  const header=document.querySelector?.('header[data-google-admin-header]')||document.querySelector?.('header.home-header');
  if(header){header.setAttribute('data-google-admin-header','');header.append(box);}
  else role.after(box);
  const css=document.createElement('style');css.id='g2bGoogleAdminStyles';css.textContent=`
/* One plain sign-in/sign-out action on every header, no Google icon or identity chip. */
.g2b-google-auth-box{display:flex;align-items:center;justify-content:flex-end;gap:0;flex:0 0 auto;max-width:100%;min-width:0;white-space:nowrap}
.g2b-google-auth-box [hidden]{display:none!important}
#g2bAdminChecking{display:block;flex:none;width:76px;height:34px;box-sizing:border-box}
#g2bAdminChecking[data-unavailable="true"]{cursor:pointer}
.g2b-google-auth-box [role=status]{position:absolute!important;width:1px!important;height:1px!important;max-width:1px!important;padding:0!important;border:0!important;overflow:hidden!important;clip-path:inset(50%);white-space:nowrap!important}
header[data-google-admin-header] :is(#g2bMobileLogin,#g2bGoogleLogout){display:flex;align-items:center;justify-content:center;flex:none;box-sizing:border-box;height:34px;min-height:34px;width:76px;min-width:76px;padding:0 10px;border:1px solid #cbd4e1;background:var(--card);border-radius:6px;color:var(--text);font:inherit;font-size:12px;font-weight:700;line-height:1;white-space:nowrap;cursor:pointer}
header[data-google-admin-header] :is(#g2bMobileLogin,#g2bGoogleLogout)[hidden]{display:none!important}
header[data-google-admin-header] :is(#g2bMobileLogin,#g2bGoogleLogout):hover{background:var(--row-hover)}
header[data-google-admin-header] :is(#g2bMobileLogin,#g2bGoogleLogout):focus-visible{outline:2px solid var(--primary);outline-offset:2px}
header[data-google-admin-header] #g2bMobileLogin:disabled{cursor:wait;opacity:.65}
#mobileGoogleLoginDialog #g2bPasswordForm:not([hidden]){display:grid;gap:10px;margin-bottom:14px;font-size:14px}
#g2bPasswordForm input,#g2bPasswordForm button{height:42px;border:1px solid var(--border);border-radius:8px;font:inherit}
#g2bPasswordForm input{min-width:0;padding:0 12px;font-size:16px}
#g2bPasswordForm button{background:var(--primary);color:white;cursor:pointer}
#mobileGoogleLoginDialog [hidden]{display:none!important}
#mobileGoogleLoginDialog h3{margin-bottom:18px}
#mobileGoogleLoginDialog #mobileGoogleLoginMessage:empty{display:none}
#mobileGoogleLoginDialog #mobileGoogleOfficialButton{margin:0 0 16px}
#mobileGoogleRememberRow{display:flex;align-items:center;gap:7px;margin:8px 0 14px;color:var(--text-sub);font-size:13px;line-height:1.4;cursor:pointer}
#mobileGoogleRememberRow[hidden]{display:none!important}
#mobileGoogleRemember{width:16px;height:16px;accent-color:var(--primary)}
`;
  document.head.append(css);
  let timer=null,authBusy=false,gisReady=false;
  let passwordForm,passwordField,pendingGoogle="";
  let loginDialog=null,dialogGoogle=null,dialogStatus=null,rememberBox=null,rememberRow=null,dialogRendered=false,dialogLoadFailed=false;
  if(header&&document.body?.append){
    loginDialog=document.createElement('dialog');loginDialog.id='mobileGoogleLoginDialog';
    loginDialog.setAttribute('aria-labelledby','mobileGoogleLoginTitle');
    loginDialog.innerHTML='<h3 id="mobileGoogleLoginTitle">관리자 로그인</h3><div id="mobileGoogleOfficialButton"></div><label id="mobileGoogleRememberRow" hidden><input type="checkbox" id="mobileGoogleRemember"> 개인 기기에서 14일간 로그인 유지</label><form id="g2bPasswordForm" hidden><label for="g2bPassword">관리자 전용 비밀번호</label><input id="g2bPassword" type="password" autocomplete="off" required><button type="submit">확인</button></form><p id="mobileGoogleLoginMessage" role="status" aria-live="polite"></p><button type="button" class="mobile-google-close">닫기</button>';
    document.body.append(loginDialog);
    dialogGoogle=loginDialog.querySelector('#mobileGoogleOfficialButton');
    passwordForm=loginDialog.querySelector('#g2bPasswordForm');
    passwordField=loginDialog.querySelector('#g2bPassword');
    passwordForm.addEventListener('submit',e=>{
      e.preventDefault();
      if(pendingGoogle&&!authBusy){
        const password=passwordField.value;
        passwordField.value="";
        authenticate(pendingGoogle,password);
      }
    });
    loginDialog.addEventListener('close',resetPassword);
    dialogStatus=loginDialog.querySelector('#mobileGoogleLoginMessage');
    rememberBox=loginDialog.querySelector('#mobileGoogleRemember');
    rememberRow=loginDialog.querySelector('#mobileGoogleRememberRow');
    loginDialog.querySelector('.mobile-google-close').addEventListener('click',()=>loginDialog.close());
    mobileLogin.addEventListener('click',()=>{
      if(!loginDialog.open){if(rememberBox)rememberBox.checked=false;loginDialog.showModal();}
      dialogStatus.textContent=dialogLoadFailed?'Google 로그인 연결에 실패했습니다. 페이지를 다시 열어 주세요.':gisReady?'':'Google 로그인 연결 중…';
      renderDialogGoogle();
    });
  }
  function renderDialogGoogle(){
    if(!loginDialog?.open||!dialogGoogle||!gisReady||dialogRendered)return;
    // Google personalizes large buttons with the signed-in account on shared devices.
    google.accounts.id.renderButton(dialogGoogle,{type:'standard',text:'signin_with',logo_alignment:'left',width:Math.min(284,dialogGoogle.clientWidth||284),size:'medium',theme:'outline',shape:'rectangular',locale:'ko'});
    dialogRendered=true;
  }
  // Cloudflare Pages uses a first-party cookie endpoint; GitHub Pages can use CHIPS.
  const sessionUrl=['bidradar365.pages.dev','bidradar.pages.dev'].includes(window.location?.hostname)?
    window.location.origin+'/api/admin':'';
  let restoringAtBoot=true,retryRestoreTimer=null;
  const client=createAdminAuthClient({workerUrl:config.workerUrl,enableSessions:true,sessionUrl,onChange:()=>update()});
  const display=()=>client.snapshot();
  function update(){
    const state=display();
    box.setAttribute('data-phase',state.phase);
    if(rememberRow)rememberRow.hidden=!!pendingGoogle||state.sessionSupported!==true;
    const unresolved=restoringAtBoot||['checking','unavailable'].includes(state.phase);
    checking.hidden=!unresolved;
    logout.hidden=unresolved||(!state.authorized && state.phase!=='read_only');
    mobileLogin.hidden=unresolved||state.authorized||state.phase==='read_only';
    mobileLogin.disabled=unresolved;
    checking.setAttribute('title',state.phase==='unavailable'?'인증 서버 연결 확인 중':'관리자 인증 확인 중');
    note.textContent=state.authorized?'관리자 인증됨':
      state.phase==='read_only'?'승인되지 않은 Google 계정 · 일반 조회만 가능합니다.':
      (restoringAtBoot||state.phase==='checking')?'Google 로그인 확인 중…':
      state.phase==='unavailable'?'인증 서버 연결을 다시 확인하고 있습니다.':
      state.phase==='failed'?'로그인 확인 실패 · 다시 로그인해 주세요.':
      state.phase==='expired'?'로그인 시간이 만료되었습니다. 다시 로그인해 주세요.':
      'Google 계정으로 로그인하면 관리자 권한을 확인합니다.';
    note.title='';
    if(dialogStatus){
      dialogStatus.textContent=state.phase==='signed_out'?'':note.textContent;
      if(state.authorized&&loginDialog.open)loginDialog.close();
    }
    clearTimeout(timer);
    if(state.authorized&&state.expiresAt){
      timer=setTimeout(update,Math.min(60000,Math.max(1000,state.expiresAt*1000-Date.now()-31000)));
    }
    window.dispatchEvent(new CustomEvent('g2b-google-admin-updated',{detail:{authorized:state.authorized,phase:state.phase}}));
  }
  const adapter=Object.freeze({
    enabled:true,
    isAdmin:()=>client.signedIn(),
    snapshot:display,
    post:(route,operation)=>client.post(route,operation),
    postRaw:(route,operation)=>client.postRaw(route,operation),
    logout:()=>signOut()
  });
  window.g2bGoogleAdmin=adapter;
  const channel=window.BroadcastChannel?new window.BroadcastChannel('g2b-admin-logout'):null;
  // Only a non-secret pending-logout flag is stored. Never save credentials.
  const pendingKey='g2b-admin-server-logout-pending';
  const pendingLogout=()=>{try{return window.localStorage?.getItem(pendingKey)==='1';}catch(_){return false;}};
  function setPending(value){try{if(value)window.localStorage?.setItem(pendingKey,'1');else window.localStorage?.removeItem(pendingKey);}catch(_){}}
  function clearUI(){
    if(loginDialog?.open)loginDialog.close();
    if(rememberBox)rememberBox.checked=false;
    window.google?.accounts?.id?.disableAutoSelect?.();
  }
  async function signOut(){
    const revoke=display().sessionSupported===true||pendingLogout();
    if(revoke)setPending(true);
    const result=client.logout({force:revoke});
    clearUI();
    channel?.postMessage('logout');
    try{await result;if(revoke)setPending(false);}
    catch(_){window.alert?.('관리자 화면은 종료했지만 서버 로그아웃을 확인하지 못했습니다. 공용 PC에서는 사이트 데이터도 삭제해 주세요.');}
  }
  function receiveLogout(){client.clearLocal?.();clearUI();}
  if(channel)channel.onmessage=e=>{if(e.data==='logout')receiveLogout();};
  window.addEventListener('storage',e=>{if(e.key===pendingKey&&e.newValue==='1')receiveLogout();});
  logout.addEventListener('click',()=>signOut());
  async function restoreSession(){
    clearTimeout(retryRestoreTimer);
    try{
      if(pendingLogout()){
        await client.logout({force:true});setPending(false);
      }
      await client.restore?.();
    }catch(_){
      retryRestoreTimer=setTimeout(restoreSession,3000);
      return;
    }finally{
      restoringAtBoot=pendingLogout();
      update();
    }
    if(display().phase==='unavailable')retryRestoreTimer=setTimeout(restoreSession,3000);
  }
  // Closing a page is not an explicit logout. Reload always revalidates with the Worker.
  window.addEventListener('pagehide',()=>{resetPassword();client.clearLocal?.();});
  window.addEventListener('pageshow',e=>{if(e.persisted)restoreSession();});
  function resetPassword(){
    pendingGoogle="";
    if(passwordField)passwordField.value="";
    if(passwordForm)passwordForm.hidden=true;
    if(dialogGoogle)dialogGoogle.hidden=false;
    if(rememberRow)rememberRow.hidden=!display().sessionSupported;
  }
  async function authenticate(credential,password){
    if(authBusy)return;
    authBusy=true;
    try{
      const remember=rememberBox?.checked===true;
      const result=await client.authenticate(credential,{remember,password});
      if(result?.sessionMode)setPending(false);

    }catch(err){
      if(loginDialog?.open&&['password_required','invalid_password'].includes(err?.message)){
        pendingGoogle=credential;
        passwordForm.hidden=false;
        dialogGoogle.hidden=rememberRow.hidden=true;
        passwordField.value="";
        passwordField.focus();
        dialogStatus.textContent=err.message==='invalid_password'?'비밀번호가 맞지 않습니다.':'';
      }else{
        resetPassword();
        note.textContent=err?.message==='password_limited'?'5분 뒤 다시 시도해 주세요.':
          err?.message==='session_unavailable'?'인증 서버를 확인할 수 없습니다. 새로고침 후 다시 시도해 주세요.':
          err?.message==='session_cookie_unavailable'?'로그인하려면 쿠키를 허용해 주세요.':'Google 인증을 다시 진행해 주세요.';
        if(dialogStatus)dialogStatus.textContent=note.textContent;
      }
    }finally{authBusy=false;}
  }
  function startGIS(){
    if(window.google?.accounts?.id){
      google.accounts.id.initialize({
        client_id:config.clientId,
        callback:response=>authenticate(response.credential),
        auto_select:false,
        ux_mode:'popup'
      });
      gisReady=true;
      if(dialogStatus&&loginDialog.open)dialogStatus.textContent='';
      renderDialogGoogle();
    }else note.textContent='Google 로그인 라이브러리를 불러오지 못했습니다.';
  }
  if(window.google?.accounts?.id){startGIS();}
  else{
    const script=document.createElement('script');
    script.src='https://accounts.google.com/gsi/client';script.async=true;
    script.onload=startGIS;
    script.onerror=()=>{dialogLoadFailed=true;note.textContent='Google 로그인 연결에 실패했습니다.';if(dialogStatus)dialogStatus.textContent=note.textContent;};
    document.head.append(script);
  }
  restoreSession();
  window.addEventListener('focus',()=>{
    update();
    // Cross-tab logout is checked again on focus, without disturbing token-only sessions.
    if(pendingLogout()||display().sessionMode||display().phase==='unavailable')restoreSession();
  });

  if(header&&window.ResizeObserver&&typeof window.syncHeaderOffset==='function'){
    const headerObserver=new window.ResizeObserver(()=>window.syncHeaderOffset());
    headerObserver.observe(header);
  }
})(window.__g2bGoogleAdminConfig);
