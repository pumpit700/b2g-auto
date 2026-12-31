import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const embed=fs.readFileSync(new URL('../quote_embed.js',import.meta.url),'utf8').split('// Open the actual official')[0];
for (const first of ['session','dashboard']) {
  test('automatic quote connection after reload, first ready: '+first, async()=>{
    let signed=false,live=false,calls=0;
    const nodes={};
    const document={documentElement:{dataset:{layout:'pc'}},getElementById:id=>nodes[id]??={
      addEventListener(){},classList:{contains:()=>false},style:{},setAttribute(){},removeAttribute(k){delete this[k];}
    }};
    const window={addEventListener(){},g2bGoogleAdmin:{
      enabled:true,isAdmin:()=>signed,snapshot:()=>({phase:signed?'administrator':'checking'}),
      postRaw:async()=>{calls++;return {ok:true,url:'https://script.google.com/macros/s/test/exec'};}
    }};
    window.top=window;
    const install=vm.runInNewContext(embed+'\ninstallQuoteEmbed',{document,window,URL,setTimeout(){},clearTimeout(){}});
    const update=install({isAdmin:()=>signed&&live});
    update(false,true);
    if(first==='session')signed=true;else live=true;
    update(false,!live);
    assert.equal(calls,signed?1:0);
    assert.equal(nodes.quoteFrame.src,undefined);
    signed=live=true;
    update(true,false);update(true,false);
    await new Promise(setImmediate);
    assert.equal(calls,1);
    assert.match(nodes.quoteFrame.src,/exec\?embed=dashboard/);
    signed=false;update(false,false);
    assert.equal(nodes.quoteFrame.src,undefined);
  });
}

test('signed-in PC can open quotes even if public favorites reads fail; logout clears frame', async()=>{
  let signed=true,calls=0;
  const nodes={};
  const document={documentElement:{dataset:{layout:'pc'}},getElementById:id=>nodes[id]??={
    addEventListener(){},classList:{contains:()=>false},style:{},setAttribute(){},removeAttribute(k){delete this[k];}
  }};
  const window={addEventListener(){},g2bGoogleAdmin:{enabled:true,isAdmin:()=>signed,
    snapshot:()=>({phase:signed?'administrator':'signed_out'}),
    postRaw:async()=>{calls++;return {ok:true,url:'https://script.google.com/macros/s/test/exec'};}
  }};window.top=window;
  const source=fs.readFileSync(new URL('../stars.js',import.meta.url),'utf8');
  assert.match(source,/const quoteAdmin=\(\)=>Boolean\(googleAuth\?\.isAdmin\(\)\)/);
  assert.match(source,/installQuoteEmbed\(\{isAdmin:quoteAdmin,endpoint,notify\}\)/);
  assert.match(source,/quoteAccess\(quoteAdmin\(\), Boolean\(googleAuth\?\.snapshot/);
  assert.match(source,/const isAdmin = \(\) => Boolean\(liveReady && googleAuth\?\.isAdmin\(\)\)/);
  const install=vm.runInNewContext(embed+'\ninstallQuoteEmbed',{document,window,URL,setTimeout(){},clearTimeout(){}});
  const update=install({isAdmin:()=>signed});
  update(true,false);
  await new Promise(setImmediate);
  assert.equal(nodes.quoteMenu.hidden,false);
  assert.equal(calls,1);
  assert.match(nodes.quoteFrame.src,/exec\?embed=dashboard/);
  signed=false;update(false,false);
  assert.equal(nodes.quoteMenu.hidden,true);
  assert.equal(nodes.quoteFrame.src,undefined);
});
