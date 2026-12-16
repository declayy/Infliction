import {createLandmarker} from './pose_capture.js';
import {createFaceLandmarker} from './reference_face.js';
import {sampleFaceSkin} from './skin_tone.js';

const clamp=(n,lo,hi)=>Math.max(lo,Math.min(hi,n));
const hex=rgb=>'#'+rgb.map(v=>Math.round(clamp(v,0,255)).toString(16).padStart(2,'0')).join('');
export function clothingColorIntent(text) {
  return /(?:kleidung|kleider|outfit|clothes|clothing|garment)/i.test(text) &&
    /(?:farb|color|colour)/i.test(text) &&
    /(?:bild|referenz|vorlage|image|photo|picture|reference)/i.test(text);
}
export function garmentRegion(name) {
  const n=String(name||'').toLowerCase();
  if(/skin|body|face|hair|eye|nail|underwear|bra\b|skin|haut/.test(n)) return null;
  if(/shoe|boot|sneaker|footwear|schuh|stiefel/.test(n)) return 'feet';
  if(/trouser|pants|jeans|skirt|shorts|hose|rock\b|leggings/.test(n)) return 'lower';
  if(/shirt|jacket|coat|hoodie|sweater|blouse|dress|bluse|jacke|pullover|kleid|mantel/.test(n)) return 'upper';
  return null;
}
// Quantized dominant color, excluding pixels close to the observed face color.
export function dominantFabricColor(samples,skin) {
  if(!Array.isArray(skin)||skin.length!==3) return null;
  const bins=new Map();
  for(const rgb of samples) {
    if(!Array.isArray(rgb)||rgb.length!==3||!rgb.every(Number.isFinite)) continue;
    if(Math.hypot(...rgb.map((v,i)=>v-skin[i]))<55) continue;
    const key=rgb.map(v=>Math.floor(clamp(v,0,255)/32)).join(',');
    const bin=bins.get(key)||[];bin.push(rgb);bins.set(key,bin);
  }
  const ranked=[...bins.values()].sort((a,b)=>b.length-a.length);
  if(!ranked.length||ranked[0].length<12||ranked[0].length<samples.length*.18) return null;
  return {rgb:[0,1,2].map(c=>ranked[0].reduce((sum,p)=>sum+p[c],0)/ranked[0].length),support:ranked[0].length};
}
// Pose face landmarks provide a fallback for profiles where face mesh detection fails.
function samplePoseFaceColor(image,result) {
  const points=result.landmarks?.[0], mask=result.segmentationMasks?.[0];
  if(!points||!mask) return null;
  const canvas=document.createElement('canvas'), scale=Math.min(1,768/Math.max(image.width,image.height));
  canvas.width=Math.max(1,Math.round(image.width*scale));canvas.height=Math.max(1,Math.round(image.height*scale));
  const ctx=canvas.getContext('2d',{willReadFrequently:true});ctx.drawImage(image,0,0,canvas.width,canvas.height);
  const pixels=ctx.getImageData(0,0,canvas.width,canvas.height).data, confidence=mask.getAsFloat32Array();
  const values=[];
  for(const id of [0,1,2,3,4,5,6,9,10]) {
    const p=points[id];
    if(!p||(p.visibility??1)<.65||p.x<0||p.x>=1||p.y<0||p.y>=1) continue;
    if(confidence[Math.floor(p.y*mask.height)*mask.width+Math.floor(p.x*mask.width)]<.8) continue;
    const k=(Math.floor(p.y*canvas.height)*canvas.width+Math.floor(p.x*canvas.width))*4;
    if(pixels[k+3]>=240) values.push([pixels[k],pixels[k+1],pixels[k+2]]);
  }
  if(values.length<3) return null;
  return [0,1,2].map(c=>values.map(v=>v[c]).sort((a,b)=>a-b)[Math.floor(values.length/2)]);
}
function sampleRegions(image,result) {
  const p=result.landmarks?.[0], mask=result.segmentationMasks?.[0];
  if(!p||!mask) return {};
  const data=mask.getAsFloat32Array(), mw=mask.width,mh=mask.height;
  const canvas=document.createElement('canvas'), scale=Math.min(1,768/Math.max(image.width,image.height));
  canvas.width=Math.max(1,Math.round(image.width*scale));canvas.height=Math.max(1,Math.round(image.height*scale));
  const ctx=canvas.getContext('2d',{willReadFrequently:true});ctx.drawImage(image,0,0,canvas.width,canvas.height);
  const pixels=ctx.getImageData(0,0,canvas.width,canvas.height).data;
  const point=i=>p[i]&&(p[i].visibility??1)>.65?p[i]:null;
  const regions={};
  function sample(name,a,b,c,d) {
    if(![a,b,c,d].every(Boolean)) return;
    const values=[];
    for(let v=.12;v<=.88;v+=.04) for(let u=.16;u<=.84;u+=.04) {
      const x=(a.x*(1-u)+b.x*u)*(1-v)+(c.x*(1-u)+d.x*u)*v;
      const y=(a.y*(1-u)+b.y*u)*(1-v)+(c.y*(1-u)+d.y*u)*v;
      if(x<0||x>=1||y<0||y>=1) continue;
      if(data[Math.floor(y*mh)*mw+Math.floor(x*mw)]<.8) continue;
      const k=(Math.floor(y*canvas.height)*canvas.width+Math.floor(x*canvas.width))*4;
      if(pixels[k+3]>=240) values.push([pixels[k],pixels[k+1],pixels[k+2]]);
    }
    regions[name]=values;
  }
  sample('upper',point(11),point(12),point(23),point(24));
  sample('lower',point(23),point(24),point(25),point(26));
  for(const side of [[27,29,31],[28,30,32]]) {
    const [ankle,heel,toe]=side.map(point);
    if(!ankle||!heel||!toe) continue;
    // Sample a small triangle inside the foot silhouette.
    const blend=(a,b,t)=>({x:a.x*(1-t)+b.x*t,y:a.y*(1-t)+b.y*t});
    sample('foot'+side[0],ankle,blend(ankle,toe,.3),heel,toe);
  }
  return regions;
}
export async function estimateClothingColors(urls,materials) {
  if(!Array.isArray(urls)||!urls.length||urls.length>8) return {};
  const pose=await createLandmarker('IMAGE',{outputSegmentationMasks:true});
  let face;
  const results={upper:[],lower:[],feet:[]};
  try {
    face=await createFaceLandmarker();
    for(const url of urls) {
      const match=/^data:image\/(?:png|jpeg|webp);base64,([A-Za-z0-9+/=]+)$/.exec(url);
      if(!match) continue;
      const image=await createImageBitmap(new Blob([Uint8Array.from(atob(match[1]),c=>c.charCodeAt(0))]));
      let result;
      try {
        result=pose.detect(image);
        const skin=sampleFaceSkin(image,face.detect(image).faceLandmarks?.[0]) || samplePoseFaceColor(image,result);
        if(!skin) continue;
        const regions=sampleRegions(image,result);
        for(const [name,samples] of Object.entries(regions)) {
          const color=dominantFabricColor(samples,skin);
          if(color) results[name.startsWith('foot')?'feet':name].push(color);
        }
      } finally {result?.close();image.close();}
    }
  } finally {pose.close();face?.close();}
  const out={};
  for(const name of materials||[]) {
    const region=garmentRegion(name), candidates=results[region];
    if(!candidates?.length) continue;
    const best=candidates.sort((a,b)=>b.support-a.support)[0];
    out[name]=hex(best.rgb);
  }
  return out;
}
