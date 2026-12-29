// The existing private doGet must be renamed quoteStandaloneGet_ first.
// Keep the original owner check, DB logic and deployment permissions unchanged.
function doGet(e) {
  const output = quoteStandaloneGet_(e);
  if (!e || !e.parameter || e.parameter.embed !== 'dashboard') return output;
  const html = output.getContent();
  const head = /<head(?:\s[^>]*)?>/i;
  if (!head.test(html)) throw new Error('견적관리 화면의 head를 확인하세요.');
  const guard = `<style>html:not([data-quote-host-ok]) body{display:none!important}body>header{display:none!important}.layout{min-height:100vh!important}aside{top:0!important;height:100vh!important}@media(max-width:760px){aside{height:auto!important;position:static!important}}</style><script>
  (function(){
    'use strict';
    const origin='https://pumpit700.github.io';
    if(window.top===window)return;
    const nonce=Array.from(crypto.getRandomValues(new Uint8Array(24)),x=>x.toString(16).padStart(2,'0')).join('');
    let timer,tries=0;
    function request(){if(++tries>120){clearInterval(timer);return;}window.top.postMessage({type:'quote-embed-request-v1',nonce},origin);}
    window.addEventListener('message',function receive(e){
      if(e.origin!==origin||e.source!==window.top||e.data?.type!=='quote-embed-allow-v1'||e.data.nonce!==nonce)return;
      clearInterval(timer);window.removeEventListener('message',receive);
      document.documentElement.setAttribute('data-quote-host-ok','');
      window.top.postMessage({type:'quote-embed-ready-v1',nonce},origin);
    });
    timer=setInterval(request,500);request();
  })();
  </script>`;
  return output.setContent(html.replace(head, match => match + guard))
    .setXFrameOptionsMode(HtmlService.XFrameOptionsMode.ALLOWALL);
}
