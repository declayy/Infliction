import test from 'node:test';
import assert from 'node:assert/strict';
import {updateSculpt, createSculptField, createFaceSculptField} from '../renderer/companion/body_sculpt.js';

const bones = {hips:[0,1,0],head:[0,2,0],chest:[0,1.55,0],neck:[0,1.8,0],
  leftUpperArm:[.25,1.7,0],rightUpperArm:[-.25,1.7,0],
  leftLowerArm:[.6,1.7,0],leftHand:[.9,1.7,0]};
test('sculpt updates merge, validate and reset', () => {
  const first = updateSculpt({}, {regions:{hips:{width:.4},nose:{front:.5}}});
  assert.equal(updateSculpt(first,{regions:{hips:{depth:.2}}}).hips.width,.4);
  assert.deepEqual(updateSculpt(first,{reset:true}),{});
  for (const patch of [{regions:{unknown:{width:1}}},{regions:{hips:{width:2}}},
    {regions:{leftThigh:{width:.2}}},{regions:{nose:{front:NaN}}}])
    assert.equal(updateSculpt(first,patch),null);
});
test('body field deforms local surfaces symmetrically and leaves distant points alone', () => {
  const field = createSculptField(bones,{hips:{width:.8}});
  const left = field([.2,1,.05]), right = field([-.2,1,.05]);
  assert.ok(left[0] > .2);
  assert.ok(Math.abs(left[0]+right[0]) < 1e-8);
  assert.deepEqual(field([0,5,0]),[0,5,0]);
  const arm = createSculptField(bones,{leftUpperArm:{thickness:1}});
  assert.ok(arm([.42,1.76,0])[1] > 1.76);
});
test('face field moves the nose locally and preserves distant vertices', () => {
  const points = [[-.15,1.7,-.1],[.15,2,.12],[-.15,2,.12],[.15,1.7,-.1]];
  const field = createFaceSculptField(bones,points,{nose:{front:1}});
  const nose = [0,1.841,.12];
  assert.ok(field(nose)[2] > nose[2]);
  assert.deepEqual(field([0,1,0]),[0,1,0]);
  assert.equal(createFaceSculptField(bones,[],{}),null);
});
