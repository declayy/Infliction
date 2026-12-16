import test from 'node:test';
import assert from 'node:assert/strict';
import { createProceduralMotion } from '../renderer/companion/procedural_motion.js';

test('ordered motion has finite unit directions and cumulative displacement', () => {
  const motion = createProceduralMotion({ name:'walk_wave', segments:[
    { type:'walk', duration:1, direction:'forward', intensity:1 },
    { type:'wave', duration:1 }
  ] });
  assert.equal(motion.frames.length, 41);
  assert.ok(Math.abs(motion.frames.at(-1).root.z - 0.34) < 1e-8);
  assert.equal(motion.frames.at(-1).root.y, 0);
  assert.equal(motion.keepRoot, true);
  for (const frame of motion.frames) for (const bone of frame.bones) {
    const {x,y,z} = bone.direction;
    assert.ok(Math.abs(Math.hypot(x,y,z) - 1) < 1e-8);
  }
  const arm = i => motion.frames[i].bones.find(b => b.bone === 'LeftUpperArm').direction;
  assert.notDeepEqual(arm(5), arm(25));
});

test('motion generation is deterministic and seated motion lowers the root', () => {
  const args = { name:'sit', segments:[{type:'sit', duration:2}] };
  const a = createProceduralMotion(args);
  assert.deepEqual(a, createProceduralMotion(args));
  assert.ok(a.frames.some(f => f.root.y < -0.2));
  assert.ok(a.frames.every(f => f.root.x === 0 && f.root.z === 0));
});

test('invalid input and excessive travel are rejected', () => {
  for (const args of [
    {name:'../bad',segments:[{type:'walk',duration:1}]},
    {name:'x',segments:[{type:'unknown',duration:1}]},
    {name:'x',segments:[{type:'walk',duration:1,tempo:NaN}]},
    {name:'x',segments:Array(5).fill({type:'idle',duration:12})},
    {name:'x',segments:[{type:'run',duration:12,tempo:3,intensity:1,direction:'forward'}]}
  ]) assert.throws(() => createProceduralMotion(args));
});
