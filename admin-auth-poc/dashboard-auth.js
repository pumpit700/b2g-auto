// Isolated Google-admin dashboard adapter, only injected when review config is explicitly enabled.
;(function bootGoogleAdminDashboard(config){
  'use strict';
  if(!config||typeof config.clientId!=='string'||typeof config.workerUrl!=='string')return;
  if(!config.clientId.endsWith('.apps.googleusercontent.com')||!/^https:\/\/[a-zA-Z0-9.-]+\.workers\.dev$/.test(config.workerUrl))return;
  if(typeof createAdminAuthClient!=='function'||window.g2bGoogleAdmin?.enabled)return;
  const role=document.getElementById('starRole');
  if(!role)return;
  const box=document.createElement('div');box.id='g2bGoogleAdminBox';box.className='g2b-google-auth-box';
  const button=document.createElement('div');button.id='g2bGoogleButton';button.className='g2b-google-login-button';
  const note=document.createElement('div');note.id='g2bGoogleLoginStatus';note.setAttribute('role','status');note.setAttribute('aria-live','polite');
  const logout=document.createElement('button');logout.id='g2bGoogleLogout';logout.type='button';logout.className='copy-btn';logout.textContent='로그아웃';logout.hidden=true;
  const compactLabel=document.createElement('span');compactLabel.className='g2b-google-compact-label';compactLabel.textContent='로그인';compactLabel.setAttribute('aria-hidden','true');
  const mobileLogin=document.createElement('button');mobileLogin.id='g2bMobileLogin';mobileLogin.className='g2b-google-mobile-login';mobileLogin.type='button';mobileLogin.textContent='로그인';
  box.append(button,compactLabel,note,mobileLogin,logout);
  const header=document.querySelector?.('header[data-google-admin-header]')||document.querySelector?.('header.home-header');
  if(header){header.setAttribute('data-google-admin-header','');header.append(box);}
  else role.after(box);
  const css=document.createElement('style');css.id='g2bGoogleAdminStyles';css.textContent=`
.g2b-google-auth-box{display:flex;align-items:center;justify-content:flex-end;gap:8px;flex:0 0 auto;max-width:100%;min-width:0}
.g2b-google-login-button{display:flex;align-items:center;justify-content:center;flex-shrink:0;min-height:40px}
.g2b-google-auth-box [hidden]{display:none!important}
.g2b-google-auth-box [role=status]{font-size:12px;line-height:1.4;color:var(--muted,#607389);max-width:180px;overflow-wrap:anywhere}
.g2b-google-auth-box[data-phase="signed_out"] [role=status]{position:absolute;width:1px;height:1px;padding:0;overflow:hidden;clip-path:inset(50%);white-space:nowrap}
.g2b-google-compact-label{display:inline;font-size:12px;font-weight:600;white-space:nowrap;color:var(--text)}
.g2b-google-auth-box[data-phase="administrator"] [role=status]{display:inline-flex;align-items:center;gap:6px;padding:7px 10px;border:1px solid var(--border);border-radius:999px;background:var(--card);color:var(--text);font-weight:650;white-space:nowrap}
.g2b-google-auth-box[data-phase="administrator"] [role=status]::before{content:"";width:7px;height:7px;flex:none;border-radius:50%;background:#258552}
.g2b-google-auth-box #g2bGoogleLogout{height:36px;min-height:36px;padding:0 12px;border:1px solid var(--border);background:var(--card);border-radius:999px;font:inherit;font-size:12px;font-weight:600;color:var(--text);white-space:nowrap;cursor:pointer}
.g2b-google-auth-box #g2bGoogleLogout:hover{background:var(--row-hover)}
.g2b-google-auth-box #g2bGoogleLogout:focus-visible{outline:2px solid var(--primary);outline-offset:2px}
@media(max-width:1024px){header[data-google-admin-header]>.g2b-google-auth-box{margin-left:auto}header[data-google-admin-header]>.header-right{order:5} .g2b-google-auth-box #g2bGoogleLogout{min-height:40px;height:40px}}
@media(max-width:640px){header[data-google-admin-header]>.header-left{order:0;flex:1 1 0;min-width:0}header[data-google-admin-header]>.header-left h1{min-width:0;overflow-wrap:anywhere}header[data-google-admin-header]>.home-search-toggle{order:1;margin-left:0}header[data-google-admin-header]>.g2b-google-auth-box{order:2;margin-left:4px;gap:5px;max-width:100%}header[data-google-admin-header]>.home-header-search{order:3} .g2b-google-auth-box [role=status]{max-width:112px;font-size:11px} .g2b-google-auth-box[data-phase="administrator"] [role=status]{padding:5px 7px} .g2b-google-auth-box #g2bGoogleLogout{padding:0 9px;font-size:11px}}
@media(max-width:480px){.g2b-google-auth-box[data-phase="signed_out"] .g2b-google-compact-label{display:inline}.g2b-google-auth-box[data-phase="administrator"] [role=status]{white-space:normal;max-width:80px}.g2b-google-auth-box[data-phase="administrator"]{flex-wrap:wrap;gap:4px}}
`;
  document.head.append(css);
  let timer=null,authBusy=false,gisReady=false,renderedMode='';
  let loginDialog=null,dialogGoogle=null,dialogStatus=null,dialogRendered=false,dialogLoadFailed=false;
  if(header&&document.body?.append){
    loginDialog=document.createElement('dialog');loginDialog.id='mobileGoogleLoginDialog';
    loginDialog.setAttribute('aria-labelledby','mobileGoogleLoginTitle');
    loginDialog.innerHTML='<h3 id="mobileGoogleLoginTitle">관리자 로그인</h3><p>Google 계정으로 로그인해 주세요.</p><div id="mobileGoogleOfficialButton"></div><p id="mobileGoogleLoginMessage" role="status" aria-live="polite"></p><button type="button" class="mobile-google-close">닫기</button>';
    document.body.append(loginDialog);
    dialogGoogle=loginDialog.querySelector('#mobileGoogleOfficialButton');
    dialogStatus=loginDialog.querySelector('#mobileGoogleLoginMessage');
    loginDialog.querySelector('.mobile-google-close').addEventListener('click',()=>loginDialog.close());
    mobileLogin.addEventListener('click',()=>{
      if(!loginDialog.open)loginDialog.showModal();
      dialogStatus.textContent=dialogLoadFailed?'Google 로그인 연결에 실패했습니다. 페이지를 다시 열어 주세요.':gisReady?'':'Google 로그인 연결 중…';
      renderDialogGoogle();
    });
  }
  function renderDialogGoogle(){
    if(!loginDialog?.open||!dialogGoogle||!gisReady||dialogRendered)return;
    google.accounts.id.renderButton(dialogGoogle,{type:'icon',size:'large',theme:'outline',shape:'square',locale:'ko'});
    dialogRendered=true;
  }
  const client=createAdminAuthClient({workerUrl:config.workerUrl,onChange:()=>update()});
  const display=()=>client.snapshot();
  function update(){
    const state=display();
    box.setAttribute('data-phase',state.phase);
    logout.hidden=!state.authorized && state.phase!=='read_only';
    button.hidden=state.authorized;
    compactLabel.hidden=state.phase!=='signed_out';
    mobileLogin.hidden=state.authorized||state.phase==='read_only';
    mobileLogin.disabled=state.phase==='checking';
    note.textContent=state.authorized?'관리자 인증됨':
      state.phase==='read_only'?'승인되지 않은 Google 계정 · 일반 조회만 가능합니다.':
      state.phase==='checking'?'Google 로그인 확인 중…':
      state.phase==='failed'?'로그인 확인 실패 · 다시 로그인해 주세요.':
      state.phase==='expired'?'로그인 시간이 만료되었습니다. 다시 로그인해 주세요.':
      'Google 계정으로 로그인하면 관리자 권한을 확인합니다.';
    note.title='';
    if(dialogStatus){
      dialogStatus.textContent=state.phase==='signed_out'?'':note.textContent;
      if(state.authorized&&loginDialog.open)loginDialog.close();
    }
    renderGoogleButton();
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
  function signOut(broadcast=true){
    client.logout();
    if(loginDialog?.open)loginDialog.close();
    window.google?.accounts?.id?.disableAutoSelect?.();
    if(broadcast)channel?.postMessage('logout');
  }
  if(channel)channel.onmessage=e=>{if(e.data==='logout')signOut(false);};
  logout.addEventListener('click',()=>signOut());
  window.addEventListener('pagehide',()=>signOut(false));
  function renderGoogleButton(){
    if(!gisReady||button.hidden||renderedMode)return;
    google.accounts.id.renderButton(button,{type:'icon',size:'large',theme:'outline',shape:'circle',locale:'ko'});
    renderedMode='icon';
  }
  function startGIS(){
    if(window.google?.accounts?.id){
      google.accounts.id.initialize({
        client_id:config.clientId,
        callback:async response=>{
          if(authBusy)return;authBusy=true;
          try{await client.authenticate(response.credential);}
          catch(err){note.textContent='Google 인증 확인 실패: '+(err?.message||'연결 오류');if(dialogStatus)dialogStatus.textContent=note.textContent;}
          finally{authBusy=false;}
        },
        auto_select:false,
        ux_mode:'popup'
      });
      gisReady=true;
      renderGoogleButton();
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
  update();
  window.addEventListener('focus',update);

  if(header&&window.ResizeObserver&&typeof window.syncHeaderOffset==='function'){
    const headerObserver=new window.ResizeObserver(()=>window.syncHeaderOffset());
    headerObserver.observe(header);
  }
})(window.__g2bGoogleAdminConfig);
