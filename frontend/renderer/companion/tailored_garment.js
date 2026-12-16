import * as THREE from './js/three.module.js';
import {validFabric,createFabricTexture} from './fabric_texture.js';

export const GARMENT_STYLES=['shirt','long_sleeve','shorts','trousers','bodysuit','skirt','dress'];
export function validateTailoring(value) {
  if(!value||!GARMENT_STYLES.includes(value.style)) return null;
  const color=value.color||'#303040', looseness=value.looseness??.5;
  if(typeof color!=='string'||!/^#[0-9a-f]{6}$/i.test(color)||!Number.isFinite(looseness)||looseness<0||looseness>1) return null;
  const config={style:value.style,color:color.toLowerCase(),looseness};
  if(['skirt','dress'].includes(value.style)) {
    const length=value.length??1;
    if(!Number.isFinite(length)||length<.35||length>1.75) return null;
    config.length=length;
    if(value.fabric!==undefined) {
      if(!validFabric(value.fabric)) return null;
      config.fabric=value.fabric;
    }
    if(value.flare!==undefined) {
      if(!Array.isArray(value.flare)||value.flare.length!==5||!value.flare.every(v=>Number.isFinite(v)&&v>=1&&v<=2.8)) return null;
      config.flare=value.flare.slice();
    }
  }
  return config;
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
export function skirtWeights(t, side, belowKnee) {
  const smooth=x=>{x=Math.max(0,Math.min(1,x));return x*x*(3-2*x);};
  const leg=.65*smooth(t), left=Math.max(0,Math.min(1,side));
  const calf=leg*smooth(belowKnee)*Math.max(left,1-left);
  const dominant=left>=.5?'left':'right';
  return {hips:1-leg,left:leg*left-(dominant==='left'?calf:0),
    right:leg*(1-left)-(dominant==='right'?calf:0),calf,dominant};
}
// A continuous flared surface, weighted across both thighs and the pelvis.
function createSkirtMesh(sources,boneMap,config,material) {
  const source=sources.find(mesh=>['hips','leftUpperLeg','rightUpperLeg','leftLowerLeg','neck']
    .every(name=>mesh.skeleton.bones.some(b=>boneMap.get(b)===name)));
  if(!source) throw Error('Rock benötigt ein vollständiges Hüft- und Beinrig.');
  const bones=source.skeleton.bones;
  const index=name=>bones.findIndex(b=>boneMap.get(b)===name);
  const position=name=>new THREE.Vector3().setFromMatrixPosition(source.skeleton.boneInverses[index(name)].clone().invert());
  const hip=position('hips'), neck=position('neck'), knee=position('leftLowerLeg');
  const up=neck.clone().sub(hip).normalize();
  const right=position('leftUpperLeg').sub(position('rightUpperLeg'));
  right.addScaledVector(up,-right.dot(up)).normalize();
  const forward=new THREE.Vector3().crossVectors(right,up).normalize();
  const bodyHeight=neck.distanceTo(hip)*2;
  const legLength=hip.clone().sub(knee).dot(up);
  if(bodyHeight<.05||legLength<.03||right.lengthSq()<.9) throw Error('Ungültige Körpermaße für Rock.');
  const widths=[], depths=[];
  for(const body of sources) {
    const pos=body.geometry.attributes.position;
    for(let i=0;i<pos.count;i+=2) {
      const p=new THREE.Vector3().fromBufferAttribute(pos,i).applyMatrix4(body.bindMatrix).sub(hip);
      if(Math.abs(p.dot(up))>bodyHeight*.035) continue;
      const x=Math.abs(p.dot(right)), z=Math.abs(p.dot(forward));
      if(x<bodyHeight*.45 && z<bodyHeight*.35) {widths.push(x);depths.push(z);}
    }
  }
  if(widths.length<20) throw Error('Zu wenig Körperoberfläche für die Rockweite.');
  const percentile=(a,p)=>a.sort((x,y)=>x-y)[Math.floor((a.length-1)*p)];
  const rx=percentile(widths,.98)+bodyHeight*.012, rz=percentile(depths,.98)+bodyHeight*.012;
  const inv=source.bindMatrix.clone().invert(), positions=[],uv=[],skinIndices=[],weights=[],triangles=[];
  const rings=12, sides=48, length=config.length||1;
  for(let row=0;row<=rings;row++) {
    const t=row/rings, y=bodyHeight*.055*(1-t)-legLength*length*t;
    const f=t*4, i=Math.min(3,Math.floor(f)), u=f-i;
    const flare=config.flare ? config.flare[i]*(1-u)+config.flare[i+1]*u : 1+(.22+config.looseness*.55)*t*t;
    for(let col=0;col<=sides;col++) {
      const angle=col/sides*Math.PI*2, x=Math.cos(angle), z=Math.sin(angle);
      const pleat=1+(.012+config.looseness*.025)*t*Math.cos(angle*12);
      const p=hip.clone().addScaledVector(up,y).addScaledVector(right,x*rx*flare*pleat)
        .addScaledVector(forward,z*rz*flare*pleat).applyMatrix4(inv);
      positions.push(p.x,p.y,p.z);uv.push(col/sides,t);
      const kneeDepth=(legLength*length*t-legLength)/Math.max(.03,legLength*.7);
      const w=skirtWeights(t,(x+1)/2,kneeDepth);
      const calfIndex=index(w.dominant+'LowerLeg');
      skinIndices.push(index('hips'),index('leftUpperLeg'),index('rightUpperLeg'),calfIndex>=0?calfIndex:index('hips'));
      weights.push(w.hips+(calfIndex<0?w.calf:0),w.left,w.right,calfIndex<0?0:w.calf);
      if(row<rings && col<sides) {
        const a=row*(sides+1)+col,b=a+sides+1;
        triangles.push(a,a+1,b,b,a+1,b+1);
      }
    }
  }
  const geometry=new THREE.BufferGeometry();
  geometry.setAttribute('position',new THREE.Float32BufferAttribute(positions,3));
  geometry.setAttribute('uv',new THREE.Float32BufferAttribute(uv,2));
  geometry.setAttribute('skinIndex',new THREE.Uint16BufferAttribute(skinIndices,4));
  geometry.setAttribute('skinWeight',new THREE.Float32BufferAttribute(weights,4));
  geometry.setIndex(triangles);geometry.computeVertexNormals();
  const fabricMaterial=config.fabric?material.clone():material;
  if(config.fabric) {
    fabricMaterial.map=createFabricTexture(config.fabric);
    fabricMaterial.color.setRGB(1,1,1);
  }
  const mesh=new THREE.SkinnedMesh(geometry,fabricMaterial);
  mesh.name='Infliction '+config.style+' skirt';mesh.userData.inflictionClothGrid=true;mesh.userData.inflictionTailored=true;mesh.userData.inflictionGarment=true;
  mesh.position.copy(source.position);mesh.quaternion.copy(source.quaternion);mesh.scale.copy(source.scale);
  mesh.bindMode=source.bindMode;mesh.bind(source.skeleton,source.bindMatrix);mesh.frustumCulled=false;
  source.parent.add(mesh);
  return mesh;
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
    for(const source of (config.style==='skirt'?[]:sources)) {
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
        if(['shirt','dress'].includes(config.style) && region==='arm') {
          const sides=['left','right'].map(side=>[rest.get(side+'UpperArm'),rest.get(side+'LowerArm')])
            .filter(pair=>pair.every(Boolean));
          if(!sides.length) continue;
          const [start,end]=sides.sort((a,b)=>a[0].distanceToSquared(center)-b[0].distanceToSquared(center))[0];
          const axis=end.clone().sub(start);
          if(axis.lengthSq()<1e-8 || center.clone().sub(start).dot(axis)/axis.lengthSq()>.55) continue;
        }
        if(garmentCovers(config.style==='dress'?'shirt':config.style,region,center.y,anchors)) kept.push(...ids);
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
    if(['skirt','dress'].includes(config.style)) meshes.push(createSkirtMesh(sources,boneMap,config,material));
    if(!meshes.length) throw Error('Keine geeignete skinnierte Körperoberfläche gefunden.');
    return {config,meshes,dispose(){for(const mesh of meshes){
      mesh.removeFromParent();mesh.geometry.dispose();
      if(mesh.material!==material){mesh.material.map?.dispose();mesh.material.dispose();}
    }material.dispose();}};
  } catch(error) {
    for(const mesh of meshes){mesh.removeFromParent();mesh.geometry.dispose();
      if(mesh.material!==material){mesh.material.map?.dispose();mesh.material.dispose();}
    }material.dispose();throw error;
  }
}
