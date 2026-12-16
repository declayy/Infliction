const path=require('node:path');
const {inspectGcRuntime}=require('./gc_runtime.cjs');
const runtime=path.join(__dirname,'vendor','gc-runtime');
if(!inspectGcRuntime(runtime)) throw Error('Stage a complete GC runtime with npm run stage:gc first.');
const base=require('./package.json').build;
module.exports={...base,files:[...base.files,'gc_runtime.cjs','!vendor/gc-runtime/**/*'],
  extraResources:[...base.extraResources,{from:runtime,to:'gustavos-companion'}]};
