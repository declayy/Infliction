const http=require('node:http'),fs=require('node:fs'),path=require('node:path');
const root=path.resolve(__dirname,'../renderer');
http.createServer((req,res)=>{
 if(req.url==='/test'){
  res.setHeader('Content-Type','text/html');
  res.end(`<body>starting<iframe src="/companion/companion_viewer.html"></iframe><script>
  const frame=document.querySelector('iframe');
  const send=msg=>frame.contentWindow.postMessage({channel:'infliction-companion-command',...msg},location.origin);
  window.addEventListener('message',async e=>{
   if(e.source!==frame.contentWindow||e.data?.channel!=='infliction-companion')return;
   const m=e.data;
   try {
    if(m.event==='ready')send({cmd:'loadVrm',url:'/companion/models/yuki.vrm',modelId:'tailor-test'});
    if(m.event==='vrmLoaded'){
      const counts=await frame.contentWindow.__tailorTest();
      if(!counts.every(n=>n>0))throw Error('empty styles '+JSON.stringify(counts));
      send({cmd:'tailorGarment',config:{style:'shirt',color:'#336699'},requestId:'create'});
    }
    if(m.event==='tailoredChanged'&&m.requestId==='create'){
      if(!m.ok||m.capabilities.tailoredGarments.length!==1)throw Error(m.message||'create failed');
      send({cmd:'setClothSimulation',enabled:false,requestId:'cloth'});
    }
    if(m.event==='clothChanged'&&m.requestId==='cloth'){
      if(!m.ok||m.capabilities.clothEnabled!==false)throw Error('cloth toggle failed');
      send({cmd:'removeTailoredGarment',style:'shirt',requestId:'remove'});
    }
    if(m.event==='tailoredChanged'&&m.requestId==='remove'){
      if(!m.ok||m.capabilities.tailoredGarments.length)throw Error('remove failed');
      document.body.textContent='ANATOMY_OK tailored garments and lifecycle';
    }
   }catch(error){document.body.textContent='ANATOMY_ERROR '+(error.stack||error);}
  });
  <\/script>`);return;
 }
 const file=path.resolve(root,'.'+decodeURIComponent(req.url.split('?')[0]));
 if(!file.startsWith(root+path.sep)){res.writeHead(403).end();return;}
 fs.readFile(file,(err,b)=>{
  if(err){res.writeHead(404).end();return;}
  if(file.endsWith('companion_viewer.html')){
   const hook=`window.__tailorTest=async()=>{
     const {createTailoredGarment,GARMENT_STYLES}=await import('./tailored_garment.js');
     const counts=[];
     for(const style of GARMENT_STYLES){
       const g=createTailoredGarment(vrm,rawGarmentBone,{style,color:'#336699',...(['skirt','dress'].includes(style)?{length:1.5,flare:[1,1.1,1.3,1.6,2]}:{})});
       for(const mesh of g.meshes){
         const weights=mesh.geometry.attributes.skinWeight;
         for(let i=0;i<weights.count;i++){
           const sum=[0,1,2,3].reduce((n,j)=>n+weights.getComponent(i,j),0);
           if(!Number.isFinite(sum)||Math.abs(sum-1)>.001) throw Error('Invalid skin weights '+style);
         }
         if(style==='skirt'){
           const THREE=await import('three'), bone=rawGarmentBone('hips');
           vrm.scene.updateMatrixWorld(true);
           const p=new THREE.Vector3().fromBufferAttribute(mesh.geometry.attributes.position,0);
           const before=mesh.applyBoneTransform(0,p.clone());
           bone.position.x+=.1;vrm.scene.updateMatrixWorld(true);
           const after=mesh.applyBoneTransform(0,p.clone());
           bone.position.x-=.1;vrm.scene.updateMatrixWorld(true);
           if(before.distanceTo(after)<.01)throw Error('Skirt does not follow skeleton');
           const {createClothSimulation}=await import('./cloth_simulation.js');
           const original=Float32Array.from(mesh.geometry.attributes.position.array);
           const sim=createClothSimulation(mesh,rawGarmentBone);
           for(let k=0;k<12;k++)sim.update(1/60);
           const simulated=mesh.geometry.attributes.position.array;
           if(!simulated.every(Number.isFinite)||!simulated.some((v,i)=>Math.abs(v-original[i])>1e-6))throw Error('Cloth did not move');
           for(let i=0;i<49*3;i++)if(Math.abs(simulated[i]-original[i])>1e-4)throw Error('Waist not pinned');
           sim.reset();
           if(!simulated.every((v,i)=>v===original[i]))throw Error('Cloth reset failed');

         }
       }
       counts.push(g.meshes.reduce((n,m)=>n+m.geometry.index.count,0));g.dispose();
     }
     return counts;
   }; `;
   b=Buffer.from(b.toString().replace('// Signal ready',hook+'// Signal ready'));
  }
  res.setHeader('Content-Type',/\.(m?js)$/.test(file)?'text/javascript':/\.html$/.test(file)?'text/html':/\.wasm$/.test(file)?'application/wasm':'application/octet-stream');res.end(b);
 });
}).listen(18761,'127.0.0.1');
