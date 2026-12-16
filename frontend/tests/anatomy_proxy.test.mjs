import test from 'node:test';
import assert from 'node:assert/strict';
import * as THREE from '../renderer/companion/js/three.module.js';
import {matchBaseVertices,shapeProxyVertices} from '../renderer/companion/anatomy_proxy.js';

test('matches UV corners across GLB seams',()=>{
  const geometry=new THREE.BufferGeometry();
  geometry.setAttribute('uv',new THREE.Float32BufferAttribute([.2,.7,.2,.7,.4,.5],2));
  const base={arrays:{faceVerts:[8,9,8],faceUVs:[0,1,0],uvs:[.2,.3,.4,.5]}};
  const matches=matchBaseVertices(base,geometry);
  assert.deepEqual([...matches.get(8)],[0,1]);
  assert.deepEqual([...matches.get(9)],[2]);
});

test('shape edits preserve the attachment boundary',()=>{
  const points=[], faces=[];
  for(let y=0;y<7;y++) for(let x=0;x<7;x++) points.push(new THREE.Vector3(x,y,x*.1));
  for(let y=0;y<6;y++) for(let x=0;x<6;x++) {
    const i=y*7+x;faces.push([i,i+1,i+8,i+7]);
  }
  const changed=shapeProxyVertices(points,faces,{width:1,length:1,projection:1});
  assert.deepEqual(changed[0].toArray(),points[0].toArray());
  assert.deepEqual(changed[3].toArray(),points[3].toArray());
  assert.throws(()=>shapeProxyVertices(points,faces,{width:2}));
  const asymmetric=points.map(p=>p.clone());asymmetric[24].x+=.5;
  assert.notDeepEqual(shapeProxyVertices(asymmetric,faces,{width:1})[24].toArray(),asymmetric[24].toArray());
});
