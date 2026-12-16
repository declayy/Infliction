const http=require('node:http'),fs=require('node:fs'),path=require('node:path');
const root=path.resolve(__dirname,'../renderer');
http.createServer((req,res)=>{
 if(req.url==='/test'){
  res.setHeader('Content-Type','text/html');
  res.end(`<script type="importmap">{"imports":{"three":"/companion/js/three.module.js","three/examples/jsm/loaders/GLTFLoader.js":"/companion/js/GLTFLoader.js"}}</script><body>starting<script type="module">
  try {
   const {createCharacter}=await import('/companion/vendor/ara3d/index.js');
   const {GLTFLoader}=await import('/companion/js/GLTFLoader.js');
   const {createSkinToneController}=await import('/companion/skin_tone.js');
   const c=await createCharacter({outfit:'none',top:'none',bottom:'none',underwear:false,shoes:'none',gender:0,age:.5,muscle:.5,weight:.5,height:.5,proportions:.5},{animations:'none'});
   const g=await new GLTFLoader().parseAsync(c.glb.buffer.slice(c.glb.byteOffset,c.glb.byteOffset+c.glb.byteLength),'');
   let head;g.scene.traverse(n=>{if(n.isBone&&n.name==='Head')head=n;});
   const ctl=createSkinToneController(g.scene,head), mats=[];
   g.scene.traverse(n=>{if(n.isMesh)for(const m of [n.material].flat())if(m?.color)mats.push([m,m.color.clone(),m.map]);});
   if(!ctl.available||!ctl.apply('#bc866d'))throw Error('skin unavailable');
   const changed=mats.filter(([m,c])=>!m.color.equals(c));
   if(!changed.length||mats.some(([m,c,map])=>m.map!==map))throw Error('no change or lost texture');
   ctl.apply(null);
   if(mats.some(([m,c])=>!m.color.equals(c)))throw Error('reset failed');
   c.dispose();document.body.textContent='ANATOMY_OK skin texture and reset '+changed.length;
  }catch(e){document.body.textContent='ANATOMY_ERROR '+e.stack}
  <\/script>`);return;
 }
 const file=path.resolve(root,'.'+decodeURIComponent(req.url.split('?')[0]));
 if(!file.startsWith(root+path.sep)){res.writeHead(403).end();return;}
 fs.readFile(file,(e,b)=>{if(e){res.writeHead(404).end();return;}res.setHeader('Content-Type',/\.(m?js)$/.test(file)?'text/javascript':/\.json$/.test(file)?'application/json':'application/octet-stream');res.end(b);});
}).listen(18761,'127.0.0.1');