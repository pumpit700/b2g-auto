// Read-only private shortcut. Worker-held signing secret only; no registered browser credentials.
// Never include QUOTE_WEBAPP_URL in the public GET response or source repository.
function quoteLinkResponse_(e) {
  try {
    const body=e && e.postData && e.postData.contents;
    const props=PropertiesService.getScriptProperties();
    const key=props.getProperty('key');
    if(!key||typeof body!=='string'||body.length>4096)return json_({error:403});
    const envelope=JSON.parse(body);
    const message=envelope.message, signature=envelope.signature;
    if(typeof message!=='string'||typeof signature!=='string')return json_({error:403});
    const mac=Utilities.base64Encode(Utilities.computeHmacSha256Signature(message,key,Utilities.Charset.UTF_8));
    if(signature.length!==mac.length)return json_({error:403});
    let mismatch=0;
    for(let i=0;i<mac.length;i++)mismatch|=signature.charCodeAt(i)^mac.charCodeAt(i);
    if(mismatch)return json_({error:403});
    const op=JSON.parse(message);
    if(!op||op.id!=='quote-link'||op.origin!==GOOGLE_ADMIN_ORIGIN||
       !Number.isInteger(op.time)||Math.abs(Date.now()/1000-op.time)>90)return json_({error:403});
    const url=String(props.getProperty('QUOTE_WEBAPP_URL')||'').trim();
    if(!/^https:\/\/script\.google\.com\/macros\/s\/[A-Za-z0-9_-]+\/exec$/.test(url))return json_({error:'quote_not_configured'});
    return json_({ok:true,url:url});
  } catch (_) { return json_({error:403}); }
}
