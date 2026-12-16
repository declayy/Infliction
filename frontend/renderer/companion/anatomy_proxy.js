import * as THREE from './js/three.module.js';
import {decodePack} from './vendor/mhx2/ara-pack.js';

const ASSETS=new URL('./vendor/ara3d/data/',import.meta.url);
const variants=new Set(['penis','penis2','vulva','vulva2']);
let basePromise;
function loadBase() {
  if (!basePromise) basePromise=fetch(new URL('base.pack',ASSETS)).then(r=>{
    if(!r.ok) throw new Error('Körperdaten konnten nicht geladen werden.');
    return r.arrayBuffer();
  }).then(b=>decodePack(new Uint8Array(b))).catch(e=>{basePromise=null;throw e;});
  return basePromise;
}
const uvKey=(u,v)=>[u,v].map(n=>Math.round(n*1e5)).join(',');

export function shapeProxyVertices(vertices, faces, shape={}) {
  const fields=['width','length','projection'];
  if(!shape || typeof shape!=='object' || Array.isArray(shape) ||
      Object.entries(shape).some(([k,v])=>!fields.includes(k)||!Number.isFinite(v)||v < -1||v > 1))
    throw new Error('Anatomieform benötigt width, length oder projection im Bereich -1 bis 1.');
  if(!fields.some(k=>shape[k])) return vertices;
  const edges=new Map(), adjacent=vertices.map(()=>new Set());
  for(const face of faces) for(let j=0;j<face.length;j++) {
    const a=face[j], b=face[(j+1)%face.length], key=[Math.min(a,b),Math.max(a,b)].join(',');
    edges.set(key,(edges.get(key)||0)+1);adjacent[a].add(b);adjacent[b].add(a);
  }
  const boundary=new Set();
  for(const [key,count] of edges) if(count===1) key.split(',').map(Number).forEach(i=>boundary.add(i));
  if(!boundary.size) throw new Error('Anschlussrand der Körpergeometrie fehlt.');
  const pivot=new THREE.Vector3();
  boundary.forEach(i=>pivot.add(vertices[i]));pivot.multiplyScalar(1/boundary.size);
  const distance=vertices.map(()=>Infinity), queue=[...boundary];
  queue.forEach(i=>distance[i]=0);
  for(let n=0;n<queue.length;n++) for(const j of adjacent[queue[n]]) if(distance[j]===Infinity) {
    distance[j]=distance[queue[n]]+1;queue.push(j);
  }
  return vertices.map((p,i)=>{
    const t=Math.min(1,distance[i]/3), w=t*t*(3-2*t);
    return new THREE.Vector3(
      p.x+(p.x-pivot.x)*(shape.width||0)*.35*w,
      p.y+(p.y-pivot.y)*(shape.length||0)*.35*w,
      p.z+(p.z-pivot.z)*(shape.projection||0)*.35*w);
  });
}

// Match MakeHuman vertex IDs to GLB vertices using the original UV corners.
// UV seams can produce several GLB vertices for the same source vertex.
export function matchBaseVertices(base, geometry) {
  const uv=geometry.attributes.uv;
  if(!uv) throw new Error('Hautmesh hat keine UV-Koordinaten.');
  const byUv=new Map();
  for(let i=0;i<uv.count;i++) {
    const key=uvKey(uv.getX(i),1-uv.getY(i));
    if(!byUv.has(key)) byUv.set(key,[]);
    byUv.get(key).push(i);
  }
  const {faceVerts,faceUVs,uvs}=base.arrays, result=new Map();
  for(let c=0;c<faceVerts.length;c++) {
    const v=faceVerts[c], t=faceUVs[c], found=byUv.get(uvKey(uvs[t*2],uvs[t*2+1]));
    if(found) {
      if(!result.has(v)) result.set(v,new Set());
      for(const i of found) result.get(v).add(i);
    }
  }
  return result;
}

