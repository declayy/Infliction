import * as THREE from './js/three.module.js';

// Align a bone's longitudinal direction and, when available, its lateral axis.
export function poseCorrection(current, target, currentAxis, targetAxis) {
  const swing = new THREE.Quaternion().setFromUnitVectors(current, target);
  if (!currentAxis || !targetAxis) return swing;
  const from = currentAxis.clone().applyQuaternion(swing);
  const to = targetAxis.clone();
  from.addScaledVector(target,-from.dot(target));
  to.addScaledVector(target,-to.dot(target));
  if (from.lengthSq()<1e-8 || to.lengthSq()<1e-8) return swing;
  from.normalize(); to.normalize();
  const angle = Math.atan2(target.dot(new THREE.Vector3().crossVectors(from,to)),from.dot(to));
  return new THREE.Quaternion().setFromAxisAngle(target,angle).multiply(swing);
}