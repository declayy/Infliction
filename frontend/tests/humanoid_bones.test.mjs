import test from 'node:test';
import assert from 'node:assert/strict';
import { canonicalBoneName } from '../renderer/companion/humanoid_bones.js';

test('maps VRM, Mixamo and Ara humanoid names', () => {
  for (const [source, expected] of [
    ['J_Bip_C_Hips', 'hips'], ['J_Bip_L_UpperArm', 'leftUpperArm'],
    ['mixamorig:RightForeArm', 'rightLowerArm'], ['LeftUpLeg', 'leftUpperLeg'],
    ['Spine1', 'chest'], ['Spine2', 'upperChest'], ['RightToeBase', 'rightToes'],
  ]) assert.equal(canonicalBoneName(source), expected);
});

test('does not confuse auxiliary or finger bones with the hand', () => {
  assert.equal(canonicalBoneName('LeftHandIndex1'), 'leftIndexProximal');
  assert.equal(canonicalBoneName('SkirtHelper'), null);
  assert.equal(canonicalBoneName(null), null);
});

test('maps all finger joints and Mixamo numbering',()=>{
  for(const side of ['left','right']) for(const finger of ['Thumb','Index','Middle','Ring','Little']) {
    const joints=finger==='Thumb'?['Metacarpal','Proximal','Distal']:['Proximal','Intermediate','Distal'];
    joints.forEach((joint,i)=>{
      const expected=side+finger+joint;
      assert.equal(canonicalBoneName(side+finger+joint),expected);
      assert.equal(canonicalBoneName('mixamorig:'+side+'Hand'+finger+(i+1)),expected);
    });
  }
});