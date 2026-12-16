const fs=require('node:fs');
const path=require('node:path');
const {inspectGcRuntime}=require('../gc_runtime.cjs');
const source=process.argv[2]||process.env.INFLICTION_GC_PUBLISH;
const destination=path.resolve(__dirname,'../vendor/gc-runtime');
if(!source || !inspectGcRuntime(path.resolve(source))) {
  console.error('GC publish directory must contain GustavosCompanion.exe and UnityPlayer/GustavosCompanion3D.exe plus its _Data directory.');
  process.exit(1);
}
if(fs.existsSync(destination)) {
  console.error('Staging directory already exists. Move it aside before staging another build: '+destination);
  process.exit(1);
}
fs.mkdirSync(path.dirname(destination),{recursive:true});
try {
  fs.cpSync(path.resolve(source),destination,{recursive:true,errorOnExist:true,force:false});
  if(!inspectGcRuntime(destination)) throw Error('Staged runtime failed validation.');
  console.log('GC runtime staged at '+destination);
} catch(error) {
  console.error(error.message+'; inspect the partial staging directory before retrying.');
  process.exitCode=1;
}
