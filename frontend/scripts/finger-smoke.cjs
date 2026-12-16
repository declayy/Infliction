const http=require('node:http'),fs=require('node:fs'),path=require('node:path');
const root=path.resolve(__dirname,'../renderer');
http.createServer((req,res)=>{
 if(req.url==='/test'){
  res.setHeader('Content-Type','text/html');
  res.end(`<body>starting<iframe src="/companion/companion_viewer.html"></iframe><script>
  window.onerror=(message)=>{document.body.textContent='ANATOMY_ERROR '+message;};
  const frame=document.querySelector('iframe');
  const send=msg=>frame.contentWindow.postMessage({channel:'infliction-companion-command',...msg},location.origin);
  window.addEventListener('message',e=>{
    if(e.source!==frame.contentWindow||e.data?.channel!=='infliction-companion')return;
    const m=e.data; document.body.firstChild.textContent='stage '+m.event+' '+(m.requestId||'');
    try {
      if(m.event==='ready')send({cmd:'loadVrm',url:'/companion/models/yuki.vrm',modelId:'finger-test'});
      if(m.event==='vrmLoaded'){
        if(!m.capabilities.poseBones.includes('LeftMiddleProximal'))throw Error('middle finger unavailable');
        window.initial=frame.contentWindow.__fingerTest();
        send({cmd:'setHeldPose',pose:{fingers:{left:{middle:1}},duration:0},requestId:'curl'});
      }
      if(m.event==='heldPoseChanged' && m.requestId==='reset'){
        setTimeout(()=>{
          window.initial=frame.contentWindow.__fingerTest();
          const f={duration:5,root:{x:0,y:0,z:0},bones:[{bone:'LeftMiddleProximal',x:0,y:0,z:-65,blend:1}]};
          send({cmd:'learnPoseMotion',name:'finger_motion',frames:[f,f],requestId:'motion'});
        },250);
      }
      if(m.event==='motionLearned' && m.requestId==='motion'){
        send({cmd:'playMotion',name:'finger_motion'});
        const end=performance.now()+8000;
        const timer=setInterval(()=>{
          const q=frame.contentWindow.__fingerTest();
          const delta=Math.abs(q[0]*initial[0]+q[1]*initial[1]+q[2]*initial[2]+q[3]*initial[3]);
          if(delta<.95||performance.now()>end){
            clearInterval(timer);document.body.textContent=delta<.95?'ANATOMY_OK finger pose and motion '+delta:'ANATOMY_ERROR no finger motion '+delta;
          }
        },150);
      }
      if(m.event==='motionSaveError')throw Error(m.message);
      if(m.event==='heldPoseChanged' && m.requestId==='curl'){
        if(!m.ok)throw Error('pose rejected');
        const end=performance.now()+8000;
        const timer=setInterval(()=>{
          const q=frame.contentWindow.__fingerTest();
          const delta=Math.abs(q[0]*initial[0]+q[1]*initial[1]+q[2]*initial[2]+q[3]*initial[3]);
          if(delta<.95 || performance.now()>end){
            clearInterval(timer); if(delta>=.95){document.body.textContent='ANATOMY_ERROR no finger movement '+delta;return;} send({cmd:'setHeldPose',pose:{reset:true,duration:0},requestId:'reset'});
          }
        },150);
      }
    }catch(error){document.body.textContent='ANATOMY_ERROR '+error.stack}
  });
  <\/script>`);return;
 }
 const file=path.resolve(root,'.'+decodeURIComponent(req.url.split('?')[0]));
 if(!file.startsWith(root+path.sep)){res.writeHead(403).end();return;}
 fs.readFile(file,(e,b)=>{
  if(e){res.writeHead(404).end();return;}
  if(file.endsWith('companion_viewer.html')){
   const hook="window.__fingerTest=()=>motionBoneNode('LeftMiddleProximal').quaternion.toArray();\n";
   b=Buffer.from(b.toString().replace("// Signal ready",hook+"// Signal ready"));
  }
  res.setHeader('Content-Type',/\.(m?js)$/.test(file)?'text/javascript':/\.html$/.test(file)?'text/html':'application/octet-stream');res.end(b);
 });
}).listen(18761,'127.0.0.1');