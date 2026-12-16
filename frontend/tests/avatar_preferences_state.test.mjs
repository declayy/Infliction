import test from 'node:test';
import assert from 'node:assert/strict';
import {snapshotAvatarPreferences,changesGeneratedWardrobe} from '../renderer/companion/avatar_preferences_state.js';
test('regeneration preserves independent avatar edits and clones nested state',()=>{
  const state={characterConfig:{SkinTone:'#abcdef'},selectedOutfit:'casual',garmentVisibility:{shirt:false},
    wornGarments:[{id:'one'}],tailoredGarments:[{style:'skirt',length:1.3}],clothEnabled:false,
    heldPose:{Head:{x:10}},scene:{key:3},sculpt:{hips:{width:.2}}};
  const copy=snapshotAvatarPreferences(state);
  state.tailoredGarments[0].length=.5;state.sculpt.hips.width=0;
  assert.equal(copy.tailoredGarments[0].length,1.3);
  assert.equal(copy.sculpt.hips.width,.2);assert.equal(copy.clothEnabled,false);
  const changed=snapshotAvatarPreferences(state,{wardrobeChanged:true});
  assert.equal(changed.selectedOutfit,'');assert.deepEqual(changed.garmentVisibility,{});
  assert.equal(changed.wornGarments.length,1);assert.equal(state.selectedOutfit,'casual');
});
test('wardrobe patches are recognized inside character parameters',()=>{
  assert.equal(changesGeneratedWardrobe({params:{hair:'short'}}),false);
  assert.equal(changesGeneratedWardrobe({kind:'ara-character',params:{top:'shirt'}}),true);
  assert.equal(changesGeneratedWardrobe(null),false);
});
