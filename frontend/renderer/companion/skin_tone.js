import * as THREE from './js/three.module.js';

const median=values=>{const a=[...values].sort((x,y)=>x-y), n=a.length;
  return n%2?a[(n-1)/2]:(a[n/2-1]+a[n/2])/2;};
const hex=rgb=>'#'+rgb.map(v=>Math.round(Math.max(0,Math.min(255,v))).toString(16).padStart(2,'0')).join('');
export function combineSkinSamples(samples) {
  const valid=samples.filter(v=>Array.isArray(v)&&v.length===3&&v.every(n=>Number.isFinite(n)&&n>=0&&n<=255));
  return valid.length ? hex([0,1,2].map(c=>median(valid.map(v=>v[c])))) : null;
}

// Sample small regions of the visible cheeks and forehead.
export function sampleFaceSkin(image,points) {
  if(!points || ![10,234,454].every(i=>Number.isFinite(points[i]?.x)&&Number.isFinite(points[i]?.y))) return null;
  const width=image.width,height=image.height;
  const span=Math.hypot((points[234].x-points[454].x)*width,(points[234].y-points[454].y)*height);
  if(span<35) return null;
  const canvas=document.createElement('canvas'), scale=Math.min(1,768/Math.max(width,height));
  canvas.width=Math.round(width*scale);canvas.height=Math.round(height*scale);
  const ctx=canvas.getContext('2d',{willReadFrequently:true});ctx.drawImage(image,0,0,canvas.width,canvas.height);
  const radius=Math.max(2,Math.round(span*scale*.022)), samples=[];
  for(const id of [50,101,205,280,330,425,151]) {
    const p=points[id]; if(!Number.isFinite(p?.x)||!Number.isFinite(p?.y)) continue;
    const x=Math.round(p.x*canvas.width),y=Math.round(p.y*canvas.height);
    if(x-radius<0||y-radius<0||x+radius>=canvas.width||y+radius>=canvas.height) continue;
    const data=ctx.getImageData(x-radius,y-radius,radius*2+1,radius*2+1).data, channels=[[],[],[]];
    for(let i=0;i<data.length;i+=4) {
      const max=Math.max(data[i],data[i+1],data[i+2]), min=Math.min(data[i],data[i+1],data[i+2]);
      if(data[i+3]<240 || max>248 || max<18 || max-min>110) continue;
      for(let c=0;c<3;c++) channels[c].push(data[i+c]);
    }
    if(channels[0].length>=8) samples.push(channels.map(median));
  }
  return samples.length>=2 ? [0,1,2].map(c=>median(samples.map(v=>v[c]))) : null;
}

export async function estimateReferenceSkinTone(urls) {
  if(!Array.isArray(urls)||!urls.length||urls.length>8) return null;
  const {createFaceLandmarker}=await import('./reference_face.js');
  const task=await createFaceLandmarker(), samples=[];
  try {
    for(const url of urls) {
      const match=/^data:image\/(?:png|jpeg|webp);base64,([A-Za-z0-9+/=]+)$/.exec(url);
      if(!match) continue;
      const image=await createImageBitmap(new Blob([Uint8Array.from(atob(match[1]),c=>c.charCodeAt(0))]));
      try {const value=sampleFaceSkin(image,task.detect(image).faceLandmarks?.[0]); if(value) samples.push(value);}
      finally {image.close();}
    }
    return combineSkinSamples(samples);
  } finally {task.close();}
}

function isSkinMaterial(name) {
  return /skin|body|face|flesh/i.test(name) &&
    !/hair|eye|brow|lash|mouth|lip|teeth|tongue|cloth|detail|blush|makeup|tattoo/i.test(name);
}

// Match the diffuse color at sampled skin UVs, retaining the original texture.
export function createSkinToneController(root,headBone) {
  const records=new Map();
  root.traverse(mesh=>{
    if(!mesh.isMesh || !mesh.geometry?.attributes.uv) return;
    for(const mat of [mesh.material].flat()) {
      if(!mat?.color || !isSkinMaterial(mat.name||'') || records.has(mat)) continue;
      records.set(mat,{mesh,original:mat.color.clone(),sample:null});
    }
  });
  function sample(mat,record) {
    if(record.sample) return record.sample;
    const texture=mat.map;
    if(!texture) return record.sample=new THREE.Color(1,1,1);
    const image=texture.image;
    if(!image?.width||!image?.height) throw new Error('Hauttextur kann nicht ausgewertet werden.');
    const canvas=document.createElement('canvas'), factor=Math.min(1,1024/Math.max(image.width,image.height));
    canvas.width=Math.max(1,Math.round(image.width*factor));canvas.height=Math.max(1,Math.round(image.height*factor));
    const ctx=canvas.getContext('2d',{willReadFrequently:true});ctx.drawImage(image,0,0,canvas.width,canvas.height);
    const pixels=ctx.getImageData(0,0,canvas.width,canvas.height).data;
    const mesh=record.mesh, uv=mesh.geometry.attributes.uv, si=mesh.geometry.attributes.skinIndex, sw=mesh.geometry.attributes.skinWeight;
    const headIndex=mesh.skeleton?.bones.indexOf(headBone) ?? -1, channels=[[],[],[]];
    texture.updateMatrix();
    const stride=Math.max(1,Math.floor(uv.count/3000));
    const collect=onlyHead=>{
      for(let i=0;i<uv.count;i+=stride) {
        if(onlyHead && si && sw && headIndex>=0) {
          let weight=0;for(let j=0;j<4;j++) if(si.getComponent(i,j)===headIndex) weight+=sw.getComponent(i,j);
          if(weight<.55) continue;
        }
        const p=texture.transformUv(new THREE.Vector2(uv.getX(i),uv.getY(i)));
        const x=Math.min(canvas.width-1,Math.max(0,Math.floor(p.x*canvas.width)));
        const y=Math.min(canvas.height-1,Math.max(0,Math.floor(p.y*canvas.height)));
        const k=(y*canvas.width+x)*4;
        if(pixels[k+3]<240) continue;
        const color=new THREE.Color().setRGB(pixels[k]/255,pixels[k+1]/255,pixels[k+2]/255,
          texture.colorSpace===THREE.SRGBColorSpace ? THREE.SRGBColorSpace : THREE.LinearSRGBColorSpace);
        channels[0].push(color.r);channels[1].push(color.g);channels[2].push(color.b);
      }
    };
    collect(true);if(channels[0].length<8){channels.forEach(a=>a.length=0);collect(false);}
    if(!channels[0].length) throw new Error('Keine Hauttexturproben verfügbar.');
    return record.sample=new THREE.Color(...channels.map(median));
  }
  return {
    available:records.size>0,
    apply(tone) {
      if(tone===null) {for(const [mat,r] of records) mat.color.copy(r.original);return !!records.size;}
      if(!/^#[0-9a-f]{6}$/i.test(tone||'')||!records.size) return false;
      const desired=new THREE.Color(tone), changes=[];
      for(const [mat,r] of records) {
        const base=sample(mat,r);
        changes.push([mat,[desired.r/Math.max(.005,base.r),desired.g/Math.max(.005,base.g),desired.b/Math.max(.005,base.b)]]);
      }
      for(const [mat,values] of changes) mat.color.setRGB(...values.map(v=>Math.min(8,v)));
      return true;
    }
  };
}
