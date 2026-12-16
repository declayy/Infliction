import { FilesetResolver, FaceLandmarker } from './vendor/mediapipe/vision_bundle.mjs';
const wasmPath=new URL('./vendor/mediapipe/wasm',import.meta.url).href;
const modelPath=new URL('./vendor/mediapipe/face_landmarker.task',import.meta.url).href;
export const EXPRESSION_KEYS=['happy','sad','angry','surprised','blinkLeft','blinkRight','aa','ih','ou','ee','oh'];
export const FACE_MORPHS=[
  'browDownLeft','browDownRight','browInnerUp','browOuterUpLeft','browOuterUpRight',
  'cheekPuff','cheekSquintLeft','cheekSquintRight','eyeBlinkLeft','eyeBlinkRight',
  'eyeLookDownLeft','eyeLookDownRight','eyeLookInLeft','eyeLookInRight','eyeLookOutLeft','eyeLookOutRight',
  'eyeLookUpLeft','eyeLookUpRight','eyeSquintLeft','eyeSquintRight','eyeWideLeft','eyeWideRight',
  'jawForward','jawLeft','jawOpen','jawRight','mouthClose','mouthDimpleLeft','mouthDimpleRight',
  'mouthFrownLeft','mouthFrownRight','mouthFunnel','mouthLeft','mouthLowerDownLeft','mouthLowerDownRight',
  'mouthPressLeft','mouthPressRight','mouthPucker','mouthRight','mouthRollLower','mouthRollUpper',
  'mouthShrugLower','mouthShrugUpper','mouthSmileLeft','mouthSmileRight','mouthStretchLeft','mouthStretchRight',
  'mouthUpperUpLeft','mouthUpperUpRight','noseSneerLeft','noseSneerRight','tongueOut'
];
export async function createExpressionLandmarker(runningMode) {
  const fileset=await FilesetResolver.forVisionTasks(wasmPath);
  return FaceLandmarker.createFromOptions(fileset,{
    baseOptions:{modelAssetPath:modelPath,delegate:'CPU'},runningMode,numFaces:1,outputFaceBlendshapes:true
  });
}
// Convert measured facial action coefficients to the available VRM presets.
export function expressionFromFace(result,poseImage=null,aspect=1) {
  if(poseImage) {
    const face=result?.faceLandmarks?.[0]?.[1], nose=poseImage[0];
    if(!face||!nose||![face.x,face.y,nose.x,nose.y,aspect].every(Number.isFinite)||(nose.visibility??1)<.45 ||
      Math.hypot((face.x-nose.x)*aspect,face.y-nose.y)>.15) return null;
  }
  const categories=result?.faceBlendshapes?.[0]?.categories;
  if(!Array.isArray(categories)||!categories.length) return null;
  const scores=new Map(categories.filter(c=>typeof c.categoryName==='string' && Number.isFinite(c.score))
    .map(c=>[c.categoryName,Math.max(0,Math.min(1,c.score))]));
  if(!scores.size)return null;
  const s=name=>scores.get(name)||0, avg=(a,b)=>(s(a)+s(b))/2;
  const clamp=n=>Math.max(0,Math.min(1,n));
  const smile=avg('mouthSmileLeft','mouthSmileRight');
  const frown=avg('mouthFrownLeft','mouthFrownRight');
  const browDown=avg('browDownLeft','browDownRight'), jaw=s('jawOpen');
  const pucker=Math.max(s('mouthPucker'),s('mouthFunnel'));
  const stretch=avg('mouthStretchLeft','mouthStretchRight');
  return {
    happy:clamp(smile*1.25),sad:clamp(frown*1.2+s('browInnerUp')*.3),
    angry:clamp(browDown*.8+avg('mouthPressLeft','mouthPressRight')*.25),
    surprised:clamp(s('browInnerUp')*.5+avg('eyeWideLeft','eyeWideRight')*.45+jaw*.3),
    blinkLeft:s('eyeBlinkLeft'),blinkRight:s('eyeBlinkRight'),
    aa:clamp(jaw*(1-pucker)*(1-stretch)),ih:clamp(jaw*stretch*.6),
    ou:clamp(s('mouthPucker')*(1-jaw*.5)),ee:clamp(stretch*(1-pucker)),
    oh:clamp(s('mouthFunnel')*(.5+jaw*.5))
  };
}
export function interpolateExpressions(a,b,t) {
  if(!a&&!b)return null;
  const clamp=n=>Math.max(0,Math.min(1,Number(n)||0));
  return Object.fromEntries(EXPRESSION_KEYS.map(key=>[key,clamp(a?.[key])*(1-t)+clamp(b?.[key])*t]));
}
export function faceMorphsFromResult(result) {
  const categories=result?.faceBlendshapes?.[0]?.categories;
  if(!Array.isArray(categories))return null;
  const out={};
  for(const item of categories) if(FACE_MORPHS.includes(item.categoryName) && Number.isFinite(item.score))
    out[item.categoryName]=Math.max(0,Math.min(1,item.score));
  return Object.keys(out).length?out:null;
}
export function interpolateFaceMorphs(a,b,t) {
  if(!a&&!b)return null;
  const clamp=n=>Math.max(0,Math.min(1,Number(n)||0));
  return Object.fromEntries([...new Set([...Object.keys(a||{}),...Object.keys(b||{})])]
    .map(key=>[key,clamp(a?.[key])*(1-t)+clamp(b?.[key])*t]));
}
