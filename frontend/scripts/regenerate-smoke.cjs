const http=require('node:http'),fs=require('node:fs'),path=require('node:path');
const root=path.resolve(__dirname,'../renderer');
http.createServer((req,res)=>{
 if(req.url==='/test'){
  res.setHeader('Content-Type','text/html');
  res.end(`<body>starting<script>
  const prefs=new Map();let count=0;
  window.infliction={
    getAvatarPreferences:async id=>prefs.get(id)||null,
    saveAvatarPreferences:async(id,p)=>{prefs.set(id,structuredClone(p));return true;},
    saveGeneratedAvatar:async p=>{
      if(!atob(p.base64.slice(0,20)).startsWith('glTF'))throw Error('invalid GLB');
      const id=(++count===1?'a':'b').repeat(64);
      if(count===2&&(!p.preferences||p.preferences.clothEnabled!==false||
        p.preferences.tailoredGarments?.[0]?.style!=='skirt'))throw Error('preferences lost');
      if(p.preferences)prefs.set(id,structuredClone(p.preferences));
      return {id,name:'test.glb',format:'glb'};
    }
  };
  const frame=document.createElement('iframe');
  const send=o=>frame.contentWindow.postMessage({channel:'infliction-companion-command',...o},location.origin);
  window.addEventListener('message',e=>{
    if(e.source!==frame.contentWindow||e.data?.channel!=='infliction-companion')return;
    const m=e.data;
    try{
      if(['avatarGenerationError','vrmError','garmentRestoreError'].includes(m.event))throw Error(m.message);
      if(m.event==='ready')send({cmd:'generateAvatar',input:{gender:0,age:.5,outfit:'none',bottom:'none',underwear:false,shoes:'none'},options:{animations:'none'}});
      if(m.event==='avatarGenerated'&&count===1)send({cmd:'tailorGarment',config:{style:'skirt',color:'#336699'},requestId:'skirt'});
      if(m.event==='tailoredChanged'&&m.requestId==='skirt'){
        if(!m.ok)throw Error(m.message);send({cmd:'setClothSimulation',enabled:false,requestId:'cloth'});
      }
      if(m.event==='clothChanged'&&m.requestId==='cloth')
        send({cmd:'generateAvatar',input:{height:.6},options:{animations:'none'}});
      if(m.event==='vrmLoaded'&&count===2&&
        (m.capabilities.clothEnabled!==false||m.capabilities.tailoredGarments?.[0]?.style!=='skirt'))
        throw Error('restored avatar lost preferences');
      if(m.event==='avatarGenerated'&&count===2) {
        if(!m.model||!prefs.get('b'.repeat(64)))throw Error('missing saved state');
        document.body.textContent='ANATOMY_OK regeneration preserves clothing and cloth settings';
      }
    }catch(error){document.body.textContent='ANATOMY_ERROR '+error.stack;}
  });
  frame.src='/companion/companion_viewer.html';document.body.append(frame);
  <\/script>`);return;
 }
 const file=path.resolve(root,'.'+decodeURIComponent(req.url.split('?')[0]));
 if(!file.startsWith(root+path.sep)){res.writeHead(403).end();return;}
 fs.readFile(file,(err,b)=>{
  if(err){res.writeHead(404).end();return;}
  res.setHeader('Content-Type',/\.(m?js)$/.test(file)?'text/javascript':/\.html$/.test(file)?'text/html':/\.wasm$/.test(file)?'application/wasm':'application/octet-stream');res.end(b);
 });
}).listen(18761,'127.0.0.1');
