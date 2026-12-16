import test from 'node:test';
import assert from 'node:assert/strict';
import {referenceGarmentIntent,measureSkirt} from '../renderer/companion/reference_garment.js';
import {validateTailoring} from '../renderer/companion/tailored_garment.js';
test('reference garment requests distinguish skirts, dresses and unrelated prompts',()=>{
  assert.equal(referenceGarmentIntent('Übernimm den Rock aus diesem Bild'),'skirt');
  assert.equal(referenceGarmentIntent('Recreate the dress from this photo'),'dress');
  assert.equal(referenceGarmentIntent('Mach den Rock rot'),null);
});
function fixture() {
  const width=400,height=500,mask=new Float32Array(width*height).fill(1);
  const pixels=new Uint8ClampedArray(width*height*4);
  const points=[];points[23]={x:.4,y:.4};points[24]={x:.6,y:.4};
  points[25]={x:.44,y:.68};points[26]={x:.56,y:.68};
  for(let y=0;y<height;y++)for(let x=0;x<width;x++) {
    const t=(y/height-.4)/.28,half=.13+Math.max(0,t)*.07;
    const c=t>=0&&t<=1.12&&Math.abs(x/width-.5)<half?[32,75,165]:[185,135,105];
    pixels.set([...c,255],(y*width+x)*4);
  }
  return {points,mask,mw:width,mh:height,pixels,width,height};
}
test('measures a flared skirt and its color from sections',()=>{
  const fit=measureSkirt(fixture());
  assert.ok(fit);assert.ok(Math.abs(fit.length-1.12)<.09);
  assert.equal(fit.color,'#204ba5');assert.ok(fit.flare[4]>1.35);
  assert.deepEqual(validateTailoring({style:'skirt',...fit}),{style:'skirt',...fit,looseness:.5});
  assert.equal(validateTailoring({...fit,flare:[1,2]}),null);
  assert.equal(validateTailoring({...fit,flare:[1,1,1,1,Infinity]}),null);
});
test('rejects missing and occluded measurements',()=>{
  const f=fixture();f.points[25].visibility=.1;
  assert.equal(measureSkirt(f),null);
  assert.equal(measureSkirt({}),null);
});

