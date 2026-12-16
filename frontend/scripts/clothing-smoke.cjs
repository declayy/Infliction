const http=require('node:http'),fs=require('node:fs'),path=require('node:path');
const root=path.resolve(__dirname,'../renderer');
http.createServer((req,res)=>{
 if(req.url==='/test'){
  res.setHeader('Content-Type','text/html');
  res.end(`<body>starting<script type="module">
  try {
   const {estimateClothingColors}=await import('/companion/reference_clothing.js');
   const sample=await fetch('/sample');
   if(!sample.ok)throw Error('Set INFLICTION_CLOTHING_TEST_IMAGE to a full-body portrait.');
   const blob=await sample.blob();
   const data=await new Promise(resolve=>{const r=new FileReader();r.onload=()=>resolve(r.result);r.readAsDataURL(blob);});
   const colors=await estimateClothingColors([data],['Shirt','Pants','BodySkin']);
   if(!/^#[0-9a-f]{6}$/.test(colors.Shirt||'')||colors.BodySkin){
    const {createFaceLandmarker}=await import('/companion/reference_face.js');
    const {createLandmarker}=await import('/companion/pose_capture.js');
    const {sampleFaceSkin}=await import('/companion/skin_tone.js');
    const im=await createImageBitmap(blob), f=await createFaceLandmarker(), p=await createLandmarker('IMAGE',{outputSegmentationMasks:true});
    const fr=f.detect(im), pr=p.detect(im);
    const diag={colors,faces:fr.faceLandmarks.length,skin:sampleFaceSkin(im,fr.faceLandmarks[0]),poses:pr.landmarks.length,masks:pr.segmentationMasks?.length};
    pr.close();f.close();p.close();im.close();throw Error(JSON.stringify(diag));
   }
   document.body.textContent='ANATOMY_OK reference clothing '+JSON.stringify(colors);
  }catch(e){document.body.textContent='ANATOMY_ERROR '+(e.stack||e);}
  <\/script>`);return;
 }
 if(req.url==='/sample'){
  if(!process.env.INFLICTION_CLOTHING_TEST_IMAGE){res.writeHead(404).end();return;}
  fs.readFile(process.env.INFLICTION_CLOTHING_TEST_IMAGE,(err,b)=>{if(err){res.writeHead(404).end();return;}res.setHeader('Content-Type','image/jpeg');res.end(b);});return;
 }
 const file=path.resolve(root,'.'+decodeURIComponent(req.url.split('?')[0]));
 if(!file.startsWith(root+path.sep)){res.writeHead(403).end();return;}
 fs.readFile(file,(err,b)=>{
  if(err){res.writeHead(404).end();return;}
  res.setHeader('Content-Type',/\.(m?js)$/.test(file)?'text/javascript':/\.wasm$/.test(file)?'application/wasm':'application/octet-stream');res.end(b);
 });
}).listen(18761,'127.0.0.1');