export async function attachAnatomyProxy(scene, hips, params, variant) {
  if (!variants.has(variant) || !hips || !params || params.age<.5 ||
      params.detail==='low' || params.detail==='high' || params.restPose==='T')
    throw new Error('Anatomie benötigt einen erwachsenen Ara-Avatar mit mittlerer Detailstufe und A-Pose.');
  const [base,response]=await Promise.all([loadBase(),fetch(new URL('./vendor/mhx2/'+variant+'.mxa',import.meta.url))]);
  if(!response.ok) throw new Error('Anatomie-Proxy nicht verfügbar.');
  const asset=await response.json(), candidates=[];
  scene.traverse(n=>{
    if(n.isSkinnedMesh && n.skeleton.bones.includes(hips) &&
      [n.material].flat().some(m=>/skin/i.test(m?.name||''))) candidates.push(n);
  });
  if(!candidates.length) throw new Error('Ara-Hautmesh fehlt.');
  const source=candidates[0], skin=source.geometry, pos=skin.attributes.position;
  const index=skin.index, jointAttr=skin.attributes.skinIndex, weightAttr=skin.attributes.skinWeight;
  if(!index || !jointAttr || !weightAttr) throw new Error('Riggierte Ara-Hautgeometrie fehlt.');
  const matches=matchBaseVertices(base,skin);
  const helperCache=new Map(), basePos=base.arrays.positions;
  const helper=i=>{
    if(helperCache.has(i)) return helperCache.get(i);
    if(i<=13379) throw new Error('Körperreferenz '+i+' fehlt. Generiere den Avatar ohne verdeckende Kleidung.');
    const near=[];
    for(const [v,ids] of matches) {
      const d=(basePos[v*3]-basePos[i*3])**2+(basePos[v*3+1]-basePos[i*3+1])**2+(basePos[v*3+2]-basePos[i*3+2])**2;
      near.push([d,v,ids.values().next().value]);
    }
    near.sort((a,b)=>a[0]-b[0]);
    const selected=near.slice(0,6), delta=new THREE.Vector3();
    let sum=0;
    for(const [d,v,n] of selected) {
      const w=1/Math.max(d,1e-8), actual=new THREE.Vector3().fromBufferAttribute(pos,n);
      actual.sub(new THREE.Vector3().fromArray(basePos,v*3).multiplyScalar(.1));
      delta.addScaledVector(actual,w);sum+=w;
    }
    if(!sum) throw new Error('Keine Körperreferenzen für Hilfsgeometrie.');
    const value={point:new THREE.Vector3().fromArray(basePos,i*3).multiplyScalar(.1).addScaledVector(delta,1/sum),index:selected[0][2]};
    helperCache.set(i,value);return value;
  };
  const original=i=>{
    const ids=matches.get(i);
    if(!ids?.size) return helper(i).point.clone();
    return new THREE.Vector3().fromBufferAttribute(pos,ids.values().next().value);
  };
  const deleted=new Set();
  asset.proxy.delete_verts.forEach((v,i)=>{
    if(v) for(const n of matches.get(i)||[]) deleted.add(n);
  });
  if(!deleted.size) throw new Error('Anatomische Anschlussflächen fehlen im Hautmesh.');
  const box=asset.proxy.bounding_box, boxes=[box.x,box.z,box.y], axes=['x','z','y'];
  const scales=boxes.map(([a,b,s],d)=>{
    try { return Math.abs(original(b)[axes[d]]-original(a)[axes[d]])/s; }
    catch { return .1; }
  });
  const fitted=asset.proxy.fitting.map(([refs,weights,offset])=>{
    const p=new THREE.Vector3();
    refs.forEach((v,k)=>{if(weights[k]) p.addScaledVector(original(v),weights[k]);});
    p.x+=offset[0]*scales[0];p.y+=offset[1]*scales[1];p.z+=offset[2]*scales[2];
    return p;
  });
  const vertices=shapeProxyVertices(fitted,asset.mesh.faces,params.anatomyShape || {});
  const replacement=skin.clone(), kept=[], groups=[];
  const originalGroups=skin.groups.length ? skin.groups : [{start:0,count:index.count,materialIndex:0}];
  for(const g of originalGroups) {
    const start=kept.length;
    for(let j=g.start;j<g.start+g.count;j+=3) {
      const tri=[index.getX(j),index.getX(j+1),index.getX(j+2)];
      if(!tri.some(i=>deleted.has(i))) kept.push(...tri);
    }
    groups.push({start,count:kept.length-start,materialIndex:g.materialIndex});
  }
  if(kept.length===index.count) {replacement.dispose();throw new Error('Keine Körperflächen ersetzt.');}
  replacement.setIndex(kept);replacement.clearGroups();
  for(const g of groups) replacement.addGroup(g.start,g.count,g.materialIndex);
  const ji=[],sw=[];
  asset.proxy.fitting.forEach(([refs,weights])=>{
    const accum=new Map();
    refs.forEach((v,k)=>{
      if(!weights[k]) return;
      const n=matches.get(v)?.values().next().value ?? helper(v).index;
      for(let j=0;j<4;j++) {
        const bone=jointAttr.getComponent(n,j), w=Math.abs(weights[k])*weightAttr.getComponent(n,j);
        if(w) accum.set(bone,(accum.get(bone)||0)+w);
      }
    });
    const top=[...accum].sort((a,b)=>b[1]-a[1]).slice(0,4), sum=top.reduce((s,v)=>s+v[1],0)||1;
    for(let k=0;k<4;k++){ji.push(top[k]?.[0]||0);sw.push((top[k]?.[1]||0)/sum);}
  });
  const geo=new THREE.BufferGeometry(), outPos=[],outJ=[],outW=[],uv=[],triangles=[],lookup=new Map();
  asset.mesh.faces.forEach((face,f)=>{
    const tex=asset.mesh.uv_faces[f];
    const corners=face.map((v,k)=>{
      const key=v+':'+tex[k];
      if(!lookup.has(key)) {
        const n=outPos.length/3;lookup.set(key,n);
        outPos.push(...vertices[v].toArray());outJ.push(...ji.slice(v*4,v*4+4));
        outW.push(...sw.slice(v*4,v*4+4));
        const [u,w]=asset.mesh.uv_coordinates[tex[k]];uv.push(u,1-w);
      }
      return lookup.get(key);
    });
    for(let k=1;k+1<corners.length;k++) triangles.push(corners[0],corners[k],corners[k+1]);
  });
  geo.setAttribute('position',new THREE.Float32BufferAttribute(outPos,3));
  geo.setAttribute('uv',new THREE.Float32BufferAttribute(uv,2));
  geo.setAttribute('skinIndex',new THREE.Uint16BufferAttribute(outJ,4));
  geo.setAttribute('skinWeight',new THREE.Float32BufferAttribute(outW,4));
  geo.setIndex(triangles);geo.computeVertexNormals();
  const material=[source.material].flat().find(m=>/skin/i.test(m?.name||''));
  const patch=new THREE.SkinnedMesh(geo,material);
  patch.name='MHX2 anatomical surface';
  patch.position.copy(source.position);patch.quaternion.copy(source.quaternion);patch.scale.copy(source.scale);
  source.parent.add(patch);patch.bind(source.skeleton,source.bindMatrix);
  source.geometry=replacement;
  return {variant,dispose(){source.geometry=skin;replacement.dispose();patch.removeFromParent();geo.dispose();}};
}

