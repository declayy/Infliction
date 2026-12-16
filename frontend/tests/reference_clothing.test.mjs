import test from 'node:test';
import assert from 'node:assert/strict';
import {clothingColorIntent,garmentRegion,dominantFabricColor} from '../renderer/companion/reference_clothing.js';
test('only explicit reference color requests trigger matching',()=>{
  assert.equal(clothingColorIntent('Übertrage die Kleidungsfarben aus diesem Bild'),true);
  assert.equal(clothingColorIntent('Übernimm die Kleidung aus diesem Bild'),false);
  assert.equal(clothingColorIntent('Ändere die Farbe der Haut'),false);
});
test('restricts material mapping to recognized garment regions',()=>{
  assert.equal(garmentRegion('Jacket_01'),'upper');
  assert.equal(garmentRegion('Jeans'),'lower');
  assert.equal(garmentRegion('Sneakers'),'feet');
  assert.equal(garmentRegion('BodySkin'),null);
});
test('rejects skin and insufficient fabric evidence',()=>{
  const skin=[190,135,100], blue=[20,60,180];
  assert.equal(dominantFabricColor(Array(40).fill(skin),skin),null);
  assert.deepEqual(dominantFabricColor([...Array(30).fill(blue),...Array(10).fill(skin)],skin).rgb,blue);
  assert.equal(dominantFabricColor([blue],skin),null);
});
