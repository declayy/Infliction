const test=require('node:test');
const assert=require('node:assert/strict');
const path=require('node:path');
const {inspectGcRuntime,bundledGcRuntime}=require('../gc_runtime.cjs');
test('requires both WPF executable and complete Unity player',()=>{
  const root=path.join('published','gc');
  const required=[path.join(root,'GustavosCompanion.exe'),path.join(root,'UnityPlayer','GustavosCompanion3D.exe'),
    path.join(root,'UnityPlayer','GustavosCompanion3D_Data')];
  for(const missing of required) assert.equal(inspectGcRuntime(root,p=>required.includes(p)&&p!==missing),null);
  assert.equal(inspectGcRuntime(root,p=>required.includes(p)).executable,required[0]);
});
test('prefers packaged runtime and falls back to development staging',()=>{
  const packaged=path.join('resources','gustavos-companion');
  const dev=path.join('app','vendor','gc-runtime');
  const exists=p=>p.startsWith(packaged)||p.startsWith(dev);
  assert.equal(bundledGcRuntime('resources','app',exists).root,packaged);
  assert.equal(bundledGcRuntime('resources','app',p=>p.startsWith(dev)).root,dev);
  assert.equal(bundledGcRuntime('resources','app',()=>false),null);
});