// Transfer the second Ara build's garments to the anatomically complete body.
// Both builds use identical shape and rig parameters.
function mergeWardrobe(target, dressed) {
  const meshes=root=>{const out=[];root.traverse(n=>{if(n.isSkinnedMesh)out.push(n);});return out;};
  const names=n=>[n.material].flat().map(m=>m?.name||'');
  const nude=meshes(target), clothed=meshes(dressed);
  const existing=new Set(nude.flatMap(names)), bones=new Map();
  for(const mesh of nude) mesh.skeleton.bones.forEach((b,i)=>bones.set(b.name,[b,mesh.skeleton.boneInverses[i]]));
  for(const mesh of clothed) {
    if(names(mesh).some(n=>existing.has(n))) continue;
    const mapped=mesh.skeleton.bones.map(b=>bones.get(b.name));
    if(mapped.some(b=>!b)) throw new Error('Kleidung und Körper haben unterschiedliche Skelette.');
    const copy=mesh.clone(false);
    copy.name='Wardrobe_'+mesh.name;
    target.add(copy);
    copy.bind(new THREE.Skeleton(mapped.map(v=>v[0]),mapped.map(v=>v[1].clone())),mesh.bindMatrix);
  }
  const skin=nude.find(n=>names(n).includes('Skin')), covered=clothed.find(n=>names(n).includes('Skin'));
  if(!skin || !covered) throw new Error('Körperflächen für Kleidung fehlen.');
  const triangles=geometry=>{
    const uv=geometry.attributes.uv, idx=geometry.index, keys=new Set();
    const key=i=>uvKey(uv.getX(i),uv.getY(i));
    const tri=i=>[0,1,2].map(k=>key(idx.getX(i+k))).sort().join(';');
    for(let i=0;i<idx.count;i+=3) keys.add(tri(i));
    return {keys,tri};
  };
  const visible=triangles(covered.geometry).keys, geo=skin.geometry, idx=geo.index;
  const identify=triangles(geo).tri, kept=[];
  for(let i=0;i<idx.count;i+=3) if(visible.has(identify(i)))
    kept.push(idx.getX(i),idx.getX(i+1),idx.getX(i+2));
  geo.setIndex(kept);
}

