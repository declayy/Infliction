import {POSE_BONES,canonicalPoseBone,validateFingerPose,expandFingerPose} from './held_pose.js';
import {EXPRESSION_KEYS} from './expression_capture.js';

// Sparse authoring is expanded into complete poses before playback.
export function compileMotionKeyframes(args) {
  const name=String(args?.name || ''), description=String(args?.description || '').trim();
  const repeat=args?.repeat ?? 1;
  if(!/^[A-Za-z0-9_-]{1,64}$/.test(name)||['__proto__','constructor','prototype'].includes(name)||!description||description.length>400||
    !Number.isInteger(repeat)||repeat<1||repeat>8||!Array.isArray(args?.frames)||
    args.frames.length<2||args.frames.length>60||args.frames.length*repeat>600) throw Error('Ungültige Bewegungsfolge.');
  const frames=[], held=new Map();
  let root={x:0,y:0,z:0}, expressions={}, hasRoot=false, hasExpressions=false, total=0;
  for(const frame of args.frames) {
    const duration=frame?.duration;
    if(!Number.isFinite(duration)||duration<.1||duration>10) throw Error('Ungültige Frame-Dauer.');
    if(frame.bones!==undefined && (!Array.isArray(frame.bones)||frame.bones.length>64)) throw Error('Ungültige Gelenke.');
    const bones=[...(frame.bones||[])];
    if(frame.fingers!==undefined) {
      const fingers=validateFingerPose(frame.fingers);
      if(!fingers) throw Error('Ungültige Fingerhaltung.');
      bones.unshift(...expandFingerPose(fingers));
    }
    const seen=new Set();
    for(const bone of bones) {
      const key=canonicalPoseBone(bone?.bone);
      const values=['x','y','z'].map(axis=>bone?.[axis] ?? 0);
      if(!POSE_BONES.has(key)||seen.has(key)||!values.every(v=>Number.isFinite(v)&&Math.abs(v)<=180)) throw Error('Ungültige Gelenkrotation.');
      seen.add(key);
      held.set(key,{bone:key,x:values[0],y:values[1],z:values[2],blend:1});
    }
    if(frame.root!==undefined) {
      if(!frame.root||!['x','y','z'].every(a=>Number.isFinite(frame.root[a])&&Math.abs(frame.root[a])<=1)) throw Error('Ungültige Verschiebung.');
      root={...frame.root}; hasRoot=true;
    }
    if(frame.expressions!==undefined) {
      if(!frame.expressions||typeof frame.expressions!=='object'||Array.isArray(frame.expressions)||
        !Object.entries(frame.expressions).every(([k,v])=>EXPRESSION_KEYS.includes(k)&&Number.isFinite(v)&&v>=0&&v<=1)) throw Error('Ungültige Mimik.');
      expressions={...expressions,...frame.expressions};hasExpressions=true;
    }
    frames.push({duration,bones:[...held.values()],root:{...root},expressions:{...expressions}});
    total+=duration;
  }
  if(total*repeat>60||!frames.some(f=>f.bones.length||Object.keys(f.expressions).length||hasRoot)) throw Error('Leere oder zu lange Bewegung.');
  // Joints introduced later start in neutral, and omitted joints hold their last value.
  const neutral=[...held.keys()].map(bone=>({bone,x:0,y:0,z:0,blend:1}));
  for(const frame of frames) {
    const current=new Map(frame.bones.map(b=>[b.bone,b]));
    frame.bones=neutral.map(b=>current.get(b.bone)||b);
    if(!hasRoot) delete frame.root;
    if(!hasExpressions) delete frame.expressions;
  }
  const expanded=[];
  const first=frames[0].root, last=frames.at(-1).root;
  for(let i=0;i<repeat;i++) for(const frame of frames) {
    const copy={...frame};
    if(hasRoot) {
      copy.root=Object.fromEntries(['x','y','z'].map(a=>[a,frame.root[a]+i*(last[a]-first[a])]));
      if(Object.values(copy.root).some(v=>Math.abs(v)>1)) throw Error('Wiederholung überschreitet den Bewegungsbereich.');
    }
    expanded.push(copy);
  }
  return {name,description,sourceHeight:1,frames:expanded};
}
