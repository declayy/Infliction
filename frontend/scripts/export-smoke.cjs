const http=require('node:http'),fs=require('node:fs'),path=require('node:path');
const root=path.resolve(__dirname,'../renderer');
http.createServer((req,res)=>{
 if(req.url==='/test'){
  res.setHeader('Content-Type','text/html');
  res.end(`<script type="importmap">{"imports":{"three":"/companion/js/three.module.js","three/examples/jsm/loaders/GLTFLoader.js":"/companion/js/GLTFLoader.js","@pixiv/three-vrm":"/companion/js/three-vrm.module.js"}}</script><body>starting<script type="module">
  try {
   const {GLTFLoader}=await import('/companion/js/GLTFLoader.js');
   const {VRMLoaderPlugin}=await import('@pixiv/three-vrm');
   const {createCharacter}=await import('/companion/vendor/ara3d/index.js');
   const {createSkinToneController}=await import('/companion/skin_tone.js');
   const {exportAvatarScene}=await import('/companion/avatar_export.js');
   const {Color}=await import('three');
   const c=await createCharacter({outfit:'none',top:'none',bottom:'none',underwear:false,shoes:'none',gender:0,age:.5,muscle:.5,weight:.5,height:.5,proportions:.5},{animations:'none'});
   const g=await new GLTFLoader().parseAsync(c.glb.buffer.slice(c.glb.byteOffset,c.glb.byteOffset+c.glb.byteLength),'');
   const tone=createSkinToneController(g.scene,null);
   if(!tone.apply('#bc866d'))throw Error('skin unavailable');
   const bytes=await exportAvatarScene(g.scene,g.animations);
   const round=await new GLTFLoader().parseAsync(bytes.buffer,'');
   const expected=new Map();
   g.scene.traverse(n=>{if(n.isMesh)for(const m of [n.material].flat())if(/skin/i.test(m?.name||''))expected.set(m.name,m.color.clone());});
   let matched=0;
   round.scene.traverse(n=>{if(n.isMesh)for(const m of [n.material].flat())if(expected.has(m?.name)){
     const color=expected.get(m.name);
     if(!m.color.equals(color))throw Error('skin color mismatch '+m.name+' '+JSON.stringify([color.toArray(),m.color.toArray()]));
     matched++;
   }});
   if(!matched)throw Error('skin missing after export');   let bright;
   g.scene.traverse(n=>{if(n.isMesh)for(const m of [n.material].flat())if(!bright && /skin/i.test(m?.name||'') && m.map)bright=m;});
   if(!bright)throw Error('textured skin missing');
   bright.color.setRGB(2,1.3,1.1);
   const brightBytes=await exportAvatarScene(g.scene);
   const brightRound=await new GLTFLoader().parseAsync(brightBytes.buffer,'');
   let normalized=false;
   brightRound.scene.traverse(n=>{if(n.isMesh)for(const m of [n.material].flat())if(m?.name===bright.name && m.map && Math.max(...m.color.toArray())<=1)normalized=true;});
   if(!normalized||bright.color.r!==2)throw Error('bright texture normalization failed');
   const loader=new GLTFLoader();loader.register(parser=>new VRMLoaderPlugin(parser));
   const vrm=await loader.loadAsync('/companion/models/yuki.vrm');
   const {createTailoredGarment}=await import('/companion/tailored_garment.js');
   const {encodeFabric,FABRIC_SIZE}=await import('/companion/fabric_texture.js');
   const fabric=encodeFabric(new Uint8Array(FABRIC_SIZE*FABRIC_SIZE*3).fill(100));
   const garment=createTailoredGarment(vrm.userData.vrm,n=>vrm.userData.vrm.humanoid.getRawBoneNode(n),{style:'skirt',fabric});
   const fabricBytes=await exportAvatarScene(vrm.scene);
   const fabricRound=await new GLTFLoader().parseAsync(fabricBytes.buffer,'');
   let fabricFound=false;
   fabricRound.scene.traverse(n=>{if(n.isMesh&&n.name.includes('skirt')&&n.material?.map)fabricFound=true;});
   if(!fabricFound)throw Error('fabric texture lost during export');
   garment.dispose();
   const sourceMaps=new Set();
   vrm.scene.traverse(n=>{if(n.isMesh)for(const m of [n.material].flat())if(m?.map)sourceMaps.add(m.name);});
   if(!sourceMaps.size)throw Error('no source textures');
   const vrmBytes=await exportAvatarScene(vrm.scene,vrm.animations);
   const vrmRound=await new GLTFLoader().parseAsync(vrmBytes.buffer,'');
   let meshes=0;const maps=new Set();vrmRound.scene.traverse(n=>{if(n.isSkinnedMesh)meshes++;if(n.isMesh)for(const m of [n.material].flat())if(m?.map)maps.add(m.name);});
   for(const name of sourceMaps)if(!maps.has(name))throw Error('texture lost: '+name);
   if(!meshes)throw Error('VRM geometry or skinning lost');
   c.dispose();document.body.textContent='ANATOMY_OK generated skin and VRM meshes '+meshes;
  }catch(e){document.body.textContent='ANATOMY_ERROR '+e.stack}
  <\/script>`);return;
 }
 const file=path.resolve(root,'.'+decodeURIComponent(req.url.split('?')[0]));
 if(!file.startsWith(root+path.sep)){res.writeHead(403).end();return;}
 fs.readFile(file,(e,b)=>{if(e){res.writeHead(404).end();return;}res.setHeader('Content-Type',/\.(m?js)$/.test(file)?'text/javascript':/\.json$/.test(file)?'application/json':'application/octet-stream');res.end(b);});
}).listen(18761,'127.0.0.1');
