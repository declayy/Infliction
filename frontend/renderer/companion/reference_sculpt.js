import {createLandmarker} from './pose_capture.js';
import {createFaceLandmarker, estimateFace, estimateFaceProfile} from './reference_face.js';

const median = values => {
  const sorted=[...values].sort((a,b)=>a-b), n=sorted.length;
  return n%2 ? sorted[(n-1)/2] : (sorted[n/2-1]+sorted[n/2])/2;
};
const clamp = (v,min,max) => Math.max(min,Math.min(max,v));

// Widths are measured perpendicular to the visible torso or limb in the
// segmentation mask. Reject sections that run into another body part.
export function measureBodyWidths(points, mask, maskWidth, maskHeight, imageWidth, imageHeight, profile=false) {
  if (!points || !mask || !maskWidth || !maskHeight || !imageWidth || !imageHeight) return {};
  const aspect=imageWidth/imageHeight;
  const visible=i=>points[i] && (points[i].visibility ?? 1)>=.65;
  if (![11,12,23,24].every(visible)) return {};
  const p=i=>[points[i].x*aspect,points[i].y];
  const mid=(a,b)=>[(a[0]+b[0])/2,(a[1]+b[1])/2];
  const shoulders=mid(p(11),p(12)), hips=mid(p(23),p(24));
  const axis=[hips[0]-shoulders[0],hips[1]-shoulders[1]], torso=Math.hypot(...axis);
  if (torso<.05 || (!profile && Math.abs(points[11].z-points[12].z) > .6*Math.hypot(p(11)[0]-p(12)[0],p(11)[1]-p(12)[1]))) return {};
  const sample=(center, direction, limit) => {
    const length=Math.hypot(...direction);
    if (length<1e-5) return null;
    const normal=[-direction[1]/length,direction[0]/length];
    const occupied=(x,y)=>{
      const u=Math.floor(x/aspect*maskWidth), v=Math.floor(y*maskHeight);
      return u>=0 && u<maskWidth && v>=0 && v<maskHeight && mask[v*maskWidth+u]>.55;
    };
    if (!occupied(...center)) return null;
    const step=1/Math.max(maskHeight,200);
    const extent=sign=>{
      let n=0;
      while (n<limit && occupied(center[0]+normal[0]*n*sign,center[1]+normal[1]*n*sign)) n+=step;
      return n>=limit ? null : n;
    };
    const a=extent(-1), b=extent(1);
    return a === null || b === null || a+b<step*3 ? null : a+b;
  };
  const result={};
  for (const [name,t] of [['chest',.23],['waist',.62],['hips',.94]]) {
    const c=[shoulders[0]+axis[0]*t,shoulders[1]+axis[1]*t];
    const width=sample(c,axis,torso*.9);
    if (width) result[name+(profile ? 'Depth' : 'Width')]=width/torso;
  }
  if (profile) return result;
  result.shoulderWidth=Math.hypot(p(11)[0]-p(12)[0],p(11)[1]-p(12)[1])/torso;
  for (const [name,a,b] of [['leftUpperArm',11,13],['rightUpperArm',12,14],
    ['leftForearm',13,15],['rightForearm',14,16],['leftThigh',23,25],['rightThigh',24,26],
    ['leftCalf',25,27],['rightCalf',26,28]]) {
    if (!visible(a) || !visible(b)) continue;
    const start=p(a), end=p(b), width=sample(mid(start,end),[end[0]-start[0],end[1]-start[1]],torso*.3);
    if (width) result[name+'Thickness']=width/torso;
  }
  return result;
}

// Side views provide silhouette depth. World landmarks distinguish a profile
// from a frontal image before the same mask measurements are interpreted.
export function measureBodyDepths(points, world, mask, mw, mh, iw, ih) {
  if (!world?.[11] || !world?.[12] || !points?.[11] || !points?.[12]) return {};
  const dx=world[11].x-world[12].x, dz=world[11].z-world[12].z;
  if (![dx,dz].every(Number.isFinite) || Math.abs(dz)<Math.abs(dx)*1.5 || Math.abs(dz)<.05) return {};
  // Widths measured in the image plane of a profile correspond to depth.
  // Unlike the frontal estimator, the profile may have very close shoulders.
  return measureBodyWidths(points, mask, mw, mh, iw, ih, true);
}

