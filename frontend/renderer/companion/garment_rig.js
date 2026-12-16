import * as THREE from './js/three.module.js';
import { GLTFLoader } from './js/GLTFLoader.js';
import { canonicalBoneName } from './humanoid_bones.js';

function restPosition(inverse) {
  return new THREE.Vector3().setFromMatrixPosition(inverse.clone().invert());
}
function basis(hip, neck, left, right) {
  const x = left.clone().sub(right).normalize();
  const y = neck.clone().sub(hip).normalize();
  const z = new THREE.Vector3().crossVectors(x, y).normalize();
  if (z.lengthSq() < 0.9) throw new Error('Das Kleidungs-Skelett hat keine gültige Ausrichtung.');
  y.crossVectors(z, x).normalize();
  return new THREE.Matrix4().makeBasis(x, y, z);
}
function disposeScene(scene) {
  const geometries = new Set(), materials = new Set(), textures = new Set();
  scene.traverse(node => {
    if (node.geometry) geometries.add(node.geometry);
    for (const material of [node.material].flat()) if (material) materials.add(material);
  });
  for (const material of materials) {
    for (const value of Object.values(material)) if (value?.isTexture) textures.add(value);
    material.dispose();
  }
  textures.forEach(texture => texture.dispose());
  geometries.forEach(geometry => geometry.dispose());
}

// Map a self-contained, skinned humanoid GLB into the avatar's bind space.
export async function attachGarment(bytes, avatar, rawBone) {
  const view = new DataView(bytes);
  if (bytes.byteLength < 20 || view.getUint32(0, true) !== 0x46546c67 || view.getUint32(4, true) !== 2)
    throw new Error('Erwartet wird eine GLB-2.0-Datei.');
  const jsonLength = view.getUint32(12, true);
  if (20 + jsonLength > bytes.byteLength || view.getUint32(16, true) !== 0x4e4f534a) throw new Error('Ungültiger GLB-Header.');
  const json = JSON.parse(new TextDecoder().decode(new Uint8Array(bytes, 20, jsonLength)).trim());
  if ([...(json.buffers || []), ...(json.images || [])].some(item => item.uri && !item.uri.startsWith('data:')))
    throw new Error('Kleidung muss eine eigenständige GLB-Datei ohne externe Ressourcen sein.');
  const gltf = await new GLTFLoader().parseAsync(bytes, '');
  const group = new THREE.Group();
  const skeletons = [];
  try {
  const sourceMeshes = [];
  gltf.scene.traverse(node => { if (node.isSkinnedMesh) sourceMeshes.push(node); });
  if (!sourceMeshes.length) throw new Error('Die GLB enthält keine riggierte Kleidung.');
  const targetInverses = new Map();
  avatar.scene.traverse(node => {
    if (node.isSkinnedMesh) node.skeleton.bones.forEach((bone, index) => {
      if (!targetInverses.has(bone)) targetInverses.set(bone, node.skeleton.boneInverses[index]);
    });
  });
  const sourceAnchors = new Map();
  for (const mesh of sourceMeshes) mesh.skeleton.bones.forEach((bone, i) => {
    const name = canonicalBoneName(bone.name);
    if (name && !sourceAnchors.has(name)) sourceAnchors.set(name, restPosition(mesh.skeleton.boneInverses[i]));
  });
  const targetAnchors = new Map();
  for (const name of ['hips','neck','head','leftUpperArm','rightUpperArm']) {
    const inverse = targetInverses.get(rawBone(name));
    if (inverse) targetAnchors.set(name, restPosition(inverse));
  }
  const neck = sourceAnchors.has('neck') && targetAnchors.has('neck') ? 'neck' : 'head';
  const anchors = ['hips', neck, 'leftUpperArm', 'rightUpperArm'];
  if (!anchors.every(name => sourceAnchors.has(name) && targetAnchors.has(name)))
    throw new Error('Avatar und Kleidung benötigen kompatible Hüft-, Kopf-/Nacken- und Oberarmknochen.');
  const [sh, sn, sl, sr] = anchors.map(name => sourceAnchors.get(name));
  const [th, tn, tl, tr] = anchors.map(name => targetAnchors.get(name));
  const scale = th.distanceTo(tn) / sh.distanceTo(sn);
  if (!Number.isFinite(scale) || scale < 0.05 || scale > 20) throw new Error('Unplausibler Maßstab des Kleidungsstücks.');
  const rotation = basis(th, tn, tl, tr).multiply(basis(sh, sn, sl, sr).invert());
  const alignment = new THREE.Matrix4().makeTranslation(th.x, th.y, th.z)
    .multiply(rotation).multiply(new THREE.Matrix4().makeScale(scale, scale, scale))
    .multiply(new THREE.Matrix4().makeTranslation(-sh.x, -sh.y, -sh.z));
  for (const source of sourceMeshes) {
    const mapped = source.skeleton.bones.map(bone => {
      let node = bone;
      while (node?.isBone) {
        const target = rawBone(canonicalBoneName(node.name));
        if (target && targetInverses.has(target)) return target;
        node = node.parent;
      }
      return rawBone('hips');
    });
    if (mapped.some(bone => !bone || !targetInverses.has(bone))) throw new Error('Kleidungsrig konnte nicht zugeordnet werden.');
    const skeleton = new THREE.Skeleton(mapped, mapped.map(bone => targetInverses.get(bone).clone()));
    skeletons.push(skeleton);
    const mesh = new THREE.SkinnedMesh(source.geometry, source.material);
    mesh.name = source.name;
    if (source.morphTargetInfluences) mesh.morphTargetInfluences = source.morphTargetInfluences.slice();
    mesh.frustumCulled = false;
    mesh.bind(skeleton, alignment.clone().multiply(source.bindMatrix));
    group.add(mesh);
  }
  avatar.scene.add(group);
  return { group, dispose() {
    avatar.scene.remove(group);
    skeletons.forEach(skeleton => skeleton.dispose());
    disposeScene(gltf.scene);
  } };
  } catch (error) {
    avatar.scene.remove(group);
    skeletons.forEach(skeleton => skeleton.dispose());
    disposeScene(gltf.scene);
    throw error;
  }
}
