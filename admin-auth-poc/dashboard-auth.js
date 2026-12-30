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
  const logoutButton=document.createElement('button');logoutButton.id='g2bGoogleLogout';logoutButton.type='button';logoutButton.className='copy-btn';logoutButton.textContent='로그아웃';logoutButton.hidden=true;
  const compactLabel=document.createElement('span');compactLabel.className='g2b-google-compact-label';compactLabel.textContent='로그인';compactLabel.setAttribute('aria-hidden','true');
  box.append(button,compactLabel,note,logoutButton);
  const header=document.querySelector?.('header.home-header');
  if(header){header.setAttribute('data-google-admin-header','');header.append(box);}
  else role.after(box);
  const css=document.createElement('style');css.id='g2bGoogleAdminStyles';css.textContent=`
.g2b-google-auth-box{display:flex;align-items:center;justify-content:flex-end;gap:8px;flex:0 0 auto;max-width:100%;min-width:0}
.g2b-google-login-button{display:flex;align-items:center;justify-content:center;flex-shrink:0;min-height:40px}
.g2b-google-auth-box [hidden]{display:none!important}
.g2b-google-auth-box [role=status]{font-size:12px;line-height:1.4;color:var(--muted,#607389);max-width:180px;overflow-wrap:anywhere}
.g2b-google-auth-box[data-phase="signed_out"] [role=status]{position:absolute;width:1px;height:1px;padding:0;overflow:hidden;clip-path:inset(50%);white-space:nowrap}
#g2bMfa{border:1px solid var(--border,#ced7e1);border-radius:14px;padding:22px;width:min(340px,92vw);background:var(--card,white);color:var(--text,#192e46)}
#g2bMfa::backdrop{background:#142e4659}
#g2bMfa form{display:grid;grid-template-columns:1fr 1fr;gap:12px}
#g2bMfa label,#g2bMfa input,#g2bMfa [role=alert]{grid-column:1/-1}
#g2bMfa input[type=text]{width:100%;min-width:0;padding:10px;font-size:22px;letter-spacing:5px;text-align:center}
#g2bMfa small{grid-column:1/-1;color:var(--muted,#66788a)}
#g2bMfa label[for=g2bRemember]{font-size:14px;cursor:pointer}
#g2bMfa [role=alert]{font-size:13px;color:#ba3025}
#g2bMfa button{border:0;border-radius:8px;padding:12px;cursor:pointer}
#g2bMfa button[type=submit]{background:var(--primary,#145db2);color:white}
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
  const client=createAdminAuthClient({workerUrl:config.workerUrl,onChange:()=>update()});
  const display=()=>client.snapshot();
  const removeTrust=document.createElement('button');
  removeTrust.type='button';removeTrust.className='copy-btn';removeTrust.id='g2bRemoveTrust';
  removeTrust.textContent='이 PC 등록 해제 후 로그아웃';removeTrust.hidden=true;
  role.after(removeTrust);
  const dialog=document.createElement('dialog');
  dialog.id='g2bMfa';dialog.setAttribute('aria-labelledby','g2bMfaTitle');
  const form=document.createElement('form');
  const label=document.createElement('label');label.id='g2bMfaTitle';
  label.textContent='인증 앱의 6자리 코드';label.htmlFor='g2bMfaCode';
  const code=document.createElement('input');
  code.id='g2bMfaCode';code.type='text';code.inputMode='numeric';code.maxLength=6;
  code.autocomplete='off';code.pattern='[0-9]{6}';code.required=true;
  const remember=document.createElement('input');remember.type='checkbox';remember.id='g2bRemember';
  const choice=document.createElement('label');choice.htmlFor=remember.id;
  choice.append(remember,' 개인 PC에서 30일간 추가 인증 생략');
  const warning=document.createElement('small');warning.textContent='공용 PC에서는 선택하지 마세요.';
  const error=document.createElement('div');error.setAttribute('role','alert');
  const submit=document.createElement('button');submit.type='submit';submit.textContent='확인';
  const cancel=document.createElement('button');cancel.type='button';cancel.textContent='취소';
  form.append(label,code,choice,warning,error,cancel,submit);dialog.append(form);
  document.body?.append(dialog);
  const channel=window.BroadcastChannel?new window.BroadcastChannel('g2b-admin-logout'):null;
  function logout(broadcast=true,removeDevice=false){
    if(broadcast)channel?.postMessage('logout');
    window.google?.accounts?.id?.disableAutoSelect?.();
    return client.logout('signed_out',removeDevice);
  }
  if(channel)channel.onmessage=e=>{if(e.data==='logout')logout(false);};
  cancel.addEventListener('click',()=>logout(false));
  dialog.addEventListener('cancel',e=>{e.preventDefault();logout(false);});
  form.addEventListener('submit',async e=>{
    e.preventDefault();
    if(submit.disabled)return;
    const value=code.value;code.value='';submit.disabled=true;error.textContent='';
    try{const requested=remember.checked;
      const result=await client.verify(value,requested);
      if(requested&&result.authorized&&!result.trusted)note.textContent='관리자 인증됨 · PC 등록 실패';}
    catch(err){
      if(!dialog.open)return;
      error.textContent='코드가 틀렸거나 이미 사용됐습니다. 새 코드를 입력하세요.';
      code.focus();
    }finally{submit.disabled=false;}
  });
  window.addEventListener('pagehide',()=>logout(false));
  function update(){
    const state=display();
    box.setAttribute('data-phase',state.phase);
    logoutButton.hidden=!state.authorized && state.phase!=='read_only';
    const pending=state.phase==='mfa_required';
    if(pending&&!dialog.open){remember.checked=false;code.value='';error.textContent='';dialog.showModal();code.focus();}
    if(!pending&&dialog.open){code.value='';dialog.close();}
    button.hidden=state.authorized||pending||state.phase==='checking';
    compactLabel.hidden=state.phase!=='signed_out';
    note.textContent=state.authorized?'관리자 인증됨':
      state.phase==='read_only'?'승인되지 않은 Google 계정 · 일반 조회만 가능합니다.':
      state.phase==='locked'?'5회 오류 · 5분 후 다시 시도하세요.':
      pending?'인증 앱 확인 대기 중':
      state.phase==='logout_failed'?'서버 로그아웃 확인 실패 · 공용 PC에서는 모든 창을 닫으세요.':
      state.phase==='checking'?'Google 로그인 확인 중…':
      state.phase==='failed'?'로그인 확인 실패 · 다시 로그인해 주세요.':
      state.phase==='expired'?'로그인 시간이 만료되었습니다. 다시 로그인해 주세요.':
      'Google 계정으로 로그인하면 관리자 권한을 확인합니다.';
    note.title=state.trusted?'개인 PC로 등록됨':'';
    removeTrust.hidden=!state.trusted||!state.authorized;
    renderGoogleButton();
    clearTimeout(timer);
    if(state.phase==='expired'&&state.deadline){client.logout('expired');return;}
    if((state.authorized||pending)&&state.expiresAt){
      timer=setTimeout(update,Math.max(1,Math.min(state.deadline,state.expiresAt*1000)-Date.now()));
    }
    window.dispatchEvent(new CustomEvent('g2b-google-admin-updated',{detail:{authorized:state.authorized,phase:state.phase}}));
  }
  const adapter=Object.freeze({
    enabled:true,
    isAdmin:()=>client.signedIn(),
    snapshot:display,
    post:(route,operation)=>client.post(route,operation),
    postRaw:(route,operation)=>client.postRaw(route,operation),
    logout:()=>logout()
  });
  window.g2bGoogleAdmin=adapter;
  logoutButton.addEventListener('click',()=>logout());
  removeTrust.addEventListener('click',()=>logout(true,true));
  for(const type of ['pointerdown','keydown','wheel']){
    window.addEventListener(type,e=>{
      if(e.isTrusted&&client.signedIn())client.activity().catch(()=>{});
    },{passive:true});
  }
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
          catch(err){note.textContent='Google 인증 확인 실패: '+(err?.message||'연결 오류');}
          finally{authBusy=false;}
        },
        auto_select:false,
        ux_mode:'popup'
      });
      gisReady=true;
      renderGoogleButton();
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
  document.addEventListener?.('visibilitychange',()=>{if(!document.hidden)update();});
  if(header&&window.ResizeObserver&&typeof window.syncHeaderOffset==='function'){
    const headerObserver=new window.ResizeObserver(()=>window.syncHeaderOffset());
    headerObserver.observe(header);
  }
})(window.__g2bGoogleAdminConfig);
