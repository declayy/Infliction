import {createLandmarker} from './pose_capture.js';
import {FABRIC_SIZE,encodeFabric} from './fabric_texture.js';

export function referenceGarmentIntent(text) {
  const s=String(text||'');
  if(!/(?:bild|foto|referenz|vorlage|image|photo|picture|reference)/i.test(s) ||
     !/(?:übernimm|uebernimm|nachbauen|nachbilden|nachmachen|replizier|copy|recreate|match|übertrage|uebertrage)/i.test(s)) return null;
  if(/(?:kleid\b|\bdress\b)/i.test(s)) return 'dress';
  if(/(?:rock\b|rocks\b|skirt\b)/i.test(s)) return 'skirt';
  return null;
}
const clamp=(v,a,b)=>Math.max(a,Math.min(b,v));
const median=a=>a.sort((x,y)=>x-y)[Math.floor(a.length/2)];
// Estimate a visible, front-facing garment from horizontal sections in image space.
export function measureSkirt({points,mask,mw,mh,pixels,width,height}) {
  if(!points||!mask||!pixels||!mw||!mh||!width||!height) return null;
  if(![23,24,25,26].every(i=>points[i]&&(points[i].visibility??1)>.65)) return null;
  const hip={x:(points[23].x+points[24].x)/2,y:(points[23].y+points[24].y)/2};
  const knee={x:(points[25].x+points[26].x)/2,y:(points[25].y+points[26].y)/2};
  const dy=knee.y-hip.y, hipWidth=Math.abs(points[23].x-points[24].x);
  if(dy<.045||hipWidth<.025||Math.abs(knee.x-hip.x)>hipWidth*.65) return null;
  const inside=(x,y)=>x>=0&&x<1&&y>=0&&y<1&&mask[Math.floor(y*mh)*mw+Math.floor(x*mw)]>.7;
  const rgb=(x,y)=>{
    if(!inside(x,y)) return null;
    const k=(Math.floor(y*height)*width+Math.floor(x*width))*4;
    return pixels[k+3]>=240?[pixels[k],pixels[k+1],pixels[k+2]]:null;
  };
  const center=t=>hip.x+(knee.x-hip.x)*t;
  const seed=[];
  for(let t=.08;t<=.24;t+=.04) for(let u=-.15;u<=.15;u+=.05) {
    const c=rgb(center(t)+u*hipWidth,hip.y+dy*t);if(c)seed.push(c);
  }
  if(seed.length<8) return null;
  const color=[0,1,2].map(c=>median(seed.map(v=>v[c])));
  const similar=c=>c&&Math.hypot(...c.map((v,i)=>v-color[i]))<65;
  const step=Math.max(1/width,hipWidth/70);
  const widths=[];
  let misses=0;
  for(let t=.08;t<=1.75;t+=.04) {
    const y=hip.y+dy*t,x=center(t);
    if(y>=1) break;
    // A small gap is tolerated for folds and highlights.
    if(!similar(rgb(x,y))) {if(++misses>=3) break;continue;}
    misses=0;
    const extent=sign=>{
      let last=0,gap=0;
      for(let d=step;d<hipWidth*1.7;d+=step) {
        if(similar(rgb(x+sign*d,y))) {last=d;gap=0;} else if(++gap>3) break;
      }
      return last;
    };
    const w=extent(-1)+extent(1);
    if(w<hipWidth*.35||w>hipWidth*3.2) {if(++misses>=3)break;continue;}
    widths.push({t,w});
  }
  if(widths.length<5) return null;
  const base=median(widths.slice(0,3).map(v=>v.w));
  const length=clamp(widths.at(-1).t,.35,1.75);
  const flare=Array.from({length:5},(_,i)=>{
    const t=.08+(length-.08)*i/4;
    const near=widths.filter(v=>Math.abs(v.t-t)<.12);
    return clamp((near.length?median(near.map(v=>v.w)):base)/base,1,2.8);
  });
  const swatch=new Uint8Array(FABRIC_SIZE*FABRIC_SIZE*3);
  for(let row=0;row<FABRIC_SIZE;row++) {
    const t=.08+(length-.08)*(row+.5)/FABRIC_SIZE;
    const section=widths.reduce((a,b)=>Math.abs(a.t-t)<Math.abs(b.t-t)?a:b);
    for(let col=0;col<FABRIC_SIZE;col++) {
      const x=center(t)+((col+.5)/FABRIC_SIZE-.5)*section.w*.90;
      const c=rgb(x,hip.y+dy*t)||color;
      swatch.set(c,(row*FABRIC_SIZE+col)*3);
    }
  }
  return {length,flare,fabric:encodeFabric(swatch),color:'#'+color.map(v=>Math.round(v).toString(16).padStart(2,'0')).join('')};
}
export async function estimateReferenceGarment(urls,style) {
  if(!['skirt','dress'].includes(style)||!Array.isArray(urls)||!urls.length||urls.length>8) return null;
  const pose=await createLandmarker('IMAGE',{outputSegmentationMasks:true});
  const found=[];
  try {
    for(const url of urls) {
      const match=/^data:image\/(?:png|jpeg|webp);base64,([A-Za-z0-9+/=]+)$/.exec(url);
      if(!match) continue;
      const image=await createImageBitmap(new Blob([Uint8Array.from(atob(match[1]),c=>c.charCodeAt(0))]));
      let result;
      try {
        result=pose.detect(image);
        const mask=result.segmentationMasks?.[0];if(!mask)continue;
        const canvas=document.createElement('canvas'),scale=Math.min(1,768/Math.max(image.width,image.height));
        canvas.width=Math.max(1,Math.round(image.width*scale));canvas.height=Math.max(1,Math.round(image.height*scale));
        const ctx=canvas.getContext('2d',{willReadFrequently:true});ctx.drawImage(image,0,0,canvas.width,canvas.height);
        const fit=measureSkirt({points:result.landmarks?.[0],mask:mask.getAsFloat32Array(),mw:mask.width,mh:mask.height,
          pixels:ctx.getImageData(0,0,canvas.width,canvas.height).data,width:canvas.width,height:canvas.height});
        if(fit) found.push(fit);
      } finally {result?.close();image.close();}
    }
  } finally {pose.close();}
  if(!found.length) return null;
  return {style,length:median(found.map(v=>v.length)),color:found[0].color,fabric:found[0].fabric,
    flare:Array.from({length:5},(_,i)=>median(found.map(v=>v.flare[i])))};
}
