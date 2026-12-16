const http=require('node:http'),fs=require('node:fs'),path=require('node:path');
const root=path.resolve(__dirname,'../renderer');
http.createServer((req,res)=>{
 if(req.url==='/test'){
  res.setHeader('Content-Type','text/html');
  res.end(`<body>starting<iframe src="/companion/companion_viewer.html"></iframe><script>
  const frame=document.querySelector('iframe');
  const send=msg=>frame.contentWindow.postMessage({channel:'infliction-companion-command',...msg},location.origin);
  window.addEventListener('message',e=>{
    if(e.source!==frame.contentWindow||e.data?.channel!=='infliction-companion')return;
    const m=e.data;
    try {
      if(m.event==='ready')send({cmd:'loadVrm',url:'/companion/models/yuki.vrm',modelId:'pose-test'});
      if(m.event==='vrmLoaded'){
        const basis=frame.contentWindow.__poseTestBasis();
        if(!basis)throw Error('missing rig basis');
        const axis=basis.axis, dir=basis.direction, a=.7;
        const rotated={x:axis.x*Math.cos(a)+axis.z*Math.sin(a),y:axis.y,z:-axis.x*Math.sin(a)+axis.z*Math.cos(a)};
        const f={duration:10,root:{x:0,y:0,z:0},bones:[{bone:'Hips',direction:dir,axis:rotated}]};
        window.expected=rotated;
        send({cmd:'learnPoseMotion',name:'yaw_test',frames:[f,f],requestId:'test'});
      }
      if(m.event==='motionLearned'&&m.requestId==='test'){
        send({cmd:'playMotion',name:'yaw_test'});
        const deadline=performance.now()+8000;
        const timer=setInterval(()=>{
          const actual=frame.contentWindow.__poseTestBasis().axis, b=window.expected;
          const dot=actual.x*b.x+actual.y*b.y+actual.z*b.z;
          if(dot>.96 || performance.now()>deadline) {
            clearInterval(timer);
            document.body.textContent=dot>.96?'ANATOMY_OK hip yaw '+dot:'ANATOMY_ERROR hip yaw '+dot+' '+JSON.stringify(frame.contentWindow.__poseTestStatus());
          }
        },200);
      }
      if(['motionSaveError','vrmError'].includes(m.event))throw Error(JSON.stringify(m));
    }catch(error){document.body.textContent='ANATOMY_ERROR '+error.stack}
  });
  <\/script>`);return;
 }
 const file=path.resolve(root,'.'+decodeURIComponent(req.url.split('?')[0]));
 if(!file.startsWith(root+path.sep)){res.writeHead(403).end();return;}
 fs.readFile(file,(e,b)=>{
  if(e){res.writeHead(404).end();return;}
  if(file.endsWith('companion_viewer.html')){
   const hook=`window.__poseTestStatus=()=>({active:!!activeMotion, elapsed:activeMotion?(performance.now()-activeMotion.started)/1000:0, bindings:activeMotion?.poseBindings?.size}); window.__poseTestBasis=()=>{
     const hips=motionBoneNode('Hips'), spine=motionBoneNode('Spine'), left=motionBoneNode('LeftUpperLeg'), right=motionBoneNode('RightUpperLeg');
     if(!hips||!spine||!left||!right)return null;
     const direction=spine.getWorldPosition(new THREE.Vector3()).sub(hips.getWorldPosition(new THREE.Vector3())).normalize();
     const axis=left.getWorldPosition(new THREE.Vector3()).sub(right.getWorldPosition(new THREE.Vector3())).normalize();
     axis.addScaledVector(direction,-axis.dot(direction)).normalize();
     return {direction:direction.toArray ? {x:direction.x,y:direction.y,z:direction.z}:null,axis:{x:axis.x,y:axis.y,z:axis.z}};
   };\n`;
   b=Buffer.from(b.toString().replace("// Signal ready",hook+"// Signal ready"));
  }
  res.setHeader('Content-Type',/\.(m?js)$/.test(file)?'text/javascript':/\.html$/.test(file)?'text/html':/\.json$/.test(file)?'application/json':'application/octet-stream');res.end(b);
 });
}).listen(18761,'127.0.0.1');