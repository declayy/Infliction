const http=require('node:http'),fs=require('node:fs'),path=require('node:path');
const root=path.resolve(__dirname,'../renderer');
http.createServer((req,res)=>{
 if(req.url==='/test'){
  res.setHeader('Content-Type','text/html');
  res.end(`<script type="importmap">{"imports":{"three":"/companion/js/three.module.js","three/examples/jsm/loaders/GLTFLoader.js":"/companion/js/GLTFLoader.js"}}</script><body>starting<script type="module">
  try {
   const THREE=await import('three'), {createCharacter}=await import('/companion/vendor/ara3d/index.js');
   const {GLTFLoader}=await import('/companion/js/GLTFLoader.js');
   const {attachAnatomyProxy,bakeAnatomy}=await import('/companion/anatomy_proxy.js');
   const results=[];
   for(const gender of [0,1]) {
    const c=await createCharacter({outfit:'none',top:'none',bottom:'none',underwear:false,shoes:'none',gender,age:.5,muscle:.5,weight:.5,height:.5,proportions:.5},{animations:'none'});
    const g=await new GLTFLoader().parseAsync(c.glb.buffer.slice(c.glb.byteOffset,c.glb.byteOffset+c.glb.byteLength),'');
    let hip;g.scene.traverse(n=>{if(n.isBone&&n.name==='Hips')hip=n;});
    for(const variant of gender===0?['vulva','vulva2']:['penis','penis2']){
     const baked=await bakeAnatomy(c.glb,{...c.params,anatomyShape:{width:.4,length:.2,projection:.5}},variant); const round=await new GLTFLoader().parseAsync(baked.buffer,''); const p=await attachAnatomyProxy(g.scene,hip,{...c.params,anatomyShape:{width:.4,length:.2,projection:.5}},variant);
     const patch=g.scene.getObjectByName('MHX2 anatomical surface');
     const roundPatch=round.scene.getObjectByName('MHX2_anatomical_surface')||round.scene.getObjectByName('MHX2 anatomical surface'); if(!roundPatch?.isSkinnedMesh)throw Error('baked mesh missing '+variant+' '+JSON.stringify(round.scene.children.map(n=>n.name))); const bounds=new THREE.Box3().setFromBufferAttribute(patch.geometry.attributes.position);
     const before=patch.getVertexPosition(0,new THREE.Vector3());
     let leg;g.scene.traverse(n=>{if(n.isBone&&n.name==='LeftUpLeg')leg=n;});
     if(!leg)throw Error('missing leg');
     leg.rotation.x+=.6;g.scene.updateMatrixWorld(true);
     const after=patch.getVertexPosition(0,new THREE.Vector3());
     const moved=before.distanceTo(after);
     let roundLeg;round.scene.traverse(n=>{if(n.isBone&&n.name==="LeftUpLeg")roundLeg=n;}); if(!roundLeg)throw Error("roundtrip leg missing");roundLeg.rotation.x+=.6;round.scene.updateMatrixWorld(true);g.scene.updateMatrixWorld(true); const a=patch.getVertexPosition(0,new THREE.Vector3()).applyMatrix4(patch.matrixWorld), b=roundPatch.getVertexPosition(0,new THREE.Vector3()).applyMatrix4(roundPatch.matrixWorld); if(a.distanceTo(b)>.002) throw Error('roundtrip offset '+a.distanceTo(b)); if(!Number.isFinite(bounds.min.x)||!patch.geometry.attributes.skinWeight||moved<.00001)throw Error('invalid patch '+variant+' '+moved);
     results.push({variant,vertices:patch.geometry.attributes.position.count,moved});
     p.dispose();leg.rotation.x-=.6;g.scene.updateMatrixWorld(true);
    }
    c.dispose();
   }
   const dressed=await createCharacter({gender:1,age:.5,outfit:'male_casualsuit01',shoes:'none'},{animations:'none'});
   const body=await createCharacter({...dressed.params,outfit:'none',bottom:'none',underwear:false},{animations:'none'});
   const combined=await bakeAnatomy(body.glb,body.params,'penis2',dressed.glb);
   const restored=await new GLTFLoader().parseAsync(combined.buffer,'');
   let clothing=0, garment, hip, leg;
   restored.scene.traverse(n=>{
     if(n.isSkinnedMesh&&n.name.startsWith('Wardrobe_')){clothing++;garment=n;}
     if(n.isBone&&n.name==='Hips')hip=n;
     if(n.isBone&&n.name==='LeftUpLeg')leg=n;
   });
   if(!clothing) throw Error('Clothing was not preserved in the exported GLB.');
   if(!garment.skeleton.bones.includes(hip)||!leg) throw Error('Clothing is not bound to the body rig.');
   restored.scene.updateMatrixWorld(true);
   const before=Array.from({length:garment.geometry.attributes.position.count},(_,i)=>garment.getVertexPosition(i,new THREE.Vector3()));
   leg.rotation.x+=.6;restored.scene.updateMatrixWorld(true);
   const movement=Math.max(...before.map((p,i)=>p.distanceTo(garment.getVertexPosition(i,new THREE.Vector3()))));
   if(movement<.001) throw Error('Clothing did not follow the leg.');
   results.push({clothing});
   dressed.dispose();body.dispose();
   document.body.textContent='ANATOMY_OK '+JSON.stringify(results);
  }catch(e){document.body.textContent='ANATOMY_ERROR '+e.stack}
  <\/script>`);return;
 }
 const file=path.resolve(root,'.'+decodeURIComponent(req.url.split('?')[0]));
 if(!file.startsWith(root+path.sep)){res.writeHead(403).end();return;}
 fs.readFile(file,(e,b)=>{if(e){res.writeHead(404).end();return;}res.setHeader('Content-Type',/\.(m?js)$/.test(file)?'text/javascript':/\.json$/.test(file)?'application/json':'application/octet-stream');res.end(b);});
}).listen(18761,'127.0.0.1');
