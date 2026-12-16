import test from 'node:test';
import assert from 'node:assert/strict';
import * as THREE from '../renderer/companion/js/three.module.js';
import {poseCorrection} from '../renderer/companion/pose_orientation.js';

test('aligns both bone direction and lateral twist',()=>{
  const up=new THREE.Vector3(0,1,0), right=new THREE.Vector3(1,0,0), targetAxis=new THREE.Vector3(0,0,1);
  const correction=poseCorrection(up,up,right,targetAxis);
  assert.ok(up.clone().applyQuaternion(correction).distanceTo(up)<1e-6);
  assert.ok(right.clone().applyQuaternion(correction).distanceTo(targetAxis)<1e-6);
});

test('handles missing and degenerate lateral axes',()=>{
  const up=new THREE.Vector3(0,1,0), target=new THREE.Vector3(0,0,1);
  for(const q of [poseCorrection(up,target),poseCorrection(up,target,up,target)])
    assert.ok(up.clone().applyQuaternion(q).distanceTo(target)<1e-6);
});