// Bake the replacement into the saved GLB so it survives outside Infliction.
export async function bakeAnatomy(bytes, params, variant, wardrobeBytes=null) {
  const [{GLTFLoader},{GLTFExporter}]=await Promise.all([
    import('./js/GLTFLoader.js'),import('./js/GLTFExporter.js')
  ]);
  const buffer=bytes.buffer.slice(bytes.byteOffset,bytes.byteOffset+bytes.byteLength);
  const gltf=await new GLTFLoader().parseAsync(buffer,'');
  let hips;
  gltf.scene.traverse(n=>{if(n.isBone && n.name==='Hips') hips=n;});
  let proxy, wardrobe;
  try {
    proxy=await attachAnatomyProxy(gltf.scene,hips,params,variant);
    if(wardrobeBytes) {
      const buffer=wardrobeBytes.buffer.slice(wardrobeBytes.byteOffset,wardrobeBytes.byteOffset+wardrobeBytes.byteLength);
      wardrobe=await new GLTFLoader().parseAsync(buffer,'');
      mergeWardrobe(gltf.scene,wardrobe.scene);
    }
    const result=await new GLTFExporter().parseAsync(gltf.scene,{
      binary:true, animations:gltf.animations, onlyVisible:false
    });
    if(!(result instanceof ArrayBuffer)) throw new Error('GLB-Export fehlgeschlagen.');
    return new Uint8Array(result);
  } finally {
    proxy?.dispose();
    const geometries=new Set(), materials=new Set(), textures=new Set();
    for(const root of [gltf.scene,wardrobe?.scene].filter(Boolean)) root.traverse(n=>{
      if(n.geometry) geometries.add(n.geometry);
      for(const m of [n.material].flat()) if(m) materials.add(m);
    });
    for(const m of materials) {
      for(const v of Object.values(m)) if(v?.isTexture) textures.add(v);
      m.dispose();
    }
    geometries.forEach(g=>g.dispose());textures.forEach(t=>t.dispose());
  }
}
