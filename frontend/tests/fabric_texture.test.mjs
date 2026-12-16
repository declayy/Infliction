import test from 'node:test';
import assert from 'node:assert/strict';
import {FABRIC_SIZE,encodeFabric,decodeFabric,validFabric,createFabricTexture} from '../renderer/companion/fabric_texture.js';
import {validateTailoring} from '../renderer/companion/tailored_garment.js';
test('fabric round trip, validation and cylindrical texture',()=>{
  const rgb=Uint8Array.from({length:FABRIC_SIZE*FABRIC_SIZE*3},(_,i)=>i%256);
  const encoded=encodeFabric(rgb);
  assert.ok(validFabric(encoded));assert.deepEqual(decodeFabric(encoded),rgb);
  assert.equal(validFabric(encoded+'!'),false);assert.equal(decodeFabric('bad'),null);
  const texture=createFabricTexture(encoded);
  assert.equal(texture.image.width,128);assert.equal(texture.image.height,64);
  assert.equal(texture.image.data[3],255);texture.dispose();
  assert.equal(validateTailoring({style:'skirt',fabric:'bad'}),null);
  assert.equal(validateTailoring({style:'skirt',fabric:encoded}).fabric,encoded);
});
