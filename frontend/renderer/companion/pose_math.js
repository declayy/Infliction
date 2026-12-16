const limbPairs = [
  ['LeftUpperArm',11,13], ['LeftLowerArm',13,15],
  ['RightUpperArm',12,14], ['RightLowerArm',14,16],
  ['LeftUpperLeg',23,25], ['LeftLowerLeg',25,27], ['LeftFoot',27,31],
  ['RightUpperLeg',24,26], ['RightLowerLeg',26,28], ['RightFoot',28,32],
];
const visible = point => point && (point.visibility ?? 1) >= .45;
const midpoint = (a,b) => ({x:(a.x+b.x)/2, y:(a.y+b.y)/2, z:((a.z || 0)+(b.z || 0))/2});
function direction(a,b) {
  // MediaPipe camera coordinates have downward Y and depth away from the
  // camera. Three.js uses upward Y and positive Z toward the viewer.
  const x = b.x-a.x, y = a.y-b.y, z = a.z-b.z;
  const length = Math.hypot(x,y,z);
  return Number.isFinite(length) && length > 1e-5 ? {x:x/length,y:y/length,z:z/length} : null;
}
export function rootMotionFromHipSamples(samples) {
  if (!Array.isArray(samples) || !samples.length) return [];
  const origin = samples[0].hipImage || {x:0,y:0,z:0};
  const height = Math.max(0.1, samples[0].height || 0.6);
  return samples.map(sample => {
    const hip = sample.hipImage || origin;
    return {
      x:hip.x === origin.x ? 0 : (hip.x-origin.x)/height,
      y:hip.y === origin.y ? 0 : (origin.y-hip.y)/height,
      // MediaPipe image-space Z increases away from the camera. The avatar's
      // positive Z points toward the viewer, so invert the normalized change.
      z:hip.z === origin.z ? 0 : (origin.z-hip.z)/height,
    };
  });
}

export function frameFromPose(result) {
  const points = result.worldLandmarks?.[0], image = result.landmarks?.[0];
  if (!points || !image || ![11,12,23,24].every(i => visible(points[i]) && visible(image[i]))) return null;
  const hips = midpoint(points[23],points[24]), shoulders = midpoint(points[11],points[12]);
  const torso = direction(hips,shoulders);
  if (!torso) return null;
  const bones = [{bone:'Hips', direction:torso}];
  const hipAxis = direction(points[24],points[23]);
  if (hipAxis) bones[0].axis = hipAxis;
  if ([7,8].every(i => visible(points[i]))) {
    const ears = midpoint(points[7],points[8]);
    const neck = direction(shoulders,ears), axis = direction(points[8],points[7]);
    if (neck && axis) bones.push({bone:'Neck',direction:neck,axis});
  }
  for (const [bone,from,to] of limbPairs) {
    if (!visible(points[from]) || !visible(points[to])) continue;
    const vector = direction(points[from],points[to]);
    if (vector) bones.push({bone,direction:vector});
  }
  const hipImage = midpoint(image[23],image[24]);
  const visibleY = [0,27,28,31,32].filter(i => visible(image[i])).map(i => image[i].y);
  const height = visibleY.length > 1 ? Math.max(...visibleY)-Math.min(...visibleY) : 0;
  return {bones, hipImage, height};
}

import {EXPRESSION_KEYS,FACE_MORPHS} from './expression_capture.js';
// A short, time-weighted window reduces landmark jitter while retaining fast
// gestures. Missing observations stay missing and are never invented.
export function smoothPoseSamples(samples, radius = .075) {
  return samples.map((sample, index) => {
    const neighbors = [];
    for (let i=index; i>=0 && sample.time-samples[i].time <= radius; i--) neighbors.push(samples[i]);
    for (let i=index+1; i<samples.length && samples[i].time-sample.time <= radius; i++) neighbors.push(samples[i]);
    const weight = entry => Math.max(0, 1-Math.abs(entry.time-sample.time)/radius);
    const bones = sample.bones.map(bone => {
      if (!bone.direction) {
        const sum={x:0,y:0,z:0}; let total=0;
        for (const neighbor of neighbors) {
          const found=neighbor.bones.find(item=>item.bone===bone.bone && !item.direction);
          if (!found || !['x','y','z'].every(key=>Number.isFinite(found[key]))) continue;
          const w=weight(neighbor); total+=w;
          for (const key of ['x','y','z']) sum[key]+=found[key]*w;
        }
        return total ? {...bone,x:sum.x/total,y:sum.y/total,z:sum.z/total} : bone;
      }
      const sum = {x:0,y:0,z:0};
      for (const neighbor of neighbors) {
        const found = neighbor.bones.find(item => item.bone === bone.bone);
        if (!found?.direction) continue;
        const w = weight(neighbor);
        for (const axis of ['x','y','z']) sum[axis] += found.direction[axis]*w;
      }
      const length = Math.hypot(sum.x,sum.y,sum.z);
      const axisSum = {x:0,y:0,z:0};
      if (bone.axis) {
        for (const neighbor of neighbors) {
          const axis = neighbor.bones.find(item => item.bone === bone.bone)?.axis;
          if (!axis) continue;
          for (const key of ['x','y','z']) axisSum[key] += axis[key]*weight(neighbor);
        }
      }
      const axisLength = Math.hypot(axisSum.x,axisSum.y,axisSum.z);
      const axis = bone.axis && axisLength > 1e-5 ? {
        x:axisSum.x/axisLength,y:axisSum.y/axisLength,z:axisSum.z/axisLength
      } : bone.axis;
      return {...bone, ...(axis ? {axis} : {}), direction:length > 1e-5
        ? {x:sum.x/length,y:sum.y/length,z:sum.z/length} : bone.direction};
    });
    const hipImage = {x:0,y:0,z:0};
    let total = 0;
    for (const neighbor of neighbors) {
      const w = weight(neighbor); total += w;
      for (const axis of ['x','y','z']) hipImage[axis] += (neighbor.hipImage[axis] || 0)*w;
    }
    for (const axis of ['x','y','z']) hipImage[axis] /= total;
    let expressions=sample.expressions;
    if(expressions) {
      const observed=neighbors.filter(n=>n.expressions);
      const weightSum=observed.reduce((sum,n)=>sum+weight(n),0);
      if(weightSum>0) expressions=Object.fromEntries(EXPRESSION_KEYS.map(key=>[key,
        observed.reduce((sum,n)=>sum+(n.expressions[key]||0)*weight(n),0)/weightSum]));
    }
    let faceMorphs=sample.faceMorphs;
    if(faceMorphs) {
      const observed=neighbors.filter(n=>n.faceMorphs);
      const weightSum=observed.reduce((sum,n)=>sum+weight(n),0);
      if(weightSum>0) faceMorphs=Object.fromEntries(FACE_MORPHS.filter(key=>key in faceMorphs)
        .map(key=>[key,observed.reduce((sum,n)=>sum+(n.faceMorphs[key]||0)*weight(n),0)/weightSum]));
    }
    return {...sample,bones,hipImage,...(expressions?{expressions}:{}),...(faceMorphs?{faceMorphs}:{})};
  });
}
