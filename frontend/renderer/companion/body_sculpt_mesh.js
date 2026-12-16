import * as THREE from './js/three.module.js';
import {createSculptField, createFaceSculptField, measureSculptGeometry, SCULPT_REGIONS, FACE_REGIONS} from './body_sculpt.js';

const boneNames = ['hips','head','chest','neck','leftUpperArm','rightUpperArm','leftLowerArm',
  'rightLowerArm','leftHand','rightHand','leftUpperLeg','rightUpperLeg','leftLowerLeg',
  'rightLowerLeg','leftFoot','rightFoot','leftToes','rightToes','leftMiddleProximal','rightMiddleProximal'];
function surfaceType(mesh) {
  for (let node=mesh; node; node=node.parent) if (node.userData?.inflictionGarment) return 'body';
  const material = [mesh.material].flat().map(m=>m?.name || '').join(' ').toLowerCase();
  const name = String(mesh.name || '').toLowerCase();
  if (/hair|accessory/.test(material + ' ' + name)) return null;
  if (/face|eye|brow|lash|mouth|teeth|tongue/.test(material) || /face|head/.test(name)) return 'face';
  if (/skin|body|cloth|shirt|pants|trouser|dress|jacket|coat|glove|shoe|top|sleeve|skirt/.test(material) ||
      /body|torso/.test(name)) return 'body';
  return null;
}

