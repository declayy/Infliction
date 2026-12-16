import * as THREE from './js/three.module.js';

// A compact RGB fabric swatch is persisted with the garment configuration.
export const FABRIC_SIZE=32;
export const validFabric=value=>typeof value==='string'&&value.length===4096&&/^[A-Za-z0-9+/]+$/.test(value);
export function encodeFabric(rgb) {
  if(!(rgb instanceof Uint8Array)||rgb.length!==FABRIC_SIZE*FABRIC_SIZE*3) return null;
  let s='';for(const byte of rgb)s+=String.fromCharCode(byte);
  return btoa(s);
}
export function decodeFabric(value) {
  if(!validFabric(value)) return null;
  return Uint8Array.from(atob(value),c=>c.charCodeAt(0));
}
// Wrap the visible front swatch around the skirt, repeating it on the back.
export function createFabricTexture(value) {
  const rgb=decodeFabric(value);if(!rgb)return null;
  const w=128,h=64,data=new Uint8Array(w*h*4);
  for(let y=0;y<h;y++)for(let x=0;x<w;x++) {
    const u=(Math.cos((x+.5)/w*Math.PI*2)+1)/2;
    const sx=Math.min(FABRIC_SIZE-1,Math.floor(u*FABRIC_SIZE));
    const sy=Math.min(FABRIC_SIZE-1,Math.floor(y/h*FABRIC_SIZE));
    const a=(sy*FABRIC_SIZE+sx)*3,b=(y*w+x)*4;
    data[b]=rgb[a];data[b+1]=rgb[a+1];data[b+2]=rgb[a+2];data[b+3]=255;
  }
  const texture=new THREE.DataTexture(data,w,h,THREE.RGBAFormat);
  texture.colorSpace=THREE.SRGBColorSpace;
  texture.magFilter=THREE.LinearFilter;texture.minFilter=THREE.LinearMipMapLinearFilter;
  texture.generateMipmaps=true;texture.wrapS=THREE.RepeatWrapping;texture.needsUpdate=true;
  return texture;
}
