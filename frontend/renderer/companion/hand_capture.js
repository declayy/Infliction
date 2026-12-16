import { FilesetResolver, HandLandmarker } from './vendor/mediapipe/vision_bundle.mjs';
import { expandFingerPose } from './held_pose.js';

const wasmPath=new URL('./vendor/mediapipe/wasm',import.meta.url).href;
const modelPath=new URL('./vendor/mediapipe/hand_landmarker.task',import.meta.url).href;
export async function createHandLandmarker(runningMode) {
  const fileset=await FilesetResolver.forVisionTasks(wasmPath);
  return HandLandmarker.createFromOptions(fileset,{
    baseOptions:{modelAssetPath:modelPath,delegate:'CPU'},runningMode,numHands:2
  });
}
function bend(a,b,c) {
  if(!a||!b||!c) return null;
  const u=[b.x-a.x,b.y-a.y,b.z-a.z],v=[c.x-b.x,c.y-b.y,c.z-b.z];
  const length=Math.hypot(...u)*Math.hypot(...v);
  if(!Number.isFinite(length)||length<1e-8) return null;
  const dot=Math.max(-1,Math.min(1,u.reduce((s,n,i)=>s+n*v[i],0)/length));
  return Math.acos(dot)*180/Math.PI;
}

// Associate hands with body wrists in image space, avoiding mirrored-label ambiguity.
export function fingerBonesFromHands(handResult,poseImage,aspect=1) {
  if(!poseImage || !Number.isFinite(aspect) || aspect<=0) return [];
  const hands=handResult?.landmarks || [], world=handResult?.worldLandmarks || [];
  const pairs=[];
  for(let i=0;i<hands.length;i++) for(const [side,index] of [['left',15],['right',16]]) {
    const wrist=hands[i]?.[0], body=poseImage[index];
    if(!wrist||!body||(body.visibility??1)<.45) continue;
    const distance=Math.hypot((wrist.x-body.x)*aspect,wrist.y-body.y);
    if(Number.isFinite(distance)&&distance<.18) pairs.push({i,side,distance});
  }
  pairs.sort((a,b)=>a.distance-b.distance);
  const usedHands=new Set(),usedSides=new Set(),bones=[];
  for(const {i,side} of pairs) {
    if(usedHands.has(i)||usedSides.has(side)||!world[i]?.length) continue;
    usedHands.add(i);usedSides.add(side);
    const points=world[i];
    for(const [finger,start] of [['thumb',1],['index',5],['middle',9],['ring',13],['little',17]]) {
      const joints=finger==='thumb'?[0,1,2]:[0,1,2];
      const limits=finger==='thumb'?[45,60,65]:[75,100,75];
      const template=expandFingerPose({[side]:{[finger]:1}});
      for(const j of joints) {
        const from=j===0?0:start+j-1, joint=start+j, next=start+j+1;
        const angle=bend(points[from],points[joint],points[next]);
        if(angle===null) continue;
        const curl=Math.min(1,Math.max(0,angle/limits[j]));
        const base=template[j];
        bones.push({...base,x:0,y:base.y*curl,z:base.z*curl,blend:1});
      }
    }
  }
  return bones;
}
