export const POSE_BONES = new Set([
  'Hips','Spine','Chest','UpperChest','Neck','Head','LeftShoulder','RightShoulder',
  'LeftUpperArm','RightUpperArm','LeftLowerArm','RightLowerArm','LeftHand','RightHand',
  'LeftIndexDistal','LeftIndexIntermediate','LeftIndexProximal','RightIndexDistal','RightIndexIntermediate','RightIndexProximal',
  'LeftThumbDistal','LeftThumbIntermediate','LeftThumbProximal','RightThumbDistal','RightThumbIntermediate','RightThumbProximal',
  'LeftUpperLeg','RightUpperLeg','LeftLowerLeg','RightLowerLeg','LeftFoot','RightFoot','LeftToes','RightToes'
]);

export function validateHeldPose(args) {
  if (!args || typeof args !== 'object') return null;
  const duration = args.duration ?? 0.35;
  if (!Number.isFinite(duration) || duration < 0 || duration > 10) return null;
  if (args.reset === true) return { reset:true, duration, bones:[] };
  if (!Array.isArray(args.bones) || !args.bones.length || args.bones.length > POSE_BONES.size) return null;
  const names = new Set(), bones = [];
  for (const entry of args.bones) {
    if (!entry || !POSE_BONES.has(entry.bone) || names.has(entry.bone)) return null;
    const values = ['x','y','z'].map(axis => entry[axis] ?? 0);
    if (!values.every(n => Number.isFinite(n) && Math.abs(n) <= 180)) return null;
    names.add(entry.bone);
    bones.push({bone:entry.bone, x:values[0], y:values[1], z:values[2]});
  }
  return {reset:false, duration, bones};
}

export function poseBlend(elapsed, duration) {
  const t = duration <= 0 ? 1 : Math.max(0, Math.min(1, elapsed / duration));
  return t*t*(3-2*t);
}
