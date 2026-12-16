import * as THREE from './js/three.module.js';

export const GARMENT_STYLES=['shirt','long_sleeve','shorts','trousers','bodysuit'];
export function validateTailoring(value) {
  if(!value||!GARMENT_STYLES.includes(value.style)) return null;
  const color=value.color||'#303040', looseness=value.looseness??.5;
  if(!/^#[0-9a-f]{6}$/i.test(color)||!Number.isFinite(looseness)||looseness<0||looseness>1) return null;
  return {style:value.style,color:color.toLowerCase(),looseness};
}
function part(name) {
  const n=String(name||'').toLowerCase();
  if(/finger|thumb|index|middle|ring|little|hand/.test(n)) return 'hand';
  if(/foot|toe/.test(n)) return 'foot';
  if(/lowerleg|calf|shin/.test(n)) return 'calf';
  if(/upperleg|thigh/.test(n)) return 'thigh';
  if(/lowerarm|forearm/.test(n)) return 'forearm';
  if(/upperarm|(^|left|right)arm$/.test(n)) return 'arm';
  if(/head|neck|eye|jaw/.test(n)) return 'head';
  if(/hips|pelvis|spine|chest|shoulder|collar/.test(n)) return 'torso';
  return 'other';
}
export function garmentCovers(style,region,height,anchors) {
  if(!Number.isFinite(height)||region==='other'||region==='head'||region==='hand'||region==='foot') return false;
  const {hip,knee,neck}=anchors;
  if(style==='shirt'||style==='long_sleeve'||style==='bodysuit') {
    if(region==='torso') return height>=hip-(style==='bodysuit'?.06:0.035) && height<=neck;
    if(region==='arm') return true;
    if(region==='forearm') return style==='long_sleeve'||style==='bodysuit';
    if(style==='bodysuit'&&(region==='thigh'||region==='calf')) return true;
  }
  if(style==='shorts'||style==='trousers') {
    if(region==='torso') return height>=hip-.045 && height<=hip+.035;
    if(region==='thigh') return style==='trousers'||height>=hip-(hip-knee)*.57;
    if(region==='calf') return style==='trousers';
  }
  return false;
}
// Construct a fitted, skinned shell from the avatar's body surface in bind space.
// The source skeleton and morph deltas are retained.
export function createTailoredGarment(avatar,getBone,options) {
  const config=validateTailoring(options);
  if(!avatar?.scene||!config) throw Error('Ungültiger Kleidungsschnitt.');
  const sources=[];
  avatar.scene.traverse(mesh=>{
    if(!mesh.isSkinnedMesh||!mesh.geometry?.attributes.position||!mesh.geometry.attributes.normal||
       !mesh.geometry.attributes.skinIndex||!mesh.geometry.attributes.skinWeight) return;
    for(let n=mesh;n;n=n.parent) if(n.userData?.inflictionGarment||n.userData?.inflictionTailored) return;
    const mats=[mesh.material].flat();
    if(mats.some(m=>/hair|face|head|cloth|shirt|pants|dress|jacket|shoe|eye|anatom/i.test(m?.name||''))) return;
    if(mats.some(m=>/skin|body|flesh|torso|haut/i.test(m?.name||'')) || /body|torso/i.test(mesh.name)) sources.push(mesh);
  });
  const material=new THREE.MeshStandardMaterial({name:'Infliction '+config.style,color:config.color,roughness:.88,side:THREE.DoubleSide});
  const meshes=[];
  const boneMap=new Map();
  for(const name of ['hips','spine','chest','upperChest','neck','head','leftShoulder','rightShoulder',
    'leftUpperArm','rightUpperArm','leftLowerArm','rightLowerArm','leftHand','rightHand',
    'leftUpperLeg','rightUpperLeg','leftLowerLeg','rightLowerLeg','leftFoot','rightFoot','leftToes','rightToes']) {
    const bone=getBone(name);if(bone) boneMap.set(bone,name);
  }
  try {
    for(const source of sources) {
      const geometry=source.geometry, pos=geometry.attributes.position, normal=geometry.attributes.normal;
      const si=geometry.attributes.skinIndex, sw=geometry.attributes.skinWeight;
      const rest=new Map(source.skeleton.bones.map((b,i)=>[boneMap.get(b),new THREE.Vector3().setFromMatrixPosition(source.skeleton.boneInverses[i].clone().invert())]));
      const hips=rest.get('hips'), neck=rest.get('neck')||rest.get('head'), knee=rest.get('leftLowerLeg')||rest.get('rightLowerLeg');
      const foot=rest.get('leftFoot')||rest.get('rightFoot'), elbow=rest.get('leftLowerArm')||rest.get('rightLowerArm');
      if(!hips||!neck||!knee||!foot||!elbow) continue;
      const height=neck.y-foot.y;
      if(height<=.05) continue;
      const anchors={hip:hips.y,knee:knee.y,neck:neck.y,elbow:elbow.y};
      const regions=source.skeleton.bones.map(b=>part(boneMap.get(b)));
      const index=geometry.index, count=index?index.count:pos.count, kept=[];
      for(let t=0;t+2<count;t+=3) {
        const ids=[0,1,2].map(j=>index?index.getX(t+j):t+j);
        const scores=new Map(), center=new THREE.Vector3();
        for(const v of ids) {
          center.addScaledVector(new THREE.Vector3().fromBufferAttribute(pos,v).applyMatrix4(source.bindMatrix),1/3);
          for(let k=0;k<4;k++) {
            const region=regions[si.getComponent(v,k)]||'other', weight=sw.getComponent(v,k);
            scores.set(region,(scores.get(region)||0)+weight);
          }
        }
        const region=[...scores].sort((a,b)=>b[1]-a[1])[0]?.[0];
        if(config.style==='shirt' && region==='arm') {
          const sides=['left','right'].map(side=>[rest.get(side+'UpperArm'),rest.get(side+'LowerArm')])
            .filter(pair=>pair.every(Boolean));
          if(!sides.length) continue;
          const [start,end]=sides.sort((a,b)=>a[0].distanceToSquared(center)-b[0].distanceToSquared(center))[0];
          const axis=end.clone().sub(start);
          if(axis.lengthSq()<1e-8 || center.clone().sub(start).dot(axis)/axis.lengthSq()>.55) continue;
        }
        if(garmentCovers(config.style,region,center.y,anchors)) kept.push(...ids);
      }
      if(kept.length<30) continue;
      const shell=geometry.clone();shell.clearGroups();shell.setIndex(kept);
      const positions=shell.attributes.position;
      // Convert the desired body-height clearance into mesh-local units.
      const inv=source.bindMatrix.clone().invert();
      const localA=new THREE.Vector3(0,0,0).applyMatrix4(inv), localB=new THREE.Vector3(0,height*(.004+.014*config.looseness),0).applyMatrix4(inv);
      const clearance=localA.distanceTo(localB);
      for(let i=0;i<positions.count;i++) {
        const v=new THREE.Vector3().fromBufferAttribute(positions,i);
        const n=new THREE.Vector3().fromBufferAttribute(normal,i).normalize();
        v.addScaledVector(n,clearance);positions.setXYZ(i,v.x,v.y,v.z);
        if(!shell.morphTargetsRelative) for(const morph of shell.morphAttributes.position||[]) {
          morph.setXYZ(i,morph.getX(i)+n.x*clearance,morph.getY(i)+n.y*clearance,morph.getZ(i)+n.z*clearance);
        }
      }
      positions.needsUpdate=true;shell.computeBoundingBox();shell.computeBoundingSphere();
      const mesh=new THREE.SkinnedMesh(shell,material);
      mesh.name='Infliction '+config.style;mesh.userData.inflictionTailored=true;mesh.userData.inflictionGarment=true;
      mesh.position.copy(source.position);mesh.quaternion.copy(source.quaternion);mesh.scale.copy(source.scale);
      mesh.bindMode=source.bindMode;mesh.bind(source.skeleton,source.bindMatrix);
      if(source.morphTargetDictionary) mesh.morphTargetDictionary={...source.morphTargetDictionary};
      if(source.morphTargetInfluences) mesh.morphTargetInfluences=source.morphTargetInfluences.slice();
      mesh.frustumCulled=false;
      source.parent.add(mesh);meshes.push(mesh);
    }
    if(!meshes.length) throw Error('Keine geeignete skinnierte Körperoberfläche gefunden.');
    return {config,meshes,dispose(){for(const mesh of meshes){mesh.removeFromParent();mesh.geometry.dispose();}material.dispose();}};
  } catch(error) {
    for(const mesh of meshes){mesh.removeFromParent();mesh.geometry.dispose();}material.dispose();throw error;
  }
}
