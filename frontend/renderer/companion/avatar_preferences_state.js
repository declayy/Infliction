export function snapshotAvatarPreferences(state,{wardrobeChanged=false}={}) {
  const snapshot={
    characterConfig:state.characterConfig,selectedOutfit:state.selectedOutfit,
    garmentVisibility:state.garmentVisibility,wornGarments:state.wornGarments,
    tailoredGarments:state.tailoredGarments,clothEnabled:state.clothEnabled,
    heldPose:state.heldPose,scene:state.scene,sculpt:state.sculpt
  };
  if(wardrobeChanged){snapshot.selectedOutfit='';snapshot.garmentVisibility={};}
  return structuredClone(snapshot);
}
export function changesGeneratedWardrobe(input) {
  if(!input||typeof input!=='object'||Array.isArray(input))return false;
  const patch=input.params&&typeof input.params==='object'?input.params:input;
  return ['outfit','top','bottom','shoes','underwear','hat','hats'].some(key=>Object.hasOwn(patch,key));
}
