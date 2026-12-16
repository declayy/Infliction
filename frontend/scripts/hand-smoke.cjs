const http=require('node:http'),fs=require('node:fs'),path=require('node:path');
const root=path.resolve(__dirname,'../renderer');
http.createServer((req,res)=>{
 if(req.url==='/test'){
  res.setHeader('Content-Type','text/html');
  res.end(`<body>starting<script type="module">
  try {
   const {createHandLandmarker,fingerBonesFromHands}=await import('/companion/hand_capture.js');
   const {createLandmarker}=await import('/companion/pose_capture.js');
   const body=await createLandmarker('IMAGE');
   const task=await createHandLandmarker('IMAGE');
   try {
    const canvas=document.createElement('canvas');canvas.width=256;canvas.height=256;
    body.detect(canvas);
    const blank=task.detect(canvas);
    if(blank.landmarks.length)throw Error('unexpected blank detection');
    const sample=await fetch('/sample');
    if(sample.ok){
     const bitmap=await createImageBitmap(await sample.blob());
     try {
      const result=task.detect(bitmap);
      if(!result.landmarks.length||!result.worldLandmarks.length)throw Error('no hand detected');
      const wrist=result.landmarks[0][0], pose=[];
      pose[15]={x:wrist.x,y:wrist.y,visibility:1};
      const bones=fingerBonesFromHands(result,pose,bitmap.width/bitmap.height);
      if(bones.length!==15||bones.some(b=>![b.x,b.y,b.z].every(Number.isFinite)))throw Error('invalid finger bones');
     }finally{bitmap.close();}
    }
    document.body.textContent='ANATOMY_OK hand model'+(sample.ok?' with image':' initialized');
   }finally{task.close();body.close();}
  }catch(e){document.body.textContent='ANATOMY_ERROR '+e.stack}
  <\/script>`);return;
 }
 if(req.url==='/sample'){
  if(!process.env.INFLICTION_HAND_TEST_IMAGE){res.writeHead(404).end();return;}
  fs.readFile(process.env.INFLICTION_HAND_TEST_IMAGE,(e,b)=>{if(e){res.writeHead(404).end();return;}res.setHeader('Content-Type','image/jpeg');res.end(b);});return;
 }
 const file=path.resolve(root,'.'+decodeURIComponent(req.url.split('?')[0]));
 if(!file.startsWith(root+path.sep)){res.writeHead(403).end();return;}
 fs.readFile(file,(e,b)=>{if(e){res.writeHead(404).end();return;}res.setHeader('Content-Type',/\.(m?js)$/.test(file)?'text/javascript':/\.json$/.test(file)?'application/json':/\.wasm$/.test(file)?'application/wasm':'application/octet-stream');res.end(b);});
}).listen(18761,'127.0.0.1');