export async function analyzeSculptImages(dataUrls) {
  let pose, face;
  const samples=[];
  try {
    try { pose=await createLandmarker('IMAGE',{outputSegmentationMasks:true}); } catch (_) {}
    try { face=await createFaceLandmarker(); } catch (_) {}
    if (!pose && !face) throw new Error('Lokale Bilderkennung nicht verfügbar.');
    for (const url of dataUrls) {
      const match=/^data:image\/(?:png|jpeg|webp);base64,([A-Za-z0-9+/=]+)$/.exec(url);
      if (!match) throw new Error('Ungültiges Referenzbild.');
      const image=await createImageBitmap(new Blob([Uint8Array.from(atob(match[1]),c=>c.charCodeAt(0))]));
      let masks=[];
      try {
        const values={};
        if (pose) {
          const result=pose.detect(image); masks=result.segmentationMasks || [];
          if (masks[0]) {
            const mask=masks[0].getAsFloat32Array(), args=[mask,masks[0].width,masks[0].height,image.width,image.height];
            const depths=measureBodyDepths(result.landmarks?.[0],result.worldLandmarks?.[0],...args);
            Object.assign(values,Object.keys(depths).length ? depths : measureBodyWidths(result.landmarks?.[0],...args));
          }
        }
        if (face) {
          const points=face.detect(image).faceLandmarks?.[0];
          const profile=estimateFaceProfile(points,image.width,image.height);
          const measured=profile ? null : estimateFace(points,image.width,image.height);
          if (profile) Object.assign(values,profile);
          else if (measured) {
            values.noseWidth=measured.ratios.noseWidthToFace;
            values.lipsWidth=measured.ratios.mouthWidthToFace;
            values.cheeksWidth=measured.ratios.faceWidthToHeight;
          }
        }
        samples.push(values);
      } finally { masks.forEach(mask=>mask.close()); image.close(); }
    }
    const keys=new Set(samples.flatMap(s=>Object.keys(s))), result={};
    for (const key of keys) result[key]=median(samples.map(s=>s[key]).filter(Number.isFinite));
    return result;
  } finally { pose?.close(); face?.close(); }
}

// Compare the current avatar render and reference with the same detector.
// Widths and profile projections are fitted only when measured in the reference.
export function sculptFromMeasurements(target, current, previous, supported) {
  const mapping={chestDepth:['chest','depth'],waistDepth:['waist','depth'],hipsDepth:['hips','depth'],
    chestWidth:['chest','width'],waistWidth:['waist','width'],hipsWidth:['hips','width'],
    shoulderWidth:['shoulders','width'],noseWidth:['nose','width'],lipsWidth:['lips','width'],
    cheeksWidth:['cheeks','width']};
  for (const side of ['left','right']) for (const part of ['UpperArm','Forearm','Thigh','Calf'])
    mapping[side+part+'Thickness']=[side+part,'thickness'];
  const regions={};
  for (const [key,[region,field]] of Object.entries(mapping)) {
    if (!supported.includes(region) || !(target[key]>0) || !(current[key]>0)) continue;
    const delta=clamp((target[key]/current[key]-1)*2.5,-.65,.65);
    if (Math.abs(delta)<.025) continue;
    regions[region]={...regions[region],[field]:clamp((previous?.[region]?.[field] || 0)+delta,-1,1)};
  }
  for (const [key,region] of [['noseProjection','nose'],['lipsProjection','lips'],['chinProjection','jaw']]) {
    if(!supported.includes(region)||!Number.isFinite(target[key])||!Number.isFinite(current[key])) continue;
    const delta=clamp((target[key]-current[key])*18,-.65,.65);
    if(Math.abs(delta)<.025) continue;
    regions[region]={...regions[region],front:clamp((previous?.[region]?.front || 0)+delta,-1,1)};
  }
  return Object.keys(regions).length ? {regions} : null;
}