export function createBodySculpt(root, getBone) {
  const meshes = [], originals = new Map(), clones = new Map();
  root.traverse(mesh => { if (mesh.isSkinnedMesh && mesh.geometry?.attributes.position && surfaceType(mesh)) meshes.push(mesh); });
  let bones = null;
  for (const mesh of meshes) {
    const positions = new Map(mesh.skeleton.bones.map((bone,i) => [bone, mesh.skeleton.boneInverses[i]]));
    const found = {};
    for (const name of boneNames) {
      const inverse = positions.get(getBone(name));
      if (inverse) found[name] = new THREE.Vector3().setFromMatrixPosition(inverse.clone().invert()).toArray();
    }
    if (createSculptField(found, {})) { bones = found; break; }
  }
  const facePoints = [];
  for (const mesh of meshes) {
    const material = [mesh.material].flat().map(m=>m?.name || '').join(' ');
    if (surfaceType(mesh) !== 'face' || !(/face.*skin|skin.*face/i.test(material) ||
      /head|face/i.test(mesh.name) && !/eye|brow|mouth|lash|teeth/i.test(material))) continue;
    const pos = mesh.geometry.attributes.position;
    for (let i=0; i<pos.count; i++) facePoints.push(
      new THREE.Vector3().fromBufferAttribute(pos,i).applyMatrix4(mesh.bindMatrix).toArray());
    break;
  }
  const hasFace = !!bones && !!createFaceSculptField(bones, facePoints, {});
  const regions = bones ? SCULPT_REGIONS.filter(region => {
    if (FACE_REGIONS.includes(region)) return hasFace;
    const side = region.startsWith('left') ? 'left' : region.startsWith('right') ? 'right' : '';
    const required = region.endsWith('UpperArm') ? ['UpperArm','LowerArm'] : region.endsWith('Forearm') ? ['LowerArm','Hand']
      : region.endsWith('Thigh') ? ['UpperLeg','LowerLeg'] : region.endsWith('Calf') ? ['LowerLeg','Foot']
      : region.endsWith('Hand') ? ['LowerArm','Hand'] : region.endsWith('Foot') ? ['Foot'] : [];
    return required.every(name => !!bones[side+name]);
  }) : [];
  function measure() {
    if (!bones) return {};
    const body=[], face=[];
    for (const mesh of meshes) {
      const material=[mesh.material].flat().map(m=>m?.name || '').join(' ');
      const type=surfaceType(mesh);
      if (type === 'body' && (/cloth|shirt|pants|trouser|dress|jacket|coat|glove|shoe|sleeve|skirt/i.test(material) ||
          mesh.parent?.userData?.inflictionGarment)) continue;
      if (type === 'face' && !(/face.*skin|skin.*face/i.test(material) ||
          /head|face/i.test(mesh.name) && !/eye|brow|mouth|lash|teeth/i.test(material))) continue;
      const destination=type === 'face' ? face : body, pos=mesh.geometry.attributes.position;
      for (let i=0; i<pos.count; i++) destination.push(
        new THREE.Vector3().fromBufferAttribute(pos,i).applyMatrix4(mesh.bindMatrix).toArray());
    }
    return measureSculptGeometry(bones,body,face);
  }
  function restore() {
    for (const [mesh,geometry] of originals) mesh.geometry = geometry;
    for (const geometry of clones.values()) geometry.dispose();
    clones.clear();
  }
  function apply(settings) {
    if (Object.keys(settings).some(key => !regions.includes(key))) return false;
    restore();
    if (!bones) return false;
    if (!Object.values(settings).some(v => Object.values(v).some(n => n !== 0))) return true;
    const bodyField = createSculptField(bones, settings);
    const faceField = hasFace ? createFaceSculptField(bones, facePoints, settings) : null;
    if (!bodyField) return false;
    try {
      for (const mesh of meshes) {
        const face = surfaceType(mesh) === 'face';
        const relevant = Object.keys(settings).some(key => FACE_REGIONS.includes(key) === face &&
          Object.values(settings[key]).some(v => v !== 0));
        if (!relevant || (face && !faceField)) continue;
        const field = face ? faceField : bodyField;
        const source = originals.get(mesh) || mesh.geometry;
        originals.set(mesh, source);
        const geometry = source.clone();
        clones.set(mesh, geometry);
        const toBind = mesh.bindMatrix, fromBind = toBind.clone().invert();
        const deform = p => {
          const world = p.clone().applyMatrix4(toBind);
          return new THREE.Vector3(...field(world.toArray())).applyMatrix4(fromBind);
        };
        const pos = source.attributes.position, out = geometry.attributes.position;
        const normals = source.attributes.normal, outNormals = geometry.attributes.normal;
        for (let i=0; i<pos.count; i++) {
          const p = new THREE.Vector3().fromBufferAttribute(pos,i), q = deform(p);
          out.setXYZ(i,q.x,q.y,q.z);
          if (normals && outNormals && p.distanceToSquared(q) > 1e-12) {
            const n = new THREE.Vector3().fromBufferAttribute(normals,i).normalize();
            const tangent = new THREE.Vector3().crossVectors(n, Math.abs(n.y)<.9 ? new THREE.Vector3(0,1,0) : new THREE.Vector3(1,0,0)).normalize();
            const bitangent = new THREE.Vector3().crossVectors(n,tangent);
            const epsilon = 1e-4;
            const u = deform(p.clone().addScaledVector(tangent,epsilon)).sub(q);
            const v = deform(p.clone().addScaledVector(bitangent,epsilon)).sub(q);
            const adjusted = u.cross(v).normalize();
            outNormals.setXYZ(i,adjusted.x,adjusted.y,adjusted.z);
          }
        }
        const targets = source.morphAttributes.position || [], outputTargets = geometry.morphAttributes.position || [];
        for (let j=0; j<targets.length; j++) for (let i=0; i<pos.count; i++) {
          const base = new THREE.Vector3().fromBufferAttribute(pos,i);
          const target = new THREE.Vector3().fromBufferAttribute(targets[j],i);
          if (source.morphTargetsRelative) target.add(base);
          const transformed = deform(target);
          if (source.morphTargetsRelative) transformed.sub(deform(base));
          outputTargets[j].setXYZ(i,transformed.x,transformed.y,transformed.z);
        }
        out.needsUpdate = true;
        if (outNormals) outNormals.needsUpdate = true;
        outputTargets.forEach(attr => { attr.needsUpdate = true; });
        geometry.computeBoundingBox(); geometry.computeBoundingSphere();
        mesh.geometry = geometry;
      }
      return true;
    } catch (error) { restore(); throw error; }
  }
  return {available:!!bones, regions, measure, apply, dispose:restore};
}
