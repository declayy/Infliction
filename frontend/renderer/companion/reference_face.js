import { FilesetResolver, FaceLandmarker } from './vendor/mediapipe/vision_bundle.mjs';

const wasmPath = new URL('./vendor/mediapipe/wasm', import.meta.url).href;
const modelPath = new URL('./vendor/mediapipe/face_landmarker.task', import.meta.url).href;
const bounded = value => Math.round(Math.max(-0.45, Math.min(0.45, value)) * 100) / 100 || 0;

// Project measurements onto the eye line to reduce the effect of image roll.
// These are starting values for Ara modifiers, not a reconstruction of facial geometry.
export function estimateFace(points, width, height) {
  const ids = [10, 152, 234, 454, 33, 133, 362, 263, 98, 327, 61, 291, 1];
  if (!Array.isArray(points) || !width || !height || !ids.every(i =>
    points[i] && Number.isFinite(points[i].x) && Number.isFinite(points[i].y))) return null;
  const p = i => ({ x:points[i].x * width, y:points[i].y * height });
  const a = p(33), b = p(263), dx = b.x - a.x, dy = b.y - a.y;
  const span = Math.hypot(dx, dy);
  if (span < 12) return null;
  const u = { x:dx/span, y:dy/span }, v = { x:-u.y, y:u.x };
  const distance = (i, j, axis) => Math.abs((p(i).x-p(j).x)*axis.x + (p(i).y-p(j).y)*axis.y);
  const faceWidth = distance(234, 454, u), faceHeight = distance(10, 152, v);
  if (faceWidth < 20 || faceHeight < 25) return null;
  const nose = p(1), left = p(234), right = p(454);
  const leftN = Math.hypot(nose.x-left.x, nose.y-left.y), rightN = Math.hypot(nose.x-right.x, nose.y-right.y);
  if (Math.min(leftN, rightN) / Math.max(leftN, rightN) < 0.58) return null;
  const eye = (distance(33,133,u) + distance(362,263,u)) / 2 / faceWidth;
  const noseWidth = distance(98,327,u) / faceWidth;
  const mouthWidth = distance(61,291,u) / faceWidth;
  const aspect = faceWidth / faceHeight;
  return {
    modifiers: {
      'head/head-scale-horiz':bounded((aspect - 0.72) * 1.8),
      'eyes/eye-scale':bounded((eye - 0.19) * 3),
      'nose/nose-scale-horiz':bounded((noseWidth - 0.25) * 2.5),
      'mouth/mouth-scale-horiz':bounded((mouthWidth - 0.38) * 2.5),
    },
    ratios:{ faceWidthToHeight:+aspect.toFixed(2), eyeWidthToFace:+eye.toFixed(2),
      noseWidthToFace:+noseWidth.toFixed(2), mouthWidthToFace:+mouthWidth.toFixed(2) }
  };
}

// Measure a near-profile silhouette in the face's own upright coordinate
// system. Frontal faces cannot provide reliable projection measurements.
export function estimateFaceProfile(points, width, height) {
  const ids=[10,152,33,263,1,13,14];
  if(!Array.isArray(points)||!width||!height||!ids.every(i=>points[i] &&
    Number.isFinite(points[i].x)&&Number.isFinite(points[i].y))) return null;
  const p=i=>[points[i].x*width,points[i].y*height], top=p(10), bottom=p(152);
  const axis=[bottom[0]-top[0],bottom[1]-top[1]], size=Math.hypot(...axis);
  if(size<35) return null;
  const up=axis.map(v=>v/size), across=[-up[1],up[0]];
  const local=i=>{const d=[p(i)[0]-top[0],p(i)[1]-top[1]];
    return [d[0]*across[0]+d[1]*across[1],(d[0]*up[0]+d[1]*up[1])/size];};
  if(Math.hypot(p(33)[0]-p(263)[0],p(33)[1]-p(263)[1])/size>.68) return null;
  const nose=local(1), upper=local(13), lower=local(14);
  if(nose[1]<.3||nose[1]>.8||Math.abs(nose[0])/size<.06) return null;
  const sign=Math.sign(nose[0]);
  const lip=[(upper[0]+lower[0])/2,(upper[1]+lower[1])/2];
  if(lip[1]<=nose[1] || lip[1]>=.93) return null;
  return {
    noseProjection:sign*nose[0]/size,
    lipsProjection:sign*lip[0]/size,
    chinProjection:-sign*lip[0]/lip[1]/size
  };
}

// Start values for a new Ara character when no existing mesh is available
// for direct comparison. The neutral values are approximate.
export function profileCharacterEstimate(profile) {
  if(!profile) return null;
  return {modifiers:{
    'nose/nose-scale-depth':bounded((profile.noseProjection-.08)*5),
    'mouth/mouth-trans:backward|forward':bounded((profile.lipsProjection-.025)*8),
    'chin/chin-prominent':bounded((profile.chinProjection+.04)*6)
  },ratios:{...profile}};
}

export async function createFaceLandmarker() {
  const fileset = await FilesetResolver.forVisionTasks(wasmPath);
  return FaceLandmarker.createFromOptions(fileset, {
    baseOptions:{ modelAssetPath:modelPath, delegate:'CPU' }, runningMode:'IMAGE', numFaces:1,
    minFaceDetectionConfidence:0.5, minFacePresenceConfidence:0.5
  });
}

export async function analyzeFace(image, existingTask) {
  const task = existingTask || await createFaceLandmarker();
  try {
    const points=task.detect(image).faceLandmarks?.[0];
    return profileCharacterEstimate(estimateFaceProfile(points,image.width,image.height))
      || estimateFace(points,image.width,image.height);
  }
  finally { if (!existingTask) task.close(); }
}
