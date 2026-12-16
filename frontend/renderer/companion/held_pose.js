export const POSE_BONES = new Set([
  'Hips','Spine','Chest','UpperChest','Neck','Head','LeftShoulder','RightShoulder',
  'LeftUpperArm','RightUpperArm','LeftLowerArm','RightLowerArm','LeftHand','RightHand',
  'LeftIndexDistal','LeftIndexIntermediate','LeftIndexProximal','RightIndexDistal','RightIndexIntermediate','RightIndexProximal',
  'LeftThumbDistal','LeftThumbIntermediate','LeftThumbProximal','RightThumbDistal','RightThumbIntermediate','RightThumbProximal',
  'LeftUpperLeg','RightUpperLeg','LeftLowerLeg','RightLowerLeg','LeftFoot','RightFoot','LeftToes','RightToes'
]);
for (const side of ['Left','Right']) {
  for (const finger of ['Thumb','Index','Middle','Ring','Little']) {
    for (const joint of finger === 'Thumb' ? ['Metacarpal','Proximal','Distal'] : ['Proximal','Intermediate','Distal'])
      POSE_BONES.add(side+finger+joint);
  }
}
export function canonicalPoseBone(name) {
  // Older prompts used the VRM 0 thumb intermediate name.
  return String(name || '').replace(/^(Left|Right)ThumbIntermediate$/, '$1ThumbProximal');
}
const FINGERS = ['thumb','index','middle','ring','little'];
export function validateFingerPose(value) {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null;
  const result={};
  for (const [side,settings] of Object.entries(value)) {
    if (!['left','right'].includes(side)) return null;
    const entries=typeof settings === 'number' ? Object.fromEntries(FINGERS.map(f=>[f,settings])) : settings;
    if (!entries || typeof entries !== 'object' || Array.isArray(entries)) return null;
    result[side]={};
    for (const [finger,curl] of Object.entries(entries)) {
      if (!FINGERS.includes(finger) || !Number.isFinite(curl) || curl<0 || curl>1) return null;
      result[side][finger]=curl;
    }
  }
  return Object.values(result).some(v=>Object.keys(v).length) ? result : null;
}
export function expandFingerPose(fingers) {
  const bones=[];
  for (const [side,values] of Object.entries(fingers || {})) {
    const prefix=side==='left'?'Left':'Right', sign=side==='left'?-1:1;
    for (const [finger,curl] of Object.entries(values)) {
      const joints=finger==='thumb'?['Metacarpal','Proximal','Distal']:['Proximal','Intermediate','Distal'];
      const angles=finger==='thumb'?[20,35,45]:[65,90,65];
      joints.forEach((joint,i)=>bones.push({bone:prefix+finger[0].toUpperCase()+finger.slice(1)+joint,
        x:0,y:finger==='thumb'?sign*15*curl:0,z:sign*angles[i]*curl}));
    }
  }
  return bones;
}

export function validateHeldPose(args) {
  if (!args || typeof args !== 'object') return null;
  const duration = args.duration ?? 0.35;
  if (!Number.isFinite(duration) || duration < 0 || duration > 10) return null;
  if (args.reset === true) return { reset:true, duration, bones:[] };
  const fingers=args.fingers === undefined ? null : validateFingerPose(args.fingers);
  if (args.fingers !== undefined && !fingers) return null;
  const inputBones=args.bones ?? [];
  if (!Array.isArray(inputBones) || (!inputBones.length && !fingers) || inputBones.length > POSE_BONES.size) return null;
  const names = new Set(), bones = [];
  for (const entry of inputBones) {
    const bone=canonicalPoseBone(entry?.bone);
    if (!entry || !POSE_BONES.has(bone) || names.has(bone)) return null;
    const values = ['x','y','z'].map(axis => entry[axis] ?? 0);
    if (!values.every(n => Number.isFinite(n) && Math.abs(n) <= 180)) return null;
    names.add(bone);
    bones.push({bone, x:values[0], y:values[1], z:values[2]});
  }
  return {reset:false, duration, bones, ...(fingers ? {fingers} : {})};
}

export function poseBlend(elapsed, duration) {
  const t = duration <= 0 ? 1 : Math.max(0, Math.min(1, elapsed / duration));
  return t*t*(3-2*t);
}
