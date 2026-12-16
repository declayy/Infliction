(function(root) {
// llama.cpp exposes the first GGUF shard's filename stem as its model ID.
const LOCAL_MODEL_START_TIMEOUT_MS = 600_000;
function localProfileModelId(profile) {
  const path = String(profile?.modelPath || "");
  const filename = path.split(/[\\/]/).at(-1);
  return filename && /\.gguf$/i.test(filename)
    ? "llama.cpp::" + filename.slice(0, -5) : "";
}

function selectedLocalProfile(settings, profiles) {
  const config = settings?.llamaCpp;
  if (!config || settings.model !== localProfileModelId(config)) return null;
  const profile = profiles[config.profile];
  return profile && localProfileModelId(profile) === settings.model ? profile : null;
}

function localStartPayload(config) {
  return {
    server_path:config.serverPath, model_path:config.modelPath,
    mmproj_path:config.mmprojPath || null, mmproj_offload:config.mmprojOffload !== false, context:config.context,
    threads:config.threads ? Number(config.threads) : null,
    gpu_layers:config.gpuLayers, gpu_fit_target_mib:config.gpuFitTargetMiB,
    fit_context_min:config.fitContextMin, flash_attention:config.flashAttention,
    cache_type_k:config.cacheTypeK, cache_type_v:config.cacheTypeV,
    cache_prompt:config.cachePrompt, cache_reuse:config.cacheReuse,
    port:9931, uncensored_confirmed:true, tool_calling:config.toolCalling,
    spec_type:config.specType, spec_draft_n_max:config.specDraftNMax,
  };
}

async function ensureLocalProfile({settings, profiles, request, notify = () => {},
  wait = ms => new Promise(resolve => setTimeout(resolve, ms)), now = Date.now}) {
  if (!selectedLocalProfile(settings, profiles)) return false;
  const expected = localProfileModelId(settings.llamaCpp).slice('llama.cpp::'.length);
  let runtime = await request('/api/llama-cpp/status');
  if (runtime.running && runtime.model_id !== expected) {
    notify('Beende das bisherige lokale Modell, um das ausgewählte Profil zu laden …');
    await request('/api/llama-cpp/stop', {method:'POST'});
    runtime = await request('/api/llama-cpp/status');
    if (runtime.running)
      throw new Error('Das bisherige lokale Modell ließ sich nicht beenden. Bitte in den Modelleinstellungen erneut starten.');
  }
  if (!runtime.running) {
    notify('Lokales Modell wird geladen …');
    runtime = await request('/api/llama-cpp/start', {method:'POST', timeoutMs:0, body:JSON.stringify(localStartPayload(settings.llamaCpp))});
  }
  const startedAt = now();
  const elapsedLabel = () => {
    const elapsedSeconds = Math.max(0, Math.floor((now() - startedAt) / 1000));
    const minutes = Math.floor(elapsedSeconds / 60);
    const seconds = String(elapsedSeconds % 60).padStart(2, '0');
    return minutes ? `${minutes}:${seconds} Min.` : `${seconds} Sek.`;
  };
  const deadline = now() + LOCAL_MODEL_START_TIMEOUT_MS;
  while (!runtime.healthy && runtime.running && now() < deadline) {
    notify(`${runtime.startup_progress || 'Lokales Modell lädt …'} (${elapsedLabel()})`);
    await wait(1200);
    runtime = await request('/api/llama-cpp/status');
  }
  if (!runtime.healthy || runtime.model_id !== expected)
    throw new Error(runtime.failure_message || (runtime.running ? 'Das Modell lädt weiterhin. Laufzeitstatus prüfen oder erneut warten.' : 'Das lokale Modell ist noch nicht bereit. Laufzeitstatus prüfen.'));
  return true;
}

const api = {LOCAL_MODEL_START_TIMEOUT_MS, localProfileModelId, selectedLocalProfile, localStartPayload, ensureLocalProfile};
root.InflictionLocalModels = api;
if (typeof module !== "undefined" && module.exports) module.exports = api;
})(globalThis);
