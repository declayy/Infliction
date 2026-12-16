import test from 'node:test';
import assert from 'node:assert/strict';
import localModels from '../renderer/local_models.js';
const {localProfileModelId, selectedLocalProfile, ensureLocalProfile, localStartPayload} = localModels;

const profile = {modelPath:'F:\\AIModels\\test-00001-of-00002.gguf'};
const config = {...profile, profile:'qwen4', serverPath:'server.exe', mmprojPath:'vision.gguf',
  context:8192, gpuLayers:'auto', gpuFitTargetMiB:1024, fitContextMin:4096,
  flashAttention:'auto', cacheTypeK:'f16', cacheTypeV:'f16', cachePrompt:true,
  cacheReuse:0, toolCalling:true, specType:'none', specDraftNMax:3};
const profiles = {qwen4:profile};
const id = localProfileModelId(profile);
const settings = {model:id, llamaCpp:config};
test('local profiles match shard IDs on Windows and preserve vision options', () => {
  assert.equal(id, 'llama.cpp::test-00001-of-00002');
  assert.equal(selectedLocalProfile(settings, profiles), profile);
  assert.equal(selectedLocalProfile({...settings,model:'other'}, profiles), null);
  assert.equal(localStartPayload(config).mmproj_path, 'vision.gguf');
  assert.equal(localStartPayload({...config,mmprojOffload:false}).mmproj_offload,false);
  assert.equal(localStartPayload(config).mmproj_offload,true);
});
test('starts selected model once and waits for readiness', async () => {
  const calls = [];
  const request = async (path, opts) => {
    calls.push([path, opts]);
    if (path.endsWith('/start')) return {running:true,healthy:false,model_id:id.slice('llama.cpp::'.length)};
    return {running:calls.length > 1, healthy:calls.length > 1, model_id:id.slice('llama.cpp::'.length)};
  };
  assert.equal(await ensureLocalProfile({settings,profiles,request,wait:async()=>{}}), true);
  assert.equal(calls.filter(([path])=>path.endsWith('/start')).length, 1);
  assert.equal(JSON.parse(calls[1][1].body).model_path, profile.modelPath);
});

test('shows the backend load phase while waiting for model readiness', async () => {
  const notices = [];
  let polls = 0, started = false;
  const request = async path => {
    if (path.endsWith('/start')) {
      started = true;
      return {running:true, healthy:false, model_id:id.slice('llama.cpp::'.length),
        startup_progress:'Lade Modellgewichte vom Datenträger …'};
    }
    polls++;
    return {running:started, healthy:polls > 1, model_id:id.slice('llama.cpp::'.length)};
  };
  assert.equal(await ensureLocalProfile({settings,profiles,request,notify:value=>notices.push(value),wait:async()=>{}}), true);
  assert.match(notices.at(-1), /Datenträger/);
  assert.match(notices.at(-1), /Sek\./);
});
test('switches the managed runtime to the selected local model', async () => {
  const calls = [];
  const request = async (path, options) => {
    calls.push([path, options]);
    if (path.endsWith('/status'))
      return calls.filter(([entry])=>entry.endsWith('/status')).length === 1
        ? {running:true,model_id:'other'} : {running:false};
    if (path.endsWith('/stop')) return {running:false};
    return {running:true,healthy:true,model_id:id.slice('llama.cpp::'.length)};
  };
  assert.equal(await ensureLocalProfile({settings,profiles,request}), true);
  assert.deepEqual(calls.map(([path])=>path.split('/').at(-1)), ['status','stop','status','start']);
});

test('does not silently accept a failed stop or failed start', async () => {
  await assert.rejects(ensureLocalProfile({settings,profiles,request:async path=>
    path.endsWith('/status') ? {running:true,model_id:'other'} :
      path.endsWith('/stop') ? {running:false} : {running:true,healthy:false}}), /ließ sich nicht beenden/);
  await assert.rejects(ensureLocalProfile({settings,profiles,request:async path=>
    path.endsWith('/status') ? {running:false} : {running:false,failure_message:'load failed'}}), /load failed/);
  assert.equal(await ensureLocalProfile({settings:{model:'remote'},profiles,request:()=>{throw Error('unexpected');}}), false);
});

test('long loading remains attached and reports an elapsed readiness deadline', async () => {
  let clock = 0, polls = 0;
  const request = async path => {
    if (path.endsWith('/start')) throw Error('must not restart a running model');
    polls++;
    return {running:true, healthy:false, model_id:id.slice('llama.cpp::'.length)};
  };
  await assert.rejects(ensureLocalProfile({settings,profiles,request,now:()=>clock,
    wait:async()=>{clock += 200_000;}}), /lädt weiterhin/);
  assert.ok(clock >= localModels.LOCAL_MODEL_START_TIMEOUT_MS);
  assert.ok(polls >= 4);
});

test('start request allows a full initial model cache scan', async () => {
  let startOptions;
  const request=async (path,options)=>{
    if(path.endsWith('/start')) {startOptions=options;return {running:true,healthy:true,model_id:id.slice('llama.cpp::'.length)};}
    return {running:false};
  };
  assert.equal(await ensureLocalProfile({settings,profiles,request}),true);
  assert.equal(startOptions.timeoutMs,0);
});
