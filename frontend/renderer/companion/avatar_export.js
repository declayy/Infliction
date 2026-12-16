import * as THREE from './js/three.module.js';

// MToon uses shaders that the glTF exporter cannot serialize. Convert a
// separate scene to standard materials while retaining its texture maps.
function exportSceneCopy(scene) {
  const copy = scene.clone(true), nodes = new Map(), materials = new Map(), textures = [];
  function pair(source, target) {
    nodes.set(source,target);
    for (let i=0; i<source.children.length; i++) pair(source.children[i],target.children[i]);
  }
  pair(scene,copy);
  function normalizeDiffuse(material) {
    if (!material.color || Math.max(...material.color.toArray()) <= 1) return;
    const map=material.map, factor=material.color.toArray();
    if (!map) {
      material.color.setRGB(...factor.map(v=>Math.min(1,Math.max(0,v))));
      return;
    }
    const image=map.image;
    if (!image?.width || !image?.height) throw new Error('Hauttextur kann nicht exportiert werden.');
    const canvas=document.createElement('canvas');
    canvas.width=image.width;canvas.height=image.height;
    const ctx=canvas.getContext('2d',{willReadFrequently:true});
    ctx.drawImage(image,0,0);
    const pixels=ctx.getImageData(0,0,canvas.width,canvas.height), srgb=map.colorSpace===THREE.SRGBColorSpace;
    const decode=v=>srgb ? (v<=0.04045 ? v/12.92 : ((v+0.055)/1.055)**2.4) : v;
    const encode=v=>srgb ? (v<=0.0031308 ? 12.92*v : 1.055*v**(1/2.4)-0.055) : v;
    const tables=factor.map(f=>Array.from({length:256},(_,i)=>
      Math.round(255*encode(Math.max(0,Math.min(1,decode(i/255)*f))))));
    for(let i=0;i<pixels.data.length;i+=4)
      for(let c=0;c<3;c++) pixels.data[i+c]=tables[c][pixels.data[i+c]];
    ctx.putImageData(pixels,0,0);
    const baked=map.clone();
    baked.source=new THREE.Source(canvas);
    baked.needsUpdate=true;
    textures.push(baked);
    material.map=baked;
    material.color.setRGB(1,1,1);
  }
  function convert(material) {
    if (!material) return material;
    const oversized=material?.color && Math.max(...material.color.toArray())>1;
    if (!material?.isShaderMaterial && !oversized) return material;
    if (material.isShaderMaterial && !material.isMToonMaterial) throw new Error('Shader-Material kann nicht als GLB exportiert werden.');
    if (!materials.has(material)) {
      const standard = material.isMToonMaterial ? new THREE.MeshStandardMaterial({
        color:material.color.clone(), map:material.map, normalMap:material.normalMap,
        normalScale:material.normalScale?.clone(), emissive:material.emissive.clone(),
        emissiveMap:material.emissiveMap, emissiveIntensity:material.emissiveIntensity,
        opacity:material.opacity, transparent:material.transparent, alphaTest:material.alphaTest,
        side:material.side, metalness:0, roughness:0.85
      }) : material.clone();
      standard.name=material.name;
      try { normalizeDiffuse(standard); } catch(error) { standard.dispose(); throw error; }
      materials.set(material,standard);
    }
    return materials.get(material);
  }
  try {
    for (const [source,target] of nodes) {
      if (!source.isMesh) continue;
      target.material = Array.isArray(source.material) ? source.material.map(convert) : convert(source.material);
      if (source.isSkinnedMesh) {
        const bones = source.skeleton.bones.map(bone=>nodes.get(bone));
        if (bones.some(bone=>!bone)) throw new Error('Avatar-Skelett liegt außerhalb der Szene.');
        target.bind(new THREE.Skeleton(bones,source.skeleton.boneInverses.map(m=>m.clone())),source.bindMatrix);
      }
    }
    return {scene:copy, dispose:()=>{materials.forEach(material=>material.dispose());textures.forEach(t=>t.dispose());}};
  } catch (error) {
    materials.forEach(material=>material.dispose());
    textures.forEach(texture=>texture.dispose());
    throw error;
  }
}

// Export the visible, currently edited scene as a portable binary glTF.
export async function exportAvatarScene(scene, animations = []) {
  if (!scene?.isObject3D) throw new Error('Kein Avatar geladen.');
  const { GLTFExporter } = await import('./js/GLTFExporter.js');
  const snapshot = exportSceneCopy(scene);
  try {
    const result = await new GLTFExporter().parseAsync(snapshot.scene, {
      binary:true, onlyVisible:true, animations
    });
    if (!(result instanceof ArrayBuffer) || result.byteLength < 12)
      throw new Error('GLB-Export fehlgeschlagen.');
    return new Uint8Array(result);
  } finally { snapshot.dispose(); }
}
