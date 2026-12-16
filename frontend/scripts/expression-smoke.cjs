const http=require('node:http'),fs=require('node:fs'),path=require('node:path');
const root=path.resolve(__dirname,'../renderer');
http.createServer((req,res)=>{
 if(req.url==='/test'){
  res.setHeader('Content-Type','text/html');
  res.end(`<body>starting<iframe></iframe><script type="module">
  const frame=document.querySelector('iframe');
  const fail=error=>document.body.textContent='ANATOMY_ERROR '+(error.stack||error);
  try {
   const {createExpressionLandmarker,expressionFromFace}=await import('/companion/expression_capture.js');
   const task=await createExpressionLandmarker('IMAGE');
   try {
    const canvas=document.createElement('canvas');canvas.width=256;canvas.height=256;
    if(expressionFromFace(task.detect(canvas)))throw Error('blank face detected');
    const sample=await fetch('/sample');
    if(sample.ok){
     const bitmap=await createImageBitmap(await sample.blob());
     try{
      const values=expressionFromFace(task.detect(bitmap));
      if(!values||!Number.isFinite(values.happy)||values.happy<=0)throw Error('face expression missing');
     }finally{bitmap.close();}
    }
   }finally{task.close();}
   const send=msg=>frame.contentWindow.postMessage({channel:'infliction-companion-command',...msg},location.origin);
   window.addEventListener('message',e=>{
    if(e.source!==frame.contentWindow||e.data?.channel!=='infliction-companion')return;
    const m=e.data;
    try{
     if(m.event==='ready')send({cmd:'loadVrm',url:'/companion/models/yuki.vrm',modelId:'expression-test'});
     if(m.event==='vrmLoaded'){
      const f={duration:1.5,root:{x:0,y:0,z:0},bones:[{bone:'Head',x:0,y:0,z:0}],expressions:{happy:.9,blinkLeft:.7}};
      send({cmd:'learnPoseMotion',name:'expression_test',frames:[f,f],requestId:'save'});
     }
     if(m.event==='motionLearned'&&m.requestId==='save'){
      send({cmd:'playMotion',name:'expression_test'});
      const deadline=performance.now()+8000;
      const timer=setInterval(()=>{
       try {
        const value=frame.contentWindow.__expressionTest();
        if(value.happy>.8 && value.blinkLeft>.6){
         clearInterval(timer);
         setTimeout(()=>{
          const final=frame.contentWindow.__expressionTest();
          if(final.happy>=.2 || final.blinkLeft>=.2){fail(Error('expression not reset '+JSON.stringify(final)));return;} const generic=frame.contentWindow.__genericExpressionTest(); document.body.textContent=generic?'ANATOMY_OK expression playback, reset and generic morphs':'ANATOMY_ERROR generic morph playback';
         },3500);
        }else if(performance.now()>deadline){clearInterval(timer);fail(Error('expression playback timed out'));}
       }catch(error){clearInterval(timer);fail(error);}
      },150);
     }
     if(m.event==='motionSaveError')throw Error(m.message);
    }catch(error){fail(error);}
   });
   frame.src='/companion/companion_viewer.html';
  }catch(error){fail(error);}
  <\/script>`);return;
 }
 if(req.url==='/sample'){
  if(!process.env.INFLICTION_FACE_TEST_IMAGE){res.writeHead(404).end();return;}
  fs.readFile(process.env.INFLICTION_FACE_TEST_IMAGE,(e,b)=>{if(e){res.writeHead(404).end();return;}res.setHeader('Content-Type','image/jpeg');res.end(b);});return;
 }
 const file=path.resolve(root,'.'+decodeURIComponent(req.url.split('?')[0]));
 if(!file.startsWith(root+path.sep)){res.writeHead(403).end();return;}
 fs.readFile(file,(e,b)=>{
  if(e){res.writeHead(404).end();return;}
  if(file.endsWith('companion_viewer.html')){
   const hook="window.__genericExpressionTest=()=>{const saved=vrm;const scene=new THREE.Group(),mesh=new THREE.Mesh();mesh.morphTargetDictionary={jawOpen:0,mouthSmileLeft:1,mouthSmileRight:2};mesh.morphTargetInfluences=[0,0,0];scene.add(mesh);vrm={scene,expressionManager:null};try{writeMotionExpressions({happy:1},{jawOpen:.8,mouthSmileLeft:.5});const ok=mesh.morphTargetInfluences[0]===.8&&mesh.morphTargetInfluences[1]===.5;writeMotionExpressions({});return ok&&mesh.morphTargetInfluences.every(v=>v===0);}finally{vrm=saved;}};window.__expressionTest=()=>({happy:vrm.expressionManager.getValue('happy'),blinkLeft:vrm.expressionManager.getValue('blinkLeft')});\n";
   b=Buffer.from(b.toString().replace("// Signal ready",hook+"// Signal ready"));
  }
  res.setHeader('Content-Type',/\.(m?js)$/.test(file)?'text/javascript':/\.html$/.test(file)?'text/html':/\.wasm$/.test(file)?'application/wasm':'application/octet-stream');res.end(b);
 });
}).listen(18761,'127.0.0.1');