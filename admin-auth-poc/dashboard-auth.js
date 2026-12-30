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
  const logout=document.createElement('button');logout.id='g2bGoogleLogout';logout.type='button';logout.className='copy-btn';logout.textContent='Google 관리자 로그아웃';logout.hidden=true;
  box.append(button,note,logout);role.after(box);
  const css=document.createElement('style');css.id='g2bGoogleAdminStyles';css.textContent='.g2b-google-auth-box{display:grid;gap:10px;margin-top:12px}.g2b-google-login-button{min-height:40px}.g2b-google-login-button:empty{min-height:0}.g2b-google-auth-box [role=status]{font-size:12px;line-height:1.5;color:var(--muted,#607389)}.g2b-google-auth-box #g2bGoogleLogout{justify-self:start;height:auto;min-height:28px;padding:4px 11px;font-size:12px}.g2b-google-auth-box #g2bGoogleLogout[hidden]{display:none!important}';
  document.head.append(css);
  let timer=null,authBusy=false;
  const client=createAdminAuthClient({workerUrl:config.workerUrl,onChange:()=>update()});
  const display=()=>client.snapshot();
  function update(){
    const state=display();
    logout.hidden=!state.authorized;
    button.hidden=state.authorized;
    note.textContent=state.authorized?('관리자 인증됨 · '+(state.email||'Google 계정')):
      state.phase==='read_only'?'승인되지 않은 Google 계정 · 일반 조회만 가능합니다.':
      state.phase==='checking'?'Google 로그인 확인 중…':
      state.phase==='failed'?'로그인 확인 실패 · 다시 로그인해 주세요.':
      state.phase==='expired'?'로그인 시간이 만료되었습니다. 다시 로그인해 주세요.':
      'Google 계정으로 로그인하면 관리자 권한을 확인합니다.';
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
    logout:()=>client.logout()
  });
  window.g2bGoogleAdmin=adapter;
  logout.addEventListener('click',()=>{
    client.logout();window.google?.accounts?.id?.disableAutoSelect?.();
  });
  function startGIS(){
    if(window.google?.accounts?.id){
      google.accounts.id.initialize({
        client_id:config.clientId,
        callback:async response=>{
          if(authBusy)return;authBusy=true;
          try{await client.authenticate(response.credential);}
          catch(err){note.textContent='Google 인증 확인 실패: '+(err?.message||'연결 오류');}
          finally{authBusy=false;}
        },
        auto_select:false,
        ux_mode:'popup'
      });
      google.accounts.id.renderButton(button,{
        type:'standard',size:'large',theme:'outline',shape:'rectangular',
        text:'signin_with',width:260,locale:'ko'
      });
    }else note.textContent='Google 로그인 라이브러리를 불러오지 못했습니다.';
  }
  if(window.google?.accounts?.id){startGIS();}
  else{
    const script=document.createElement('script');
    script.src='https://accounts.google.com/gsi/client';script.async=true;
    script.onload=startGIS;
    script.onerror=()=>{note.textContent='Google 로그인 연결에 실패했습니다.';};
    document.head.append(script);
  }
  update();
  window.addEventListener('focus',update);
})(window.__g2bGoogleAdminConfig);
