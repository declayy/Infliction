const fs=require('node:fs');
const path=require('node:path');
function inspectGcRuntime(root,exists=fs.existsSync) {
  if(!root) return null;
  const executable=path.join(root,'GustavosCompanion.exe');
  const unity=path.join(root,'UnityPlayer','GustavosCompanion3D.exe');
  const data=path.join(root,'UnityPlayer','GustavosCompanion3D_Data');
  return [executable,unity,data].every(p=>exists(p)) ? {root,executable,unity} : null;
}
function bundledGcRuntime(resources,appDirectory,exists=fs.existsSync) {
  return [resources&&path.join(resources,'gustavos-companion'),appDirectory&&path.join(appDirectory,'vendor','gc-runtime')]
    .filter(Boolean).map(root=>inspectGcRuntime(root,exists)).find(Boolean)||null;
}
module.exports={inspectGcRuntime,bundledGcRuntime};
