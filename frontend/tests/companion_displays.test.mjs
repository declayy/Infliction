import test from 'node:test';
import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
const require=createRequire(import.meta.url);
const {describeDisplays,resolveOverlayDisplay,displayAtIndex}=require('../companion_displays.cjs');
const displays=[{id:2,bounds:{x:0,y:0},workArea:{width:1920,height:1040}},
  {id:3,bounds:{x:-1280,y:0},workArea:{width:1280,height:720}}];
test('display numbering, selection and fallback follow desktop layout',()=>{
  const list=describeDisplays(displays,2,3);
  assert.deepEqual(list.map(d=>[d.index,d.id,d.primary,d.selected]),[[1,'3',false,true],[2,'2',true,false]]);
  assert.equal(displayAtIndex(displays,1).id,3);
  assert.equal(displayAtIndex(displays,0),null);
  assert.equal(displayAtIndex(displays,1.5),null);
  assert.equal(resolveOverlayDisplay(displays,2,99).id,2);
  assert.equal(describeDisplays(displays,2,99)[1].selected,true);
  assert.equal(resolveOverlayDisplay([],2,3),null);
});
