function orderedDisplays(displays) {
  return [...displays].sort((a,b)=>a.bounds.x-b.bounds.x||a.bounds.y-b.bounds.y||String(a.id).localeCompare(String(b.id)));
}
function selectDisplays(displays,target,primaryId,activeId) {
  const ordered=orderedDisplays(displays);
  if(target==='all') return ordered;
  const found=target==='primary'?ordered.find(d=>d.id===primaryId):
    target==='active'?ordered.find(d=>d.id===activeId):ordered[Number(target)-1];
  return found?[found]:[];
}
module.exports={orderedDisplays,selectDisplays};
