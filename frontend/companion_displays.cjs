const {orderedDisplays}=require('./screen_displays.cjs');
function describeDisplays(displays,primaryId,selectedId) {
  const effective=resolveOverlayDisplay(displays,primaryId,selectedId);
  return orderedDisplays(displays).map((d,i)=>({
    index:i+1,id:String(d.id),primary:String(d.id)===String(primaryId),
    selected:String(d.id)===String(effective?.id),width:d.workArea.width,height:d.workArea.height
  }));
}
function resolveOverlayDisplay(displays,primaryId,selectedId) {
  return displays.find(d=>String(d.id)===String(selectedId)) ||
    displays.find(d=>String(d.id)===String(primaryId)) || displays[0] || null;
}
function displayAtIndex(displays,index) {
  return Number.isInteger(index)&&index>0?orderedDisplays(displays)[index-1]||null:null;
}
module.exports={describeDisplays,resolveOverlayDisplay,displayAtIndex};
