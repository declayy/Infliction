import test from 'node:test';
import assert from 'node:assert/strict';
import * as THREE from '../renderer/companion/js/three.module.js';
import {combineSkinSamples,createSkinToneController} from '../renderer/companion/skin_tone.js';

test('skin samples reject invalid values and use channel medians',()=>{
  assert.equal(combineSkinSamples([[100,80,60],[120,90,70],[250,200,180],null,[999,1,1]]),'#785a46');
  assert.equal(combineSkinSamples([]),null);
});

test('skin tone changes skin only and resets original colors',()=>{
  const root=new THREE.Group(), geometry=new THREE.PlaneGeometry();
  const skin=new THREE.MeshStandardMaterial({color:0xabcdef}), eyes=new THREE.MeshStandardMaterial({color:0x123456});
  skin.name='Body_Skin';eyes.name='Eyes';
  root.add(new THREE.Mesh(geometry,skin),new THREE.Mesh(geometry,eyes));
  const original=skin.color.clone(), eyeColor=eyes.color.clone(), controller=createSkinToneController(root);
  assert.equal(controller.available,true);
  assert.equal(controller.apply('#bc866d'),true);
  assert.ok(skin.color.equals(new THREE.Color('#bc866d')));
  assert.ok(eyes.color.equals(eyeColor));
  assert.equal(controller.apply('invalid'),false);
  assert.equal(controller.apply(null),true);
  assert.ok(skin.color.equals(original));
});