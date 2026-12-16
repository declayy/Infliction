const test=require('node:test');
const assert=require('node:assert/strict');
const {selectDisplays}=require('../screen_displays.cjs');
test('selects by layout, primary and cursor display',()=>{
  const displays=[{id:3,bounds:{x:1920,y:0}},{id:1,bounds:{x:0,y:0}},{id:2,bounds:{x:-1920,y:0}}];
  assert.deepEqual(selectDisplays(displays,'all',1,3).map(d=>d.id),[2,1,3]);
  assert.equal(selectDisplays(displays,'2',1,3)[0].id,1);
  assert.equal(selectDisplays(displays,'active',1,3)[0].id,3);
  assert.equal(selectDisplays(displays,'primary',1,3)[0].id,1);
  assert.deepEqual(selectDisplays(displays,'4',1,3),[]);
});
