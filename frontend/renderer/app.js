/* ==========================================================================
   INFLICTION - Renderer: Explorer, Monaco-Editor, Agent-Chat
   ========================================================================== */

let desktopTranscript=null;
void import("./companion/desktop_transcript.js").then(({createDesktopTranscript})=>{
  const root=document.querySelector(".companion-heading");
  if(root)desktopTranscript=createDesktopTranscript(root,{onStop:()=>{
    state.abort?.abort();
    void import("./companion/speech_output.js").then(({stopSpeech})=>stopSpeech());
  }});
}).catch(()=>{});
const API = /^https?:$/.test(window.location.protocol)
  ? window.location.origin
  : "";
const DEFAULT_MODEL = "llama.cpp::Qwen4-35B-A3B-abliterated-UD-Q3_K_XL-00001-of-00002";
const OLD_LOCAL_DEFAULT_MODEL = "qwythos-v2-mtp-q6k:latest";
const PREVIOUS_DEFAULT_MODEL = "qwythos-v2-q4km:latest";
const LEGACY_DEFAULT_MODEL = "pdurlej/qwythos-9b-claude-mythos-5-1m:Q4_K_M";
const LOCAL_LLAMA_PROFILES = {
  qwen4: {
    label: "Qwen4 35B A3B Abliterated UD Q3 K XL",
    modelPath: "C:\\AIModels\\Qwen4-35B-A3B-Abliterated-UD-Q3_K_XL\\UD-Q3_K_XL\\Qwen4-35B-A3B-abliterated-UD-Q3_K_XL-00001-of-00002.gguf",
    mmprojPath: "C:\\AIModels\\Qwen4-35B-A3B-Abliterated-UD-Q3_K_XL\\mmproj-BF16.gguf",
    mmprojOffload: false, context: 8192, specType: "draft-mtp", specDraftNMax: 3,
  },
  gemma4: {
    label: "Gemma4 12B QAT Uncensored Balanced Q4 K M",
    modelPath: "C:\\AIModels\\Gemma4-12B-QAT-Uncensored-Balanced-Q4_K_M\\Gemma4-12B-QAT-Uncensored-HauhauCS-Balanced-Q4_K_M.gguf",
    mmprojPath: "C:\\AIModels\\Gemma4-12B-QAT-Uncensored-Balanced-Q4_K_M\\mmproj-Gemma4-12B-QAT-Uncensored-HauhauCS-Balanced-BF16.gguf",
    mmprojOffload: true, context: 16384, specType: "none", specDraftNMax: 3,
  },
};
const DEFAULT_LLAMA_CPP_SETTINGS = {
  profile: "qwen4",
  serverPath: "F:\\AIModels\\llama.cpp\\b13357\\llama-server.exe",
  modelPath: LOCAL_LLAMA_PROFILES.qwen4.modelPath,
  mmprojPath: LOCAL_LLAMA_PROFILES.qwen4.mmprojPath,
  mmprojOffload: LOCAL_LLAMA_PROFILES.qwen4.mmprojOffload,
  context: LOCAL_LLAMA_PROFILES.qwen4.context,
  threads: "",
  gpuLayers: "auto",
  gpuFitTargetMiB: 1024,
  fitContextMin: 4096,
  flashAttention: "auto",
  cacheTypeK: "f16",
  cacheTypeV: "f16",
  cachePrompt: true,
  cacheReuse: 0,
  toolCalling: true,
  specType: LOCAL_LLAMA_PROFILES.qwen4.specType,
  specDraftNMax: LOCAL_LLAMA_PROFILES.qwen4.specDraftNMax,
};

const $ = (s) => document.querySelector(s);
const $$ = (s) => Array.from(document.querySelectorAll(s));
const appContextMenu = window.InflictionContextMenu.create({ document, window });

const state = {
  tree: [],
  open: [],            // [{path, name, model, dirty, viewState}]
  active: null,        // path
  dirty: new Set(),
  expanded: new Set(),
  selected: null,
  busy: false,
  transitioning: false,
  abort: null,
  providers: [],
  settings: {
    model: DEFAULT_MODEL,
    activityGroup: "workspace",
    activePanel: "explorer",
    think: null,
    thinkDepth: "normal",
    reflect: true,
    secondReviewer: false,
    offlineInference: false,
    temperature: 0.6,
    top_p: 0.9,
    top_k: 40,
    seed: null,
    num_ctx: 32768,
    keepAlive: "10m",
    llamaCpp: { ...DEFAULT_LLAMA_CPP_SETTINGS },
    rainEffect: true,
    cornerFlash: true,
    outputSchemaText: "",
  },
  history: [],
  pendingImages: [],
  pendingImageBytes: 0,
  pendingImageGeneration: 0,
};

let quickOpenFiles = [];

// UI-Aktionen aus dem laufenden Modell-Stream duerfen nicht gegen `state.busy`
// laufen. Sie werden bis zum Ende der Antwort einsortiert und dann in der
// empfangenen Reihenfolge ausgefuehrt.
const deferredUiActions = [];
const DEFERRED_UI_ACTIONS = new Set([
  "project_switch", "project_created", "project_deleted", "trigger_self_review",
  "open_file", "close_tab",
]);

let drainingDeferred = false;

async function drainDeferredUiActions() {
  if (drainingDeferred) return;
  drainingDeferred = true;
  try {
    // Nicht weiterleeren, wenn inzwischen ein neuer Lauf begonnen hat:
    // handleUiAction würde die Aktion sonst wieder einreihen (Re-Entrancy).
    while (deferredUiActions.length && !state.busy) {
      const ev = deferredUiActions.shift();
      try {
        await handleUiAction(ev);
      } catch (e) {
        uiNote("Zurueckgestellte UI-Aktion fehlgeschlagen: " + (e?.message || String(e)));
      }
    }
  } finally {
    drainingDeferred = false;
  }
}

// Slash-Autocomplete: nur Namen/Beschreibungen aus /api/commands, kein Prompt.
let slashCommands = [];
let slashIndex = 0;

// Timer zum Trace-Ausblenden: nur die juengste Runde darf das Fenster schliessen.
let traceHideTimer = null;
let mcpEventCursor = 0;
let mcpEventStreamId = "";
let mcpEventWorkspace = "";
let mcpEventsBusy = false;
let mcpEventTimer = null;
let workerMemoryTimer = null;
let llamaStatusTimer = null;

// Projektindex kann durch eine beschaedigte Datei unlesbar sein; dann darf
// auf keinen Fall automatisch ein neues Projekt angelegt werden.
const CORRUPT_INDEX_STATUS =
  "Projektindex beschädigt - bitte Index sichern, kein automatisches Anlegen.";

try {
  const savedSettings = JSON.parse(localStorage.getItem("infliction.settings") || "{}");
  // Nur echte Objekte duerfen in die Settings gemischt werden. Ein gespeicherter
  // String/Array wuerde sonst Zeichen-/Indize-Schluessel in state.settings
  // schreiben; null/undefined wuerde spaeter Methodenaufrufe zerstoeren.
  if (savedSettings && typeof savedSettings === "object" && !Array.isArray(savedSettings)) {
    Object.assign(state.settings, savedSettings);
    const savedLlama = savedSettings.llamaCpp;
    state.settings.llamaCpp = savedLlama && typeof savedLlama === "object" && !Array.isArray(savedLlama)
      ? { ...DEFAULT_LLAMA_CPP_SETTINGS, ...savedLlama }
      : { ...DEFAULT_LLAMA_CPP_SETTINGS };
    if (!savedLlama || savedLlama.modelPath === "E:\\Models\\Qwythos-9B-v2\\Qwythos-9B-v2-MTP-Q6_K.gguf") {
      state.settings.llamaCpp = { ...DEFAULT_LLAMA_CPP_SETTINGS };
    } else if (savedLlama.serverPath === "E:\\Models\\llama.cpp\\b12801\\llama-server.exe") {
      state.settings.llamaCpp.serverPath = DEFAULT_LLAMA_CPP_SETTINGS.serverPath;
    }
    const previousQwenPath = "F:\\AIModels\\Qwen4-35B-A3B-Abliterated-UD-Q3_K_XL\\UD-Q3_K_XL\\Qwen4-35B-A3B-abliterated-UD-Q3_K_XL-00001-of-00002.gguf";
    const previousGemmaPath = "F:\\AIModels\\Gemma4-12B-QAT-Uncensored-Balanced-Q4_K_M\\Gemma4-12B-QAT-Uncensored-HauhauCS-Balanced-Q4_K_M.gguf";
    if (savedLlama?.modelPath === previousQwenPath) {
      state.settings.llamaCpp.modelPath = LOCAL_LLAMA_PROFILES.qwen4.modelPath;
      state.settings.llamaCpp.mmprojPath = LOCAL_LLAMA_PROFILES.qwen4.mmprojPath;
    } else if (savedLlama?.modelPath === previousGemmaPath) {
      state.settings.llamaCpp.modelPath = LOCAL_LLAMA_PROFILES.gemma4.modelPath;
      state.settings.llamaCpp.mmprojPath = LOCAL_LLAMA_PROFILES.gemma4.mmprojPath;
    }
    if(savedLlama && typeof savedLlama==="object" && !Object.hasOwn(savedLlama,"mmprojOffload")) {
      state.settings.llamaCpp.mmprojOffload = (
        savedLlama.modelPath === previousQwenPath
        || savedLlama.modelPath === LOCAL_LLAMA_PROFILES.qwen4.modelPath
      ) ? false : true;
    }
    if (!Object.hasOwn(LOCAL_LLAMA_PROFILES, state.settings.llamaCpp.profile)) {
      state.settings.llamaCpp.profile = state.settings.llamaCpp.modelPath === LOCAL_LLAMA_PROFILES.gemma4.modelPath ? "gemma4" : "qwen4";
    }
  }
  if (!savedSettings || typeof savedSettings !== "object" || !("think" in savedSettings)) {
    state.settings.think = null;
  }
  // Alter Standard war faktisch "aus". Normal denkt jetzt bei echten Aufgaben mit.
  if (!["auto", "normal", "extended"].includes(state.settings.thinkDepth)) {
    state.settings.thinkDepth = "normal";
  }
  const savedContext = Number(state.settings.num_ctx);
  const validLlamaContext = typeof state.settings.model === "string"
    && state.settings.model.startsWith("llama.cpp::")
    && Number.isInteger(savedContext) && savedContext >= 256 && savedContext <= 131072;
  if (!validLlamaContext && ![16384, 32768].includes(savedContext)) {
    state.settings.num_ctx = 32768;
  }
} catch (_) {}
// Persistierte Werte stammen aus localStorage und koennen von Hand oder durch
// eine aeltere/beschaedigte Version falsch getippt sein. Vor allen weiteren
// Vergleichen und Methodenaufrufen auf gueltige Typen zurueckfallen.
if (typeof state.settings.model !== "string" || !state.settings.model.trim()) {
  state.settings.model = DEFAULT_MODEL;
}
if (state.settings.think !== null && typeof state.settings.think !== "boolean") {
  state.settings.think = null;
}
if (typeof state.settings.reflect !== "boolean") state.settings.reflect = true;
if (typeof state.settings.secondReviewer !== "boolean") state.settings.secondReviewer = false;
if (typeof state.settings.offlineInference !== "boolean") state.settings.offlineInference = false;
if (typeof state.settings.rainEffect !== "boolean") state.settings.rainEffect = true;
if (typeof state.settings.cornerFlash !== "boolean") state.settings.cornerFlash = true;
if (!["5m", "10m", "30m"].includes(state.settings.keepAlive)) state.settings.keepAlive = "10m";
if (!["auto", "on", "off"].includes(state.settings.llamaCpp.flashAttention)) {
  state.settings.llamaCpp.flashAttention = "auto";
}
const LLAMA_KV_CACHE_TYPES = ["f32", "f16", "bf16", "f8_e4m3", "q8_0", "q4_0", "q4_1", "iq4_nl", "q5_0", "q5_1"];
if (!LLAMA_KV_CACHE_TYPES.includes(state.settings.llamaCpp.cacheTypeK)) {
  state.settings.llamaCpp.cacheTypeK = "f16";
}
if (!LLAMA_KV_CACHE_TYPES.includes(state.settings.llamaCpp.cacheTypeV)) {
  state.settings.llamaCpp.cacheTypeV = "f16";
}
if (typeof state.settings.llamaCpp.cachePrompt !== "boolean") {
  state.settings.llamaCpp.cachePrompt = true;
}
{
  const value = Number(state.settings.llamaCpp.cacheReuse);
  state.settings.llamaCpp.cacheReuse = Number.isInteger(value) && value >= 0 && value <= 4096
    ? value : 0;
  if (!state.settings.llamaCpp.cachePrompt) state.settings.llamaCpp.cacheReuse = 0;
}
// Der Slider erlaubt 0..1.5. Ein corrupt/tamperter localStorage-Wert darf
// weder Label noch Chat-Request entkoppelt werden (Runde 20).
const clampTemperature = (value) => {
  const num = Number(value);
  return Number.isFinite(num) ? Math.min(1.5, Math.max(0, num)) : 0.6;
};
state.settings.temperature = clampTemperature(state.settings.temperature);
const clampTopP = (value) => {
  const num = Number(value);
  return Number.isFinite(num) ? Math.min(1, Math.max(0, num)) : 0.9;
};
state.settings.top_p = clampTopP(state.settings.top_p);
const clampTopK = (value) => {
  const num = Number(value);
  return Number.isInteger(num) ? Math.min(1000, Math.max(1, num)) : 40;
};
state.settings.top_k = clampTopK(state.settings.top_k);
const normalizeSeed = (value) => {
  if (value === null || value === undefined || value === "") return null;
  const num = Number(value);
  return Number.isInteger(num) ? Math.min(2147483647, Math.max(0, num)) : null;
};
state.settings.seed = normalizeSeed(state.settings.seed);
if ([OLD_LOCAL_DEFAULT_MODEL, LEGACY_DEFAULT_MODEL, "hf.co/empero-ai/Qwythos-9B-v2-GGUF:Q4_K_M"].includes(state.settings.model)) {
  state.settings.model = DEFAULT_MODEL;
}
const settingsSchema = Number(state.settings.schemaVersion);
const hasSchema = Number.isFinite(settingsSchema);
if ((!hasSchema || settingsSchema < 7) && state.settings.model === PREVIOUS_DEFAULT_MODEL) {
  state.settings.model = DEFAULT_MODEL;
}
if (!hasSchema || settingsSchema < 6) {
  // Alte feste 600s-Grenze war zu aggressiv; Default laesst Agent laufen,
  // bis echter Stillstand erkannt wird.
  state.settings.runTimeout = null;
  state.settings.stallTimeout = 480;
}
const normTimeout = (v, min, max, fallback) => {
  if (v === null || v === undefined || v === "") return fallback;
  const n = Number(v);
  if (!Number.isFinite(n)) return fallback;
  return Math.max(min, Math.min(max, Math.round(n)));
};
state.settings.runTimeout = normTimeout(state.settings.runTimeout, 60, 14400, null);
state.settings.stallTimeout = normTimeout(state.settings.stallTimeout, 60, 3600, 480);
if (typeof state.settings.outputSchemaText !== "string") state.settings.outputSchemaText = "";
state.settings.schemaVersion = 12;
if (!["workspace", "agent", "review", "tools"].includes(state.settings.activityGroup)) {
  state.settings.activityGroup = "workspace";
}
if (typeof state.settings.activePanel !== "string" || !state.settings.activePanel) {
  state.settings.activePanel = "explorer";
}
if (state.settings.model.startsWith("qwen") || state.settings.model === "minicpm-v:8b") {
  state.settings.model = DEFAULT_MODEL;
}

function persistSettings() {
  try { localStorage.setItem("infliction.settings", JSON.stringify(state.settings)); }
  catch (_) {}
}

function loadLlamaCppForm() {
  const settings = state.settings.llamaCpp;
  $("#llamaModelProfile").value = settings.profile || "qwen4";
  $("#llamaServerPath").value = settings.serverPath;
  $("#llamaModelPath").value = settings.modelPath;
  $("#llamaMmprojPath").value = settings.mmprojPath;
  $("#llamaMmprojOffload").checked = settings.mmprojOffload !== false;
  $("#llamaContext").value = String(settings.context);
  $("#llamaThreads").value = settings.threads;
  $("#llamaGpuLayers").value = settings.gpuLayers;
  $("#llamaGpuFitTarget").value = String(settings.gpuFitTargetMiB);
  $("#llamaFitContextMin").value = String(settings.fitContextMin);
  $("#llamaFlashAttention").value = settings.flashAttention;
  $("#llamaCacheTypeK").value = settings.cacheTypeK;
  $("#llamaCacheTypeV").value = settings.cacheTypeV;
  $("#llamaCachePrompt").checked = settings.cachePrompt;
  $("#llamaCacheReuse").value = String(settings.cacheReuse);
  $("#llamaToolCalling").checked = settings.toolCalling;
  $("#llamaMtp").checked = settings.specType === "draft-mtp";
}

function selectLlamaModelProfile(profileId) {
  const profile = LOCAL_LLAMA_PROFILES[profileId];
  if (!profile) return;
  const settings = state.settings.llamaCpp;
  settings.profile = profileId;
  settings.modelPath = profile.modelPath;
  settings.mmprojPath = profile.mmprojPath;
  settings.mmprojOffload = profile.mmprojOffload;
  settings.context = profile.context;
  settings.specType = profile.specType;
  settings.specDraftNMax = profile.specDraftNMax;
  settings.toolCalling = true;
  const filename = profile.modelPath.split(/[\\/]/).at(-1);
  state.settings.model = "llama.cpp::" + filename.slice(0, -5);
  persistSettings();
  void loadSettings({ updateWorkspace:false });
  loadLlamaCppForm();
  persistSettings();
  void loadLlamaCppStatus();
}

function persistLlamaCppForm() {
  const context = Math.max(256, Math.min(1048576, Number($("#llamaContext").value) || 8192));
  const fitContextMin = Number($("#llamaFitContextMin").value) || Math.min(4096, context);
  const cachePrompt = $("#llamaCachePrompt").checked;
  const cacheReuse = cachePrompt ? Math.max(0, Math.min(4096,
    Number($("#llamaCacheReuse").value) || 0)) : 0;
  if (!cachePrompt) $("#llamaCacheReuse").value = "0";
  state.settings.llamaCpp = {
    profile: $("#llamaModelProfile").value,
    serverPath: $("#llamaServerPath").value.trim().slice(0, 4000),
    modelPath: $("#llamaModelPath").value.trim().slice(0, 4000),
    mmprojPath: $("#llamaMmprojPath").value.trim().slice(0, 4000),
    mmprojOffload: $("#llamaMmprojOffload").checked,
    context,
    threads: $("#llamaThreads").value.trim(),
    gpuLayers: $("#llamaGpuLayers").value.trim() || "auto",
    gpuFitTargetMiB: Math.max(256, Math.min(32768,
      Number($("#llamaGpuFitTarget").value) || 1024)),
    fitContextMin: Math.min(context, Math.max(256, Math.min(1048576, fitContextMin))),
    flashAttention: $("#llamaFlashAttention").value,
    cacheTypeK: $("#llamaCacheTypeK").value,
    cacheTypeV: $("#llamaCacheTypeV").value,
    cachePrompt,
    cacheReuse,
    toolCalling: $("#llamaToolCalling").checked,
    specType: $("#llamaMtp").checked ? "draft-mtp" : "none",
    specDraftNMax: 3,
  };
  persistSettings();
}

const ACTIVITY_GROUPS = Object.freeze({
  workspace: ["explorer", "search", "git", "inspect"],
  agent: ["companion", "agents", "memory", "plan", "knowledge", "browser"],
  review: ["selfreview", "checkpoints", "debug"],
  tools: ["tools", "mcp", "lab", "platform"],
});

function activityGroupForPanel(panel) {
  return Object.keys(ACTIVITY_GROUPS).find((group) => ACTIVITY_GROUPS[group].includes(panel)) || null;
}

function selectActivityGroup(group, persist = true) {
  if (!Object.hasOwn(ACTIVITY_GROUPS, group)) return false;
  const changed = state.settings.activityGroup !== group;
  state.settings.activityGroup = group;
  document.querySelectorAll("[data-activity-group]").forEach((button) => {
    const selected = button.dataset.activityGroup === group;
    button.classList.toggle("active", selected);
    button.setAttribute("aria-pressed", selected ? "true" : "false");
  });
  document.querySelectorAll("[data-panel-group]").forEach((panelList) => {
    panelList.hidden = panelList.dataset.panelGroup !== group;
  });
  if (persist && changed) persistSettings();
  return true;
}
const appearanceController = window.InflictionAppearance.create({
  settings: state.settings,
  persistSettings,
  getMonaco: () => window.monaco,
  refreshMonaco: (monaco, colors, editorOpacity) => defineTheme(monaco, colors, editorOpacity),
});
appearanceController.initialize();
persistSettings();

let atmosphereCanvas = null;
let atmosphereContext = null;
let atmosphereFrame = null;
let atmosphereFlashTimer = null;
let atmosphereFlashHideTimer = null;
let atmosphereLastFrame = 0;
let atmosphereParticles = [];
function resizeAtmosphere() {
  if (!atmosphereCanvas || !atmosphereContext) return;
  const width = window.innerWidth;
  const height = window.innerHeight;
  const ratio = Math.min(1.25, window.devicePixelRatio || 1);
  atmosphereCanvas.width = Math.max(1, Math.round(width * ratio));
  atmosphereCanvas.height = Math.max(1, Math.round(height * ratio));
  atmosphereContext.setTransform(ratio, 0, 0, ratio, 0, 0);
  const count = Math.max(190, Math.min(620, Math.round(width * height / 3000)));
  atmosphereParticles = Array.from({ length: count }, () => ({
    x: Math.random() * width,
    y: Math.random() * height,
    radius: 1.35 + Math.random() * 0.9,
    speed: 80 + Math.random() * 55,
    drift: -3 + Math.random() * 6,
    alpha: 0.68 + Math.random() * 0.27,
    phase: Math.random() * Math.PI * 2,
  }));
}

function drawAtmosphere(time) {
  if (!state.settings.rainEffect || document.hidden || !atmosphereContext) {
    atmosphereFrame = null;
    atmosphereLastFrame = 0;
    return;
  }
  const width = window.innerWidth;
  const height = window.innerHeight;
  const delta = atmosphereLastFrame ? Math.min(0.04, (time - atmosphereLastFrame) / 1000) : 0;
  atmosphereLastFrame = time;
  atmosphereContext.clearRect(0, 0, width, height);
  for (const particle of atmosphereParticles) {
    particle.y += particle.speed * delta;
    particle.x += particle.drift * delta + Math.sin(particle.phase += delta * 0.4) * delta;
    if (particle.y > height + 3) {
      particle.y = -3;
      particle.x = Math.random() * width;
    }
    if (particle.x < 0) particle.x = width;
    else if (particle.x > width) particle.x = 0;
    atmosphereContext.beginPath();
    atmosphereContext.arc(particle.x, particle.y, particle.radius, 0, Math.PI * 2);
    atmosphereContext.globalAlpha = particle.alpha;
    atmosphereContext.fillStyle = getComputedStyle(document.documentElement)
      .getPropertyValue("--cold-pale").trim() || "#95c8e6";
    atmosphereContext.fill();
    atmosphereContext.globalAlpha = 1;
  }
  atmosphereFrame = window.requestAnimationFrame(drawAtmosphere);
}

function scheduleAtmosphereFlash() {
  clearTimeout(atmosphereFlashTimer);
  const flash = document.querySelector("#weatherFlash");
  if (!state.settings.cornerFlash || document.hidden || !flash) return;
  atmosphereFlashTimer = setTimeout(() => {
    flash.classList.remove("active");
    void flash.offsetWidth;
    flash.classList.add("active");
    clearTimeout(atmosphereFlashHideTimer);
    atmosphereFlashHideTimer = setTimeout(() => flash.classList.remove("active"), 1100);
    scheduleAtmosphereFlash();
  }, 3500 + Math.random() * 3000);
}

function stopAtmosphereFlash() {
  clearTimeout(atmosphereFlashTimer);
  clearTimeout(atmosphereFlashHideTimer);
  atmosphereFlashTimer = null;
  atmosphereFlashHideTimer = null;
  document.querySelector("#weatherFlash")?.classList.remove("active");
}

function stopAtmosphere() {
  stopAtmosphereFlash();
  if (atmosphereFrame !== null) window.cancelAnimationFrame(atmosphereFrame);
  atmosphereFrame = null;
  atmosphereLastFrame = 0;
  atmosphereContext?.clearRect(0, 0, window.innerWidth, window.innerHeight);
  window.removeEventListener("resize", resizeAtmosphere);
  document.removeEventListener("visibilitychange", syncAtmosphere);
}

function syncAtmosphere() {
  const rain = document.querySelector("#setRainEffect");
  const flash = document.querySelector("#setCornerFlash");
  if (rain) rain.checked = state.settings.rainEffect;
  if (flash) flash.checked = state.settings.cornerFlash;
  if (atmosphereContext) {
    if (state.settings.rainEffect && !document.hidden && atmosphereFrame === null) {
      resizeAtmosphere();
      atmosphereFrame = window.requestAnimationFrame(drawAtmosphere);
    } else if ((!state.settings.rainEffect || document.hidden) && atmosphereFrame !== null) {
      window.cancelAnimationFrame(atmosphereFrame);
      atmosphereFrame = null;
      atmosphereLastFrame = 0;
      atmosphereContext.clearRect(0, 0, window.innerWidth, window.innerHeight);
    }
  }
  if (!state.settings.cornerFlash || document.hidden) {
    stopAtmosphereFlash();
  } else {
    scheduleAtmosphereFlash();
  }
}

function initializeAtmosphere() {
  if (document.querySelector("#weatherCanvas")) return;
  const layer = document.createElement("div");
  layer.className = "weather-layer";
  layer.setAttribute("aria-hidden", "true");
  layer.innerHTML = '<canvas id="weatherCanvas"></canvas><div id="weatherFlash"></div><div class="design-motes" aria-hidden="true"><i></i><i></i><i></i><i></i><i></i><i></i></div>';
  document.body.prepend(layer);
  atmosphereCanvas = layer.querySelector("canvas");
  try { atmosphereContext = atmosphereCanvas.getContext("2d", { alpha: true }); }
  catch (_) { atmosphereContext = null; }
  window.addEventListener("resize", resizeAtmosphere, { passive: true });
  document.addEventListener("visibilitychange", syncAtmosphere);
  window.addEventListener("beforeunload", stopAtmosphere, { once: true });
  syncAtmosphere();
}

// Dialoge werden queued: ueberlappende Aufrufe duerfen sich nicht gegenseitig
// die Handler ueberschreiben und damit Promises ungeloest lassen.
let dialogOpen = false;
const dialogQueue = [];

function showDialog(options) {
  return new Promise((resolve) => {
    dialogQueue.push({ options, resolve });
    pumpDialogQueue();
  });
}

function pumpDialogQueue() {
  if (dialogOpen || !dialogQueue.length) return;
  const { options, resolve } = dialogQueue.shift();
  const { title, message = "", input = false, value = "", confirmLabel = "OK", danger = false,
    formFields = null, declineLabel = "Ablehnen", urlMode = false, url = "" } = options;
  dialogOpen = true;
  const host = $("#appDialog");
  const field = $("#dialogInput");
  const confirmButton = $("#dialogConfirm");
  const declineButton = $("#dialogDecline");
  const fieldsHost = $("#dialogFields");
  const urlHost = $("#dialogUrl");
  // Modal-Dialoge muessen den Fokus an den Ausloeser zurueckgeben, sonst
  // faellt er nach dem Verbergen auf <body> und die Tastaturnavigation
  // verliert ihren Kontext. Der dispatcher wird erst beim tatsaechlichen
  // Oeffnen gemerkt (nicht beim Einreihen in die Queue).
  const previousFocus = document.activeElement;
  let dialogActive = true;
  const restoreFocus = () => {
    if (!previousFocus || previousFocus === document.body) return;
    if (typeof previousFocus.focus !== "function") return;
    if (previousFocus.isConnected === false) return;
    previousFocus.focus();
  };
  const finish = (result) => {
    dialogActive = false;
    host.classList.add("hidden");
    host.onclick = null;
    host.onkeydown = null;
    document.removeEventListener("keydown", trapTab, true);
    $("#dialogCancel").onclick = null;
    declineButton.onclick = null;
    confirmButton.onclick = null;
    field.onkeydown = null;
    dialogOpen = false;
    resolve(result);
    restoreFocus();
    pumpDialogQueue();
  };

  $("#dialogTitle").textContent = title;
  $("#dialogMessage").textContent = message;
  field.classList.toggle("hidden", !input);
  fieldsHost.replaceChildren();
  fieldsHost.classList.toggle("hidden", !Array.isArray(formFields));
  urlHost.replaceChildren();
  urlHost.classList.toggle("hidden", !urlMode);
  if (urlMode) {
    try {
      const parsed = new URL(url);
      const hostLabel = document.createElement("strong");
      hostLabel.textContent = parsed.host;
      const fullUrl = document.createElement("code");
      fullUrl.textContent = url;
      urlHost.append(hostLabel, fullUrl);
    } catch (_) {
      const invalidUrl = document.createElement("code");
      invalidUrl.textContent = url;
      urlHost.append(invalidUrl);
    }
  }
  declineButton.classList.toggle("hidden", !Array.isArray(formFields) && !urlMode);
  declineButton.textContent = declineLabel;
  field.value = value;
  confirmButton.textContent = confirmLabel;
  confirmButton.className = danger ? "danger" : "primary";
  host.classList.remove("hidden");
  host.onclick = (event) => { if (event.target === host) finish(Array.isArray(formFields) || urlMode ? { action: "cancel" } : input ? null : false); };
  $("#dialogCancel").onclick = () => finish(Array.isArray(formFields) || urlMode ? { action: "cancel" } : input ? null : false);
  declineButton.onclick = () => finish({ action: "decline" });
  if (urlMode) {
    confirmButton.onclick = () => finish({ action: "accept" });
  } else if (Array.isArray(formFields)) {
    const controls = [];
    for (const spec of formFields) {
      if (!spec || typeof spec.name !== "string") continue;
      const wrap = document.createElement("label");
      wrap.className = "dialog-field";
      const caption = document.createElement("span");
      caption.textContent = `${spec.title || spec.name}${spec.required ? " *" : ""}`;
      wrap.append(caption);
      let control;
      const choices = Array.isArray(spec.options) ? spec.options : null;
      if (spec.type === "boolean") {
        control = document.createElement("input");
        control.type = "checkbox";
        control.checked = spec.default === true;
      } else if (choices) {
        control = document.createElement("select");
        if (spec.type === "array") control.multiple = true;
        if (!spec.required && spec.type !== "array") {
          const empty = document.createElement("option");
          empty.value = "";
          empty.textContent = "Auswählen …";
          control.append(empty);
        }
        for (const choice of choices) {
          const option = document.createElement("option");
          option.value = String(choice.value);
          option.textContent = choice.label;
          control.append(option);
        }
        if (spec.default !== undefined) {
          const values = Array.isArray(spec.default) ? spec.default.map(String) : [String(spec.default)];
          for (const option of control.options) option.selected = values.includes(option.value);
        }
      } else {
        control = document.createElement("input");
        control.type = spec.type === "number" || spec.type === "integer" ? "number" : "text";
        if (spec.type === "integer") control.step = "1";
        if (Number.isFinite(spec.minimum)) control.min = String(spec.minimum);
        if (Number.isFinite(spec.maximum)) control.max = String(spec.maximum);
        if (Number.isFinite(spec.minLength)) control.minLength = spec.minLength;
        if (Number.isFinite(spec.maxLength)) control.maxLength = spec.maxLength;
        if (spec.format === "email") control.type = "email";
        else if (spec.format === "uri") control.type = "url";
        else if (spec.format === "date") control.type = "date";
        else if (spec.format === "date-time") control.type = "datetime-local";
        if (typeof spec.default === "string" || typeof spec.default === "number") control.value = String(spec.default);
      }
      control.dataset.elicitationField = spec.name;
      if (spec.required && control.type !== "checkbox") control.required = true;
      wrap.append(control);
      if (spec.description) {
        const hint = document.createElement("small");
        hint.textContent = spec.description;
        wrap.append(hint);
      }
      fieldsHost.append(wrap);
      controls.push({ spec, control });
    }
    confirmButton.onclick = () => {
      const invalid = controls.find(({ control }) => !control.checkValidity());
      if (invalid) { invalid.control.reportValidity(); return; }
      const invalidMulti = controls.find(({ spec, control }) => spec.type === "array"
        && ([...control.selectedOptions].length < (Number.isFinite(spec.minItems) ? spec.minItems : 0)
          || (Number.isFinite(spec.maxItems) && [...control.selectedOptions].length > spec.maxItems)));
      if (invalidMulti) {
        invalidMulti.control.setCustomValidity("Bitte die erlaubte Anzahl an Optionen auswählen.");
        invalidMulti.control.reportValidity();
        invalidMulti.control.addEventListener("change", () => invalidMulti.control.setCustomValidity(""), { once: true });
        return;
      }
      const content = {};
      for (const { spec, control } of controls) {
        if (spec.type === "boolean") content[spec.name] = control.checked;
        else if (spec.type === "array") {
          const selected = [...control.selectedOptions].map((option) => option.value);
          if (selected.length || spec.required) content[spec.name] = selected;
        } else if (control.value !== "" || spec.required) {
          content[spec.name] = spec.type === "number" ? Number(control.value)
            : spec.type === "integer" ? Number.parseInt(control.value, 10) : control.value;
        }
      }
      finish({ action: "accept", content });
    };
  } else {
    confirmButton.onclick = () => finish(input ? field.value : true);
  }
  field.onkeydown = (event) => {
    if (event.key === "Enter") { event.preventDefault(); confirmButton.click(); }
    if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      $("#dialogCancel").click();
    }
  };
  host.onkeydown = (event) => {
    if (event.key === "Escape") { event.preventDefault(); $("#dialogCancel").click(); }
  };
  // aria-modal="true" verpflichtet zur echten Fokusfalle; ein reiner
  // Host-Handler greift nicht, wenn der Fokus (z. B. per Maus oder Skript)
  // hinter das Overlay geraten ist. Capture auf document faengt jeden Tab
  // ab, unabhaengig vom aktuellen Fokus (Runde 20).
  const trapTab = (event) => {
    if (event.key !== "Tab") return;
    const focusable = [...host.querySelectorAll(
      'button:not([disabled]), input:not([disabled]), select:not([disabled]), '
      + 'textarea:not([disabled]), [href], [tabindex]:not([tabindex="-1"])'
    )].filter((node) => !node.closest(".hidden"));
    if (!focusable.length) { event.preventDefault(); return; }
    const first = focusable[0];
    const last = focusable[focusable.length - 1];
    const inside = host.contains(document.activeElement);
    if (event.shiftKey && (!inside || document.activeElement === first)) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && (!inside || document.activeElement === last)) {
      event.preventDefault();
      first.focus();
    }
  };
  document.addEventListener("keydown", trapTab, true);
  requestAnimationFrame(() => {
    // Ein in derselben Frame geschlossener Dialog darf danach nicht doch
    // noch seinen (inzwischen versteckten) Eingabefokus setzen.
    if (dialogActive) (urlMode ? confirmButton : Array.isArray(formFields)
      ? fieldsHost.querySelector("input, select") || confirmButton : input ? field : confirmButton)?.focus();
  });
}

const askText = (title, value = "", message = "") => showDialog({ title, message, input: true, value });
const askConfirm = (title, message, options = {}) => showDialog({ title, message, ...options });

// ============================================================== UTIL
// Modelle und Browseraktionen brauchen gegebenenfalls laenger; der Wert ist nur
// eine harte Obergrenze gegen eine halboffene Verbindung. Startproben setzen
// einen deutlich kuerzeren timeoutMs-Wert.
const API_TIMEOUT_MS = 180_000;

async function api(path, opts = {}) {
  if (!API) throw new Error("Backend-Adresse fehlt; Infliction bitte neu starten.");
  const { timeoutMs = API_TIMEOUT_MS, ...fetchOpts } = opts;
  const controller = typeof AbortController === "function" ? new AbortController() : null;
  let timer = null;
  if (controller && timeoutMs > 0) {
    timer = setTimeout(() => controller.abort(), timeoutMs);
  }
  try {
    const res = await fetch(API + path, {
      headers: { "Content-Type": "application/json" },
      ...fetchOpts,
      ...(controller ? { signal: controller.signal } : {}),
    });
    if (!res.ok) {
      let msg = res.statusText;
      try { msg = (await res.json()).detail || msg; } catch (_) {}
      throw new Error(msg);
    }
    return res.json();
  } catch (e) {
    if (e && e.name === "AbortError") {
      throw new Error("Backend antwortet nicht (Zeitueberschreitung).");
    }
    throw e;
  } finally {
    if (timer) clearTimeout(timer);
  }
}

function setStatus(msg) {
  $("#sbMsg").textContent = msg || "";
  if(document.body.classList.contains("avatar-overlay"))desktopTranscript?.status(msg);
}

/** Globale Shortcuts duerfen die Texteingabe nicht unterbrechen. */
function isEditableTarget(target) {
  if (!target || target.nodeType !== 1) return false;
  const tag = target.tagName;
  return tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT"
    || target.isContentEditable === true;
}

function updateContextIndicator(promptTokens, contextBudget) {
  const el = $("#sbCtx");
  if (!el) return;
  const used = Number(promptTokens);
  const cap = Number.isFinite(contextBudget) && contextBudget > 0
    ? contextBudget : Math.max(1, Number(state.settings.num_ctx) || 32768);
  if (!Number.isFinite(used) || used <= 0) {
    el.textContent = "Kontext –";
    el.classList.remove("ctx-mid", "ctx-high");
    return;
  }
  const pct = Math.min(100, Math.round((used / cap) * 100));
  el.textContent = `Kontext ${pct}% (${used}/${cap})`;
  el.classList.toggle("ctx-high", pct >= 85);
  el.classList.toggle("ctx-mid", pct >= 65 && pct < 85);
}

function setAgentState(text, busy) {
  const el = $("#sbAgent");
  el.textContent = text;
  el.classList.toggle("busy", !!busy);
}

function extOf(name) {
  return (name.split(".").pop() || "").toLowerCase();
}

function langOf(name) {
  const map = {
    js: "javascript", jsx: "javascript", ts: "typescript", tsx: "typescript",
    py: "python", rb: "ruby", rs: "rust", go: "go", java: "java", c: "c",
    h: "c", cpp: "c", hpp: "c", cs: "csharp", php: "php", html: "html",
    htm: "html", css: "css", scss: "scss", less: "less", json: "json",
    md: "markdown", yml: "yaml", yaml: "yaml", toml: "toml", ini: "ini",
    sh: "shell", bash: "shell", ps1: "powershell", sql: "sql", xml: "xml",
    txt: "plaintext", log: "plaintext", csv: "plaintext", gitignore: "plaintext",
  };
  const e = extOf(name);
  return map[e] || (name.startsWith(".") ? "plaintext" : "plaintext");
}

function fileIcon(name) {
  if (name.startsWith(".")) return { ico: "◆", cls: "cfg" };
  const e = extOf(name);
  const icons = {
    js: "黄色", jsx: "黄色", ts: "蓝色", tsx: "蓝色",
    py: "🐍", rb: "红", rs: "橙", go: "青", java: "红",
    json: "{}", md: "M", css: "#", html: "◇", scss: "◇",
    yml: "⚙", yaml: "⚙", toml: "⚙", sh: ">_", ps1: ">_",
    sql: "▦", xml: "◇", php: "P", c: "C", h: "H", cpp: "C",
  };
  return { ico: icons[e] || "▪", cls: "file" };
}

// ======================================================= EXPLORER TREE
// Pfad des Knotens, der nach dem naechsten renderTree() wieder Fokus erhalten
// soll. renderTree() verbraucht den Wert genau einmal (Runde 19).
let treeFocusPath = null;

function renderTree() {
  const host = $("#tree");
  host.innerHTML = "";
  if (!state.tree.length) {
    $("#treeEmpty").classList.remove("hidden");
    host.classList.add("hidden");
    return;
  }
  $("#treeEmpty").classList.add("hidden");
  host.classList.remove("hidden");

  const walk = (nodes, depth) => {
    for (const n of nodes) {
      const el = document.createElement("div");
      const isDir = n.type === "dir";
      const isNote = n.type === "note";
      const open = state.expanded.has(n.path);
      el.className = "node " + (isDir ? "dir" : "file") + (isNote ? " note" : "");
      if (state.selected === n.path) el.classList.add("selected");
      if (state.dirty.has(n.path)) el.classList.add("dirty");
      el.style.paddingLeft = 8 + depth * 13 + "px";
      el.dataset.path = n.path;
      el.dataset.type = n.type;
      el.tabIndex = -1;
      el.title = n.path;

      if (isNote) {
        el.innerHTML = `<span class="ico">…</span><span class="nm">${escapeHtml(n.name)}</span>`;
        el.style.cursor = "default";
        el.style.color = "var(--dead)";
        el.style.fontStyle = "italic";
        host.appendChild(el);
        continue;
      }

      const arrow = isDir ? (open ? "▾" : "▸") : "";
      const ico = isDir ? "📁" : fileIcon(n.name).ico;
      el.innerHTML =
        `<span class="arrow ${open ? "open" : ""}">${arrow}</span>` +
        `<span class="ico">${ico}</span>` +
        `<span class="nm">${escapeHtml(n.name)}</span>`;

      const activate = async (restoreFocus = false) => {
        state.selected = n.path;
        if (isDir) {
          if (open) {
            state.expanded.delete(n.path);
          } else {
            state.expanded.add(n.path);
          }
          if (restoreFocus) treeFocusPath = n.path;
          renderTree();
          if (!open && (!n.children || !n.children.length)) {
            // Lazy: Kinder erst jetzt laden; loadChildren() zeichnet erneut.
            if (restoreFocus) treeFocusPath = n.path;
            await loadChildren(n);
          }
        } else {
          openFile(n.path);
        }
        if (restoreFocus) treeFocusPath = n.path;
        renderTree();
      };

      el.addEventListener("click", async (e) => {
        e.stopPropagation();
        await activate();
      });

      el.addEventListener("keydown", async (e) => {
        const items = [...host.querySelectorAll(".node")];
        const i = items.indexOf(e.currentTarget);
        let next = null;
        if (e.key === "ArrowDown") next = items[i + 1] || null;
        else if (e.key === "ArrowUp") next = items[i - 1] || null;
        else if (e.key === "Home") next = items[0] || null;
        else if (e.key === "End") next = items[items.length - 1] || null;
        else if (e.key === "ArrowRight") {
          if (isDir && !open) {
            e.preventDefault();
            await activate(true);
            return;
          }
          next = items[i + 1] || null;
        } else if (e.key === "ArrowLeft") {
          if (isDir && open) {
            e.preventDefault();
            await activate(true);
            return;
          }
          // Zum sichtbaren Elternknoten, falls vorhanden.
          const depth = parseInt(e.currentTarget.style.paddingLeft || "0", 10);
          for (let j = i - 1; j >= 0; j -= 1) {
            if (parseInt(items[j].style.paddingLeft || "0", 10) < depth) {
              next = items[j];
              break;
            }
          }
        } else if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          await activate(true);
          return;
        } else {
          return;
        }
        if (next) {
          e.preventDefault();
          next.focus();
        }
      });

      el.addEventListener("contextmenu", (e) => {
        e.preventDefault();
        e.stopPropagation();
        state.selected = n.path;
        host.querySelectorAll(".node.selected").forEach((node) => node.classList.remove("selected"));
        el.classList.add("selected");
        el.focus({ preventScroll: true });
        openExplorerContextMenu(n, e.clientX, e.clientY, el);
      });
      el.addEventListener("keydown", (e) => {
        if (e.key !== "ContextMenu" && !(e.shiftKey && e.key === "F10")) return;
        e.preventDefault();
        const rect = el.getBoundingClientRect();
        state.selected = n.path;
        openExplorerContextMenu(n, rect.left + 20, rect.top + 18, el);
      });

      host.appendChild(el);
      if (isDir && open && n.children) walk(n.children, depth + 1);
    }
  };
  walk(state.tree, 0);

  const focusPath = treeFocusPath;
  treeFocusPath = null;
  if (focusPath) {
    const focusEl = [...host.querySelectorAll(".node")].find(
      (node) => node.dataset.path === focusPath
    );
    if (focusEl) focusEl.focus({ preventScroll: true });
  }
}

function explorerNode(path, nodes = state.tree) {
  for (const node of nodes || []) {
    if (node.path === path) return node;
    const found = explorerNode(path, node.children || []);
    if (found) return found;
  }
  return null;
}

function parentRelativePath(path) {
  const normalized = String(path || "").replace(/\\/g, "/").replace(/\/$/, "");
  return normalized.includes("/") ? normalized.slice(0, normalized.lastIndexOf("/")) : "";
}

function childRelativePath(parent, name) {
  const cleanName = String(name || "").replace(/\\/g, "/").replace(/^\/+/, "");
  return parent ? `${parent.replace(/\/$/, "")}/${cleanName}` : cleanName;
}

async function copyText(value) {
  const text = String(value || "");
  try {
    if (navigator.clipboard?.writeText) await navigator.clipboard.writeText(text);
    else {
      const input = document.createElement("textarea");
      input.value = text;
      input.style.position = "fixed";
      input.style.opacity = "0";
      document.body.appendChild(input);
      input.select();
      const copied = document.execCommand("copy");
      input.remove();
      if (!copied) throw new Error("Zwischenablage nicht verfügbar");
    }
    setStatus("In Zwischenablage kopiert");
  } catch (error) {
    setStatus("Kopieren fehlgeschlagen: " + (error?.message || String(error)));
  }
}

async function toggleExplorerFolder(path) {
  const node = explorerNode(path);
  if (!node || node.type !== "dir") return;
  state.selected = path;
  const opening = !state.expanded.has(path);
  if (opening) state.expanded.add(path);
  else state.expanded.delete(path);
  renderTree();
  if (opening && (!node.children || !node.children.length)) await loadChildren(node);
}

function openExplorerContextMenu(node, x, y, invoker) {
  const path = node.path;
  const isDir = node.type === "dir";
  appContextMenu.open({
    label: `Explorer: ${node.name}`,
    invoker,
    x,
    y,
    items: [
      { label: isDir ? "Ordner auf-/zuklappen" : "Öffnen", run: () => isDir ? toggleExplorerFolder(path) : openFile(path) },
      { label: "Neue Datei", run: () => doAction("newFile", { path: childRelativePath(isDir ? path : parentRelativePath(path), "neue_datei.py") }) },
      { label: "Neuer Ordner", run: () => doAction("newFolder", { path: childRelativePath(isDir ? path : parentRelativePath(path), "neuer_ordner") }) },
      { label: "Pfad kopieren", run: () => copyText(path) },
      { label: "Umbenennen", run: () => renameExplorerPath(path) },
      { label: "Löschen", danger: true, run: () => doAction("delete", { path }) },
      { label: "Aktualisieren", run: () => refreshTree() },
    ],
  });
}

async function renameExplorerPath(path) {
  if (state.busy || state.transitioning) return setStatus("Zum Umbenennen zuerst den Agenten stoppen.");
  const nextPath = await askText("Umbenennen", path, "Neuer Pfad relativ zum Projekt.");
  if (!nextPath || nextPath === path) return;
  const descendantsPrefix = path.endsWith("/") ? path : path + "/";
  const remapPath = (candidate) => candidate === path
    ? nextPath
    : candidate.startsWith(descendantsPrefix)
      ? nextPath + candidate.slice(path.length)
      : candidate;
  const affectedTabs = state.open.filter((tab) =>
    tab.path === path || tab.path.startsWith(descendantsPrefix));
  const activeTab = state.open.find((tab) => tab.path === state.active);
  const activeWillMove = !!activeTab && affectedTabs.includes(activeTab);
  if (activeWillMove) saveActiveViewState();
  try {
    await api("/api/rename", { method: "POST", body: JSON.stringify({ src: path, dst: nextPath }) });
    for (const tab of affectedTabs) {
      const oldPath = tab.path;
      const newTabPath = remapPath(oldPath);
      const model = window.monaco?.editor?.getModel?.(modelUri(oldPath))
        || window.monaco?.editor?.getModels?.().find((item) =>
          item.uri.toString() === modelUri(oldPath).toString());
      const currentContent = model?.getValue?.();
      const isDirty = tab.dirty || (currentContent !== undefined && currentContent !== tab.content);
      if (activeWillMove && oldPath === state.active) editor?.setModel(null);
      if (currentContent !== undefined) tab.content = currentContent;
      tab.path = newTabPath;
      tab.name = newTabPath.split("/").pop();
      tab.dirty = isDirty;
      state.dirty.delete(oldPath);
      if (isDirty) state.dirty.add(newTabPath);
      disposeModel(oldPath);
    }
    state.selected = state.selected ? remapPath(state.selected) : state.selected;
    state.expanded = new Set([...state.expanded].map(remapPath));
    if (activeWillMove) {
      state.active = remapPath(state.active);
      activateTab(state.active);
    } else {
      renderTabs();
      renderDirty();
    }
    await refreshTree();
    setStatus(`Umbenannt: ${nextPath}`);
  } catch (error) {
    setStatus("Umbenennen fehlgeschlagen: " + error.message);
  }
}

/** Kinder eines Ordners nachladen und im Baum einsetzen. */
async function loadChildren(node) {
  try {
    const kids = await api(
      "/api/dir?path=" + encodeURIComponent(node.path) + "&depth=1"
    );
    node.children = kids;
    node.loaded = true;
    renderTree();
  } catch (e) {
    setStatus("Ordner konnte nicht geladen werden: " + e.message);
  }
}

function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

// Monaco normalisiert "infliction:///pfad" beim Parsen auf "infliction:/pfad".
// Alle Vergleiche und Model-Lookups muessen ueber dieselbe URI-Instanz laufen.
function modelUri(path) {
  return window.monaco.Uri.parse("infliction:///" + path);
}

function disposeModel(path) {
  const monaco = window.monaco;
  if (!monaco) return;
  const uri = modelUri(path);
  // getModel ist der kanonische Weg; der getModels-Fallback haelt alte Mocks
  // und Monaco-Builds ohne getModel kompatibel.
  const model = monaco.editor.getModel?.(uri)
    || monaco.editor.getModels?.().find((x) => x.uri.toString() === uri.toString());
  if (model) model.dispose();
}

function overlayVisible(selector) {
  const el = $(selector);
  return !!el && !el.classList.contains("hidden");
}

function anyOverlayVisible() {
  return ["#appDialog", "#unlockOverlay", "#quickOpen"].some(overlayVisible);
}

async function refreshTree() {
  try {
    state.tree = await api("/api/tree");
    await reloadExpanded(state.tree);
    renderTree();
    renderDirty();
    renderQuickOpen();
    updateWsBar();
  } catch (e) {
    setStatus("Tree-Fehler: " + e.message);
  }
}

// ================================================= LIVE-FS (Explorer/Editor)
// Der Backend-Bus meldet Aenderungen als SSE. Ereignisse werden kurz
// gebuendelt, damit ein Schreibblock nicht Dutzende Tree-Refreshes ausloest.
let fsStream = null;
let fsSeq = 0;
let fsReconnectTimer = null;
let fsReconnectDelay = 1000;
let fsSyncTimer = null;
let fsSyncing = false;
let fsPaths = new Map();   // Pfad → letzte Aenderungsart
let fsTreeDirty = false;

function setFsStatus(text, live) {
  const el = $("#sbLive");
  if (!el) return;
  el.textContent = text;
  el.classList.toggle("live-on", !!live);
}

function scheduleFsReconnect() {
  if (fsReconnectTimer) clearTimeout(fsReconnectTimer);
  fsReconnectDelay = Math.min(fsReconnectDelay * 2, 30000);
  fsReconnectTimer = setTimeout(() => {
    fsReconnectTimer = null;
    connectFsEvents();
  }, fsReconnectDelay);
}

function connectFsEvents() {
  if (fsStream || typeof EventSource === "undefined" || !API) return;
  if (fsReconnectTimer) {
    clearTimeout(fsReconnectTimer);
    fsReconnectTimer = null;
  }
  try {
    fsStream = new EventSource(API + "/api/fs/events?since=" + fsSeq);
    fsStream.onopen = () => {
      fsReconnectDelay = 1000;
      setFsStatus("Live ✓", true);
    };
    fsStream.onmessage = (message) => {
      let ev;
      try { ev = JSON.parse(message.data); } catch (_) { return; }
      const seq = Number(ev.seq);
      if (Number.isInteger(seq) && seq >= 0) fsSeq = Math.max(fsSeq, seq);
      switch (ev.type) {
        case "fs_change":
          handleFsEvent(ev);
          break;
        default:
          break;
      }
    };
    fsStream.onerror = () => {
      if (fsStream) {
        try { fsStream.close(); } catch (_) {}
        fsStream = null;
      }
      setFsStatus("Live getrennt", false);
      scheduleFsReconnect();
    };
  } catch (_) {
    setFsStatus("Live nicht verfügbar", false);
    scheduleFsReconnect();
  }
}

function stopFsEvents() {
  if (fsReconnectTimer) { clearTimeout(fsReconnectTimer); fsReconnectTimer = null; }
  if (fsStream) { try { fsStream.close(); } catch (_) {} fsStream = null; }
  if (fsSyncTimer) { clearTimeout(fsSyncTimer); fsSyncTimer = null; }
}

// Der Backend-Watcher konfiguriert sich beim Verbinden auf die aktuelle
// Workspace. Nach einem Projektwechsel muss die SSE daher neu aufgebaut
// werden, sonst beobachtet er weiter den alten Ordner.
function restartFsEventsForWorkspace() {
  stopFsEvents();
  fsSeq = 0;
  fsPaths = new Map();
  fsTreeDirty = false;
  connectFsEvents();
}

function handleFsEvent(ev) {
  if (!ev) return;
  if (ev.kind === "workspace") {
    fsPaths.clear();
    fsTreeDirty = true;
  } else if (typeof ev.path === "string" && ev.path) {
    fsPaths.set(ev.path.replace(/\\/g, "/"), ev.kind || "modified");
    fsTreeDirty = true;
  } else {
    return;
  }
  if (fsSyncTimer) clearTimeout(fsSyncTimer);
  fsSyncTimer = setTimeout(() => {
    fsSyncTimer = null;
    void syncFsChanges();
  }, 200);
}

async function syncFsChanges() {
  if (fsSyncing) return;
  fsSyncing = true;
  const paths = [...fsPaths.entries()];
  const treeDirty = fsTreeDirty;
  fsPaths = new Map();
  fsTreeDirty = false;
  try {
    if (treeDirty) await refreshTree();
    for (const [path, kind] of paths) {
      if (kind === "deleted") handleExternalDelete(path);
      else await reloadExternalFile(path);
    }
    setFsStatus("Live ✓", true);
  } catch (_) {
    setFsStatus("Live Fehler", false);
  } finally {
    fsSyncing = false;
    if (fsTreeDirty || fsPaths.size) {
      if (fsSyncTimer) clearTimeout(fsSyncTimer);
      fsSyncTimer = setTimeout(() => {
        fsSyncTimer = null;
        void syncFsChanges();
      }, 120);
    }
  }
}

async function reloadExternalFile(path) {
  const tab = state.open.find((t) => t.path === path);
  if (!tab) return;
  // Lokale, ungespeicherte Aenderungen haben immer Vorrang.
  if (tab.dirty || state.dirty.has(path)) return;
  let data;
  try {
    data = await api("/api/file?path=" + encodeURIComponent(path));
  } catch (_) {
    return;
  }
  if (!data || typeof data.content !== "string" || data.content === tab.content) return;
  tab.content = data.content;
  const monaco = window.monaco;
  const uri = monaco ? modelUri(tab.path) : null;
  const model = uri
    ? (monaco.editor.getModel?.(uri)
      || monaco.editor.getModels?.().find((x) => x.uri.toString() === uri.toString()))
    : null;
  const isActive = state.active === path;
  const selection = isActive && editor?.getSelection ? editor.getSelection() : null;
  if (model && typeof model.getValue === "function" && model.getValue() !== data.content) {
    if (typeof model.getFullModelRange === "function"
        && typeof model.pushEditOperations === "function") {
      model.pushEditOperations(
        [], [{ range: model.getFullModelRange(), text: data.content }], () => null,
      );
    } else if (typeof model.setValue === "function") {
      model.setValue(data.content);
    }
  }
  if (selection && isActive && editor?.setSelection) editor.setSelection(selection);
  if (isActive) updateLangStatus(tab.name);
}

function handleExternalDelete(path) {
  const tab = state.open.find((item) => item.path === path);
  if (!tab) return;
  if (tab.dirty || state.dirty.has(path)) {
    // Nicht still verwerfen: der Tab bleibt sichtbar und der Hinweis steht im Status.
    setStatus(`Datei extern gelöscht: ${tab.name} – ungespeicherte Änderungen bleiben erhalten.`);
    return;
  }
  void closeTab(path, true);
}

let workspaceSwitchId = 0;
let fileOpId = 0;
// Jeder Kontextwechsel (Projekt/Workspace) inkrementiert diese Generation.
// Ein noch laufendes openFile() darf danach keinen Tab mehr oeffnen.
let uiContextId = 0;

function fileOpStale(opId) {
  return opId !== fileOpId || state.busy;
}

async function reloadExpanded(nodes) {
  for (const node of nodes) {
    if (node.type !== "dir" || !state.expanded.has(node.path)) continue;
    try {
      node.children = await api("/api/dir?path=" + encodeURIComponent(node.path) + "&depth=1");
      node.loaded = true;
      await reloadExpanded(node.children);
    } catch (e) {
      setStatus("Ordner konnte nicht geladen werden: " + e.message);
    }
  }
}

function expandPath(path) {
  let current = "";
  for (const part of path.replace(/\\/g, "/").split("/").filter(Boolean)) {
    current = current ? `${current}/${part}` : part;
    state.expanded.add(current);
  }
}

function updateWsBar() {
  const el = $("#wsBar");
  if (el) {
    const p = $("#wsPath").textContent || "";
    el.textContent = p;
    el.title = p + "  (klicken zum Wechseln)";
  }
}

// ------------------------------------------------------ Laufwerke
async function loadDrives() {
  const bar = $("#driveBar");
  if (!bar) return;
  let list = [];
  try {
    list = await api("/api/drives");
  } catch (_) {
    /* alt-backend ohne /api/drives */
  }
  bar.innerHTML = "";
  if (!list.length) {
    bar.innerHTML = `<span class="drive none">keine Laufwerke</span>`;
    return;
  }
  const current = ($("#wsPath").textContent || "").replace(/[\\/].*$/, "").toUpperCase();
  for (const d of list) {
    const b = document.createElement("button");
    b.className = "drive" + (current === d.letter + ":" ? " active" : "");
    b.textContent = d.letter;
    b.title = `${d.path} - als Projekt öffnen`;
    b.addEventListener("click", () => switchWorkspace(d.path));
    bar.appendChild(b);
  }
}

async function switchWorkspace(dir) {
  if (!dir) return;
  if (state.busy || state.transitioning) {
    setStatus("Bitte zuerst den Agenten stoppen.");
    return;
  }
  const switchId = ++workspaceSwitchId;
  if (!(await confirmDiscardDirtyTabs("Workspace wechseln"))) return;
  if (switchId !== workspaceSwitchId) return;
  if (state.busy || state.transitioning) {
    setStatus("Bitte zuerst den Agenten stoppen.");
    return;
  }
  state.transitioning = true;
  const previousPath = $("#wsPath").textContent;
  try {
    const r = await api("/api/workspace", {
      method: "POST",
      body: JSON.stringify({ path: dir }),
    });
    if (switchId !== workspaceSwitchId) return;
    // Der Backend-Bus wechselt den Root und leert seinen Event-Ring. Die SSE
    // wird neu verbunden; der Client-Cursor wird dabei bewusst auf 0 gesetzt.
    restartFsEventsForWorkspace();
    closeAllTabs();
    state.selected = null;
    state.expanded.clear();
    // Der aktive Projekt bleibt erhalten (Backend aktualisiert nur dessen
    // Ordner) - der Chatverlauf darf nicht verschwinden, waehrend er noch
    // gesendet wird.
    renderStoredMessages(state.history);
    state.tree = [];
    $("#wsPath").textContent = r.workspace;
    $("#wsPath").title = r.workspace;
    renderTree();
    renderTabs();
    renderDirty();
    renderQuickOpen();
    updateWsBar();
    loadDrives();
    await loadProjects();
    setStatus("Workspace: " + r.workspace);
    void refreshTree();
  } catch (e) {
    if (switchId === workspaceSwitchId) {
      $("#wsPath").textContent = previousPath;
      $("#wsPath").title = previousPath;
      updateWsBar();
    }
    setStatus("Wechsel fehlgeschlagen: " + e.message);
  } finally {
    state.transitioning = false;
  }
}

function closeAllTabs() {
  uiContextId += 1;
  state.open.forEach((t) => {
    state.dirty.delete(t.path);
    disposeModel(t.path);
  });
  state.open = [];
  state.active = null;
  state.dirty.clear();
  quickOpenFiles = [];
  $("#editor").classList.add("hidden");
  $("#welcome").classList.remove("hidden");
  renderTabs();
  renderDirty();
  renderQuickOpen();
}

async function confirmDiscardDirtyTabs(action) {
  const dirty = state.open.filter((tab) => tab.dirty);
  if (!dirty.length) return true;
  const names = dirty.map((tab) => tab.path).join("\n");
  return askConfirm(
    "Ungespeicherte Änderungen",
    `${dirty.length} Datei(en) gehen beim ${action} verloren:\n\n${names}\n\nFortfahren?`,
    { confirmLabel: "Verwerfen und fortfahren", danger: true },
  );
}

// ========================================================== EDITOR
let editor = null;
let monacoReady = null;

function loadMonaco() {
  if (monacoReady) return monacoReady;
  monacoReady = new Promise((resolve, reject) => {
    const loader = document.createElement("script");
    // Vom Backend unter /monaco ausgeliefert (siehe server.py StaticFiles-Mount)
    loader.src = "/monaco/loader.js";
    loader.onload = () => {
      window.require.config({ paths: { vs: "/monaco" } });
      // AMD-Build: editor.main (nicht editor.api - das ist der ESM-Eintrag)
      window.require(
        ["vs/editor/editor.main"],
        () => {
          const monaco = window.monaco;
          if (!monaco) {
            reject(new Error("monaco-Global fehlt nach dem Laden"));
            return;
          }
          defineTheme(monaco);
          resolve(monaco);
        },
        (err) => reject(err || new Error("Monaco konnte nicht geladen werden"))
      );
    };
    loader.onerror = () =>
      reject(new Error("Monaco-Loader nicht gefunden - npm install ausführen"));
    document.head.appendChild(loader);
  });
  return monacoReady;
}

function defineTheme(monaco, palette = state.settings.appearance.colors, editorOpacity = state.settings.appearance.surfaces.editor) {
  // Worker-URL explizit setzen - Monaco erwartet das bei eigenem Hosting.
  self.MonacoEnvironment = {
    getWorker: () =>
      new Worker("/monaco/base/worker/workerMain.js"),
  };

  const color = (token) => String(palette[token] || "#d8d0ee").replace("#", "").toLowerCase();
  const shade = (token, alpha) => `#${color(token)}${alpha}`;
  const editorAlpha = Math.round((editorOpacity / 100) * 255).toString(16).padStart(2, "0");
  monaco.editor.defineTheme("infliction", {
    base: "vs-dark",
    inherit: true,
    rules: [
      { token: "", foreground: color("ink"), background: color("crypt") },
      { token: "comment", foreground: color("dead"), fontStyle: "italic" },
      { token: "keyword", foreground: color("violet-hot") },
      { token: "keyword.control", foreground: color("violet-pale") },
      { token: "string", foreground: color("ash") },
      { token: "string.escape", foreground: color("violet-pale") },
      { token: "number", foreground: color("violet-pale") },
      { token: "regexp", foreground: color("blood") },
      { token: "type", foreground: color("violet") },
      { token: "type.identifier", foreground: color("violet-hot") },
      { token: "identifier", foreground: color("ink") },
      { token: "function", foreground: color("violet-pale") },
      { token: "delimiter", foreground: color("corpse") },
      { token: "tag", foreground: color("violet-hot") },
      { token: "attribute.name", foreground: color("violet-pale") },
      { token: "attribute.value", foreground: color("ash") },
      { token: "variable", foreground: color("ink") },
      { token: "variable.predefined", foreground: color("violet-pale") },
      { token: "constant", foreground: color("violet-pale") },
      { token: "annotation", foreground: color("violet") },
      { token: "metatag", foreground: color("violet") },
      { token: "key", foreground: color("violet-hot") },
    ],
    colors: {
      "editor.background": shade("crypt", editorAlpha),
      "editor.foreground": `#${color("ink")}`,
      "editor.lineHighlightBackground": shade("tomb", "00"),
      "editor.lineHighlightBorder": `#${color("line")}`,
      "editorLineNumber.foreground": `#${color("dead")}`,
      "editorLineNumber.activeForeground": `#${color("violet-hot")}`,
      "editorCursor.foreground": `#${color("violet-hot")}`,
      "editor.selectionBackground": shade("violet-dead", "66"),
      "editor.inactiveSelectionBackground": shade("violet-dead", "33"),
      "editor.selectionHighlightBackground": shade("violet", "33"),
      "editor.wordHighlightBackground": shade("violet", "2e"),
      "editor.wordHighlightStrongBackground": shade("violet", "4d"),
      "editor.findMatchBackground": shade("violet", "59"),
      "editor.findMatchHighlightBackground": shade("violet", "33"),
      "editorBracketMatch.background": shade("violet", "33"),
      "editorBracketMatch.border": `#${color("violet-hot")}`,
      "editorGutter.background": shade("crypt", editorAlpha),
      "editorWhitespace.foreground": `#${color("line")}`,
      "editorIndentGuide.background1": `#${color("line-soft")}`,
      "editorIndentGuide.activeBackground1": `#${color("violet-dead")}`,
      "editorWidget.background": `#${color("grave")}`,
      "editorWidget.border": `#${color("line")}`,
      "editorSuggestWidget.background": `#${color("grave")}`,
      "editorSuggestWidget.border": `#${color("line")}`,
      "editorSuggestWidget.selectedBackground": shade("violet-dead", "55"),
      "list.hoverBackground": `#${color("tomb")}`,
      "list.activeSelectionBackground": shade("violet-dead", "55"),
      "list.focusBackground": shade("violet-dead", "66"),
      "scrollbarSlider.background": shade("violet-dead", "44"),
      "scrollbarSlider.hoverBackground": shade("violet-rot", "88"),
      "scrollbarSlider.activeBackground": shade("violet", "aa"),
      "minimap.background": shade("crypt", editorAlpha),
      "editorOverviewRuler.border": `#${color("line-soft")}`,
      "editorError.foreground": `#${color("blood")}`,
      "editorWarning.foreground": `#${color("warn")}`,
    },
  });
  monaco.editor.setTheme?.("infliction");
}

async function openFile(path) {
  const contextId = uiContextId;
  let tab = state.open.find((t) => t.path === path);
  if (!tab) {
    let data;
    try {
      data = await api("/api/file?path=" + encodeURIComponent(path));
    } catch (e) {
      setStatus("Öffnen fehlgeschlagen: " + e.message);
      return;
    }
    // Projekt-/Workspace-Wechsel während des Ladens hat diesen Tab bereits
    // verworfen. Sein Inhalt gehoert zum alten Kontext und darf nicht mehr
    // geoeffnet (und spaeter in den neuen Workspace gespeichert) werden.
    if (contextId !== uiContextId) return;
    // Parallel geoeffnete Tabs duerfen nicht doppelt in state.open landen.
    if (state.open.some((t) => t.path === path)) {
      activateTab(path);
      renderTabs();
      return;
    }
    tab = {
      path,
      name: path.split("/").pop(),
      content: data.content,
      dirty: false,
    };
    state.open.push(tab);
  }
  activateTab(path);
  renderTabs();
}

function saveActiveViewState() {
  if (!editor || typeof editor.saveViewState !== "function") return;
  const current = state.open.find((t) => t.path === state.active);
  if (!current || !editor.getModel?.()) return;
  try {
    current.viewState = editor.saveViewState();
  } catch (_) {
    // Ein verworfener/ungueltiger ViewState darf den Tabwechsel nicht blockieren.
  }
}

function activateTab(path, focusEditor = true) {
  // Monaco behaelt den ViewState nicht pro Modell; ohne explizites Sichern
  // springt Cursor/Scroll beim Rueckwechsel an den Dateianfang (Runde 22).
  if (state.active && state.active !== path) saveActiveViewState();
  state.active = path;
  const tab = state.open.find((t) => t.path === path);
  if (!tab) return;

  $("#welcome").classList.add("hidden");
  $("#editor").classList.remove("hidden");

  if (!editor) {
    // erstmalig aufbauen
  }
  ensureEditor().then(() => {
    const model = getOrCreateModel(tab);
    editor.setModel(model);
    const st = tab.viewState;
    if (st) editor.restoreViewState(st);
    if (focusEditor) editor.focus();
    updateLangStatus(tab.name);
  });
  renderTabs();
}

function getOrCreateModel(tab) {
  const monaco = window.monaco;
  const uri = modelUri(tab.path);
  let m = monaco.editor.getModel?.(uri)
    || monaco.editor.getModels?.().find((x) => x.uri.toString() === uri.toString());
  if (!m) {
    m = monaco.editor.createModel(tab.content, langOf(tab.name), uri);
    m.onDidChangeContent(() => {
      const t = state.open.find((x) => x.path === tab.path);
      if (!t) return;
      const isDirty = m.getValue() !== t.content;
      if (isDirty !== t.dirty) {
        t.dirty = isDirty;
        isDirty ? state.dirty.add(t.path) : state.dirty.delete(t.path);
        renderTabs();
        renderDirty();
        setNodeDirty(tab.path, isDirty);
      }
    });
  }
  return m;
}

/** Nur die betroffene Zeile aktualisieren, statt den ganzen Baum neu zu bauen. */
function setNodeDirty(path, dirty) {
  for (const node of $$("#tree .node")) {
    if (node.dataset.path === path) node.classList.toggle("dirty", dirty);
  }
}

let editorPromise = null;
function ensureEditor() {
  if (editorPromise) return editorPromise;
  editorPromise = loadMonaco().then((monaco) => {
    window.monaco = monaco;
    editor = monaco.editor.create($("#editor"), {
      value: "",
      language: "plaintext",
      theme: "infliction",
      fontFamily:
        "'Cascadia Code','JetBrains Mono','Fira Code',Consolas,monospace",
      fontSize: 13.5,
      lineHeight: 21,
      fontLigatures: true,
      minimap: { enabled: true, renderCharacters: false, maxColumn: 70 },
      scrollBeyondLastLine: false,
      smoothScrolling: true,
      cursorBlinking: "phase",
      cursorSmoothCaretAnimation: "on",
      renderLineHighlight: "all",
      bracketPairColorization: { enabled: true },
      guides: { bracketPairs: true, indentation: true },
      padding: { top: 12, bottom: 24 },
      automaticLayout: true,
      wordWrap: "off",
      tabSize: 2,
      fixedOverflowWidgets: true,
      suggestSelection: "first",
      quickSuggestions: { other: true, comments: false, strings: false },
    });

    editor.onDidChangeCursorPosition((e) => {
      $("#sbPos").textContent =
        `Zeile ${e.position.lineNumber}, Spalte ${e.position.column}`;
    });
    return editor;
  });
  return editorPromise;
}

function updateLangStatus(name) {
  const map = {
    javascript: "JavaScript", typescript: "TypeScript", python: "Python",
    json: "JSON", html: "HTML", css: "CSS", markdown: "Markdown",
    yaml: "YAML", rust: "Rust", go: "Go", java: "Java", c: "C",
    csharp: "C#", shell: "Shell", powershell: "PowerShell", sql: "SQL",
    xml: "XML", scss: "SCSS", toml: "TOML", plaintext: "Plain Text",
  };
  $("#sbLang").textContent = map[langOf(name)] || langOf(name);
}

function renderTabs() {
  const host = $("#tabs");
  host.setAttribute("role", "tablist");
  host.innerHTML = "";
  for (const t of state.open) {
    const el = document.createElement("div");
    el.className = "tab" + (state.active === t.path ? " active" : "") + (t.dirty ? " dirty" : "");
    el.setAttribute("role", "tab");
    // Roving tabindex: nur der aktive Tab ist per Tab-Taste erreichbar.
    el.setAttribute("tabindex", state.active === t.path ? "0" : "-1");
    el.setAttribute("aria-label", t.name + (t.dirty ? " (ungespeichert)" : ""));
    el.setAttribute("aria-selected", state.active === t.path ? "true" : "false");
    el.innerHTML =
      `<span class="dot"></span>` +
      `<span class="nm">${escapeHtml(t.name)}</span>` +
      `<span class="x" title="Schließen">×</span>`;
    el.title = t.path;
    el.addEventListener("click", (e) => {
      if (e.target.classList.contains("x")) {
        closeTab(t.path);
        e.stopPropagation();
      } else {
        activateTab(t.path);
      }
    });
    el.addEventListener("contextmenu", (e) => {
      e.preventDefault();
      e.stopPropagation();
      openTabContextMenu(t.path, e.clientX, e.clientY, el);
    });
    el.addEventListener("keydown", (e) => {
      if (e.key === "ContextMenu" || (e.shiftKey && e.key === "F10")) {
        e.preventDefault();
        const rect = el.getBoundingClientRect();
        openTabContextMenu(t.path, rect.left + 20, rect.top + 18, el);
        return;
      }
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        activateTab(t.path);
      } else if (e.key === "Delete" || e.key === "Backspace") {
        e.preventDefault();
        closeTab(t.path);
      } else if (e.key === "ArrowRight" || e.key === "ArrowLeft") {
        e.preventDefault();
        const i = state.open.findIndex((x) => x.path === t.path);
        const next = state.open[i + (e.key === "ArrowRight" ? 1 : -1)];
        if (next) {
          // Kein Editor-Fokus: sonst überschreibt der asynchrone then()
          // von activateTab() den Tab-Fokus als Microtask wieder.
          activateTab(next.path, false);
          requestAnimationFrame(() => {
            $$("#tabs .tab")[state.open.findIndex((x) => x.path === next.path)]?.focus();
          });
        }
      }
    });
    host.appendChild(el);
  }
}

function openTabContextMenu(path, x, y, invoker) {
  const tab = state.open.find((item) => item.path === path);
  if (!tab) return;
  appContextMenu.open({
    label: `Datei: ${tab.name}`,
    invoker,
    x,
    y,
    items: [
      { label: "Schließen", run: () => closeTab(path) },
      { label: "Andere Tabs schließen", run: async () => {
        for (const item of [...state.open]) if (item.path !== path) await closeTab(item.path);
      } },
      { label: "Speichern", run: () => saveTab(path) },
      { label: "Pfad kopieren", run: () => copyText(path) },
      { label: "Self-Review", disabled: selfReviewRunning || state.busy || state.dirty.has(path), run: () => runSelfReview([path]) },
    ],
  });
}

async function closeTab(path, force = false) {
  let idx = state.open.findIndex((t) => t.path === path);
  if (idx < 0) return;
  let t = state.open[idx];
  if (t.dirty && !force && !(await askConfirm(
    "Ungespeicherte Datei",
    `${t.name} ist ungespeichert. Änderungen verwerfen und schließen?`,
    { confirmLabel: "Verwerfen", danger: true },
  )))
    return;
  // Die Rueckfrage ist asynchron: Position und Tab koennen sich inzwischen
  // geaendert haben. Nicht den gemerkten Index splicen.
  idx = state.open.findIndex((x) => x.path === path);
  if (idx < 0) return;
  t = state.open[idx];
  state.open.splice(idx, 1);
  state.dirty.delete(path);
  disposeModel(path);
  if (state.active === path) {
    const next = state.open[Math.min(idx, state.open.length - 1)];
    state.active = null;
    if (next) activateTab(next.path);
    else {
      $("#editor").classList.add("hidden");
      $("#welcome").classList.remove("hidden");
    }
  }
  renderTabs();
  renderDirty();
  renderTree();
}

async function saveTab(path) {
  if (state.busy || state.transitioning) {
    return setStatus("Zum Speichern zuerst den Agenten stoppen.");
  }
  if (!path) return;
  const t = state.open.find((x) => x.path === path);
  if (!t) return;
  const monaco = window.monaco;
  const uri = monaco ? modelUri(t.path) : null;
  const m = uri
    ? (monaco.editor.getModel?.(uri)
      || monaco.editor.getModels?.().find((x) => x.uri.toString() === uri.toString()))
    : null;
  const content = m ? m.getValue() : t.content;
  try {
    await api("/api/file", {
      method: "POST",
      body: JSON.stringify({ path: t.path, content }),
    });
    if (state.busy || state.transitioning || !state.open.includes(t)) return;
    t.content = content;
    t.dirty = false;
    state.dirty.delete(t.path);
    renderTabs();
    renderDirty();
    renderTree();
    setStatus(`Gespeichert: ${t.name}`);
  } catch (e) {
    setStatus("Speichern fehlgeschlagen: " + e.message);
  }
}

async function saveActive() {
  return saveTab(state.active);
}

function renderDirty() {
  const host = $("#dirtyList");
  host.innerHTML = "";
  if (!state.dirty.size) {
    host.innerHTML = `<div class="dirty-item" style="color:var(--dead)">Keine Änderungen</div>`;
    return;
  }
  for (const p of state.dirty) {
    const el = document.createElement("div");
    el.className = "dirty-item";
    el.innerHTML = `<span class="st">●</span><span class="nm">${escapeHtml(p.split("/").pop())}</span>`;
    el.title = p;
    el.addEventListener("click", () => openFile(p));
    host.appendChild(el);
  }
}

// ==================================================== QUICK OPEN (Strg+P)
function allFlat(nodes = state.tree, out = []) {
  for (const n of nodes) {
    out.push(n);
    if (n.children) allFlat(n.children, out);
  }
  return out;
}

function flattenFiles(nodes, out = []) {
  for (const n of nodes || []) {
    if (n.type === "file") out.push(n);
    if (n.children) flattenFiles(n.children, out);
  }
  return out;
}

async function loadQuickOpenFiles() {
  try {
    quickOpenFiles = flattenFiles(await api("/api/tree/all"));
  } catch (_) {
    quickOpenFiles = allFlat().filter((n) => n.type === "file");
  }
}

function renderQuickOpen(filter = "") {
  const list = $("#qoList");
  if (!list) return;
  const f = filter.toLowerCase();
  const source = quickOpenFiles.length
    ? quickOpenFiles
    : allFlat().filter((n) => n.type === "file");
  const items = source
    .filter((n) => !f || n.name.toLowerCase().includes(f) || n.path.toLowerCase().includes(f))
    .slice(0, 60);
  list.innerHTML = "";
  items.forEach((n, i) => {
    const el = document.createElement("div");
    el.className = "qo-item" + (i === 0 ? " sel" : "");
    el.setAttribute("role", "option");
    el.setAttribute("aria-selected", i === 0 ? "true" : "false");
    el.innerHTML = `<span>${escapeHtml(n.name)}</span><span class="pth">${escapeHtml(n.path)}</span>`;
    el.addEventListener("click", () => {
      openFile(n.path);
      hideQuickOpen();
    });
    list.appendChild(el);
  });
}

let quickOpenOpener = null;

async function showQuickOpen() {
  // Fokus dorthin zurueckgeben, woher Strg+P kam (Runde 19). Ohne Merken
  // faellt der Fokus nach Escape auf <body> oder immer in den Editor.
  const active = document.activeElement;
  quickOpenOpener = active && active !== document.body && active !== $("#qoInput")
    ? active : null;
  $("#quickOpen").classList.remove("hidden");
  $("#qoInput").value = "";
  renderQuickOpen();
  $("#qoInput").focus();
  await loadQuickOpenFiles();
  renderQuickOpen($("#qoInput").value);
}
function hideQuickOpen() {
  $("#quickOpen").classList.add("hidden");
  const opener = quickOpenOpener;
  quickOpenOpener = null;
  if (opener && opener.isConnected && !opener.closest(".hidden")) {
    opener.focus();
  } else if (editor) {
    editor.focus();
  }
}

async function loadSlashCommands() {
  try {
    const data = await api("/api/commands", {
      method: "POST",
      body: JSON.stringify({ action: "list" }),
    });
    const rows = [
      ...(Array.isArray(data.commands) ? data.commands : []),
      ...(Array.isArray(data.skills) ? data.skills : []),
    ];
    slashCommands = rows.map((row) => ({
      name: String(row?.name || ""),
      desc: String(row?.description || ""),
    })).filter((row) => /^[A-Za-z0-9_.-]{1,60}$/.test(row.name));
  } catch (_) {
    slashCommands = [];
  }
  // Wenn `/` schon getippt wurde, bevor /api/commands antwortete, muss das
  // Menue jetzt nachgerendert werden - sonst bleibt es bis zum naechsten
  // Tastendruck unsichtbar.
  renderSlashMenu();
}

function activeSlashQuery() {
  const input = $("#input");
  if (!input) return null;
  const match = /^\/([^\s/]*)$/.exec(String(input.value || ""));
  return match ? match[1].toLowerCase() : null;
}

function hideSlashMenu() {
  const menu = $("#slashMenu");
  if (!menu) return;
  menu.classList.add("hidden");
  menu.innerHTML = "";
  slashIndex = 0;
}

function renderSlashMenu() {
  const menu = $("#slashMenu");
  if (!menu) return;
  const query = activeSlashQuery();
  if (query === null || !slashCommands.length) {
    hideSlashMenu();
    return;
  }
  const matches = slashCommands
    .filter((cmd) => cmd.name.toLowerCase().startsWith(query))
    .slice(0, 8);
  if (!matches.length) {
    hideSlashMenu();
    return;
  }
  slashIndex = Math.min(slashIndex, matches.length - 1);
  menu.innerHTML = "";
  matches.forEach((cmd, i) => {
    const el = document.createElement("div");
    el.className = "slash-item" + (i === slashIndex ? " sel" : "");
    el.setAttribute("role", "option");
    const name = document.createElement("span");
    name.className = "sl-name";
    name.textContent = "/" + cmd.name;
    const desc = document.createElement("span");
    desc.className = "sl-desc";
    desc.textContent = cmd.desc;
    el.append(name, desc);
    el.addEventListener("mousedown", (event) => {
      event.preventDefault();
      insertSlashCommand(cmd.name);
    });
    menu.appendChild(el);
  });
  menu.classList.remove("hidden");
}

function insertSlashCommand(name) {
  const input = $("#input");
  if (!input) return;
  input.value = "/" + name + " ";
  hideSlashMenu();
  input.focus();
  autoGrow();
}

// ============================================================ CHAT
function renderMarkdown(text) {
  const codeBlocks = [];
  let t = escapeHtml(text);
  // Codeblocker zuerst sichern: Backticks oder ** darin duerfen danach
  // nicht als Inline-Markup interpretiert werden.
  t = t.replace(/```([\w+-]*)\n([\s\S]*?)```/g, (_, _lang, code) => {
    const token = `\u0000CB${codeBlocks.length}\u0000`;
    codeBlocks.push(`<pre><code>${code}</code></pre>`);
    return token;
  });
  t = t.replace(/`([^`\n]+)`/g, "<code>$1</code>");
  // headers
  t = t.replace(/^### (.+)$/gm, "<h3>$1</h3>");
  t = t.replace(/^## (.+)$/gm, "<h2>$1</h2>");
  t = t.replace(/^# (.+)$/gm, "<h1>$1</h1>");
  t = t.replace(/^---$/gm, "<hr>");
  // bold / italic
  t = t.replace(/\*\*\*([^*]+)\*\*\*/g, "<b><i>$1</i></b>");
  t = t.replace(/\*\*([^*]+)\*\*/g, "<b>$1</b>");
  t = t.replace(/(^|[^*])\*([^*\n]+)\*/g, "$1<i>$2</i>");
  // links
  t = t.replace(/\[([^\]]+)\]\((https?:[^)\s]+)\)/g,
    '<a href="$2" data-url="$2">$1</a>');
  t = t.replace(/(^|[\s(])(https?:\/\/[^\s<)]+)/g, '$1<a href="$2" data-url="$2">$2</a>');
  // lists: aufeinanderfolgende Eintraege gehoeren in dieselbe <ul>
  t = t.replace(/(?:^(?:-|\d+\.) .+(?:\n|$))+/gm, (block) => {
    const items = block.trim().split(/\n/).map((line) => {
      const match = /^(?:-|\d+\.) (.+)$/.exec(line);
      return `<li>${match ? match[1] : line}</li>`;
    }).join("");
    return `<ul>${items}</ul>`;
  });
  t = t.replace(/\n{2,}/g, "<br><br>").replace(/\n/g, "<br>");
  return t.replace(/\u0000CB(\d+)\u0000/g, (_, index) =>
    codeBlocks[Number(index)] || "");
}

function addMessage(role, html, opts = {}) {
  const host = $("#messages");
  const el = document.createElement("div");
  el.className = "msg " + role;
  el.tabIndex = 0;
  el.setAttribute("aria-label", role === "user" ? "Eigene Nachricht" : "Antwort des Assistenten");
  el.innerHTML =
    `<div class="avatar">${role === "assistant" ? "✚" : "You"}</div>` +
    `<div class="bubble">${html}</div>`;
  el.addEventListener("contextmenu", (event) => {
    event.preventDefault();
    event.stopPropagation();
    openMessageContextMenu(el, event.target.closest("pre code"), event.clientX, event.clientY);
  });
  el.addEventListener("keydown", (event) => {
    if (event.key !== "ContextMenu" && !(event.shiftKey && event.key === "F10")) return;
    event.preventDefault();
    const rect = el.getBoundingClientRect();
    openMessageContextMenu(el, event.target.closest("pre code"), rect.left + 24, rect.top + 18);
  });
  host.appendChild(el);
  if (!opts.noScroll) host.scrollTop = host.scrollHeight;
  return el.querySelector(".bubble");
}

function openMessageContextMenu(message, code, x, y) {
  const bubble = message.querySelector(".bubble");
  const items = [];
  if (code) items.push({ label: "Code kopieren", run: () => copyText(code.textContent) });
  items.push({ label: "Nachricht kopieren", run: () => copyText(bubble?.innerText || bubble?.textContent || "") });
  appContextMenu.open({ label: "Nachrichtenaktionen", invoker: message, x, y, items });
}

function showTrace() {
  reopenTrace();
  $("#traceBody").innerHTML = "";
  return $("#traceBody");
}

/** Trace nach Auto-Hide wieder einblenden – ohne die Chronik zu löschen. */
function reopenTrace() {
  if (traceHideTimer) {
    clearTimeout(traceHideTimer);
    traceHideTimer = null;
  }
  const t = $("#trace");
  t.classList.remove("hidden");
  t.classList.remove("collapsed");
  $("#traceToggle").textContent = "▾";
  return $("#traceBody");
}

function traceLine(cls, html) {
  const body = $("#traceBody");
  if (!body) return;
  const el = document.createElement("div");
  el.className = "tr " + cls;
  el.innerHTML = html;
  body.appendChild(el);
  // DOM begrenzen: bei langen Laeufen wachst die Liste nicht unbegrenzt
  while (body.children.length > 260) body.removeChild(body.firstChild);
  scrollTrace();
  return el;
}

function scrollTrace() {
  const body = $("#traceBody");
  if (body) body.scrollTop = body.scrollHeight;
}

/** Denkblock anlegen: eigene Ueberschrift + eigene Scrollflaeche. */
function beginThinking() {
  const body = $("#traceBody");
  if (!body) return null;
  const el = document.createElement("div");
  el.className = "tr tr-thinking";
  el.innerHTML =
    `<div class="th-head">Denkprozess &middot; Reasoning</div>` +
    `<div class="th-body"></div>`;
  body.appendChild(el);
  scrollTrace();
  return el.querySelector(".th-body");
}

function appendThinking(host, text) {
  if (!host) return;
  // Wie bei Reflexionen: der DOM-Text darf bei langen Runs nicht unbegrenzt wachsen.
  host.textContent = (host.textContent + text).slice(0, 5000);
  // Immer zum aktuellsten Text scrollen, damit nichts "blockiert" wirkt
  host.scrollTop = host.scrollHeight;
  scrollTrace();
}

function hideTrace() {
  if (traceHideTimer) {
    clearTimeout(traceHideTimer);
    traceHideTimer = null;
  }
  $("#trace").classList.add("hidden");
}

async function clearChatHistory() {
  if (state.busy || state.transitioning) {
    return setStatus("Zum Löschen zuerst den Agenten stoppen.");
  }
  state.busy = true;
  $("#btnSend").disabled = true;
  setStatus("Chatverlauf wird gelöscht...");
  let ledgerCleared = true;
  try {
    if (proj.id) {
      await api(`/api/projects/${encodeURIComponent(proj.id)}/messages`, {
        method: "POST", body: JSON.stringify([]),
      });
      try {
        await api(`/api/projects/${encodeURIComponent(proj.id)}/run-events`, {
          method: "DELETE",
        });
      } catch (e) {
        ledgerCleared = false;
      }
    }
    state.history = [];
    renderStoredMessages([]);
    setStatus(ledgerCleared
      ? "Chatverlauf gelöscht."
      : "Chatverlauf gelöscht; Run-Ledger konnte nicht gelöscht werden.");
  } catch (e) {
    setStatus("Chatverlauf konnte nicht gelöscht werden: " + e.message);
  } finally {
    state.busy = false;
    $("#btnSend").disabled = false;
  }
}

function renderPendingImage() {
  const images = state.pendingImages || [];
  $("#imageAttachment").classList.toggle("hidden", !images.length);
  if (!images.length) {
    $("#imagePreview").removeAttribute("src");
    $("#imageName").textContent = "";
    return;
  }
  const image = images[0];
  $("#imagePreview").src = image.dataUrl;
  $("#imageName").textContent = images.length === 1 ? image.name : `${images.length} Referenzbilder: ${images.map((item) => item.name).join(", ")}`;
}

function loadImageFile(file, order = state.pendingImages.length, referenceTime = null, referenceVideo = null) {
  const allowed = new Set(["image/png", "image/jpeg", "image/webp"]);
  if (!allowed.has(file.type) || file.size > 8 * 1024 * 1024) {
    setStatus("Nur PNG, JPEG oder WebP bis 8 MiB werden unterstützt.");
    return;
  }
  if (state.pendingImages.length + (state.pendingImageLoads || 0) >= 8 || state.pendingImageBytes + file.size > 32 * 1024 * 1024) {
    setStatus("Bis zu 8 Referenzbilder mit zusammen höchstens 32 MiB werden unterstützt.");
    return;
  }
  const reservedOrder = Math.max(Number(order) || 0, state.pendingNextImageOrder || 0);
  state.pendingNextImageOrder = reservedOrder + 1;
  state.pendingImageLoads = (state.pendingImageLoads || 0) + 1;
  state.pendingImageBytes += file.size;
  const generation = state.pendingImageGeneration;
  const reader = new FileReader();
  reader.onload = () => {
    if (generation !== state.pendingImageGeneration) return;
    state.pendingImageLoads = Math.max(0, (state.pendingImageLoads || 1) - 1);
    const dataUrl = String(reader.result || "");
    const data = dataUrl.slice(dataUrl.indexOf(",") + 1);
    if (!data || data.length > 11_184_812) {
      state.pendingImageBytes = Math.max(0, state.pendingImageBytes - file.size);
      setStatus("Das Bild ist ungültig oder zu groß.");
      return;
    }
    state.pendingImages.push({ name: file.name, mimeType: file.type, data, dataUrl, size: file.size, order: reservedOrder,
      ...(Number.isFinite(referenceTime) ? {referenceTime} : {}), ...(referenceVideo ? {referenceVideo} : {}) });
    state.pendingImages.sort((a, b) => a.order - b.order);
    renderPendingImage();
    setStatus("Bild angehängt. Es wird ausschließlich lokal analysiert.");
  };
  reader.onerror = () => {
    if (generation !== state.pendingImageGeneration) return;
    state.pendingImageLoads = Math.max(0, (state.pendingImageLoads || 1) - 1);
    state.pendingImageBytes = Math.max(0, state.pendingImageBytes - file.size);
    setStatus("Bild konnte nicht gelesen werden.");
  };
  reader.readAsDataURL(file);
}

let referenceShapePending = false;
async function suggestAvatarSculpt(images) {
  const requestId = "sculpt-reference-" + Date.now();
  const current = await new Promise(resolve => {
    const timer = window.setTimeout(() => { pendingSculptMeasurements.delete(requestId); resolve(null); }, 20000);
    pendingSculptMeasurements.set(requestId, value => { window.clearTimeout(timer); resolve(value); });
    if (!sendCompanionCommand({cmd:"measureSculpt", requestId})) {
      window.clearTimeout(timer); pendingSculptMeasurements.delete(requestId); resolve(null);
    }
  });
  if (!current) throw new Error("Avatar-Proportionen konnten nicht erfasst werden.");
  const { analyzeSculptImages, sculptFromMeasurements } = await import("./companion/reference_sculpt.js");
  const target = await analyzeSculptImages(images.map(image => image.dataUrl));
  return sculptFromMeasurements(target, current, companionCapabilities.sculpt || {}, companionCapabilities.sculptRegions || []);
}
async function fitCurrentAvatarGeometry(images) {
  const patch = await suggestAvatarSculpt(images);
  if (!patch) throw new Error("Keine ausreichend übereinstimmenden messbaren Regionen erkannt. Verwende frontale, gut sichtbare Referenzen.");
  const requestId = "sculpt-save-" + Date.now();
  const saved = await new Promise(resolve => {
    const timer = window.setTimeout(() => { pendingSculpts.delete(requestId); resolve(false); }, 90000);
    pendingSculpts.set(requestId, ok => { window.clearTimeout(timer); resolve(ok); });
    if (!sendCompanionCommand({cmd:"setBodySculpt", sculpt:patch, requestId})) {
      window.clearTimeout(timer); pendingSculpts.delete(requestId); resolve(false);
    }
  });
  if (!saved) throw new Error("Geometrieänderung konnte nicht gespeichert werden.");
  await api("/api/companion/renderer/activate", {method:"POST"});
  return "sculpt";
}
async function fitAvatarFromReference(images) {
  const { fitAvatarToReferences } = await import("./companion/reference_avatar_fit.js");
  return fitAvatarToReferences({
    images,
    loaded: companionCapabilities.loaded,
    estimateShape: async references => {
      const { analyzeReferences } = await import("./companion/reference_shape.js");
      return analyzeReferences(references.map(image => image.dataUrl));
    },
    generate: async shape => {
      setStatus("Avatar wird mit den geschätzten Proportionen erzeugt …");
      const requestId = "reference-" + Date.now();
      const generated = await new Promise(resolve => {
        const timer = window.setTimeout(() => {
          pendingAvatarGenerations.delete(requestId);
          resolve({ event:"avatarGenerationError", message:"Zeitlimit bei der Avatar-Erzeugung." });
        }, 240000);
        pendingAvatarGenerations.set(requestId, message => { window.clearTimeout(timer); resolve(message); });
        if (!sendCompanionCommand({ cmd:"generateAvatar", input:{ modifiers:shape.modifiers }, requestId })) {
          window.clearTimeout(timer);
          pendingAvatarGenerations.delete(requestId);
          resolve({ event:"avatarGenerationError", message:"Avatar-Viewer ist nicht erreichbar." });
        }
      });
      if (generated.event !== "avatarGenerated") throw new Error(generated.message || "Avatar-Erzeugung fehlgeschlagen.");
      await api("/api/companion/renderer/activate", { method:"POST" });
    },
    fitGeometry: async references => {
      if (!companionCapabilities.loaded || !companionCapabilities.sculptRegions?.length) return false;
      await fitCurrentAvatarGeometry(references);
      return true;
    },
    fitSkinTone: async references => {
      if (!companionCapabilities.loaded || !companionCapabilities.skinToneAvailable) return false;
      const { estimateReferenceSkinTone } = await import("./companion/skin_tone.js");
      const tone = await estimateReferenceSkinTone(references.map(image => image.dataUrl));
      if (!tone) return false;
      const requestId = "skin-reference-" + Date.now();
      const applied = await new Promise(resolve => {
        const timer = window.setTimeout(() => { pendingSculpts.delete(requestId); resolve(false); }, 15000);
        pendingSculpts.set(requestId, ok => { window.clearTimeout(timer); resolve(ok); });
        if (!sendCompanionCommand({ cmd:"setSkinTone", tone, requestId })) {
          window.clearTimeout(timer);
          pendingSculpts.delete(requestId);
          resolve(false);
        }
      });
      if (applied) await api("/api/companion/renderer/activate", { method:"POST" });
      return applied;
    },
  });
}

async function learnReferenceMotion(images, intent, description) {
  if (!companionCapabilities.loaded) throw new Error("Lade zuerst einen Infliction-Avatar.");
  const video = images[0]?.referenceVideo;
  const useVideo = video && images.every(image => image.referenceVideo === video);
  if (!useVideo && images.length < 2) throw new Error("Mindestens zwei geordnete Referenzbilder sind erforderlich.");
  const { referenceMotionFiles, referenceMotionTimes } = await import("./companion/reference_motion.js");
  const { capturePoseImages, capturePoseMotion } = await import("./companion/pose_capture.js");
  const motion = useVideo ? await capturePoseMotion(video, setStatus)
    : await capturePoseImages(referenceMotionFiles(images), setStatus, {times:referenceMotionTimes(images)});
  if (intent.name) motion.name = intent.name;
  motion.description = description.slice(0, 500);
  const requestId = "reference-motion-" + Date.now();
  const saved = await new Promise(resolve => {
    const timer = window.setTimeout(() => { pendingMotionSaves.delete(requestId); resolve(false); }, 30000);
    pendingMotionSaves.set(requestId, ok => { window.clearTimeout(timer); resolve(ok); });
    if (!sendCompanionCommand({cmd:"learnPoseMotion", ...motion, requestId})) {
      window.clearTimeout(timer); pendingMotionSaves.delete(requestId); resolve(false);
    }
  });
  if (!saved) throw new Error("Die Bewegung konnte nicht gespeichert werden.");
  await api("/api/companion/renderer/activate", {method:"POST"});
  sendCompanionCommand({cmd:"playMotion", name:motion.name});
  return motion;
}

async function sendMessage(options = {}) {
  if (referenceShapePending) return;
  const input = $("#input");
  hideSlashMenu();
  const text = input.value.trim();
  let screenContext = "";
  if (!state.busy && window.infliction?.captureCompanionScreen) {
    const { screenIntent } = await import("./screen_reference.js");
    const intent = screenIntent(text);
    if (intent) {
      referenceShapePending = true;
      const originalImages = state.pendingImages;
      try {
        setStatus("Angeforderte Bildschirme werden aufgenommen …");
        const capture = await window.infliction.captureCompanionScreen(intent.target);
        if (!capture?.ok || !Array.isArray(capture.items)) throw new Error(capture?.error || "Aufnahme fehlgeschlagen.");
        if (input.value.trim() !== text || state.pendingImages !== originalImages || state.transitioning)
          throw new Error("Eingabe wurde während der Aufnahme geändert. Bitte erneut senden.");
        const items = capture.items;
        const sizes = items.map(item => Math.floor(item.base64.length * 3 / 4) - (item.base64.endsWith("==") ? 2 : item.base64.endsWith("=") ? 1 : 0));
        if (originalImages.length + (state.pendingImageLoads || 0) + items.length > 8 ||
            state.pendingImageBytes + sizes.reduce((a,b)=>a+b,0) > 32*1024*1024 || sizes.some(n=>n>8*1024*1024))
          throw new Error("Zu viele oder zu große Bildschirmaufnahmen.");
        items.forEach((item,index) => {
          const order = Math.max(state.pendingNextImageOrder || 0, originalImages.length + (state.pendingImageLoads || 0));
          state.pendingNextImageOrder = order + 1;
          originalImages.push({name:item.name,mimeType:item.mimeType,data:item.base64,
            dataUrl:"data:"+item.mimeType+";base64,"+item.base64,size:sizes[index],order});
          state.pendingImageBytes += sizes[index];
        });
        screenContext = " Bildschirmaufnahmen in Anhangsreihenfolge: " + items.map(item => "Monitor " + item.index).join(", ") + ". Beschreibe oder analysiere die angeforderten Aufnahmen.";
      } catch (error) { setStatus(error.message || "Bildschirmaufnahme fehlgeschlagen."); return; }
      finally { referenceShapePending = false; }
    }
  }
  const images = state.pendingImages || [];
  if (!images.length && /^(?:\/setting\s|setze\s|set\s)/i.test(text)) {
    const { parseNumericSetting } = await import("./setting_commands.js");
    const setting = parseNumericSetting(text);
    if (setting) {
      const { key, value } = setting;
      let ok = Number.isFinite(value);
      if (key.startsWith("model.")) {
        const property = key.slice(6);
        state.settings[property] = property === "temperature" ? clampTemperature(value)
          : property === "top_p" ? clampTopP(value) : clampTopK(value);
        $("#setTemp").value = state.settings.temperature;
        $("#tempVal").textContent = state.settings.temperature.toFixed(1);
        $("#setTopP").value = state.settings.top_p;
        $("#topPVal").textContent = state.settings.top_p.toFixed(2);
        $("#setTopK").value = state.settings.top_k;
        persistSettings();
      } else ok = appearanceController.setNumeric(key, value);
      if (ok) { input.value = ""; autoGrow(); setStatus(`Einstellung ${key} gespeichert.`); }
      return;
    }
    if (/^\/setting\s/i.test(text)) { setStatus("Unbekannte Einstellung. Beispiel /setting appearance.radius 8"); return; }
  }
  const handsFreeCommand = text.toLowerCase().replace(/[.!]$/, "");
  if (!images.length && ["/handsfree on", "freisprechen an", "/handsfree off", "freisprechen aus"].includes(handsFreeCommand)) {
    input.value = "";
    autoGrow();
    if (handsFreeCommand.endsWith("on") || handsFreeCommand.endsWith("an")) void startCompanionHandsFree();
    else stopCompanionHandsFree();
    return;
  }
  if (companionHandsFree && !options.fromHandsFree) stopCompanionHandsFree();
  if (state.pendingImageLoads) { setStatus("Warte, bis die Referenzbilder eingelesen sind."); return; }
  if (!text && !images.length) return;
  let outputSchema = null;
  const schemaText = String(state.settings.outputSchemaText || "").trim();
  if (schemaText) {
    try {
      outputSchema = JSON.parse(schemaText);
      if (!outputSchema || typeof outputSchema !== "object" || Array.isArray(outputSchema)) {
        throw new Error("Das Schema muss ein JSON-Objekt sein.");
      }
      if (new TextEncoder().encode(schemaText).length > 32_768) {
        throw new Error("Das Schema darf höchstens 32 KiB groß sein.");
      }
    } catch (error) {
      uiNote(`JSON-Schema ungültig: ${error?.message || String(error)}`);
      return;
    }
  }
  let messageText = text
    ? (images.length > 1 ? `${text}\n\nDie angehängten Referenzbilder sind in der ausgewählten Reihenfolge nummeriert. Berücksichtige sie gemeinsam für das Aussehen oder zeitlich für Bewegungen, je nach Auftrag.` : text)
    : (images.length > 1 ? "Analysiere die angehängten Referenzbilder in der angegebenen Reihenfolge." : "Analysiere das angehängte Bild.");
  const displayMessage = messageText;
  if (screenContext) messageText += "\n" + screenContext;
  if (state.transitioning) {
    setStatus("Bitte warte, bis der Wechsel abgeschlossen ist.");
    return;
  }
  if (state.busy) {
    // Neue Eingabe waehrend eines Laufs geht als Steuerung an den laufenden
    // Agenten, statt sie zu verwerfen. Der naechste Verlauf uebernimmt sie.
    input.value = "";
    autoGrow();
    void api("/api/chat/steer", {
      method: "POST",
      body: JSON.stringify({ project_id: proj.id, message: messageText }),
    }).then(() => uiNote(`Steuerung vorgemerkt: ${messageText.slice(0, 180)}`))
      .catch((e) => uiNote(`Steuerung fehlgeschlagen: ${e?.message || String(e)}`));
    return;
  }

  if (/^\/avatar-motion(?:\s|$)/i.test(text) ||
      (images.length && /beweg|motion|pose|gestik|gesture/i.test(text))) {
    const { referenceMotionIntent } = await import("./companion/reference_motion.js");
    const intent = referenceMotionIntent(text);
    if (!intent && /^\/avatar-motion/i.test(text)) {
      setStatus("Syntax: /avatar-motion optionaler_Name"); return;
    }
    if (intent) {
      referenceShapePending = true;
      try {
        const motion = await learnReferenceMotion(images, intent, text);
        addMessage("user", escapeHtml(text) + images.map(image => `<img class="chat-image" src="${image.dataUrl}" alt="Referenz">`).join(""));
        addMessage("assistant", `Bewegung „${escapeHtml(motion.name)}“ gespeichert und abgespielt.`);
        if (state.pendingImages === images && input.value.trim() === text) {
          input.value = ""; state.pendingImages = []; state.pendingImageBytes = 0;
          state.pendingImageGeneration++; renderPendingImage(); autoGrow();
        }
        setStatus("Referenzbewegung gespeichert.");
      } catch (error) { setStatus("Bewegung fehlgeschlagen: " + (error?.message || String(error))); }
      finally { referenceShapePending = false; }
      return;
    }
  }
  if (images.length && companionCapabilities.loaded) {
    const {referenceGarmentIntent,estimateReferenceGarment}=await import("./companion/reference_garment.js");
    const style=referenceGarmentIntent(text);
    if(style && !/(?:farb|color|colour)/i.test(text)) {
      referenceShapePending=true;
      try {
        setStatus("Kleidungsform wird aus der Referenz geschätzt …");
        const config=await estimateReferenceGarment(images.map(image=>image.dataUrl),style);
        if(!config) throw new Error("Keine ausreichend erkennbare frontale Kleidungsform gefunden.");
        if(state.pendingImages!==images||input.value.trim()!==text||state.transitioning) throw new Error("Eingabe wurde während der Bildanalyse geändert.");
        const saved=await new Promise(resolve=>{
          const requestId="reference-garment-"+Date.now();
          const timer=window.setTimeout(()=>{pendingSculpts.delete(requestId);resolve(false);},60000);
          pendingSculpts.set(requestId,ok=>{window.clearTimeout(timer);resolve(ok);});
          if(!sendCompanionCommand({cmd:"tailorGarment",config,requestId})) {
            window.clearTimeout(timer);pendingSculpts.delete(requestId);resolve(false);
          }
        });
        if(!saved) throw new Error("Kleidungsform konnte nicht gespeichert werden.");
        await api("/api/companion/renderer/activate",{method:"POST"});
        addMessage("user",escapeHtml(text)+images.map(image=>'<img class="chat-image" src="'+image.dataUrl+'" alt="Referenz">').join(""));
        addMessage("assistant","Kleidungsform aus der Referenz angepasst und gespeichert.");
        input.value="";state.pendingImages=[];state.pendingImageBytes=0;
        state.pendingImageGeneration++;renderPendingImage();autoGrow();setStatus("Kleidungsform gespeichert.");
      } catch(error) {setStatus(error.message||"Kleidungsanpassung fehlgeschlagen.");}
      finally {referenceShapePending=false;}
      return;
    }
  }
  if (images.length && companionCapabilities.loaded) {
    const {clothingColorIntent,estimateClothingColors} = await import("./companion/reference_clothing.js");
    if (clothingColorIntent(text)) {
      referenceShapePending = true;
      try {
        setStatus("Kleidungsfarben werden aus der Referenz geschätzt …");
        const materials = await estimateClothingColors(images.map(image=>image.dataUrl),companionCapabilities.visibleMaterials || []);
        if (!Object.keys(materials).length) throw new Error("Keine passenden sichtbaren Kleidungsflächen erkannt.");
        if (state.pendingImages !== images || input.value.trim() !== text || state.transitioning)
          throw new Error("Eingabe wurde während der Bildanalyse geändert. Bitte erneut senden.");
        const saved = await new Promise(resolve=>{
          const requestId="reference-clothing-"+Date.now();
          const timer=window.setTimeout(()=>{pendingSculpts.delete(requestId);resolve(false);},15000);
          pendingSculpts.set(requestId,ok=>{window.clearTimeout(timer);resolve(ok);});
          if(!sendCompanionCommand({cmd:"setMaterial",materials,requestId})) {
            window.clearTimeout(timer);pendingSculpts.delete(requestId);resolve(false);
          }
        });
        if(!saved) throw new Error("Kleidungsfarben konnten nicht gespeichert werden.");
        await api("/api/companion/renderer/activate",{method:"POST"});
        addMessage("user",escapeHtml(text)+images.map(image=>`<img class="chat-image" src="${image.dataUrl}" alt="Referenz">`).join(""));
        addMessage("assistant","Kleidungsfarben angepasst: "+escapeHtml(Object.keys(materials).join(", ")));
        input.value=""; state.pendingImages=[]; state.pendingImageBytes=0;
        state.pendingImageGeneration++; renderPendingImage(); autoGrow();
        setStatus("Kleidungsfarben gespeichert.");
      } catch(error) { setStatus(error.message || "Kleidungsanpassung fehlgeschlagen."); }
      finally { referenceShapePending=false; }
      return;
    }
  }
  const directFit = text.toLowerCase() === "/avatar-fit" ||
    /^(?:passe (?:die )?körperproportionen (?:des avatars |meines avatars )?an (?:dieses |das )?bild an|avatar körperproportionen an (?:dieses |das )?bild anpassen|passe (?:das )?aussehen (?:des avatars|meines avatars) an (?:dieses |das )?bild an|(?:fit|match) (?:the )?avatar(?:'s)? (?:body )?(?:proportions|appearance) to (?:this |the )?(?:image|picture))[.!]?$/i.test(text);
  if (directFit) {
    if (!images.length) { setStatus("Für /avatar-fit 1–8 Referenzbilder anhängen."); return; }
    referenceShapePending = true;
    try {
      setStatus("Referenzproportionen werden lokal geschätzt …");
      const fitResult = await fitAvatarFromReference(images);
      addMessage("user", escapeHtml(text) + images.map(image => `<img class="chat-image" src="${image.dataUrl}" alt="Referenz">`).join(""));
      const summary = fitResult.generated ? "Ara-Avatar aus den geschätzten Referenzproportionen erzeugt." : "Der bestehende Avatar wurde angepasst.";
      const applied = [fitResult.geometryApplied ? "Körper- und Gesichtsform verfeinert" : "",
        fitResult.skinToneApplied ? "Hautfarbe abgeglichen" : ""].filter(Boolean);
      const warning = fitResult.warnings.length ? ` Feinpassung eingeschränkt: ${fitResult.warnings.join("; ")}.` : "";
      addMessage("assistant", escapeHtml(`${summary}${applied.length ? ` ${applied.join(" und ")}.` : ""}${warning}`));
      if (state.pendingImages === images && input.value.trim() === text) {
        input.value = "";
        state.pendingImages = [];
        state.pendingImageBytes = 0;
        state.pendingImageGeneration += 1;
        renderPendingImage();
        autoGrow();
      }
      setStatus("Referenz-Avatar gespeichert.");
    } catch (error) {
      setStatus("Avatar-Anpassung fehlgeschlagen: " + (error?.message || String(error)));
    } finally { referenceShapePending = false; }
    return;
  }

  if (window.InflictionLocalModels.selectedLocalProfile(state.settings, LOCAL_LLAMA_PROFILES)) {
    const projectAtStart = proj.id;
    if (!await ensureSelectedLocalModel()) return;
    if (state.transitioning || proj.id !== projectAtStart || state.pendingImages !== images || input.value.trim() !== text) {
      setStatus("Eingabe oder Projekt wurde während des Modellstarts geändert. Bitte erneut senden.");
      return;
    }
  }

  const wantsReferenceShape = images.length > 0
    && /avatar|character|figur/i.test(text)
    && /aussehen|appearance|look|körper|body|proportion|bild|photo|picture|reference|referenz/i.test(text)
    && (!/beweg|motion|animat|pose|gestik|gesture/i.test(text) ||
        /aussehen|appearance|look|körperform|body shape|proportion/i.test(text))
    && /anpass|änder|aender|mach|wie|match|resembl|copy|change|fit|create|make|erstell|generier/i.test(text);
  if (wantsReferenceShape) {
    referenceShapePending = true;
    setStatus("Referenzproportionen werden lokal geschätzt …");
    try {
      if (companionCapabilities.loaded && companionCapabilities.sculptRegions?.length) {
        const patch = await suggestAvatarSculpt(images);
        if (patch) messageText += "\n\nLokal geschätzte Geometrieanpassung für den aktuellen Avatar: " + JSON.stringify(patch)
          + ". Verwende avatar.sculpt nur für die gewünschten Proportionen. Perspektive und Kleidung können die Schätzung beeinflussen.";
      } else {
        const { analyzeReferences } = await import("./companion/reference_shape.js");
        const shape = await analyzeReferences(images.map(image => image.dataUrl));
        if (shape) messageText += "\n\nLokale, unsichere Proportionsschätzung der Referenzen: " + JSON.stringify(shape)
          + ". Nutze die Ara-Modifikatoren als Startwerte für avatar.generate, sofern die gewünschte Änderung diese Proportionen betrifft. "
          + "Erhalte andere Einstellungen und berücksichtige Perspektive sowie die eigentliche Nutzerbeschreibung.";
      }
    } catch (error) {
      uiNote("Lokale Proportionsschätzung nicht verfügbar: " + (error?.message || String(error)));
    } finally { referenceShapePending = false; }
    if (state.pendingImages !== images || input.value.trim() !== text) {
      setStatus("Eingabe wurde während der Bildanalyse geändert. Bitte erneut senden.");
      return;
    }
  }
  const wantsSkinTone = images.length > 0 && (wantsReferenceShape ||
    /haut(farbe|ton)|skin\s*(tone|color|colour)|complexion/i.test(text));
  if (wantsSkinTone) {
    referenceShapePending = true;
    try {
      const {estimateReferenceSkinTone} = await import("./companion/skin_tone.js");
      const tone = await estimateReferenceSkinTone(images.map(image => image.dataUrl));
      if (tone) messageText += "\n\nLokal geschätzte sichtbare Hautfarbe: " + tone
        + ". Falls die gewünschte Anpassung die Hautfarbe umfasst, verwende avatar.customize mit skinTone. Licht beeinflusst die Schätzung.";
    } catch (error) {
      uiNote("Hautfarbschätzung nicht verfügbar: " + (error?.message || String(error)));
    } finally { referenceShapePending = false; }
    if (state.pendingImages !== images || input.value.trim() !== text) {
      setStatus("Eingabe wurde während der Bildanalyse geändert. Bitte erneut senden.");
      return;
    }
  }
  input.value = "";
  autoGrow();
  const imageMarkup = images.map((image) => `<img class="chat-image" src="${image.dataUrl}" alt="${escapeHtml(image.name)}">`).join("");
  addMessage("user", escapeHtml(displayMessage).replace(/\n/g, "<br>") + imageMarkup);
  const userEntry = { role: "user", content: messageText };
  if (images.length) userEntry.images = images.map((image) => image.data);
  state.history.push(userEntry);
  state.pendingImages = [];
  state.pendingImageBytes = 0;
  state.pendingImageLoads = 0;
  state.pendingImageGeneration += 1;
  renderPendingImage();

  state.busy = true;
  state.activeChatProjectId = proj.id;
  $("#btnSend").disabled = true;
  $("#btnStop").classList.remove("hidden");
  setAgentState("Agent arbeitet...", true);
  setStatus("Agent läuft...");

  const traceBody = showTrace();
  traceLine("tr-status", "Verbindung wird aufgebaut...");

  // Assistenten-Bubble leeren und streamen hinein
  const bubble = addMessage("assistant", `<span style="color:var(--dead);font-style:italic">Arbeite am Auftrag...</span>`);
  const toolStrip = document.createElement("div");
  toolStrip.className = "tool-strip";
  bubble.parentElement.insertBefore(toolStrip, bubble);

  if(options.companionVoice && document.body.classList.contains("avatar-overlay"))desktopTranscript?.begin();
  let full = "";
  let committedText = "";
  let answerResets = 0;
  const toolChips = [];
  function drawToolChips() {
    toolStrip.replaceChildren(...toolChips.map((chip) => {
      const el = document.createElement("span");
      el.className = "tool-chip"
        + (chip.ok === false ? " err" : chip.ok === true ? " ok" : "");
      el.textContent = `⚙ ${chip.name}`
        + (chip.ok === false ? " ✗" : chip.ok === true ? " ✓" : " …");
      el.title = `${chip.name}${chip.ms != null ? ` · ${chip.ms} ms` : ""}`
        + (chip.preview ? ": " + chip.preview.slice(0, 300) : "");
      return el;
    }));
  }
  let curThinkingEl = null;
  let curToolEl = null;
  let curTraceTextEl = null;
  let curTraceTextType = "";
  const controller = new AbortController();
  state.abort = controller;
  let streamError = "";
  let terminalEvent = false;
  let requestError = "";

  try {
    const res = await fetch(API + "/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        message: messageText,
        companion: options.companionVoice === true,
        images: images.map((image) => ({ mime_type: image.mimeType, data: image.data })),
        history: state.history.slice(0, -1),
        project_id: proj.id,
        model: state.settings.model,
        think: state.settings.think,
        thinking_depth: state.settings.thinkDepth,
        reflections: state.settings.reflect,
        review_with_second_model: state.settings.secondReviewer,
        offline_inference: state.settings.offlineInference,
        temperature: state.settings.temperature,
        top_p: state.settings.top_p,
        top_k: state.settings.top_k,
        seed: state.settings.seed,
        num_ctx: state.settings.num_ctx,
        keep_alive: state.settings.keepAlive,
        run_timeout: state.settings.runTimeout,
        stall_timeout: state.settings.stallTimeout,
        output_schema: outputSchema,
      }),
      signal: controller.signal,
    });

    if (!res.ok) {
      let message = `HTTP ${res.status}`;
      try {
        const payload = await res.json();
        message = payload.detail || payload.error || message;
      } catch (_) {}
      const error = new Error(message);
      error.status = res.status;
      throw error;
    }

    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buf = "";

    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      buf += decoder.decode(value, { stream: true });
      const lines = buf.split("\n");
      buf = lines.pop();

      for (const line of lines) {
        if (!line.trim()) continue;
        handleNdjsonLine(line);
      }
    }
    // Restliche Bytes nicht verlieren: decoder.decode() ohne stream-Flag leert
    // den Puffer und liefert den letzten, evtl. ohne Newline beendeten Datensatz.
    buf += decoder.decode();
    if (buf.trim()) handleNdjsonLine(buf);
  } catch (e) {
    if (e.name === "AbortError") {
      traceLine("tr-note", "Abgebrochen.");
      requestError = "Abgebrochen";
      if (!full) bubble.innerHTML = "<i>Abgebrochen.</i>";
    } else {
      traceLine("tr-tool", `<span class="tk">FEHLER</span> ${escapeHtml(e.message)}`);
      requestError = e.status
        ? `HTTP ${e.status}: ${e.message}`
        : `Verbindung fehlgeschlagen: ${e.message}`;
      bubble.innerHTML = e.status
        ? `<span class="appearance-error">Serverfehler (HTTP ${e.status}):</span><br>${escapeHtml(e.message)}`
        : `<span class="appearance-error">Verbindung zum Backend fehlgeschlagen:</span><br>` +
          `${escapeHtml(e.message)}<br><br>` +
          `<span style="color:var(--dead)">Backend läuft? <code>python backend/server.py</code></span>`;
    }
  }

  function handleNdjsonLine(line) {
    let ev;
    try {
      ev = JSON.parse(line);
    } catch (_) {
      traceLine("tr-note", "Antwortzeile vom Backend war kein gueltiges JSON und wurde ignoriert.");
      return;
    }
    if (!ev || typeof ev !== "object") {
      traceLine("tr-note", "Antwortzeile vom Backend hatte kein gueltiges Format.");
      return;
    }
    handleEvent(ev);
  }

  function handleEvent(ev) {
    switch (ev.type) {
      case "status": {
        const phase = ev.phase || "";
        const label = {
          reasoning: "DENKPROZESS",
          tool: "WERKZEUG",
          reflection: "REFLEXION",
          review: "ENDKONTROLLE",
          reviewer: "ZWEITPRÜFER",
        }[phase] || phase.toUpperCase();
        $("#tracePhase").textContent = label;
        traceLine("tr-status", `◈ ${escapeHtml(ev.text || "")}`);
        setAgentState(label.toLowerCase() + "...", true);
        if (phase === "reasoning" || phase === "reflection" || phase === "review" || phase === "reviewer") {
          // Denkblock NICHT vorab anlegen - er entsteht erst beim ersten
          // Denk-Token. Sonst bliebe bei Denk-freien Runden ein leerer,
          // halbtransparenter Block stehen (das war das "blockierte" Bild).
          curThinkingEl = null;
          curToolEl = null;
          curTraceTextEl = null;
          curTraceTextType = "";
        }
        break;
      }
      case "thinking": {
        if (!curThinkingEl) curThinkingEl = beginThinking();
        appendThinking(curThinkingEl, ev.text);
        break;
      }
      case "model_metrics": {
        const seconds = Number.isFinite(ev.elapsed_ms) ? (ev.elapsed_ms / 1000).toFixed(1) : "?";
        const details = [];
        if (Number.isFinite(ev.load_duration_ms) && ev.load_duration_ms >= 0) details.push(`Modell laden ${ev.load_duration_ms.toFixed(0)} ms`);
        if (Number.isFinite(ev.first_event_ms)) details.push(`erstes Signal ${(ev.first_event_ms / 1000).toFixed(1)} s`);
        if (Number.isFinite(ev.first_thinking_ms)) details.push(`erstes Denken ${(ev.first_thinking_ms / 1000).toFixed(1)} s`);
        if (Number.isFinite(ev.first_content_ms)) details.push(`erste Antwort ${(ev.first_content_ms / 1000).toFixed(1)} s`);
        if (Number.isFinite(ev.thinking_chars) && ev.thinking_chars > 0) details.push(`${ev.thinking_chars} Denkzeichen`);
        if (ev.thinking_depth && ev.thinking_depth !== "normal") details.push(`Thinking ${ev.thinking_depth}`);
        if (Number.isFinite(ev.prompt_eval_count)) {
          details.push(`${ev.prompt_eval_count} Prompt-Tokens`);
          updateContextIndicator(ev.prompt_eval_count, ev.context_budget);
        }
        if (Number.isFinite(ev.prompt_cached_tokens)) {
          details.push(`${ev.prompt_cached_tokens} wiederverwendete Prompt-Tokens`);
        }
        if (Number.isFinite(ev.prompt_eval_duration_ms) && ev.prompt_eval_duration_ms > 0) {
          details.push(`Prompt ${ev.prompt_eval_duration_ms.toFixed(0)} ms`);
        }
        if (Number.isFinite(ev.eval_count)) details.push(`${ev.eval_count} Antwort-Tokens`);
        if (Number.isFinite(ev.eval_duration_ms) && ev.eval_duration_ms > 0) {
          details.push(`Generierung ${ev.eval_duration_ms.toFixed(0)} ms`);
        }
        if (Number.isFinite(ev.prompt_tokens_per_second)) {
          details.push(`Prompt ${ev.prompt_tokens_per_second} Token/s`);
        }
        if (Number.isFinite(ev.generation_tokens_per_second)) {
          details.push(`Generierung ${ev.generation_tokens_per_second} Token/s`);
        } else if (Number.isFinite(ev.tokens_per_second)) {
          details.push(`${ev.tokens_per_second} Token/s`);
        }
        if (Number.isFinite(ev.model_size_bytes)) {
          details.push(`${(ev.model_size_bytes / 1073741824).toFixed(1)} GiB Modell`);
        }
        if (Number.isFinite(ev.vram_size_bytes)) {
          details.push(`${(ev.vram_size_bytes / 1073741824).toFixed(1)} GiB VRAM`);
        }
        if (Number.isFinite(ev.process_memory_bytes)) {
          details.push(`${(ev.process_memory_bytes / 1073741824).toFixed(1)} GiB Server-RAM`);
        }
        if (Number.isFinite(ev.process_vram_bytes)) {
          details.push(`${(ev.process_vram_bytes / 1073741824).toFixed(1)} GiB Server-VRAM`);
        }
        if (Number.isFinite(ev.peak_process_memory_bytes)) {
          details.push(`RAM-Spitze ${(ev.peak_process_memory_bytes / 1073741824).toFixed(1)} GiB`);
        }
        if (Number.isFinite(ev.peak_process_vram_bytes)) {
          details.push(`VRAM-Spitze ${(ev.peak_process_vram_bytes / 1073741824).toFixed(1)} GiB`);
        }
        if (Number.isFinite(ev.kv_cache_bytes)) {
          details.push(`KV-Puffer ${(ev.kv_cache_bytes / 1073741824).toFixed(1)} GiB`);
        }
        if (Number.isFinite(ev.kv_cache_logical_bytes)) {
          details.push(`KV-Nutzdaten ${(ev.kv_cache_logical_bytes / 1073741824).toFixed(1)} GiB`);
        }
        if (Number.isFinite(ev.peak_kv_cache_bytes)) {
          details.push(`KV-Spitze ${(ev.peak_kv_cache_bytes / 1073741824).toFixed(1)} GiB`);
        }
        if (ev.outcome === "timeout") details.push("Zeitlimit");
        else if (ev.outcome === "error") details.push("Fehler");
        traceLine(ev.outcome === "complete" ? "tr-metrics" : "tr-metrics err",
          `<b>Modellrunde · ${seconds} s</b>${details.length ? `<br>${escapeHtml(details.join(" · "))}` : ""}`);
        scrollTrace();
        break;
      }
      case "content": {
        full += ev.text;
        if(options.companionVoice && document.body.classList.contains("avatar-overlay"))desktopTranscript?.update(full);
        bubble.innerHTML = renderMarkdown(full);
        $("#messages").scrollTop = $("#messages").scrollHeight;
        break;
      }
      case "reflection":
      case "review":
      case "reviewer": {
        if (!curTraceTextEl || curTraceTextType !== ev.type) {
          curTraceTextType = ev.type;
          curTraceTextEl = traceLine(
            ev.type === "reviewer" ? "tr-review" : "tr-reflection",
            `<b>${ev.type.toUpperCase()}</b><br><span class="tr-stream-text"></span>`,
          );
        }
        const content = curTraceTextEl?.querySelector(".tr-stream-text");
        if (content) content.textContent = (content.textContent + ev.text).slice(0, 5000);
        scrollTrace();
        break;
      }
      case "compact": {
        traceLine("tr-note", `◈ ${escapeHtml(ev.text || "Kontext gekuerzt.")}`);
        scrollTrace();
        break;
      }
      case "gap": {
        traceLine("tr-gap", `<b>GAP</b><br>${escapeHtml(ev.text).slice(0, 900)}`);
        scrollTrace();
        break;
      }
      case "refusal": {
        traceLine("tr-note", escapeHtml(ev.text || "Das Modell hat die Anfrage abgelehnt."));
        scrollTrace();
        break;
      }
      case "provider_fallback": {
        traceLine("tr-note", `↪ ${escapeHtml(ev.text || "Wechsle zum nächsten Provider.")}`);
        setAgentState("Provider-Fallback...", true);
        scrollTrace();
        break;
      }
      case "provider_reset": {
        // Bereits gestreamter Text bleibt sichtbar. Der Server behaelt seine
        // partial_response ebenfalls; ein Leeren der Bubble liesse Chat und
        // gespeicherten Verlauf auseinanderlaufen.
        answerResets += 1;
        if (ev.reason === "provider_retry") {
          full = committedText;
          bubble.innerHTML = full ? renderMarkdown(full) : "";
          curThinkingEl?.closest(".tr-thinking")?.remove();
          curTraceTextEl?.remove();
          curThinkingEl = null;
          curTraceTextEl = null;
          curTraceTextType = null;
          traceLine("tr-note", "Unvollständige Modellantwort verworfen.");
          break;
        }
        if (ev.reason === "textual_tool_recovery") {
          // Nur der pseudo-Werkzeugaufruf wird verworfen, nicht die bisherige
          // echte Antwort. Sonst verschwindet bereits gestreamter Text.
          full = committedText;
          bubble.innerHTML = full ? renderMarkdown(full) : "";
          traceLine("tr-note", "Werkzeugaufruf wird ausgeführt.");
          break;
        }
        committedText = full;
        traceLine("tr-note", "Modellwechsel wegen Tokenlimit - bisherige Antwort bleibt erhalten.");
        break;
      }
      case "model_fallback": {
        answerResets += 1;
        traceLine("tr-note", escapeHtml(ev.text || "Qwythos übernimmt den Auftrag."));
        break;
      }
      case "tool_start": {
        curThinkingEl = null;
        toolChips.push({
          id: String(ev.id || ev.name),
          name: String(ev.name || "tool"),
          ok: null, preview: "",
        });
        drawToolChips();
        curToolEl = toolStrip.lastElementChild;
        traceLine("tr-tool",
          `<span class="tk">⚙ ${escapeHtml(ev.name)}</span>` +
          `<span class="targs">${escapeHtml(ev.args || "")}</span>`);
        setAgentState("werkzeug: " + ev.name, true);
        scrollTrace();
        break;
      }
      case "tool_result": {
        const id = String(ev.id || ev.name);
        let chip = [...toolChips].reverse().find((item) => item.id === id && item.ok === null);
        if (!chip) chip = toolChips[toolChips.length - 1] || null;
        if (chip) {
          chip.ok = Boolean(ev.ok);
          chip.preview = String(ev.preview || "");
          if (Number.isFinite(Number(ev.ms))) chip.ms = Number(ev.ms);
          drawToolChips();
        }
        const ms = Number(ev.ms);
        const toolError = ev.error && typeof ev.error === "object" ? ev.error : null;
        const retryability = toolError?.retryable === true ? "wiederholbar"
          : toolError?.retryable === false ? "nicht wiederholbar"
            : "Wiederholbarkeit unbekannt";
        const resultText = toolError
          ? `${toolError.code || "TOOL_FAILED"} · ${retryability}: ${toolError.cause || ev.preview || ""}`
          : String(ev.preview || "");
        const diagnostics = toolError?.diagnostics
          ? JSON.stringify(toolError.diagnostics) : "";
        const resultMarkup = toolError
          ? `<span title="${escapeHtml(diagnostics)}">${escapeHtml(resultText).slice(0, 500)}</span>`
          : escapeHtml(resultText).slice(0, 500);
        traceLine("tr-result" + (ev.ok ? "" : " err"),
          `${ev.ok ? "✓" : "✗"}${Number.isFinite(ms) ? ` ${ms} ms` : ""} `
          + resultMarkup);
        scrollTrace();
        break;
      }
      case "note": {
        traceLine("tr-note", escapeHtml(ev.text));
        scrollTrace();
        break;
      }
      case "ui_action":
        void handleUiAction(ev).catch((e) =>
          traceLine("tr-note", "UI-Aktion fehlgeschlagen: " + escapeHtml(e?.message || String(e)))
        );
        break;
      case "reviewer_result": {
        traceLine("tr-verdict", `<b>Prüfer</b><br>${escapeHtml(ev.text).slice(0, 1200)}`);
        scrollTrace();
        break;
      }
      case "error": {
        streamError = ev.message || "Unbekannter Streamfehler";
        traceLine("tr-tool", `<span class="tk appearance-error-bright">FEHLER</span> ${escapeHtml(ev.message)}`);
        if (!full) bubble.innerHTML = `<span class="appearance-error">${escapeHtml(streamError)}</span>`;
        scrollTrace();
        break;
      }
      case "final": {
        terminalEvent = true;
        if (ev.cancelled) requestError = "Abgebrochen";
        if (ev.text) {
          const incoming = String(ev.text);
          if (ev.replace_streamed === true) {
            full = incoming;
          } else if (answerResets > 0 && full && incoming) {
            if (!incoming.startsWith(full) && !full.endsWith(incoming)) {
              full = `${full}\n\n${incoming}`;
            }
            // Andernfalls ist der Final-Text bereits Teil der gestreamten
            // Antwort - nichts überschreiben.
          } else {
            full = incoming;
          }
          bubble.innerHTML = renderMarkdown(full);
        }
        const info = [];
        // Werkzeugnamen kommen vom Modell -> immer escapen, nie rohes HTML.
        if (ev.tool_rounds) info.push(`${escapeHtml(String(ev.tool_rounds))} Werkzeug-Runden`);
        if (ev.reflections)
          info.push(`${escapeHtml(String(ev.reflections))} Reflexion${ev.reflections > 1 ? "en" : ""}`);
        if (ev.gaps) info.push(`${escapeHtml(String(ev.gaps))} offene Reflexionslücke${ev.gaps > 1 ? "n" : ""}`);
        if (ev.tools_used && ev.tools_used.length) {
          const tools = Array.isArray(ev.tools_used) ? ev.tools_used : [ev.tools_used];
          info.push(tools.map((name) => escapeHtml(String(name))).join(", "));
        }
        if (info.length) traceLine("tr-verdict", "Zusammenfassung: " + info.join(" · "));
        scrollTrace();
        break;
      }
      case "done": {
        terminalEvent = true;
        if (ev.text && !full) {
          full = ev.text;
          bubble.innerHTML = renderMarkdown(full);
        }
        if (!full) bubble.innerHTML = "<i>Keine Antwort.</i>";
        if ($("#panel-debug")?.classList.contains("active")) void loadRunLog();
        break;
      }
      case "saved": {
        if (ev.ok === false) {
          traceLine("tr-error",
            `Gedächtnis NICHT gesichert: Projekt ${escapeHtml(ev.project || "")} ist nicht verfügbar.`);
          setStatus("Verlauf konnte nicht gespeichert werden.");
        } else {
          traceLine("tr-note",
            `Gedächtnis gesichert: ${escapeHtml(String(ev.count))} Nachrichten in Projekt ${escapeHtml(String(ev.project || ""))}`);
          loadProjects();
        }
        scrollTrace();
        break;
      }
    }
    $("#messages").scrollTop = $("#messages").scrollHeight;
  }

  // Abschluss
  if (streamError && !terminalEvent) {
    const partial = full || "";
    const incomplete = `[Antwort unvollständig: ${streamError}]` +
      (partial ? `\n${partial}` : "");
    state.history.push({ role: "assistant", content: incomplete });
    bubble.innerHTML = (partial ? renderMarkdown(partial) + "<br><br>" : "") +
      `<span class="appearance-error">Antwort unvollständig: ${escapeHtml(streamError)}</span>`;
    setStatus("Antwort unvollständig");
  } else if (full) {
    state.history.push({ role: "assistant", content: full });
  }
  if(options.companionVoice && document.body.classList.contains("avatar-overlay")) {
    if(full)desktopTranscript?.update(full);
    desktopTranscript?.finish(requestError||streamError||"");
  }
  state.busy = false;
  state.abort = null;
  $("#btnSend").disabled = false;
  $("#btnStop").classList.add("hidden");
  setAgentState("Agent bereit", false);
  let speechFinished = null;
  if (options.companionVoice && companionSpeechEnabled() && terminalEvent && !requestError && !streamError && full) {
    const spoken = bubble.cloneNode(true);
    spoken.querySelectorAll("pre, code, button").forEach(node => node.remove());
    const text = spoken.textContent.replace(/\s+/g, " ").trim().slice(0, 1600);
    if (text) {
      speechFinished = import("./companion/speech_output.js").then(({ speakCompanion }) =>
        speakCompanion(text, (navigator.language || "").startsWith("en") ? "en" : "de",
          level => sendCompanionCommand({ cmd:"setSpeechLevel", level }),
          visemes => sendCompanionCommand({ cmd:"setSpeechVisemes", visemes }))
      ).catch(error => setStatus("Sprachausgabe fehlgeschlagen: " + error.message));
    }
  }
  void drainDeferredUiActions();
  if (!(streamError && !terminalEvent)) {
    setStatus(requestError || (full ? "Fertig" : ""));
  }
  $("#tracePhase").textContent = "Trace";
  if (traceHideTimer) clearTimeout(traceHideTimer);
  traceHideTimer = setTimeout(() => {
    traceHideTimer = null;
    hideTrace();
  }, 4000);
  if (options.awaitSpeech && speechFinished) await speechFinished;
}

function autoGrow() {
  const el = $("#input");
  el.style.height = "auto";
  el.style.height = Math.min(el.scrollHeight, 200) + "px";
}

// ========================================================= ACTIONS
async function doAction(act, options = {}) {
  switch (act) {
    case "openFolder": {
      let dir = null;
      if (window.infliction) {
        // Nativer Windows-Dialog -> jedes Laufwerk wählbar
        dir = await window.infliction.openFolder();
      }
      if (!dir) {
        dir = await askText("Ordner öffnen", $("#wsPath").textContent, "Absoluten Ordnerpfad eingeben.");
      }
      if (dir) await switchWorkspace(dir);
      break;
    }
    case "newFile": {
      if (state.busy || state.transitioning) {
        return setStatus("Zum Anlegen zuerst den Agenten stoppen.");
      }
      const name = options.path || await askText("Neue Datei", "src/neue_datei.py", "Pfad relativ zum Projekt.");
      if (!name) return;
      if (state.busy || state.transitioning) {
        return setStatus("Zum Anlegen zuerst den Agenten stoppen.");
      }
      const opId = ++fileOpId;
      state.transitioning = true;
      try {
        const created = await api("/api/create", { method: "POST", body: JSON.stringify({ path: name, type: "file" }) });
        if (fileOpStale(opId)) return;
        await refreshTree();
        if (fileOpStale(opId)) return;
        await openFile(name);
        if (fileOpStale(opId)) return;
        setStatus(created?.checkpoint_id
          ? `Erstellt: ${name} · Wiederherstellung: ${created.checkpoint_id}`
          : "Erstellt: " + name);
      } catch (e) { setStatus("Fehler: " + e.message); }
      finally { if (opId === fileOpId) state.transitioning = false; }
      break;
    }
    case "newFolder": {
      if (state.busy || state.transitioning) {
        return setStatus("Zum Anlegen zuerst den Agenten stoppen.");
      }
      const name = options.path || await askText("Neuer Ordner", "src/neuer_ordner", "Pfad relativ zum Projekt.");
      if (!name) return;
      if (state.busy || state.transitioning) {
        return setStatus("Zum Anlegen zuerst den Agenten stoppen.");
      }
      const opId = ++fileOpId;
      state.transitioning = true;
      try {
        const created = await api("/api/create", { method: "POST", body: JSON.stringify({ path: name, type: "dir" }) });
        if (fileOpStale(opId)) return;
        expandPath(name);
        await refreshTree();
        if (fileOpStale(opId)) return;
        setStatus(created?.checkpoint_id
          ? `Ordner erstellt: ${name} · Wiederherstellung: ${created.checkpoint_id}`
          : "Ordner erstellt: " + name);
      } catch (e) { setStatus("Fehler: " + e.message); }
      finally { if (opId === fileOpId) state.transitioning = false; }
      break;
    }
    case "delete": {
      if (state.busy || state.transitioning) {
        return setStatus("Zum Löschen zuerst den Agenten stoppen.");
      }
      const target = options.path || state.selected || state.active;
      if (!target) return setStatus("Keine Datei ausgewählt.");
      if (!(await askConfirm("Datei oder Ordner löschen", `Wirklich löschen?\n${target}`, {
        confirmLabel: "Löschen", danger: true,
      }))) return;
      if (state.busy || state.transitioning) {
        return setStatus("Zum Löschen zuerst den Agenten stoppen.");
      }
      const normalized = target.replace(/\\/g, "/").replace(/\/$/, "");
      const affected = state.open.filter((tab) => {
        const tabPath = tab.path.replace(/\\/g, "/");
        return tabPath === normalized || tabPath.startsWith(normalized + "/");
      });
      if (affected.some((tab) => tab.dirty) && !(await confirmDiscardDirtyTabs("löschen"))) return;
      if (state.busy || state.transitioning) {
        return setStatus("Zum Löschen zuerst den Agenten stoppen.");
      }
      const opId = ++fileOpId;
      state.transitioning = true;
      try {
        const deleted = await api("/api/delete", { method: "POST", body: JSON.stringify({ path: target }) });
        setStatus(deleted?.checkpoint_id
          ? `Gelöscht: ${target} · Wiederherstellung: ${deleted.checkpoint_id}`
          : "Gelöscht: " + target);
        if (fileOpStale(opId)) return;
        for (const tab of affected) await closeTab(tab.path, true);
        if (fileOpStale(opId)) return;
        state.selected = null;
        await refreshTree();
        if (fileOpStale(opId)) return;
      } catch (e) { setStatus("Löschen fehlgeschlagen: " + e.message); }
      finally { if (opId === fileOpId) state.transitioning = false; }
      break;
    }
    case "save": void saveActive(); break;
    case "selfReview": runSelfReviewActive(); break;
    case "refresh": refreshTree(); break;
  }
}

// ========================================================= PROJEKTE
const proj = {
  id: null,
  name: "Kein Projekt",
  list: [],
  locked: false,
  corrupt: false,
  unreachable: false,
};

async function checkVault() {
  try {
    const s = await api("/api/vault/status", { timeoutMs: 8000 });
    proj.locked = !!s.locked;
    if (s.locked) {
      showUnlock(s);
      return false;
    }
    hideUnlock();
    return true;
  } catch (e) {
    setStatus("Vault-Status nicht erreichbar: " + e.message);
    return true; // altes Backend ohne Vault
  }
}

function showUnlock(status) {
  $("#unlockOverlay").classList.remove("hidden");
  const hint = $("#unlockHint");
  hint.textContent = status && status.key_dir ? `Schlüssel: ${status.key_dir}` : "";
  $("#unlockErr").classList.add("hidden");
  setTimeout(() => $("#unlockPw").focus(), 60);
}

function hideUnlock() {
  $("#unlockOverlay").classList.add("hidden");
  $("#unlockPw").value = "";
}

async function doUnlock() {
  const pw = $("#unlockPw").value;
  try {
    const r = await api("/api/vault/unlock", {
      method: "POST",
      body: JSON.stringify({ password: pw }),
    });
    if (r.ok) {
      proj.locked = false;
      hideUnlock();
      setStatus("Vault entsperrt");
      await Promise.all([initProjects(), loadSettings(), loadProviders(), loadLocalModels()]);
      // init() hatte den Status auf "Vault gesperrt" gesetzt; ohne diesen
      // Aufruf bliebe er nach dem Entsperren dauerhaft stehen (Runde 19).
      setAgentState(proj.unreachable ? "Agent nicht erreichbar" : "Agent bereit", false);
    } else {
      // Sonst bleibt nach einem vorherigen Verbindungsfehler "Fehler: ..."
      // stehen, obwohl diesmal nur das Passwort falsch war.
      $("#unlockErr").textContent = "Falsches Passwort.";
      $("#unlockErr").classList.remove("hidden");
      $("#unlockPw").select();
    }
  } catch (e) {
    $("#unlockErr").textContent = "Fehler: " + e.message;
    $("#unlockErr").classList.remove("hidden");
  }
}

async function loadProjects() {
  try {
    const r = await api("/api/projects");
    proj.locked = !!r.locked;
    // Der Backend meldet eine unlesbare Indexdatei als {"error": "corrupt"}.
    // In dem Fall absolut keine leere Liste vortaeuschen und nichts anlegen.
    if (r.error === "corrupt") {
      proj.corrupt = true;
      setStatus(CORRUPT_INDEX_STATUS);
      return { projects: [], error: true, corrupt: true };
    }
    proj.corrupt = false;
    proj.list = r.projects || [];
    if (r.active) proj.id = r.active;
    renderProjectList();
    return r;
  } catch (e) {
    setStatus("Projekte konnten nicht geladen werden: " + e.message);
    // Kein leeres Ergebnis vortaeuschen: sonst legt initProjects ein neues
    // Projekt an und das echte Projekt mit seinem Verlauf verschwindet.
    return { projects: [], error: true, unreachable: true };
  }
}

function renderProjectList() {
  const host = $("#projectList");
  if (!host) return;
  host.innerHTML = "";
  if (!proj.list.length) {
    host.innerHTML = `<div class="proj-empty">Noch kein Projekt - mit "+" anlegen</div>`;
  }
  for (const p of proj.list) {
    const missing = p.workspace_exists === false;
    const el = document.createElement("div");
    el.className = "proj-item" + (p.id === proj.id ? " active" : "") + (missing ? " missing" : "");
    el.tabIndex = 0;
    el.dataset.projectId = p.id;
    const when = p.updated ? new Date(p.updated * 1000).toLocaleString("de-DE") : "";
    el.innerHTML =
      `<div class="pn">${escapeHtml(p.name)}` +
      (p.id === proj.id ? `<span class="badge">aktiv</span>` : "") +
      (missing ? `<span class="badge missing">Ordner fehlt</span>` : "") +
      `</div>` +
      `<div class="pw">${escapeHtml(p.workspace || "")} &middot; ${p.message_count || 0} Nachrichten &middot; ${when}</div>`;
    el.addEventListener("click", async () => {
      closeProjectContextMenu();
      host.classList.add("hidden");
      if (p.id !== proj.id) await switchProject(p.id);
    });
    el.addEventListener("contextmenu", (e) => {
      e.preventDefault();
      e.stopPropagation();
      openProjectContextMenu(p, e.clientX, e.clientY);
    });
    el.addEventListener("keydown", (e) => {
      if (e.key === "ContextMenu" || (e.shiftKey && e.key === "F10")) {
        e.preventDefault();
        const r = el.getBoundingClientRect();
        openProjectContextMenu(p, r.left + 20, r.top + 20);
      }
    });
    host.appendChild(el);
  }
}

function toggleProjectList() {
  const host = $("#projectList");
  const opening = host.classList.contains("hidden");
  if (opening) renderProjectList();
  host.classList.toggle("hidden", !opening);
}

function closeProjectContextMenu() {
  appContextMenu.close(true);
}

function openProjectContextMenu(project, x, y) {
  if (!project) return;
  const projectId = project.id;
  const missing = project.workspace_exists === false;
  const items = [
    { label: "Öffnen", run: async () => {
      $("#projectList")?.classList.add("hidden");
      const target = proj.list.find((entry) => entry.id === projectId);
      if (target && target.id !== proj.id) await switchProject(target.id);
    } },
    { label: "Ordner neu zuordnen", show: missing, run: async () => {
      $("#projectList")?.classList.add("hidden");
      const target = proj.list.find((entry) => entry.id === projectId);
      if (!target) return;
      const repaired = await repairProjectWorkspace(target);
      if (repaired && target.id !== proj.id) await switchProject(target.id);
    } },
    { label: "Umbenennen", run: () => {
      $("#projectList")?.classList.add("hidden");
      return renameProject(projectId);
    } },
    { label: "Löschen", danger: true, run: () => {
      $("#projectList")?.classList.add("hidden");
      return deleteProject(projectId);
    } },
  ];
  const invoker = [...$("#projectList").querySelectorAll(".proj-item")]
    .find((item) => item.dataset.projectId === projectId);
  appContextMenu.open({ label: `Projekt: ${project.name}`, invoker, x, y, items });
}

async function repairProjectWorkspace(entry) {
  if (!entry) return false;
  const oldFolder = entry.workspace || "(kein Ordner)";
  const proceed = await askConfirm(
    "Projektordner fehlt",
    `„${entry.name}" verweist auf ${oldFolder}. Dieser Ordner existiert nicht mehr. Neuen Ordner zuordnen?`,
    { confirmLabel: "Ordner wählen" },
  );
  if (!proceed) {
    setStatus("Projektwechsel abgebrochen: Ordner fehlt.");
    return false;
  }
  let folder = "";
  try {
    if (window.infliction && typeof window.infliction.openFolder === "function") {
      folder = await window.infliction.openFolder();
    }
  } catch (_) {}
  if (!folder) {
    folder = await askText(
      "Projektordner", oldFolder === "(kein Ordner)" ? "C:\\" : oldFolder,
      "Absoluten Ordnerpfad eingeben.",
    ) || "";
  }
  folder = String(folder).trim();
  if (!folder) {
    setStatus("Kein Ordner gewählt.");
    return false;
  }
  try {
    const r = await api(`/api/projects/${encodeURIComponent(entry.id)}/workspace`, {
      method: "POST",
      body: JSON.stringify({ workspace: folder }),
    });
    if (entry.id === proj.id) {
      const nextWs = String(r.workspace || folder);
      $("#wsPath").textContent = nextWs;
      $("#wsPath").title = nextWs;
      if (Array.isArray(r.tree)) {
        state.tree = r.tree;
        state.expanded.clear();
        renderTree();
        renderQuickOpen();
        updateWsBar();
        loadDrives();
        restartFsEventsForWorkspace();
      }
      // Verlauf gehört zum Projekt, nicht zum Ordner - nie verwerfen.
      renderStoredMessages(state.history);
    }
    await loadProjects();
    setStatus(`Projektordner neu zugeordnet: ${folder}`);
    return true;
  } catch (e) {
    setStatus("Ordner konnte nicht zugeordnet werden: " + e.message);
    return false;
  }
}

function restoreProjectChatSettings(value) {
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    try {
      const saved = JSON.parse(localStorage.getItem("infliction.settings") || "{}");
      if (!saved || typeof saved !== "object" || Array.isArray(saved)) return;
      value = {
        model: saved.model,
        think: saved.think,
        thinking_depth: saved.thinkDepth,
        reflections: saved.reflect,
        review_with_second_model: saved.secondReviewer,
        offline_inference: saved.offlineInference,
        temperature: saved.temperature,
        top_p: saved.top_p,
        top_k: saved.top_k,
        seed: saved.seed,
        num_ctx: saved.num_ctx,
        keep_alive: saved.keepAlive,
        run_timeout: saved.runTimeout,
        stall_timeout: saved.stallTimeout,
      };
    } catch (_) {
      return;
    }
  }
  if (!value || typeof value !== "object" || Array.isArray(value)) return;
  if (typeof value.model === "string" && value.model.trim() && value.model.length <= 240) {
    state.settings.model = value.model.trim();
  }
  if (value.think === null || typeof value.think === "boolean") {
    state.settings.think = value.think;
  }
  if (["auto", "normal", "extended"].includes(value.thinking_depth)) {
    state.settings.thinkDepth = value.thinking_depth;
  }
  if (typeof value.reflections === "boolean") state.settings.reflect = value.reflections;
  if (typeof value.review_with_second_model === "boolean") {
    state.settings.secondReviewer = value.review_with_second_model;
  }
  if (typeof value.offline_inference === "boolean") {
    state.settings.offlineInference = value.offline_inference;
  }
  if (Number.isFinite(value.temperature)) state.settings.temperature = clampTemperature(value.temperature);
  if (Number.isFinite(value.top_p)) state.settings.top_p = clampTopP(value.top_p);
  if (Number.isFinite(value.top_k)) state.settings.top_k = clampTopK(value.top_k);
  if (value.seed === null || Number.isInteger(value.seed)) state.settings.seed = normalizeSeed(value.seed);
  if (Number.isInteger(value.num_ctx) && value.num_ctx >= 256 && value.num_ctx <= 131072) {
    state.settings.num_ctx = value.num_ctx;
  }
  if (["5m", "10m", "30m"].includes(value.keep_alive)) {
    state.settings.keepAlive = value.keep_alive;
  }
  if (value.run_timeout === null || Number.isFinite(value.run_timeout)) {
    state.settings.runTimeout = normTimeout(value.run_timeout, 60, 14400, null);
  }
  if (value.stall_timeout === null || Number.isFinite(value.stall_timeout)) {
    state.settings.stallTimeout = normTimeout(value.stall_timeout, 60, 3600, 480);
  }

  syncThinkControl();
  const modelSelect = $("#setModel");
  if (modelSelect) {
    for (const option of modelSelect.querySelectorAll("option[data-session-only='true']")) {
      option.remove();
    }
    let option = [...modelSelect.options].find((item) => item.value === state.settings.model);
    if (!option) {
      option = document.createElement("option");
      option.value = state.settings.model;
      option.textContent = `${state.settings.model} · Sitzung`;
      option.dataset.sessionOnly = "true";
      modelSelect.appendChild(option);
    }
    modelSelect.value = state.settings.model;
  }
  $("#chatModel").textContent = modelSelect?.selectedOptions[0]?.textContent || state.settings.model;
  $("#setReflect").checked = state.settings.reflect;
  $("#btnReflect").classList.toggle("on", state.settings.reflect);
  $("#setSecondReviewer").checked = state.settings.secondReviewer;
  $("#setOfflineInference").checked = state.settings.offlineInference;
  $("#setTemp").value = state.settings.temperature;
  $("#tempVal").textContent = state.settings.temperature.toFixed(1);
  $("#setTopP").value = state.settings.top_p;
  $("#topPVal").textContent = state.settings.top_p.toFixed(2);
  $("#setTopK").value = state.settings.top_k;
  $("#setSeed").value = state.settings.seed ?? "";
  $("#setKeepAlive").value = state.settings.keepAlive;
  syncChatContextSelect();
}

async function switchProject(pid, retry = true, internal = false) {
  // `internal` ist nur fuer orchestrierte Wechsel innerhalb einer bereits
  // laufenden Transition (z. B. initProjects nach Projektloeschung) da.
  if (!internal && (state.busy || state.transitioning)) {
    setStatus("Bitte zuerst den Agenten stoppen.");
    return false;
  }
  const entry = proj.list.find((item) => item.id === pid);
  if (entry && entry.workspace_exists === false) {
    if (!(await repairProjectWorkspace(entry))) return false;
  }
  if (!(await confirmDiscardDirtyTabs("Projekt wechseln"))) return false;
  if (!internal && (state.busy || state.transitioning)) {
    setStatus("Bitte zuerst den Agenten stoppen.");
    return false;
  }
  state.transitioning = true;
  try {
    const r = await api(`/api/projects/${encodeURIComponent(pid)}/activate`, { method: "POST" });
    proj.id = pid;
    proj.name = (r.project && r.project.name) || "Projekt";
    restoreProjectChatSettings(r.project?.chat_settings);
    $("#projectName").textContent = proj.name;
    document.title = `Infliction - ${proj.name}`;

    // Alter Verlauf gehört zum alten Projekt -> Tabs schließen
    closeAllTabs();
    state.selected = null;
    state.expanded.clear();
    state.history = Array.isArray(r.messages) ? r.messages.slice() : [];

    // Workspace + Baum des Projekts
    state.tree = r.tree || [];
    $("#wsPath").textContent = r.workspace || "";
    $("#wsPath").title = r.workspace || "";
    renderTree();
    renderQuickOpen();
    updateWsBar();
    loadDrives();
    restartFsEventsForWorkspace();

    // --- GEDÄCHTNIS: Verlauf wiederherstellen ---
    renderStoredMessages(state.history);

    await loadProjects();
    void loadProjectKnowledge();
    setStatus(`Projekt: ${proj.name} (${(r.messages || []).length} Nachrichten geladen)`);
    return true;
  } catch (e) {
    const msg = String(e.message || "");
    const missing = /Projektordner nicht gefunden|keinen Projektordner/i.test(msg);
    if (missing && retry) {
      await loadProjects();
      const broken = proj.list.find((item) => item.id === pid);
      if (broken && broken.workspace_exists === false
          && await repairProjectWorkspace(broken)) {
        state.transitioning = false;
        return await switchProject(pid, false);
      }
    }
    setStatus("Projektwechsel fehlgeschlagen: " + msg);
    return false;
  } finally {
    state.transitioning = false;
  }
}

/** Gespeicherten Verlauf in die Chatfläche zeichnen. */
function renderStoredMessages(messages) {
  const host = $("#messages");
  host.innerHTML = "";
  let shown = 0;
  for (const m of messages) {
    const role = m.role;
    if (role === "system" || role === "tool") continue; // intern, nicht zeigen
    const text = typeof m.content === "string" ? m.content : "";
    if (!text.trim()) continue;
    if (role === "user") {
      const imageData = Array.isArray(m.images) && typeof m.images[0] === "string"
        && /^[A-Za-z0-9+/]+=*$/.test(m.images[0]) && m.images[0].length <= 11_184_812
        ? m.images[0] : "";
      const imageMime = imageData.startsWith("iVBORw0KGgo") ? "image/png"
        : imageData.startsWith("/9j/") ? "image/jpeg"
          : imageData.startsWith("UklGR") ? "image/webp" : "";
      const image = imageMime ? `<img class="chat-image" src="data:${imageMime};base64,${imageData}" alt="Gesendetes Bild">` : "";
      addMessage("user", escapeHtml(text).replace(/\n/g, "<br>") + image, { noScroll: true });
    } else if (role === "assistant") {
      addMessage("assistant", renderMarkdown(text), { noScroll: true });
    }
    shown++;
  }
  if (!shown) {
    host.innerHTML =
      `<div class="msg assistant"><div class="avatar">&#10013;</div>` +
      `<div class="bubble"><b>${escapeHtml(proj.name)}</b><br><br>` +
      `Neuer Chat. Der Verlauf wird verschlüsselt gespeichert und bleibt ` +
      `erhalten, auch wenn du zu einem anderen Projekt wechselst.</div></div>`;
  }
  host.scrollTop = host.scrollHeight;
}

async function createProject() {
  if (proj.corrupt) return setStatus(CORRUPT_INDEX_STATUS);
  if (state.busy || state.transitioning) return setStatus("Zum Anlegen zuerst den Agenten stoppen.");
  if (!(await confirmDiscardDirtyTabs("Projekt anlegen"))) return;
  if (state.busy || state.transitioning) return setStatus("Zum Anlegen zuerst den Agenten stoppen.");
  const name = await askText("Neues Projekt", "Neues Projekt", "Name des Projekts.");
  if (!name) return;
  let workspace = $("#wsPath").textContent || "";
  if (window.infliction) {
    const dir = await window.infliction.openFolder();
    if (dir) workspace = dir;
  }
  if (!workspace) workspace = await askText("Projektordner", "C:\\", "Absoluten Ordnerpfad eingeben.") || "";
  if (state.busy || state.transitioning) return setStatus("Zum Anlegen zuerst den Agenten stoppen.");
  state.transitioning = true;
  try {
    const r = await api("/api/projects", {
      method: "POST",
      body: JSON.stringify({ name, workspace }),
    });
    proj.id = r.project.id;
    proj.name = r.project.name;
    state.history = [];
    $("#projectName").textContent = proj.name;
    document.title = `Infliction - ${proj.name}`;
    closeAllTabs();
    state.tree = r.tree || [];
    state.expanded.clear();
    $("#wsPath").textContent = r.workspace || workspace;
    $("#wsPath").title = r.workspace || workspace;
    renderTree();
    updateWsBar();
    loadDrives();
    restartFsEventsForWorkspace();
    renderStoredMessages([]);
    await loadProjects();
    setStatus(`Projekt angelegt: ${proj.name}`);
  } catch (e) {
    setStatus("Anlegen fehlgeschlagen: " + e.message);
  } finally {
    state.transitioning = false;
  }
}

async function renameProject(targetId = proj.id) {
  const target = proj.list.find((p) => p.id === targetId) || (targetId === proj.id ? { id: proj.id, name: proj.name } : null);
  if (!target) return setStatus("Kein Projekt ausgewählt.");
  const name = await askText("Projekt umbenennen", target.name, "Neuen Namen eingeben.");
  if (!name || name === target.name) return;
  try {
    await api(`/api/projects/${target.id}/rename`, {
      method: "POST",
      body: JSON.stringify({ name }),
    });
    if (target.id === proj.id) {
      proj.name = name;
      $("#projectName").textContent = name;
      document.title = `Infliction - ${name}`;
    }
    await loadProjects();
    setStatus("Umbenannt: " + name);
  } catch (e) {
    setStatus("Umbenennen fehlgeschlagen: " + e.message);
  }
}

async function deleteProject(targetId = proj.id) {
  const target = proj.list.find((p) => p.id === targetId) || (targetId === proj.id ? { id: proj.id, name: proj.name } : null);
  if (!target) return setStatus("Kein Projekt ausgewählt.");
  const wasActive = target.id === proj.id;
  if (state.busy || state.transitioning) return setStatus("Zum Löschen zuerst den Agenten stoppen.");
  if (target.id === proj.id && !(await confirmDiscardDirtyTabs("Projekt löschen"))) return;
  if (!(await askConfirm(
    "Projekt löschen",
    `Projekt "${target.name}" samt Chatverlauf unwiderruflich löschen?`,
    { confirmLabel: "Projekt löschen", danger: true },
  )))
    return;
  if (state.busy || state.transitioning) return setStatus("Zum Löschen zuerst den Agenten stoppen.");
  state.transitioning = true;
  try {
    const r = await api(`/api/projects/${target.id}`, { method: "DELETE" });
    if (wasActive) {
      closeAllTabs();
      proj.id = null;
      $("#projectName").textContent = "Kein Projekt";
      document.title = "Infliction - Kein Projekt";
      state.history = [];
      renderStoredMessages(state.history);
    }
    proj.list = r.projects || [];
    if (wasActive) {
      const switched = await initProjects(true);
      if (switched) setStatus("Projekt gelöscht.");
      else { proj.id = null; renderProjectList(); }
    } else {
      renderProjectList();
      setStatus(`Projekt gelöscht: ${target.name}`);
    }
  } catch (e) {
    setStatus("Löschen fehlgeschlagen: " + e.message);
  } finally {
    state.transitioning = false;
  }
}

/** Nach dem Entsperren (oder Start): aktives Projekt suchen bzw. anlegen. */
async function initProjects(internal = false) {
  const loaded = await loadProjects();
  proj.unreachable = !!loaded.unreachable;
  if (loaded.corrupt) {
    setStatus(CORRUPT_INDEX_STATUS);
    return false;
  }
  if (loaded.error) {
    setStatus("Projekte konnten nicht geladen werden; bitte erneut versuchen.");
    return false;
  }
  if (proj.list.length) {
    const target = proj.id && proj.list.find((x) => x.id === proj.id)
      ? proj.id
      : proj.list[0].id;
    return await switchProject(target, true, internal);
  } else {
    // Erstes Projekt automatisch anlegen, damit sofort nutzbar
    const wsPath = ($("#wsPath").textContent || "").trim();
    if (!wsPath || wsPath === "...") {
      setStatus("Projektordner unbekannt; bitte Ordner auswählen.");
      return false;
    }
    try {
      const r = await api("/api/projects", {
        method: "POST",
        body: JSON.stringify({ name: "Erstes Projekt", workspace: wsPath }),
      });
      proj.id = r.project.id;
      proj.name = r.project.name;
      $("#projectName").textContent = proj.name;
      document.title = `Infliction - ${proj.name}`;
      state.history = [];
      state.tree = r.tree || [];
      renderTree();
      renderStoredMessages(state.history);
      await loadProjects();
      setStatus("Projekt angelegt: " + proj.name);
      return true;
    } catch (e) {
      setStatus("Projekt konnte nicht angelegt werden: " + e.message);
      return false;
    }
  }
}

// ========================================================== SEARCH
async function runGrep() {
  const pattern = $("#grepPattern").value.trim();
  if (!pattern) return;
  const glob = $("#grepGlob").value.trim() || "*";
  const host = $("#grepResults");
  host.innerHTML = `<div class="grep-hit"><span class="l">Suche...</span></div>`;
  try {
    const res = await fetch(
      `${API}/api/grep?pattern=${encodeURIComponent(pattern)}&glob=${encodeURIComponent(glob)}`
    );
    if (res.ok) {
      const txt = await res.text();
      host.innerHTML = "";
      txt.split("\n").forEach((line) => {
        const m = line.match(/^(.+?):(\d+): (.*)$/);
        const el = document.createElement("div");
        el.className = "grep-hit";
        if (m) {
          el.innerHTML =
            `<span class="p">${escapeHtml(m[1])}</span>` +
            `<span class="l">:${m[2]}</span><br>` +
            `<span class="t">${escapeHtml(m[3])}</span>`;
          el.addEventListener("click", () => openFile(m[1]));
        } else {
          el.innerHTML = `<span class="l">${escapeHtml(line)}</span>`;
        }
        host.appendChild(el);
      });
      return;
    }
    host.innerHTML = `<div class="grep-hit"><span class="l">Kein Treffer</span></div>`;
  } catch (e) {
    host.innerHTML = `<div class="grep-hit"><span class="l">Fehler: ${escapeHtml(e.message)}</span></div>`;
  }
}

// ================================================== WISSEN & REA
let reaStream = null;
let reaRows = 0;
let reaSeq = 0;
let reaStreamId = "";
let reaSeenSeqs = new Set();
let reaReconnectTimer = null;
let reaReconnectDelay = 1000;
let reaDisconnected = false;
let knowledgeLoaded = false;

function setKnowledgeResult(text) {
  $("#kbResults").textContent = text || "Kein Eintrag";
}

function setProjectKnowledgeResult(text) {
  const host = $("#projKbResults");
  if (host) host.textContent = text || "Keine Einträge";
}

/** Projektlokale Wissenseintraege sicher rendern (kein HTML aus Quellen). */
function renderProjectKnowledge(payload) {
  const entries = payload && Array.isArray(payload.entries) ? payload.entries : [];
  const query = payload && typeof payload.query === "string" ? payload.query : "";
  const host = $("#projKbResults");
  if (host) {
    host.innerHTML = "";
    if (!entries.length) {
      host.textContent = query
        ? `Kein Projektwissen zu „${query}".`
        : "Noch keine Einträge in diesem Projekt.";
    } else {
      for (const item of entries) {
        const row = document.createElement("div");
        row.className = "kb-entry";
        const title = document.createElement("div");
        title.className = "kb-entry-title";
        title.textContent = String(item.title || item.url || "Ohne Titel").slice(0, 160);
        const source = document.createElement("div");
        source.className = "kb-entry-source";
        const when = item.updated ? new Date(Number(item.updated) * 1000).toLocaleString("de-DE") : "";
        const hashState = item.content_hash_valid;
        const integrity = hashState === false
          ? "SHA-256-Fehler; Inhalt verworfen"
          : hashState === true ? "SHA-256 geprüft" : "SHA-256 unbekannt";
        const excerptState = item.content_truncated ? " · Auszug gekürzt" : "";
        source.textContent = `${String(item.source || "projektlokal")} · ${when} · ${integrity}${excerptState}`;
        const body = document.createElement("div");
        body.textContent = String(item.content || "").replace(/\s+/g, " ").slice(0, 320);
        row.append(title, source, body);
        for (const version of Array.isArray(item.matched_versions) ? item.matched_versions : []) {
          if (!version || version.historical !== true) continue;
          const history = document.createElement("div");
          history.className = "kb-entry-history";
          const digest = typeof version.content_sha256 === "string"
            ? version.content_sha256.slice(0, 12) : "unbekannt";
          const historicalContent = String(version.content || "").replace(/\s+/g, " ").slice(0, 240);
          history.textContent = `Historische Version · SHA-256 ${digest}: ${historicalContent}`;
          row.appendChild(history);
        }
        host.appendChild(row);
      }
    }
  }
  const count = $("#projKbCount");
  if (count) count.textContent = String(entries.length);
  const field = $("#projKbQuery");
  if (field && query) field.value = query;
}

async function loadProjectKnowledge() {
  if (!proj.id) return setProjectKnowledgeResult("Kein Projekt ausgewählt.");
  try {
    const data = await api(`/api/projects/${encodeURIComponent(proj.id)}/knowledge/list`);
    renderProjectKnowledge({ entries: data.entries || [], query: "" });
  } catch (e) {
    setProjectKnowledgeResult("Fehler: " + e.message);
  }
}

async function searchProjectKnowledge() {
  const query = ($("#projKbQuery")?.value || "").trim();
  if (!query) return loadProjectKnowledge();
  if (!proj.id) return setProjectKnowledgeResult("Kein Projekt ausgewählt.");
  setProjectKnowledgeResult("Suche...");
  try {
    const data = await api(
      `/api/projects/${encodeURIComponent(proj.id)}/knowledge?q=${encodeURIComponent(query)}&limit=10`,
    );
    renderProjectKnowledge({ entries: data.entries || [], query });
  } catch (e) {
    setProjectKnowledgeResult("Fehler: " + e.message);
  }
}

async function addProjectKnowledge() {
  if (!proj.id) return setProjectKnowledgeResult("Kein Projekt ausgewählt.");
  const content = ($("#projKbContent")?.value || "").trim();
  if (!content) return setProjectKnowledgeResult("Bitte zuerst eine Erkenntnis eingeben.");
  try {
    const data = await api(`/api/projects/${encodeURIComponent(proj.id)}/knowledge`, {
      method: "POST",
      body: JSON.stringify({
        title: ($("#projKbTitle")?.value || "").trim(),
        url: ($("#projKbUrl")?.value || "").trim(),
        content,
        source: "manuell",
      }),
    });
    $("#projKbContent").value = "";
    $("#projKbTitle").value = "";
    $("#projKbUrl").value = "";
    renderProjectKnowledge({ entries: data.entries || [], query: "" });
    setStatus("Projektwissen gespeichert.");
  } catch (e) {
    setProjectKnowledgeResult("Fehler: " + e.message);
  }
}

async function refreshKnowledgePlaybooks() {
  const select = $("#kbPlaybook");
  select.innerHTML = "";
  try {
    const data = await api("/api/knowledge/playbooks");
    const names = Array.isArray(data) ? data : (data.playbooks || []);
    names.forEach((name) => {
      const option = document.createElement("option");
      option.value = String(name);
      option.textContent = String(name);
      select.appendChild(option);
    });
    if (!names.length) setKnowledgeResult("Keine Playbooks verfuegbar.");
  } catch (e) {
    setKnowledgeResult("Playbooks nicht erreichbar: " + e.message);
  }
}

async function searchKnowledge() {
  const query = $("#kbQuery").value.trim();
  if (!query) return;
  setKnowledgeResult("Suche...");
  try {
    const encoded = encodeURIComponent(query);
    const [windows, coding] = await Promise.allSettled([
      api("/api/knowledge/search?q=" + encoded),
      api("/api/knowledge/coding-search?q=" + encoded),
    ]);
    const sections = [];
    if (windows.status === "fulfilled") {
      const value = typeof windows.value === "string" ? windows.value : windows.value.result;
      if (value) sections.push("WINDOWS / REVERSE ENGINEERING\n" + value);
    }
    if (coding.status === "fulfilled") {
      const value = typeof coding.value === "string" ? coding.value : coding.value.result;
      if (value) sections.push("PROGRAMMIEREN / SOFTWAREENTWICKLUNG\n" + value);
    }
    if (!sections.length) throw new Error("Wissensquellen nicht erreichbar.");
    setKnowledgeResult(sections.join("\n\n"));
  } catch (e) {
    setKnowledgeResult("Fehler: " + e.message);
  }
}

async function loadKnowledgePlaybook() {
  const name = $("#kbPlaybook").value;
  if (!name) return;
  setKnowledgeResult("Lade " + name + "...");
  try {
    const data = await api("/api/knowledge/playbook?name=" + encodeURIComponent(name));
    setKnowledgeResult(typeof data === "string" ? data : (data.content || "Leer"));
  } catch (e) {
    setKnowledgeResult("Fehler: " + e.message);
  }
}

function appendReaEvent(payload) {
  const streamId = String(payload.stream_id || reaStreamId || "");
  if (streamId && streamId !== reaStreamId) {
    // Ein neuer Stream startet seine seq-Zaehlung neu. Alte Seqs duerfen
    // dort nicht als Duplikate gelten.
    reaStreamId = streamId;
    reaSeq = 0;
    reaSeenSeqs.clear();
  }
  if (payload.event === "snapshot") {
    // Der Snapshot wird bei JEDEM Reconnect erneut gesendet (seq=0) und darf
    // deshalb nicht in die Event-Dedup geraten, sonst bleibt die Trennmeldung
    // dauerhaft stehen. Ein verspaeteter Snapshot des alten Streams wird erst
    // nach onopen und damit mit reaDisconnected=false zugestellt.
    if (reaDisconnected) return;
    const caps = payload.capabilities || {};
    const gates = caps.gates || {};
    const active = gates.active ? Object.keys(gates.active).join(", ") : "";
    $("#reaState").textContent =
      "Manifest: " + (caps.mode || "unbekannt") + (active ? " · " + active : "");
    $("#reaState").classList.add("read-only");
    return;
  }
  const rawSeq = payload.seq;
  const seq = rawSeq === undefined || rawSeq === null ? null : Number(rawSeq);
  const validSeq = seq !== null && Number.isInteger(seq) && seq >= 0;
  const seenKey = streamId ? `${streamId}:${seq}` : String(seq);
  if (validSeq) {
    if (reaSeenSeqs.has(seenKey)) return; // doppelte Events nach Reconnect ignorieren
    reaSeenSeqs.add(seenKey);
    reaSeq = Math.max(reaSeq, seq);
    if (reaSeenSeqs.size > 500) reaSeenSeqs.delete(reaSeenSeqs.values().next().value);
  }
  const host = $("#reaEvents");
  if (++reaRows > 40 && host.firstChild) {
    host.removeChild(host.firstChild);
    reaRows--;
  }
  const row = document.createElement("div");
  row.className = "rea-row";
  row.textContent = [
    payload.event || "event",
    payload.kind || payload.action || payload.pid || "",
  ].filter(Boolean).join(" · ");
  host.appendChild(row);
}

function stopReaEvents() {
  if (reaReconnectTimer) {
    clearTimeout(reaReconnectTimer);
    reaReconnectTimer = null;
  }
  if (reaStream) {
    try { reaStream.close(); } catch (_) {}
    reaStream = null;
  }
}

function scheduleReaReconnect() {
  if (reaReconnectTimer) clearTimeout(reaReconnectTimer);
  reaReconnectDelay = Math.min(reaReconnectDelay * 2, 30000);
  reaReconnectTimer = setTimeout(() => {
    reaReconnectTimer = null;
    connectReaEvents();
  }, reaReconnectDelay);
}

function connectReaEvents() {
  if (reaStream || typeof EventSource === "undefined" || !API) return;
  if (reaReconnectTimer) {
    clearTimeout(reaReconnectTimer);
    reaReconnectTimer = null;
  }
  try {
    // Nach einem Abbruch beim zuletzt gesehenen seq weitermachen. Die
    // stream_id erlaubt dem Backend, einen veralteten Cursor nach einem
    // Neustart zu verwerfen, ohne Last-Event-ID generell zu ignorieren.
    const streamParam = reaStreamId ? "&stream_id=" + encodeURIComponent(reaStreamId) : "";
    reaStream = new EventSource(API + "/api/rea/events?since=" + reaSeq + streamParam);
    reaStream.onopen = () => {
      reaDisconnected = false;
      reaReconnectDelay = 1000;
      // Der folgende Snapshot ersetzt diesen Text durch das Manifest. Fuer
      // den Fall, dass ein aelteres Backend keinen Snapshot sendet, steht
      // hier schon ein korrekter Verbindungsstatus.
      $("#reaState").textContent = "REA-Stream verbunden";
    };
    reaStream.onmessage = (message) => {
      try { appendReaEvent(JSON.parse(message.data)); } catch (_) {}
    };
    reaStream.onerror = () => {
      if (reaStream) {
        try { reaStream.close(); } catch (_) {}
        reaStream = null;
      }
      reaDisconnected = true;
      $("#reaState").textContent = "REA-Stream getrennt";
      scheduleReaReconnect();
    };
  } catch (e) {
    reaDisconnected = true;
    $("#reaState").textContent = "REA-Stream nicht verfuegbar";
    scheduleReaReconnect();
  }
}

function setReaOutput(text) {
  const el = $("#reaOutput");
  if (el) el.textContent = String(text ?? "");
}

async function runRea(action) {
  const target = ($("#reaTarget")?.value || "").trim();
  const needsTarget = !["processes", "capabilities", "resources"].includes(action);
  if (needsTarget && !target) {
    setReaOutput("Bitte zuerst eine PID oder einen Prozessnamen eingeben.");
    return;
  }
  setReaOutput(`REA ${action}${target ? " · " + target : ""} läuft...`);
  try {
    const data = await api("/api/rea/run", {
      method: "POST",
      body: JSON.stringify({ action, target: target || null }),
    });
    if (!data || data.ok === false) {
      setReaOutput("FEHLER: " + (data?.error || "REA-Aktion fehlgeschlagen."));
      return;
    }
    setReaOutput(data.result || "(kein Ergebnis)");
    const state = $("#reaState");
    if (state) {
      state.textContent = `REA ${data.action} · ${data.target ?? "Scope"} · read-only`;
      state.classList.add("read-only");
    }
  } catch (e) {
    setReaOutput("Fehler: " + e.message);
  }
}

async function runReaWrite() {
  const target = Number.parseInt(($("#reaTarget")?.value || "").trim(), 10);
  const address = $("#reaWriteAddress")?.value.trim() || "";
  const data = $("#reaWriteData")?.value.trim() || "";
  if (!labToken || !Number.isInteger(target) || target !== labSessionPid) {
    setReaOutput("Öffne zuerst im Lab eine Sitzung mit derselben PID und bestätige die Schreibfreigabe im Popup.");
    return;
  }
  if (!address || !/^(?:[\da-f]{2}\s*)+$/i.test(data)) {
    setReaOutput("Adresse eingeben und Bytes als Hex-Paare angeben, z. B. 0x5000 · DE AD BE EF.");
    return;
  }
  setReaOutput(`Schreibe ${data.replace(/\s+/g, " ")} in PID ${target} ...`);
  try {
    const result = await labControl({ action: "write", token: labToken, address, data });
    setReaOutput(typeof result === "string" ? result : JSON.stringify(result, null, 2));
  } catch (error) {
    setReaOutput("Fehler: " + error.message);
  }
}

// ============================================================= LAB (opt-in)
let labToken = "";
let labSessionPid = null;
let labEventCursor = 0;
let labEventStreamId = "";
let labPollTimer = null;
let labApprovalTimer = null;
let labApprovalBusy = false;
let mcpElicitationBusy = false;
let mcpElicitationTimer = null;

const LAB_APPROVAL_LABELS = {
  "REA-Lesezugriff": "REA-Lesezugriff auf diesen Prozess",
  project_file_write: "Projektdatei schreiben",
  dependency_install: "Projektabhängigkeiten installieren",
  write: "Speicher schreiben",
  debugger: "Debugger",
  injection: "Code-Injection",
  kernel: "Kernel-Zugriff",
  "HID/input": "HID/Input steuern",
  "Lua-Ausfuehrung": "Lua ausführen",
  ssh_target_config: "SSH-Ziel konfigurieren",
  ssh_host_key_scan: "SSH-Host-Key abrufen",
  ssh_host_key_trust: "SSH-Host-Key pinnen",
  ssh_remote_command: "Remote-Befehl ausführen",
  ssh_remote_workspace_config: "Remote-Workspace zuordnen",
  ssh_remote_workspace_read: "Remote-Workspace lesen",
  ssh_remote_workspace_sync: "Remote-Dateien synchronisieren",
  wsl_command: "WSL-Befehl ausführen",
  container_run: "Container ausführen",
};

async function pollLabApproval() {
  if (labApprovalBusy) return;
  labApprovalBusy = true;
  try {
    const payload = await api("/api/lab/approval/next", { timeoutMs: 4000 });
    const request = payload?.request;
    if (!request) return;
    const requestCapabilities = request.capabilities || [];
    const isSshApproval = requestCapabilities.some((item) => item.startsWith("ssh_"));
    const isWslApproval = requestCapabilities.includes("wsl_command");
    const isContainerApproval = requestCapabilities.includes("container_run");
    const isSshRemote = requestCapabilities.includes("ssh_remote_command");
    const isSshWorkspace = requestCapabilities.some((item) => item.startsWith("ssh_remote_workspace_"));
    const isSshHostKey = requestCapabilities.includes("ssh_host_key_trust");
    const isSshScan = requestCapabilities.includes("ssh_host_key_scan");
    const isProjectFileWrite = requestCapabilities.includes("project_file_write");
    const isDependencyInstall = requestCapabilities.includes("dependency_install");
    const target = isSshApproval || isWslApproval || isContainerApproval
      ? (request.resource || (isContainerApproval ? "Container-Konfiguration unbekannt" : isWslApproval ? "WSL-Befehl unbekannt" : "SSH-Ziel unbekannt"))
      : isDependencyInstall
        ? (request.resource || "Paketinstallationsplan unbekannt")
      : isProjectFileWrite
      ? (request.resource || "Dateipfad unbekannt")
      : `${request.process_name || "Prozess"} · PID ${request.pid}`;
    const capabilities = requestCapabilities
      .map((item) => LAB_APPROVAL_LABELS[item] || item).join(", ");
    const isReaRead = requestCapabilities.includes("REA-Lesezugriff");
    const approved = await askConfirm(
      isSshRemote
        ? "SSH-Remote-Befehl freigeben?"
        : isSshWorkspace
          ? "Remote-Workspace-Aktion freigeben?"
        : isWslApproval
          ? "WSL-Befehl freigeben?"
        : isSshHostKey
          ? "SSH-Host-Key freigeben?"
          : isSshApproval
            ? "SSH-Zieländerung freigeben?"
      : isContainerApproval
        ? "Containerlauf freigeben?"
      : isDependencyInstall
        ? "Paketinstallation freigeben?"
      : isProjectFileWrite
        ? "Dateiänderung freigeben?"
        : isReaRead ? "Prozessanalyse freigeben?" : "Lab-Sitzung freigeben?",
      isSshApproval
        ? `Infliction bittet um deine ausdrückliche Freigabe. Prüfe Ziel, Aktion und Fingerprint sorgfältig:\n\n${target}${isSshScan ? "\n\nDer Scan sendet eine SSH-Netzwerkanfrage und authentifiziert den Server nicht." : ""}${isSshHostKey ? "\n\nHost-Key nur freigeben, wenn du den Fingerprint über einen unabhängigen vertrauenswürdigen Kanal verglichen hast." : ""}`
      : isWslApproval
        ? `Infliction möchte diesen Befehl in der angegebenen lokalen WSL-Distribution ausführen. Prüfe Distribution, Arbeitsordner, Shell, Befehl und Zeitlimit. Ohne Freigabe wird die Distribution nicht gestartet.\n\n${target}`
      : isContainerApproval
        ? `Infliction möchte diesen Container mit der angezeigten Image-, argv-, Mount-, Netzwerk- und Ressourcen-Konfiguration einmalig starten. Prüfe insbesondere jeden schreibbaren Mount und die Netzwerkeinstellung. Ohne Freigabe startet nichts.\n\n${target}`
      : isDependencyInstall
        ? `Infliction möchte genau die angezeigte Paketinstallation einmalig im Projekt ausführen. Prüfe Manifest, Lockfile, Befehl, Quellen und Schreibziele. Paketmanager-Konfigurationen können zusätzliche Quellen festlegen. Installationsskripte oder Build-Backends laufen nur, wenn der angezeigte Befehl sie zulässt. Ohne Freigabe wird kein Paketmanager gestartet.\n\n${target}`
      : isProjectFileWrite
        ? `Infliction möchte die Datei „${target}“ im ausgewählten Projektordner schreiben oder ändern. Ohne Freigabe bleibt die Datei unverändert.`
        : isReaRead
          ? `Infliction möchte ${target} lesend analysieren. Ohne Freigabe startet die Analyse nicht. Die Freigabe gilt 30 Minuten nur für diesen Prozessstart und Programmpfad.`
          : `Infliction möchte eine Sitzung für ${target} öffnen. Freigegebene Rechte: ${capabilities}. Die Sitzung wird protokolliert und läuft nach 30 Minuten ab.`,
      { confirmLabel: isDependencyInstall ? "Installation erlauben" : isProjectFileWrite ? "Änderung erlauben" : "Freigeben", danger: isDependencyInstall || isSshApproval || isWslApproval || isContainerApproval || !isReaRead },
    );
    await api("/api/lab/approval/decision", {
      method: "POST",
      timeoutMs: 5000,
      body: JSON.stringify({ id: request.id, approved: approved === true }),
    });
  } catch (_) {
  } finally {
    labApprovalBusy = false;
  }
}

function startLabApprovalPolling() {
  if (labApprovalTimer) return;
  void pollLabApproval();
  labApprovalTimer = setInterval(() => void pollLabApproval(), 700);
  void pollMcpElicitation();
  mcpElicitationTimer = setInterval(() => void pollMcpElicitation(), 700);
}

function elicitationFieldSpecs(schema) {
  const properties = schema?.properties && typeof schema.properties === "object" ? schema.properties : {};
  const required = new Set(Array.isArray(schema.required) ? schema.required : []);
  return Object.entries(properties).map(([name, field]) => {
    const type = field.type;
    const enumValues = type === "array"
      ? field.items?.enum || field.items?.anyOf?.map((option) => option.const)
      : field.enum;
    const enumLabels = type === "array" ? field.items?.anyOf : field.oneOf;
    const options = Array.isArray(enumValues) ? enumValues.map((value) => ({ value, label: String(value) }))
      : null;
    if (options && Array.isArray(enumLabels)) {
      for (const option of options) {
        const titled = enumLabels.find((item) => item.const === option.value);
        if (titled?.title) option.label = String(titled.title);
      }
    }
    return {
      name, type, required: required.has(name), title: field.title || name,
      description: field.description || "", default: field.default,
      minimum: field.minimum, maximum: field.maximum, minLength: field.minLength,
      maxLength: field.maxLength, format: field.format,
      minItems: field.minItems, maxItems: field.maxItems,
      options,
    };
  });
}

async function pollMcpElicitation() {
  if (mcpElicitationBusy) return;
  mcpElicitationBusy = true;
  try {
    const payload = await api("/api/mcp/elicitation/next", { timeoutMs: 4000 });
    const request = payload?.request;
    if (!request) return;
    let response;
    if (request.mode === "url") {
      response = await showDialog({
        title: `MCP-Server fragt: ${request.server || "Unbekannt"}`,
        message: `${request.message || "Der Server möchte eine externe Seite öffnen."}\n\nPrüfe Ziel und Begründung. Die Seite wird nur nach deiner ausdrücklichen Zustimmung im Browser geöffnet.`,
        urlMode: true, url: request.url, confirmLabel: "Im Browser öffnen",
      });
      if (response?.action === "accept") {
        try { await window.infliction.openExternal(request.url); }
        catch (_) { response = { action: "cancel" }; }
      }
    } else {
      const fields = elicitationFieldSpecs(request.schema);
      response = await showDialog({
      title: `MCP-Server fragt: ${request.server || "Unbekannt"}`,
      message: `${request.message || "Der Server benötigt zusätzliche Angaben."}\n\nPrüfe die Anfrage, bevor du antwortest. Gib keine Passwörter oder Zugangsdaten ein.`,
      formFields: fields,
      confirmLabel: "Antwort senden",
      declineLabel: "Ablehnen",
      });
    }
    await api("/api/mcp/elicitation/decision", {
      method: "POST", timeoutMs: 5000,
      body: JSON.stringify({ id: request.id, response: response || { action: "cancel" } }),
    });
  } catch (_) {
  } finally {
    mcpElicitationBusy = false;
  }
}

function setLabOutput(text) {
  $("#labOutput").textContent = typeof text === "string" ? text : JSON.stringify(text, null, 2);
}

async function labControl(payload) {
  const result = await api("/api/lab/control", {
    method: "POST",
    body: JSON.stringify(payload),
  });
  const raw = result.result || "";
  try { return JSON.parse(raw); } catch (_) { return raw; }
}

async function openLabSession() {
  const pid = Number.parseInt($("#labPid").value.trim(), 10);
  if (!Number.isInteger(pid) || pid <= 0) {
    setLabOutput("PID muss eine positive Zahl sein.");
    return;
  }
  try {
    const allowWrite = $("#labWrite").checked;
    const allowInject = $("#labInject").checked;
    const session = await labControl({
      action: "open",
      pid,
      process_name: $("#labName").value.trim(),
      allow_write: allowWrite || allowInject,
      allow_debug: $("#labDebug").checked,
      allow_inject: allowInject,
      allow_kernel: $("#labKernel").checked,
      allow_input: $("#labInput").checked,
      allow_lua: $("#labLua").checked,
      origin: $("#labFixture").checked ? "fixture" : "explicit",
    });
    if (session.error_code) {
      setLabOutput(session);
      return;
    }
    labToken = session.token;
    labSessionPid = pid;
    $("#labToken").textContent = "Token: " + labToken;
    setLabOutput(session);
  } catch (e) {
    setLabOutput("Fehler: " + e.message);
  }
}

const LAB_SIZE_ACTIONS = new Set([
  "read", "write", "freeze", "unfreeze", "kernel_read", "kernel_write",
  "kernel_alloc", "kernel_physical_read", "alloc", "free", "protect", "read_typed",
]);
const LAB_SOURCE_ACTIONS = new Set([
  "script", "lua", "lua_run", "asm", "assemble_write", "disasm",
]);

// Kontrollfelder (Aktion, Token, PID, Opt-ins) gehoeren ausschliesslich in die
// UI-Logik. Ein params-JSON darf sie niemals ueberschreiben.
const LAB_CONTROL_KEYS = new Set([
  "action", "token", "pid", "origin", "process_name",
  "allow_write", "allow_debug", "allow_inject", "allow_kernel", "allow_input",
  "success", "error", "error_code", "host_effect",
]);

// Explizite, pro Aktion festgelegte Datenfelder aus dem params-JSON.
// Alles andere (insbesondere __proto__/constructor) wird verworfen.
const LAB_PARAMS_BY_ACTION = {
  read: ["address", "size"],
  read_typed: ["address", "size", "value_type"],
  write: ["address", "size", "data"],
  patch: ["address", "pattern", "replacement"],
  alloc: ["address", "size", "protect"],
  free: ["address", "size"],
  protect: ["address", "size", "protect"],
  inject: ["dll_path", "path"],
  inject_dll: ["dll_path", "path"],
  inject_shellcode: ["shellcode", "data", "wait_ms", "parameter"],
  shellcode: ["shellcode", "data", "wait_ms", "parameter"],
  freeze: ["address", "size", "interval_ms"],
  unfreeze: ["address"],
  events: ["since"],
  event_log: ["since"],
  debug_events: ["since"],
  debug_start: ["timeout_ms"],
  breakpoint: ["address", "slot", "length", "access"],
  clear_breakpoint: ["slot"],
  script: ["source"],
  lua: ["source"],
  lua_eval: ["source"],
  lua_run: ["source", "timeout_ms"],
  asm: ["source", "address", "bitness"],
  assemble_write: ["address", "source", "bitness"],
  asm_write: ["address", "source", "bitness"],
  disasm: ["data", "source", "address", "bitness", "count"],
  jmp: ["address", "target"],
  nop: ["address", "count", "size"],
  kernel_read: ["address", "size"],
  kernel_write: ["address", "data"],
  kernel_alloc: ["size", "protect"],
  kernel_physical_read: ["address", "size"],
  kernel_load: ["path", "dll_path"],
  hid_emulate: ["action_name", "name", "params"],
  scan_first: ["value_type", "mode", "value", "stride", "max_bytes", "limit", "label"],
  scan_next: ["scan_id", "mode", "value", "limit"],
  scan_aob: ["pattern", "limit", "max_bytes"],
  aob: ["pattern", "limit", "max_bytes"],
  pointer_map: ["address", "target", "depth", "max_bytes", "limit"],
  resolve_chain: ["address", "offsets", "module", "width"],
  pointer_chain: ["address", "offsets", "module", "width"],
  scan_snapshot: ["scan_id"],
  note: ["text", "confidence", "binding", "tags", "target"],
  notes_search: ["query", "confidence", "limit", "target"],
  notes_delete: ["note_id"],
  notes_clear: ["target"],
};

async function runLabAction() {
  if (!labToken) {
    setLabOutput("Zuerst eine Lab-Session oeffnen.");
    return;
  }
  const action = $("#labAction").value;
  const payload = { action, token: labToken };
  const address = $("#labAddress").value.trim();
  const sizeText = $("#labSize").value.trim();
  const data = $("#labData").value.trim();
  const dll = $("#labDll").value.trim();
  const shellcode = $("#labShellcode").value.trim();
  const offsets = $("#labOffsets").value.trim();
  const moduleValue = $("#labModule").value.trim();
  const query = $("#labQuery").value.trim();
  const paramsText = $("#labParams").value.trim();

  if (address) payload.address = address;
  if (sizeText) {
    const n = Number.parseInt(sizeText, 10);
    if (Number.isFinite(n)) {
      if (LAB_SIZE_ACTIONS.has(action)) payload.size = n;
      if (action === "breakpoint" || action === "clear_breakpoint") payload.slot = n;
      if (action === "scan_first" || action === "scan_next" || action === "scan_aob") payload.limit = n;
      if (action === "debug_start" || action === "lua_run") payload.timeout_ms = n;
      if (action === "pointer_map") payload.depth = n;
    }
  }
  if (data) {
    if (action === "write") payload.data = data;
    else if (action === "patch") {
      const parts = data.split(/->/);
      payload.pattern = (parts[0] || "").trim();
      payload.replacement = (parts[1] || "").trim();
    } else if (LAB_SOURCE_ACTIONS.has(action)) payload.source = data;
    else if (action === "note") payload.text = data;
    else if (action === "scan_first" || action === "scan_next") payload.value = data;
    else if (action === "hid_emulate") payload.action_name = data;
    else if (action === "notes_search") payload.query = data;
    else if (action === "notes_delete") payload.note_id = data;
  }
  if (dll) {
    if (action === "inject" || action === "inject_dll") payload.dll_path = dll;
    else if (action === "kernel_load") payload.path = dll;
  }
  if (shellcode) payload.shellcode = shellcode;
  if (offsets) payload.offsets = offsets;
  if (moduleValue) {
    if (action === "resolve_chain") payload.module = moduleValue;
    else if (action === "jmp") payload.target = moduleValue;
    else if (action === "read_typed" || action === "scan_first") payload.value_type = moduleValue;
    else if (action === "breakpoint") payload.access = moduleValue;
  }
  if (query) {
    if (action === "notes_search") payload.query = query;
    else if (action === "notes_clear") payload.target = query;
    else if (action === "hid_emulate") payload.action_name = query;
    else if (action === "scan_first") payload.label = query;
  }
  if (paramsText) {
    try {
      const extra = JSON.parse(paramsText);
      if (extra && typeof extra === "object" && !Array.isArray(extra)) {
        const allowed = new Set(LAB_PARAMS_BY_ACTION[action] || []);
        for (const key of Object.keys(extra)) {
          const forbidden = LAB_CONTROL_KEYS.has(key) || key.startsWith("allow_")
            || ["__proto__", "constructor", "prototype"].includes(key);
          if (!allowed.has(key) || forbidden) continue;
          payload[key] = extra[key];
        }
      }
    } catch (_) {
      setLabOutput("Params ist kein gueltiges JSON.");
      return;
    }
  }
  try {
    setLabOutput(await labControl(payload));
  } catch (e) {
    setLabOutput("Fehler: " + e.message);
  }
}

async function pollLabEvents() {
  try {
    const payload = await api("/api/lab/events?since=" + labEventCursor);
    const rows = payload.events || [];
    const host = $("#labEvents");
    // Die Antwort nennt die Stream-ID auch bei leerer Eventliste. Sonst
    // bleibt ein alter Cursor nach einem Backend-Neustart haengen.
    const streamId = String(payload.stream_id || rows[0]?.stream_id || "");
    if (streamId && streamId !== labEventStreamId) {
      labEventStreamId = streamId;
      labEventCursor = 0;
      host.replaceChildren();
    }
    rows.forEach((row) => {
      const seq = Number(row.seq);
      if (!Number.isInteger(seq) || seq <= 0 || seq <= labEventCursor) return;
      labEventCursor = Math.max(labEventCursor, seq);
      const el = document.createElement("div");
      el.className = "lab-row";
      el.textContent = "#" + row.seq + " " + row.event + (row.kind ? " · " + row.kind : "");
      host.appendChild(el);
      while (host.childElementCount > 40) host.removeChild(host.firstChild);
    });
  } catch (_) { /* Lab-Stream ist optional */ }
}

/** Mutation-log nur waehrend der sichtbaren Lab-Ansicht aktualisieren. */
function startLabEvents() {
  stopLabEvents();
  void pollLabEvents();
  labPollTimer = setInterval(() => void pollLabEvents(), 1500);
}

function stopLabEvents() {
  if (labPollTimer) {
    clearInterval(labPollTimer);
    labPollTimer = null;
  }
}

// ==================================================== SETTINGS / STATUS
const OPENROUTER_UNCENSORED_FREE_MODELS = new Set(["cognitivecomputations/dolphin-mistral-24b-venice-edition:free"]);

function applyProviderPreset() {
  const preset = $("#providerPreset").value;
  const values = preset === "openrouter"
    ? {
      id: "openrouter", name: "OpenRouter",
      url: "https://openrouter.ai/api/v1",
      model: "cognitivecomputations/dolphin-mistral-24b-venice-edition:free",
    }
    : { id: "custom", name: "OpenAI-kompatibel", url: "https://api.example.com/v1", model: "" };
  $("#providerId").value = values.id;
  $("#providerName").value = values.name;
  $("#providerUrl").value = values.url;
  $("#providerModel").value = values.model;
  $("#providerContextWindow").value = "";
  $("#providerKey").value = "";
}

async function loadProviders() {
  const host = $("#providerList");
  if (!host) return;
  try {
    const result = await api("/api/providers", { timeoutMs: 15000 });
    state.providers = result.providers || [];
    const status = $("#ollamaStatus");
    if (state.providers.some((p) => p.enabled && p.uncensored === true)) {
      status.classList.add("ok");
      status.classList.remove("bad");
      $("#ollamaText").textContent = "API-Provider bereit · Fallback aktiviert";
    } else {
      status.classList.remove("ok");
    }
    host.innerHTML = "";
    if (!result.providers.length) {
      host.innerHTML = `<div class="provider-empty">Noch kein API-Provider eingerichtet.</div>`;
      return;
    }
    for (const provider of result.providers) {
      const row = document.createElement("div");
      row.className = "provider-item";
      const enabled = document.createElement("input");
      enabled.type = "checkbox";
      enabled.checked = !!provider.enabled && provider.uncensored === true;
      enabled.disabled = provider.uncensored !== true;
      enabled.title = provider.uncensored === true ? "Als uncensored Fallback verwenden" : "Nicht für den uncensored-Flow freigegeben";
      enabled.addEventListener("change", async () => {
        const previous = !enabled.checked;
        try {
          await api(`/api/providers/${encodeURIComponent(provider.id)}/enabled`, {
            method: "POST", body: JSON.stringify({ enabled: enabled.checked }),
          });
          await loadSettings({ updateWorkspace: false });
        } catch (e) {
          enabled.checked = previous;
          setStatus("Provider-Einstellung fehlgeschlagen: " + e.message);
        }
      });
      const meta = document.createElement("div");
      meta.className = "meta";
      const strong = document.createElement("strong");
      strong.textContent = provider.name;
      const detail = document.createElement("span");
      detail.textContent = provider.uncensored === true
        ? `${provider.model} · uncensored freigegeben · ${Number.isInteger(provider.context_window) ? `${provider.context_window.toLocaleString("de-DE")} Token Kontextlimit` : "Kontextlimit unbekannt"} · API-Schlüssel gespeichert`
        : `${provider.model} · nicht für uncensored routing freigegeben`;
      meta.append(strong, detail);
      const remove = document.createElement("button");
      remove.type = "button";
      remove.textContent = "Entfernen";
      remove.addEventListener("click", async () => {
        try {
          await api(`/api/providers/${encodeURIComponent(provider.id)}`, { method: "DELETE" });
          await loadProviders();
          await loadSettings({ updateWorkspace: false });
          setStatus(`Provider entfernt: ${provider.name}`);
        } catch (e) { setStatus("Provider konnte nicht entfernt werden: " + e.message); }
      });
      row.append(enabled, meta, remove);
      host.appendChild(row);
    }
  } catch (e) {
    host.innerHTML = `<div class="provider-empty">Provider-Liste: ${escapeHtml(e.message)}</div>`;
  }
}

async function loadLocalModels() {
  const select = $("#localModelSelect");
  const host = $("#localModelList");
  if (!select || !host) return;
  try {
    const result = await api("/api/local-models", { timeoutMs: 12000 });
    select.innerHTML = '<option value="">Modell auswaehlen...</option>';
    for (const model of result.installed || []) {
      const option = document.createElement("option");
      option.value = model.id;
      option.textContent = model.name || model.id;
      select.appendChild(option);
    }
    host.innerHTML = "";
    const approved = result.approved || [];
    if (!approved.length) {
      host.textContent = "Noch keine eigenen Modelle freigegeben.";
      host.className = "provider-list provider-empty";
      return;
    }
    host.className = "provider-list";
    for (const model of approved) {
      const row = document.createElement("div");
      row.className = "local-model-item";
      const label = document.createElement("span");
      label.textContent = `${model.label} · ${model.id} · Werkzeuge ${model.tool_calling ? "an" : "aus"}`;
      const remove = document.createElement("button");
      remove.type = "button";
      remove.textContent = "Entfernen";
      remove.addEventListener("click", async () => {
        try {
          await api(`/api/local-models?model_id=${encodeURIComponent(model.id)}`, { method: "DELETE" });
          await Promise.all([loadLocalModels(), loadSettings({ updateWorkspace: false })]);
          setStatus(`Lokales Modell entfernt: ${model.label}`);
        } catch (e) {
          setStatus("Lokales Modell konnte nicht entfernt werden: " + e.message);
        }
      });
      row.append(label, remove);
      host.appendChild(row);
    }
  } catch (e) {
    select.innerHTML = '<option value="">Lokale Modelle nicht verfuegbar</option>';
    host.textContent = "Modellkatalog konnte nicht geladen werden: " + e.message;
    host.className = "provider-list provider-empty";
  }
}

async function approveLocalModel() {
  const modelId = $("#localModelSelect").value;
  const label = $("#localModelLabel").value.trim() || modelId;
  const confirmed = $("#localModelConfirm").checked;
  if (!modelId) {
    setStatus("Waehle zuerst ein installiertes Ollama-Modell aus.");
    return;
  }
  if (!confirmed) {
    setStatus("Bestaetige zuerst, dass du das Modell als uncensored freigibst.");
    return;
  }
  const button = $("#localModelApprove");
  button.disabled = true;
  try {
    await api("/api/local-models", {
      method: "POST",
      body: JSON.stringify({
        model_id: modelId,
        label,
        uncensored_confirmed: true,
        tool_calling: $("#localModelTools").checked,
      }),
    });
    $("#localModelConfirm").checked = false;
    $("#localModelTools").checked = false;
    await Promise.all([loadLocalModels(), loadSettings({ updateWorkspace: false })]);
    setStatus(`Lokales Modell freigegeben: ${label}`);
  } catch (e) {
    setStatus("Lokales Modell konnte nicht freigegeben werden: " + e.message);
  } finally {
    button.disabled = false;
  }
}

async function loadPythonEnvironments() {
  const host = $("#environmentList");
  if (!host) return;
  host.className = "provider-list provider-empty";
  host.textContent = "Umgebungen werden geladen …";
  try {
    const result = await api("/api/environments");
    const environments = Array.isArray(result.environments) ? result.environments : [];
    host.replaceChildren();
    if (!environments.length) {
      host.className = "provider-list provider-empty";
      host.textContent = result.scan_complete === false
        ? "Keine Umgebung im durchsuchten Workspace-Bereich gefunden; die Suche war begrenzt."
        : "Keine virtuelle Python-Umgebung in diesem Workspace gefunden.";
      if (result.active) {
        const stale = document.createElement("div");
        stale.className = "local-model-item";
        const label = document.createElement("span");
        label.textContent = `Standardumgebung fehlt: ${result.active}`;
        const clear = document.createElement("button");
        clear.type = "button";
        clear.textContent = "Standard lösen";
        clear.addEventListener("click", async () => {
          try {
            await api("/api/environments", {
              method: "POST",
              body: JSON.stringify({ action: "venv_deactivate" }),
            });
            await loadPythonEnvironments();
          } catch (error) {
            setStatus("Standardumgebung konnte nicht gelöst werden: " + error.message);
          }
        });
        host.append(label, clear);
      }
      return;
    }
    host.className = "provider-list";
    for (const environment of environments) {
      const row = document.createElement("div");
      row.className = "local-model-item";
      const label = document.createElement("span");
      label.textContent = `${environment.path} · ${environment.interpreter}${environment.active ? " · Standard" : ""}`;
      const activate = document.createElement("button");
      activate.type = "button";
      activate.textContent = environment.active ? "Standard lösen" : "Als Standard verwenden";
      activate.addEventListener("click", async () => {
        try {
          await api("/api/environments", {
            method: "POST",
            body: JSON.stringify({
              action: environment.active ? "venv_deactivate" : "venv_activate",
              path: environment.path,
            }),
          });
          await loadPythonEnvironments();
          setStatus(environment.active
            ? "Standard-Python-Umgebung deaktiviert"
            : `Standard-Python-Umgebung: ${environment.path}`);
        } catch (error) {
          setStatus("Python-Umgebung konnte nicht aktiviert werden: " + error.message);
        }
      });
      const inspect = document.createElement("button");
      inspect.type = "button";
      inspect.textContent = "Details";
      inspect.addEventListener("click", async () => {
        try {
          const details = await api("/api/environments", {
            method: "POST",
            body: JSON.stringify({ action: "venv_inspect", path: environment.path }),
          });
          const output = $("#environmentDetails");
          output.hidden = false;
          output.textContent = `${details.path}\n${details.interpreter}\n\n${details.config}`;
        } catch (error) {
          setStatus("Environment-Details konnten nicht geladen werden: " + error.message);
        }
      });
      const remove = document.createElement("button");
      remove.type = "button";
      remove.textContent = "Entfernen";
      remove.addEventListener("click", async () => {
        const confirmed = await askConfirm(
          "Python-Umgebung entfernen",
          `Die virtuelle Umgebung im Workspace wird gelöscht:\n${environment.path}`,
          { confirmLabel: "Umgebung entfernen", danger: true },
        );
        if (!confirmed) return;
        try {
          await api("/api/environments", {
            method: "POST",
            body: JSON.stringify({ action: "venv_remove", path: environment.path }),
          });
          $("#environmentDetails").hidden = true;
          await loadPythonEnvironments();
          setStatus(`Python-Umgebung entfernt: ${environment.path}`);
        } catch (error) {
          setStatus("Python-Umgebung konnte nicht entfernt werden: " + error.message);
        }
      });
      row.append(label, activate, inspect, remove);
      host.appendChild(row);
    }
    if (result.active && !environments.some((item) => item.path.toLowerCase() === result.active.toLowerCase())) {
      const stale = document.createElement("div");
      stale.className = "local-model-item";
      const label = document.createElement("span");
      label.textContent = `Standardumgebung fehlt: ${result.active}`;
      const clear = document.createElement("button");
      clear.type = "button";
      clear.textContent = "Standard lösen";
      clear.addEventListener("click", async () => {
        try {
          await api("/api/environments", {
            method: "POST",
            body: JSON.stringify({ action: "venv_deactivate" }),
          });
          await loadPythonEnvironments();
        } catch (error) {
          setStatus("Standardumgebung konnte nicht gelöst werden: " + error.message);
        }
      });
      stale.append(label, clear);
      host.appendChild(stale);
    }
  } catch (error) {
    host.className = "provider-list provider-empty";
    host.textContent = "Python-Umgebungen konnten nicht geladen werden: " + error.message;
  }
}

async function createPythonEnvironment() {
  const input = $("#environmentPath");
  const button = $("#environmentCreate");
  const path = input.value.trim();
  if (!path) {
    setStatus("Gib einen Pfad innerhalb des Workspace an.");
    input.focus();
    return;
  }
  button.disabled = true;
  try {
    const result = await api("/api/environments", {
      method: "POST",
      body: JSON.stringify({ action: "venv_create", path }),
    });
    $("#environmentDetails").hidden = true;
    await loadPythonEnvironments();
    setStatus(`Python-Umgebung erstellt: ${result.created}`);
  } catch (error) {
    setStatus("Python-Umgebung konnte nicht erstellt werden: " + error.message);
  } finally {
    button.disabled = false;
  }
}

function syncChatContextSelect(runtimeContext) {
  const select = $("#setCtx");
  const current = String(state.settings.num_ctx);
  const values = new Set([current]);
  if (runtimeContext >= 256 && runtimeContext <= 131072) values.add(String(runtimeContext));
  for (const option of [...select.options]) {
    if (option.dataset.runtimeContext && !values.has(option.value)) option.remove();
  }
  for (const value of values) {
    if ([...select.options].some((option) => option.value === value)) continue;
    const option = document.createElement("option");
    option.value = value;
    option.textContent = `${Number(value).toLocaleString("de-DE")} Tokens · llama.cpp`;
    option.dataset.runtimeContext = "true";
    select.appendChild(option);
  }
  select.value = current;
}

function formatResourceBytes(bytes) {
  if (!Number.isFinite(bytes)) return "?";
  const magnitude = Math.abs(bytes);
  const sign = bytes < 0 ? "-" : "";
  if (magnitude >= 1073741824) {
    return `${sign}${(magnitude / 1073741824).toFixed(1)} GiB`;
  }
  return `${sign}${(magnitude / 1048576).toFixed(1)} MiB`;
}

function formatGpuMemoryStatus(gpu) {
  if (!gpu || !Number.isFinite(gpu.total_bytes) || !Number.isFinite(gpu.used_bytes)
      || !Number.isFinite(gpu.free_bytes)) return "";
  const parts = [
    `GPU-Speicher ${formatResourceBytes(gpu.used_bytes)} / ${formatResourceBytes(gpu.total_bytes)} belegt (${formatResourceBytes(gpu.free_bytes)} frei)`,
  ];
  if (Number.isFinite(gpu.reserve_target_bytes)) {
    parts.push(`Reserve-Ziel ${formatResourceBytes(gpu.reserve_target_bytes)}`);
  }
  if (Number.isFinite(gpu.reserve_headroom_bytes)) {
    parts.push(gpu.reserve_headroom_bytes >= 0
      ? `Reserve-Puffer ${formatResourceBytes(gpu.reserve_headroom_bytes)}`
      : `Reserve unterschritten ${formatResourceBytes(-gpu.reserve_headroom_bytes)}`);
  }
  return ` · ${parts.join(" · ")}`;
}

function formatResourcePeaks(peaks) {
  return [
    Number.isFinite(peaks?.process_memory_bytes)
      ? `RAM-Spitze ${(peaks.process_memory_bytes / 1073741824).toFixed(1)} GiB` : null,
    Number.isFinite(peaks?.process_vram_bytes)
      ? `VRAM-Spitze ${(peaks.process_vram_bytes / 1073741824).toFixed(1)} GiB` : null,
    Number.isFinite(peaks?.kv_cache_bytes)
      ? `KV-Spitze ${(peaks.kv_cache_bytes / 1048576).toFixed(1)} MiB` : null,
  ].filter(Boolean).join(" · ");
}

async function loadLlamaCppStatus() {
  const status = $("#llamaRuntimeStatus");
  if (!status) return;
  try {
    const result = await api("/api/llama-cpp/status", { timeoutMs: 3500 });
    if (!result.running) {
      const base = result.failure_message
        ? `${result.failure_message}${result.failure_detail ? ` ${result.failure_detail}` : ""}${result.log_path ? ` · Log: ${result.log_path}` : ""}`
        : "Runtime nicht gestartet";
      const retained = formatResourcePeaks(result.resource_peaks);
      status.textContent = `${base}${retained ? ` · Letzte Spitzen: ${retained}` : ""}`;
      return;
    }
    if (state.settings.model === `llama.cpp::${result.model_id}` && result.context) {
      const chatContextLimit = Math.min(131072, result.context);
      if (Number(state.settings.num_ctx) > chatContextLimit) {
        state.settings.num_ctx = chatContextLimit;
        persistSettings();
      }
      syncChatContextSelect(chatContextLimit);
    }
    const kvCache = result.kv_cache;
    const kvBuffers = Array.isArray(kvCache?.buffers)
      ? kvCache.buffers.filter((entry) => Number.isFinite(entry?.size_mib) && entry.size_mib >= 0)
      : [];
    const kvMemory = Number.isFinite(kvCache?.buffer_bytes)
      ? ` · KV-Puffer ${ (kvCache.buffer_bytes / 1048576).toFixed(1) } MiB${kvBuffers.length
        ? ` (${kvBuffers.map((entry) => `${entry.backend} ${entry.size_mib.toFixed(1)} MiB`).join(", ")})`
        : ""}${Number.isFinite(kvCache.reported_total_bytes)
          ? ` · KV-Nutzdaten ${(kvCache.reported_total_bytes / 1048576).toFixed(1)} MiB`
          : ""}`
      : "";
    const promptCache = result.prompt_cache_metrics;
    const promptCacheText = Number.isFinite(promptCache?.reused_tokens_total)
      ? ` · Prompt-Cache kumulativ ${promptCache.reused_tokens_total.toLocaleString("de-DE")} Tokens wiederverwendet${Number.isFinite(promptCache.reuse_ratio)
        ? ` (${(promptCache.reuse_ratio * 100).toFixed(1)} %)` : ""}`
      : "";
    const slotText = Number.isFinite(result.slots?.slot_count)
      ? ` · Slots ${result.slots.slot_count}` : "";
    const retained = formatResourcePeaks(result.resource_peaks);
    const peakText = retained ? ` · ${retained}` : "";
    const gpuText = formatGpuMemoryStatus(result.gpu_memory);
    status.textContent = result.healthy
      ? `Bereit · ${result.model_id} · ${result.context} Kontext · ${result.gpu_layers} GPU-Layer · ${result.gpu_fit_target_mib} MiB VRAM-Reserve${gpuText} · Flash Attention ${result.flash_attention} · KV ${result.cache_type_k}/${result.cache_type_v}${kvMemory} · Prompt-Cache ${result.cache_prompt ? "ein" : "aus"}${promptCacheText}${slotText}${peakText} · Prefix-Reuse ${result.cache_reuse} · Mindestkontext ${result.fit_context_min} · ${result.base_url}`
      : `Modell lädt oder Server nicht bereit · PID ${result.pid} · Log: ${result.log_path}`;
  } catch (error) {
    status.textContent = `Statusfehler: ${error.message}`;
  }
}

let localModelStarting = null;
async function ensureSelectedLocalModel() {
  const { ensureLocalProfile } = window.InflictionLocalModels;
  if (localModelStarting) {
    setStatus("Lokales Modell lädt bereits.");
    return false;
  }
  const settings = { model:state.settings.model, llamaCpp:{...state.settings.llamaCpp} };
  const operation = ensureLocalProfile({ settings, profiles:LOCAL_LLAMA_PROFILES,
    request:api, notify:setStatus });
  localModelStarting = operation;
  try {
    await operation;
    return state.settings.model === settings.model
      && state.settings.llamaCpp.modelPath === settings.llamaCpp.modelPath;
  } catch (error) {
    setStatus("Lokales Modell: " + (error?.message || String(error)));
    return false;
  } finally { localModelStarting = null; }
}

async function startLlamaCpp() {
  const button = $("#llamaStart");
  persistLlamaCppForm();
  if (!$("#llamaUncensoredConfirm").checked) {
    setStatus("Bestätige zuerst die Freigabe des lokalen Modells.");
    return;
  }
  button.disabled = true;
  try {
    const activeRuntime = await api("/api/llama-cpp/status", { timeoutMs: 5000 });
    if (activeRuntime?.running) {
      await api("/api/llama-cpp/stop", { method: "POST" });
      await new Promise((resolve) => setTimeout(resolve, 350));
    }
    const result = await api("/api/llama-cpp/start", {
      timeoutMs: 0,
      method: "POST",
      body: JSON.stringify({
        server_path: $("#llamaServerPath").value.trim(),
        model_path: $("#llamaModelPath").value.trim(),
        mmproj_path: $("#llamaMmprojPath").value.trim() || null,
        mmproj_offload: $("#llamaMmprojOffload").checked,
        context: Number($("#llamaContext").value),
        threads: $("#llamaThreads").value ? Number($("#llamaThreads").value) : null,
        gpu_layers: $("#llamaGpuLayers").value.trim(),
        gpu_fit_target_mib: state.settings.llamaCpp.gpuFitTargetMiB,
        fit_context_min: state.settings.llamaCpp.fitContextMin,
        flash_attention: state.settings.llamaCpp.flashAttention,
        cache_type_k: state.settings.llamaCpp.cacheTypeK,
        cache_type_v: state.settings.llamaCpp.cacheTypeV,
        cache_prompt: state.settings.llamaCpp.cachePrompt,
        cache_reuse: state.settings.llamaCpp.cacheReuse,
        port: 9931,
        uncensored_confirmed: true,
        tool_calling: $("#llamaToolCalling").checked,
        spec_type: state.settings.llamaCpp.specType,
        spec_draft_n_max: state.settings.llamaCpp.specDraftNMax,
      }),
    });
    const status = $("#llamaRuntimeStatus");
    const startedAt = Date.now();
    const deadline = Date.now() + window.InflictionLocalModels.LOCAL_MODEL_START_TIMEOUT_MS;
    let runtime = result;
    while (Date.now() < deadline) {
      if (!runtime.running) {
        throw new Error(runtime.failure_message
          ? `${runtime.failure_message}${runtime.failure_detail ? ` ${runtime.failure_detail}` : ""}`
          : runtime.health_error || "llama-server wurde während des Ladens beendet.");
      }
      if (runtime.healthy) break;
      const elapsedSeconds = Math.max(0, Math.floor((Date.now() - startedAt) / 1000));
      const elapsed = elapsedSeconds >= 60
        ? `${Math.floor(elapsedSeconds / 60)}:${String(elapsedSeconds % 60).padStart(2, "0")} Min.`
        : `${elapsedSeconds} Sek.`;
      status.textContent = `${runtime.startup_progress || "Modell lädt …"} (${elapsed}) · PID ${runtime.pid} · Runtime beenden ist jederzeit möglich`;
      await new Promise((resolve) => setTimeout(resolve, 1200));
      runtime = await api("/api/llama-cpp/status", { timeoutMs: 5000 });
    }
    if (!runtime.healthy) {
      throw new Error(`llama-server lädt weiterhin. Laufzeitstatus prüfen oder erneut warten. Log: ${runtime.log_path || "nicht verfügbar"}`);
    }
    state.settings.model = `llama.cpp::${result.model_id}`;
    persistSettings();
    await Promise.all([loadSettings({ updateWorkspace: false }), loadLlamaCppStatus()]);
    setStatus(`llama.cpp gestartet: ${result.model_id}`);
  } catch (error) {
    setStatus(`llama.cpp konnte nicht gestartet werden: ${error.message}`);
  } finally {
    button.disabled = false;
  }
}

async function stopLlamaCpp() {
  const button = $("#llamaStop");
  button.disabled = true;
  try {
    const result = await api("/api/llama-cpp/stop", { method: "POST" });
    await Promise.all([loadSettings({ updateWorkspace: false }), loadLlamaCppStatus()]);
    setStatus(result.stopped ? "llama.cpp-Runtime beendet." : "Keine llama.cpp-Runtime lief.");
  } catch (error) {
    setStatus(`llama.cpp konnte nicht beendet werden: ${error.message}`);
  } finally {
    button.disabled = false;
  }
}

async function saveProvider() {
  const button = $("#providerSave");
  button.disabled = true;
  try {
    const provider = {
      id: $("#providerId").value.trim(),
      name: $("#providerName").value.trim(),
      base_url: $("#providerUrl").value.trim(),
      model: $("#providerModel").value.trim(),
      context_window: $("#providerContextWindow").value.trim()
        ? Number($("#providerContextWindow").value) : null,
      api_key: $("#providerKey").value,
      enabled: true,
    };
    await api("/api/providers", { method: "POST", body: JSON.stringify(provider) });
    $("#providerKey").value = "";
    await loadProviders();
    await loadSettings({ updateWorkspace: false });
    setStatus(`Provider gespeichert: ${provider.name}`);
  } catch (e) {
    setStatus("Provider konnte nicht gespeichert werden: " + e.message);
  } finally { button.disabled = false; }
}

async function fetchProviderModels() {
  // Die API erwartet die exakte, gespeicherte Provider-ID; nur der Preset-
  // Vergleich ist case-insensitive.
  const rawId = $("#providerId").value.trim();
  const id = rawId.toLowerCase();
  const button = $("#providerFetchModels");
  button.disabled = true;
  try {
    const result = await api(`/api/providers/${encodeURIComponent(rawId)}/models`);
    const openRouter = id === "openrouter";
    const models = openRouter
      ? result.models.filter((model) => OPENROUTER_UNCENSORED_FREE_MODELS.has(model.id))
      : [];
    const list = $("#providerModelOptions");
    list.innerHTML = "";
    for (const model of models) {
      if (!model.id) continue;
      const option = document.createElement("option");
      option.value = model.id;
      option.label = model.name || model.id;
      list.appendChild(option);
    }
    setStatus(`${models.length} ${openRouter ? "geprüfte uncensored/free " : ""}Modelle geladen; Modell-ID auswählen.`);
  } catch (e) {
    setStatus("Modelle konnten nicht geladen werden: " + e.message + " (Provider zuerst speichern.)");
  } finally { button.disabled = false; }
}

function syncThinkControl() {
  const mode = state.settings.think;
  const checkbox = $("#setThink");
  const button = $("#btnThink");
  const depth = $("#setThinkDepth");
  if (depth) depth.value = state.settings.thinkDepth;
  checkbox.checked = mode === true;
  checkbox.indeterminate = mode === null;
  button.classList.toggle("on", mode !== false);
  button.classList.toggle("auto", mode === null);
  button.title = mode === null ? "Reasoning automatisch" : `Reasoning ${mode ? "an" : "aus"}`;
}

let settingsLoadId = 0;

/** refreshWorkspace=false: Provider-Aktionen duerfen den Projektordner nicht ueberschreiben. */
async function loadSettings({ updateWorkspace = true } = {}) {
  const loadId = ++settingsLoadId;
  const applyWorkspace = (value) => {
    if (!updateWorkspace || loadId !== settingsLoadId || state.transitioning) return;
    $("#wsPath").textContent = value;
    $("#wsPath").title = value;
  };
  syncThinkControl();
  $("#setReflect").checked = state.settings.reflect;
  $("#btnReflect").classList.toggle("on", state.settings.reflect);
  $("#setSecondReviewer").checked = state.settings.secondReviewer;
  $("#setOfflineInference").checked = state.settings.offlineInference;
  $("#setRainEffect").checked = state.settings.rainEffect;
  $("#setCornerFlash").checked = state.settings.cornerFlash;
  state.settings.temperature = clampTemperature(state.settings.temperature);
  $("#setTemp").value = state.settings.temperature;
  $("#tempVal").textContent = state.settings.temperature.toFixed(1);
  $("#setTopP").value = state.settings.top_p;
  $("#topPVal").textContent = state.settings.top_p.toFixed(2);
  $("#setTopK").value = state.settings.top_k;
  $("#setSeed").value = state.settings.seed ?? "";
  $("#setKeepAlive").value = state.settings.keepAlive;
  syncChatContextSelect();
  try {
    const h = await api("/api/health", { timeoutMs: 8000 });
    applyWorkspace(h.workspace);
  } catch (e) {
    $("#ollamaStatus").classList.add("bad");
    $("#ollamaText").textContent = "Backend nicht erreichbar";
    // Der HTML-Platzhalter "..." darf nie als Projektordner verwendet werden.
    applyWorkspace("");
  }

  try {
    const local = await api("/api/ollama/status", { timeoutMs: 8000 });
    const st = $("#ollamaStatus");
    if (local.available) {
      st.classList.add("ok"); st.classList.remove("bad");
      $("#ollamaText").textContent = "Ollama verbunden";
      st.title = local.url || "";
    } else {
      st.classList.add("bad"); st.classList.remove("ok");
      const reason = String(local.error || "Server nicht erreichbar");
      $("#ollamaText").textContent = `Ollama offline · ${reason}`;
      st.title = reason;
    }
  } catch (_) {
    $("#ollamaStatus").classList.add("bad");
    $("#ollamaStatus").classList.remove("ok");
    $("#ollamaText").textContent = "Ollama-Status nicht verfügbar";
  }

  try {
    const m = await api("/api/models");
    const sel = $("#setModel");
    sel.innerHTML = "";
    for (const mod of m.models) {
      const o = document.createElement("option");
      o.value = mod.id;
      const capabilityMatrix = mod.capability_matrix || {};
      const reported = ["reported", "configured"].includes(mod.capability_status)
        && Array.isArray(mod.capabilities);
      const visibleCapabilities = reported
        ? [mod.tool_calling ? "Tools" : "kein Tool-Calling", mod.vision ? "Vision" : "kein Vision"]
        : ["Fähigkeiten unbekannt"];
      if (capabilityMatrix.streaming?.value === true) visibleCapabilities.push("Stream-API");
      if (capabilityMatrix.structured_output?.value === true) visibleCapabilities.push("JSON-Schema-API");
      if (Number.isInteger(mod.context_window) && mod.context_window > 0) {
        visibleCapabilities.push(`${mod.context_window.toLocaleString("de-DE")} ctx`);
      }
      if (mod.provider === "ollama") {
        visibleCapabilities.push({
          tool_aware: "Template geprüft",
          no_tool_marker: "Template ohne Tools",
          missing: "Template fehlt",
          unknown: "Template unbekannt",
        }[mod.template_status] || "Template unbekannt");
      } else if (mod.provider === "llama.cpp") {
        visibleCapabilities.push(
          mod.template_status === "fingerprinted"
            ? "GGUF-Template gehasht" : "GGUF-Template unbekannt",
        );
      }
      o.textContent = `${mod.label || mod.id} · ${visibleCapabilities.join(" · ")}`;
      const capabilityTitle = reported
        ? `${mod.capability_status === "configured" ? "Lokale Runtime konfiguriert" : "Ollama meldet"}: ${mod.capabilities.join(", ") || "keine Fähigkeiten"}`
        : "Für dieses Modell liegen keine verlässlichen Laufzeitfähigkeiten vor.";
      const capabilityEvidenceTitle = ["streaming", "structured_output"]
        .map((key) => {
          const detail = capabilityMatrix[key];
          if (!detail) return "";
          const label = key === "streaming" ? "Streaming" : "Strukturierte Ausgabe";
          const state = detail.status === "configured" ? "API konfiguriert"
            : detail.status === "unsupported" ? "im Adapter nicht unterstützt" : "unbekannt";
          return `${label}: ${state}; Modell-E2E ${detail.model_verified ? "verifiziert" : "offen"}`;
        }).filter(Boolean).join(". ");
      const toolTemplateTitle = capabilityMatrix.tools?.status === "incompatible_template"
        ? "Tool-Calling: Template ist nicht mit Tool-Calling kompatibel (.Tools fehlt)."
        : "";
      const templateTitle = ["ollama", "llama.cpp"].includes(mod.provider)
        ? ` Template SHA-256: ${mod.template_sha256 || "unbekannt"}`
        : "";
      const contextTitle = Number.isInteger(mod.context_window)
        ? ` ${mod.provider === "ollama" ? "Modelllimit" : mod.provider === "llama.cpp" ? "Runtimekontext" : "Kontextlimit"}: ${mod.context_window} Tokens, ${mod.context_limit_source === "discovered" ? "laut OpenRouter-Modellmetadaten" : mod.context_limit_source === "reported" ? "laut Ollama-Modellmetadaten" : mod.context_limit_source === "runtime" ? "laut aktiver llama.cpp-Runtime" : "konfiguriert"}`
        : (mod.provider !== "ollama" && mod.provider !== "llama.cpp")
          ? " Kontextlimit unbekannt; keine Grenze geraten"
          : "";
      o.title = [capabilityTitle, capabilityEvidenceTitle, toolTemplateTitle, contextTitle, templateTitle].filter(Boolean).join(". ");
      if (mod.id === state.settings.model) o.selected = true;
      sel.appendChild(o);
    }
    const { selectedLocalProfile } = window.InflictionLocalModels;
    if (selectedLocalProfile(state.settings, LOCAL_LLAMA_PROFILES) && !m.models.some(x => x.id === state.settings.model)) {
      const option = document.createElement("option");
      option.value = state.settings.model;
      option.textContent = LOCAL_LLAMA_PROFILES[state.settings.llamaCpp.profile].label + " · startet bei Bedarf";
      sel.appendChild(option);
      sel.value = state.settings.model;
    } else if (m.models.length && !m.models.find((x) => x.id === state.settings.model)) {
      state.settings.model = m.models[0].id;
      sel.value = state.settings.model;
      persistSettings();
    }
    $("#chatModel").textContent = sel.selectedOptions[0]?.textContent || state.settings.model;
  } catch (e) {
    $("#setModel").innerHTML = `<option>${escapeHtml(state.settings.model)}</option>`;
  }
}

function bindSettings() {
  appearanceController.bind();
  loadLlamaCppForm();
  $("#llamaModelProfile")?.addEventListener("change", (event) => selectLlamaModelProfile(event.target.value));
  for (const id of [
    "llamaServerPath", "llamaModelPath", "llamaMmprojPath", "llamaContext",
    "llamaThreads", "llamaGpuLayers", "llamaGpuFitTarget",
    "llamaFitContextMin", "llamaFlashAttention", "llamaCacheTypeK",
    "llamaCacheTypeV", "llamaCachePrompt", "llamaCacheReuse", "llamaToolCalling", "llamaMtp",
  ]) {
    $("#" + id).addEventListener("change", persistLlamaCppForm);
  }
  $("#setRainEffect").addEventListener("change", (e) => {
    state.settings.rainEffect = e.target.checked;
    persistSettings();
    syncAtmosphere();
  });
  $("#setCornerFlash").addEventListener("change", (e) => {
    state.settings.cornerFlash = e.target.checked;
    persistSettings();
    syncAtmosphere();
  });
  initializeAtmosphere();
  $("#localModelSelect")?.addEventListener("change", (event) => {
    const selected = event.target.selectedOptions[0];
    if (selected?.value && !$("#localModelLabel").value.trim()) {
      $("#localModelLabel").value = selected.textContent;
    }
  });
  $("#localModelApprove")?.addEventListener("click", () => void approveLocalModel());
  $("#localModelRefresh")?.addEventListener("click", () => void loadLocalModels());
  $("#setModel").addEventListener("change", (e) => {
    state.settings.model = e.target.value;
    if (!state.settings.model.startsWith("llama.cpp::")) {
      if (![16384, 32768].includes(Number(state.settings.num_ctx))) state.settings.num_ctx = 32768;
      syncChatContextSelect();
    }
    $("#chatModel").textContent = e.target.selectedOptions[0]?.textContent || e.target.value;
    persistSettings();
    if (state.settings.model.startsWith("llama.cpp::")) void loadLlamaCppStatus();
  });
  $("#setThink").addEventListener("change", (e) => {
    state.settings.think = e.target.checked;
    syncThinkControl();
    persistSettings();
  });
  $("#setThinkDepth")?.addEventListener("change", (e) => {
    state.settings.thinkDepth = ["auto", "normal", "extended"].includes(e.target.value)
      ? e.target.value
      : "normal";
    syncThinkControl();
    persistSettings();
  });
  $("#setReflect").addEventListener("change", (e) => {
    state.settings.reflect = e.target.checked;
    $("#btnReflect").classList.toggle("on", e.target.checked);
    persistSettings();
  });
  $("#setSecondReviewer").addEventListener("change", (e) => {
    state.settings.secondReviewer = e.target.checked;
    persistSettings();
  });
  $("#setOfflineInference").addEventListener("change", (e) => {
    state.settings.offlineInference = e.target.checked;
    persistSettings();
  });
  $("#setTemp").addEventListener("input", (e) => {
    state.settings.temperature = clampTemperature(e.target.value);
    $("#tempVal").textContent = state.settings.temperature.toFixed(1);
    persistSettings();
  });
  $("#setTopP").addEventListener("input", (e) => {
    state.settings.top_p = clampTopP(e.target.value);
    $("#topPVal").textContent = state.settings.top_p.toFixed(2);
    persistSettings();
  });
  $("#setTopK").addEventListener("change", (e) => {
    state.settings.top_k = clampTopK(e.target.value);
    e.target.value = state.settings.top_k;
    persistSettings();
  });
  $("#setSeed").addEventListener("change", (e) => {
    state.settings.seed = normalizeSeed(e.target.value);
    e.target.value = state.settings.seed ?? "";
    persistSettings();
  });
  $("#setCtx").addEventListener("change", (e) => {
    const minContext = state.settings.model.startsWith("llama.cpp::") ? 256 : 16384;
    state.settings.num_ctx = Math.max(minContext, parseInt(e.target.value, 10) || 32768);
    persistSettings();
  });
  $("#setKeepAlive").addEventListener("change", (e) => {
    state.settings.keepAlive = ["5m", "10m", "30m"].includes(e.target.value)
      ? e.target.value : "10m";
    e.target.value = state.settings.keepAlive;
    persistSettings();
  });

  $("#btnThink").addEventListener("click", (e) => {
    state.settings.think = state.settings.think === null
      ? true
      : state.settings.think === true ? false : null;
    syncThinkControl();
    persistSettings();
  });
  $("#btnReflect").addEventListener("click", (e) => {
    state.settings.reflect = !state.settings.reflect;
    e.target.classList.toggle("on", state.settings.reflect);
    $("#setReflect").checked = state.settings.reflect;
    persistSettings();
  });

  $("#providerPreset").addEventListener("change", applyProviderPreset);
  $("#providerSave").addEventListener("click", saveProvider);
  $("#providerFetchModels").addEventListener("click", fetchProviderModels);
  $("#environmentCreate")?.addEventListener("click", () => void createPythonEnvironment());
  $("#environmentRefresh")?.addEventListener("click", () => void loadPythonEnvironments());
  $('[data-panel="settings"]')?.addEventListener("click", () => void loadPythonEnvironments());
  $("#llamaStart")?.addEventListener("click", () => void startLlamaCpp());
  $("#llamaStop")?.addEventListener("click", () => void stopLlamaCpp());
  $("#llamaRefresh")?.addEventListener("click", () => void loadLlamaCppStatus());
  void loadLlamaCppStatus();
}

// ======================================================== SELF-REVIEW
// Der Review liest von der Festplatte. Deshalb werden nur gespeicherte Dateien
// zugelassen und der Lauf ist strikt lesend (think=false, feste 32k, 0.2).
let selfReviewRunning = false;
let selfReviewSelection = null; // null = Default-Auswahl (aktive Datei)

function selfReviewOpenPanel() {
  $$(".act").find((x) => x.dataset.panel === "selfreview")?.click();
}

function selfReviewIsTreeFile(path) {
  const walk = (nodes) => nodes.some((node) =>
    node.path === path
      ? node.type === "file"
      : Array.isArray(node.children) && walk(node.children));
  return walk(state.tree);
}

function selfReviewCandidates() {
  const paths = [];
  for (const tab of state.open) {
    if (tab.path && !paths.includes(tab.path)) paths.push(tab.path);
  }
  const selected = state.selected;
  if (selected && !paths.includes(selected)
      && (state.open.some((tab) => tab.path === selected) || selfReviewIsTreeFile(selected))) {
    paths.push(selected);
  }
  return paths.slice(0, 40);
}

function renderSelfReviewFiles(onlyActive = false) {
  const host = $("#srFiles");
  if (!host) return;
  host.innerHTML = "";
  const files = selfReviewCandidates();
  if (!files.length) {
    const empty = document.createElement("div");
    empty.className = "sr-empty";
    empty.textContent = "Keine Datei offen. Datei im Explorer öffnen oder auswählen.";
    host.appendChild(empty);
    return;
  }
  const preferred = onlyActive
    ? new Set([state.active || state.selected || files[0]].filter(Boolean))
    : (selfReviewSelection instanceof Set ? selfReviewSelection : new Set([state.active, state.selected].filter(Boolean)));
  for (const file of files) {
    const label = document.createElement("label");
    label.className = "sr-file";
    label.title = file;
    const box = document.createElement("input");
    box.type = "checkbox";
    box.value = file;
    box.checked = preferred.size ? preferred.has(file) : true;
    box.addEventListener("change", () => {
      selfReviewSelection = new Set(
        $$("#srFiles input:checked").map((input) => input.value)
      );
    });
    const name = document.createElement("span");
    name.textContent = file;
    label.append(box, name);
    host.appendChild(label);
  }
}

function selectedSelfReviewFiles() {
  return $$("#srFiles input:checked").map((input) => input.value);
}

function setSelfReviewBusy(busy) {
  for (const selector of ["#srRun", "#srActive", "#srOwn", "#tabSelfReview"]) {
    const button = $(selector);
    if (button) button.disabled = busy;
  }
}

function srStatus(message, cls = "") {
  const el = $("#srStatus");
  if (!el) return;
  el.textContent = message;
  el.className = "sr-status" + (cls ? " " + cls : "");
}

function srCenter(message) {
  const host = $("#srResults");
  if (!host) return;
  host.innerHTML = "";
  const el = document.createElement("div");
  el.className = "sr-center";
  el.textContent = message;
  host.appendChild(el);
}

function renderSelfReviewResults(payload) {
  const host = $("#srResults");
  if (!host) return;
  host.innerHTML = "";
  if (!payload || payload.ok === false) {
    srStatus("Self-Review fehlgeschlagen.", "err");
    srCenter("Das Backend hat keinen gültigen Review-Report geliefert.");
    return;
  }
  const counts = payload.counts || {};
  const files = Array.isArray(payload.files) ? payload.files.length : (counts.files || 0);
  const findings = Array.isArray(payload.findings) ? payload.findings : [];
  const rejected = Array.isArray(payload.rejected) ? payload.rejected : [];
  // Ein optionales own_source-Flag des Backends aendert die Darstellung nicht.
  const ownSource = payload.own_source === true;
  srStatus(
    `${files} Datei(en) · ${findings.length} verifizierte Befunde · ${rejected.length} verworfen` +
    (ownSource ? " · eigener Code" : ""),
    findings.length ? "ok" : "",
  );

  if (!findings.length) {
    srCenter("Keine verifizierten Befunde. Der Review hat nichts belegbar gefunden.");
  }
  for (const item of findings) {
    const finding = item && typeof item === "object" ? item : {};
    const card = document.createElement("div");
    card.className = "sr-finding";
    if (finding.verified_at) card.title = String(finding.verified_at);

    const head = document.createElement("div");
    head.className = "sr-finding-head";
    const loc = document.createElement("span");
    loc.textContent = `${finding.file || "?"}:${finding.line ?? "?"}`;
    const category = document.createElement("span");
    category.className = "sr-cat";
    category.textContent = String(finding.category || "unknown");
    head.append(loc, category);
    card.appendChild(head);

    const claimLabel = document.createElement("span");
    claimLabel.className = "sr-label";
    claimLabel.textContent = "Befund";
    const claim = document.createElement("div");
    claim.className = "sr-text";
    claim.textContent = String(finding.claim || "");
    const fixLabel = document.createElement("span");
    fixLabel.className = "sr-label";
    fixLabel.textContent = "Fix";
    const fix = document.createElement("div");
    fix.className = "sr-text";
    fix.textContent = String(finding.fix || "");
    const evidenceLabel = document.createElement("span");
    evidenceLabel.className = "sr-label";
    evidenceLabel.textContent = "Belegstelle";
    const evidence = document.createElement("pre");
    evidence.className = "sr-evidence";
    evidence.textContent = String(finding.evidence || "");
    card.append(claimLabel, claim, fixLabel, fix, evidenceLabel, evidence);
    host.appendChild(card);
  }

  if (rejected.length) {
    const label = document.createElement("div");
    label.className = "sr-label";
    label.textContent = `Verworfen (${rejected.length})`;
    host.appendChild(label);
    for (const item of rejected) {
      const row = document.createElement("div");
      row.className = "sr-rejected";
      if (item && typeof item === "object") {
        row.textContent = `${item.file || "?"}: ${item.reason || ""}`;
      } else {
        row.textContent = String(item || "");
      }
      host.appendChild(row);
    }
  }
}

async function runSelfReview(files, options = {}) {
  const clean = [...new Set((files || []).map((x) => String(x || "").trim()).filter(Boolean))].slice(0, 40);
  if (!clean.length) {
    srStatus("Keine Datei ausgewählt.", "err");
    return;
  }
  if (selfReviewRunning) return;
  if (state.busy || state.transitioning) {
    srStatus("Bitte zuerst den Agenten stoppen.", "err");
    return;
  }
  if (!proj.id) {
    srStatus("Kein aktives Projekt.", "err");
    return;
  }
  const dirty = clean.filter((path) => state.dirty.has(path));
  if (dirty.length) {
    srStatus("Bitte zuerst speichern – der Review liest die Datei von der Festplatte.", "err");
    return;
  }

  selfReviewRunning = true;
  setSelfReviewBusy(true);
  srStatus("Self-Review läuft…");
  srCenter("Dateien werden einzeln gelesen und geprüft. Das dauert einen Moment.");
  setStatus("Self-Review läuft...");
  try {
    const payload = await api("/api/self-review", {
      method: "POST",
      body: JSON.stringify({
        project_id: proj.id,
        files: clean,
        own_source: !!options.ownSource,
        model: state.settings.model,
        think: false,
        num_ctx: 32768,
        temperature: 0.2,
      }),
    });
    renderSelfReviewResults(payload);
    setStatus(`Self-Review: ${payload?.counts?.findings ?? 0} verifizierte Befunde`);
  } catch (error) {
    srStatus("Fehler: " + error.message, "err");
    srCenter("Self-Review konnte nicht abgeschlossen werden: " + error.message);
    setStatus("Self-Review fehlgeschlagen: " + error.message);
  } finally {
    selfReviewRunning = false;
    setSelfReviewBusy(false);
  }
}

function runSelfReviewActive() {
  selfReviewOpenPanel();
  renderSelfReviewFiles(true);
  void runSelfReview(selectedSelfReviewFiles());
}

const OWN_SOURCE_FILES = [
  "backend/agent.py",
  "backend/tools.py",
  "backend/server.py",
  "frontend/renderer/app.js",
];

function runSelfReviewOwn() {
  selfReviewOpenPanel();
  void runSelfReview(OWN_SOURCE_FILES, { ownSource: true });
}

// ============================ PARITY PANELS (Agenten/CP/MCP/Plan)
function cleanUiText(value) {
  const text = typeof value === "string" ? value : String(value ?? "");
  const marker = text.indexOf("__infliction_ui__");
  return (marker >= 0 ? text.slice(0, marker) : text).trimEnd();
}

function paritySetStatus(id, text, isError = false) {
  const el = $(id);
  if (!el) return;
  el.textContent = String(text).slice(0, 400);
  el.classList.toggle("err", !!isError);
}

function parityEmpty(el, text) {
  if (!el) return;
  el.replaceChildren();
  const empty = document.createElement("div");
  empty.className = "parity-empty";
  empty.textContent = text;
  el.appendChild(empty);
}

function parityRow(title, meta, msg, action) {
  const row = document.createElement("div");
  row.className = "parity-row";
  const head = document.createElement("div");
  head.className = "parity-title";
  head.textContent = String(title ?? "").slice(0, 300);
  row.appendChild(head);
  if (meta) {
    const line = document.createElement("div");
    line.className = "parity-meta";
    line.textContent = String(meta).slice(0, 300);
    row.appendChild(line);
  }
  if (msg) {
    const body = document.createElement("div");
    body.className = "parity-msg";
    body.textContent = String(msg).slice(0, 2000);
    row.appendChild(body);
  }
  const actions = Array.isArray(action) ? action : [action];
  for (const item of actions) {
    if (!item || typeof item.run !== "function") continue;
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = String(item.label || "Ausführen").slice(0, 40);
    button.addEventListener("click", () => void item.run());
    row.appendChild(button);
  }
  return row;
}

async function loadAgents() {
  const rolesEl = $("#agentRoles");
  const historyEl = $("#agentHistory");
  try {
    const data = await api("/api/agents/status");
    const roles = Array.isArray(data?.roles) ? data.roles : [];
    rolesEl?.replaceChildren(...roles.map((role) => parityRow(
      role.name,
      `${role.read_only ? "read-only" : "mit Aenderungen"} · ${(role.tools || []).join(", ")}`,
      role.description,
    )));
    if (!roles.length) parityEmpty(rolesEl, "Keine Rollen gemeldet.");
    const history = Array.isArray(data?.history) ? data.history : [];
    historyEl?.replaceChildren(...history.map((item) => parityRow(
      `${item.role || "?"} · ${new Date(item.finished_at * 1000).toLocaleString()}`,
      `${item.events || 0} Events · Aenderungen: ${item.mutated ? "ja" : "nein"} · ${(item.tools_used || []).join(", ")}`,
      `${String(item.task || "").slice(0, 200)}\n${String(item.summary || "").slice(0, 600)}`,
    )));
    if (!history.length) parityEmpty(historyEl, "Noch keine Subagent-Läufe.");
    paritySetStatus("#agentsStatus", `${roles.length} Rollen · ${history.length} Läufe`);
  } catch (e) {
    paritySetStatus("#agentsStatus", "Fehler: " + e.message, true);
  }
}

async function loadCheckpoints() {
  const el = $("#cpList");
  const filter = $("#cpFilter")?.value.trim() || "";
  try {
    const data = await api("/api/checkpoints", {
      method: "POST",
      body: JSON.stringify({ action: "list", path: filter, limit: 120 }),
    });
    const rows = Array.isArray(data?.checkpoints) ? data.checkpoints : [];
    el?.replaceChildren(...rows.map((cp) => {
      const timestamp = Number(cp.created_at);
      const created = Number.isFinite(timestamp)
        ? new Date(timestamp * 1000).toLocaleString("de-DE", {
          year: "numeric", month: "2-digit", day: "2-digit",
          hour: "2-digit", minute: "2-digit",
        })
        : "Zeit unbekannt";
      const size = Number(cp.size);
      const sizeText = Number.isFinite(size) && size >= 0
        ? `${size.toLocaleString("de-DE")} Bytes`
        : "Größe unbekannt";
      return parityRow(
      cp.path,
      `${cp.id} · ${cp.tool || "?"} · ${cp.kind || "?"} · ${sizeText} · ${created} · SHA ${String(cp.sha256 || "").slice(0, 12)}`,
      "",
      [
        {
          label: "Prüfen",
          run: async () => {
            paritySetStatus("#cpStatus", `Prüfe Checkpoint ${cp.id} in isolierter Wiederherstellung …`);
            try {
              const result = await api("/api/checkpoints", {
                method: "POST",
                body: JSON.stringify({ action: "verify", checkpoint_id: cp.id }),
              });
              paritySetStatus("#cpStatus", cleanUiText(result?.result || "Verifikation abgeschlossen."), !result?.ok);
            } catch (e) {
              paritySetStatus("#cpStatus", "Fehler: " + e.message, true);
            }
          },
        },
        {
          label: "↶ Rewind",
          run: async () => {
          const ok = await askConfirm("Rewind", `${cp.path} auf Checkpoint ${cp.id} zurücksetzen?`);
          if (!ok) return;
          try {
            const result = await api("/api/checkpoints", {
              method: "POST",
              body: JSON.stringify({ action: "rewind", checkpoint_id: cp.id }),
            });
            paritySetStatus("#cpStatus", cleanUiText(result?.result || "Rewind ausgeführt."), !result?.ok);
            await loadCheckpoints();
            await refreshTree();
          } catch (e) {
            paritySetStatus("#cpStatus", "Fehler: " + e.message, true);
          }
        },
        },
      ],
    );
    }));
    if (!rows.length) parityEmpty(el, "Keine Checkpoints vorhanden.");
    paritySetStatus("#cpStatus", `${rows.length} Checkpoint(s)`);
  } catch (e) {
    paritySetStatus("#cpStatus", "Fehler: " + e.message, true);
  }
}

async function snapshotActiveFile() {
  const path = state.active;
  if (!path) {
    paritySetStatus("#cpStatus", "Keine aktive Datei zum Sichern.", true);
    return;
  }
  try {
    const data = await api("/api/checkpoints", {
      method: "POST",
      body: JSON.stringify({ action: "snapshot", path }),
    });
    paritySetStatus("#cpStatus", data?.ok ? `Checkpoint für ${path} angelegt.` : "Datei konnte nicht gesichert werden.", !data?.ok);
    await loadCheckpoints();
  } catch (e) {
    paritySetStatus("#cpStatus", "Fehler: " + e.message, true);
  }
}

async function loadMemory() {
  try {
    const data = await api("/api/memory", {
      method: "POST",
      body: JSON.stringify({ action: "read" }),
    });
    const text = cleanUiText(data?.result || "");
    const area = $("#memoryText");
    if (area) area.value = text === "Projektgedächtnis ist leer." ? "" : text;
    paritySetStatus("#memoryStatus", `Geladen (${text.length} Zeichen)`);
  } catch (e) {
    paritySetStatus("#memoryStatus", "Fehler: " + e.message, true);
  }
}

async function saveMemory(action) {
  const text = $("#memoryText")?.value || "";
  try {
    const data = await api("/api/memory", {
      method: "POST",
      body: JSON.stringify({ action, replace: text, entry: text }),
    });
    paritySetStatus("#memoryStatus", cleanUiText(data?.result || "Gespeichert."), !data?.ok);
    await loadMemory();
  } catch (e) {
    paritySetStatus("#memoryStatus", "Fehler: " + e.message, true);
  }
}

let toolCatalogCache = [];

function renderToolCatalog() {
  const query = ($("#toolsFilter")?.value || "").toLocaleLowerCase();
  const rows = toolCatalogCache.filter((item) => {
    const haystack = `${item.name} ${item.group} ${item.description}`.toLocaleLowerCase();
    return !query || haystack.includes(query);
  });
  $("#toolsList")?.replaceChildren(...rows.map((item) => {
    const flag = item.read_only ? "read-only" : (item.mutating ? "mutating" : "gated");
    return parityRow(
      item.name,
      `${item.group} · ${flag}`,
      item.description,
    );
  }));
  if (!rows.length) parityEmpty($("#toolsList"), "Keine passenden Werkzeuge gefunden.");
  paritySetStatus("#toolsStatus", `${rows.length} von ${toolCatalogCache.length} Werkzeugen`);
}

async function loadToolCatalog() {
  try {
    const data = await api("/api/tools");
    toolCatalogCache = Array.isArray(data?.tools) ? data.tools : [];
    renderToolCatalog();
  } catch (e) {
    paritySetStatus("#toolsStatus", `Katalog nicht ladbar: ${e?.message || String(e)}`, true);
  }
}

// ------------------------------------------------------------- Debug-Log
let runLogCache = [];

function debugTime(value) {
  const seconds = Number(value);
  if (!Number.isFinite(seconds)) return "?";
  const date = new Date(seconds * 1000);
  return Number.isNaN(date.getTime()) ? "?" : date.toLocaleTimeString("de-DE", { hour12: false });
}

function renderRunLog() {
  const list = $("#debugList");
  if (!list) return;
  const query = ($("#debugFilter")?.value || "").trim().toLocaleLowerCase("de-DE");
  const rows = runLogCache.filter((ev) => {
    if (!query) return true;
    return [
      ev.run_id, ev.event, ev.category, ev.phase, ev.text,
      ev.detail, ev.task, ev.tool_name, ev.arguments, ev.status,
      ev.output_preview, ev.model_name,
    ].map((part) => String(part ?? "")).join(" ").toLocaleLowerCase("de-DE").includes(query);
  });
  if (!rows.length) {
    parityEmpty(list, runLogCache.length
      ? "Kein Eintrag passt zum Filter."
      : "Noch kein Run-Log vorhanden - starte eine Chat-Antwort.");
    paritySetStatus("#debugStatus", `${rows.length} von ${runLogCache.length} Einträgen`);
    return;
  }
  const frag = document.createDocumentFragment();
  let currentRun = "";
  for (const ev of rows) {
    const runId = String(ev.run_id || "");
    if (runId !== currentRun) {
      currentRun = runId;
      const count = rows.filter((item) => String(item.run_id || "") === runId).length;
      const head = document.createElement("div");
      head.className = "debug-run";
      head.textContent = `LAUF ${runId || "?"} · ${count} Einträge`;
      frag.appendChild(head);
    }
    const el = document.createElement("div");
    el.className = "debug-item " + String(ev.category || "")
      .toLocaleLowerCase("de-DE").replace(/[^a-z_-]/g, "");
    const meta = document.createElement("span");
    meta.className = "debug-meta";
    const parts = [debugTime(ev.created_at), ev.event];
    if (ev.phase) parts.push(ev.phase);
    if (Number.isInteger(ev.seq)) parts.push("#" + ev.seq);
    if (Number.isFinite(ev.elapsed_ms)) parts.push(`${ev.elapsed_ms} ms`);
    meta.textContent = parts.join(" · ") + " ";
    const badge = document.createElement("span");
    badge.className = "debug-badge";
    badge.textContent = String(ev.category || ev.event || "log");
    const text = document.createElement("span");
    text.className = "debug-text";
    text.textContent = String(
      ev.text ?? ev.detail ?? ev.task ?? ev.arguments
      ?? ev.output_preview ?? ev.tool_name ?? ""
    );
    el.append(meta, badge, text);
    frag.appendChild(el);
  }
  list.replaceChildren(frag);
  paritySetStatus("#debugStatus", `${rows.length} von ${runLogCache.length} Einträgen`);
}

async function loadRunLog() {
  if (!proj.id) {
    paritySetStatus("#debugStatus", "Kein aktives Projekt.", true);
    return;
  }
  try {
    const data = await api(
      `/api/projects/${encodeURIComponent(proj.id)}/run-log?limit=1200`
    );
    runLogCache = Array.isArray(data?.events) ? data.events : [];
    renderRunLog();
  } catch (e) {
    paritySetStatus("#debugStatus", `Run-Log nicht ladbar: ${e?.message || String(e)}`, true);
  }
}

function exportRunLog() {
  if (!runLogCache.length) {
    paritySetStatus("#debugStatus", "Kein Run-Log zum Exportieren.", true);
    return;
  }
  try {
    const blob = new Blob([JSON.stringify(runLogCache, null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = `infliction-runlog-${proj.id || "project"}.json`;
    link.click();
    URL.revokeObjectURL(url);
  } catch (e) {
    paritySetStatus("#debugStatus", `Export fehlgeschlagen: ${e?.message || String(e)}`, true);
  }
}

async function clearRunLog() {
  if (!proj.id) return;
  if (typeof window.confirm === "function"
      && !window.confirm("Run-Log dieses Projekts wirklich loeschen?")) return;
  try {
    await api(`/api/projects/${encodeURIComponent(proj.id)}/run-events`, {
      method: "DELETE",
    });
    runLogCache = [];
    renderRunLog();
  } catch (e) {
    paritySetStatus("#debugStatus", `Loeschvorgang fehlgeschlagen: ${e?.message || String(e)}`, true);
  }
}

async function loadMcpStatus() {
  try {
    const data = await api("/api/mcp/status");
    const servers = data?.servers && typeof data.servers === "object" ? data.servers : {};
    const names = Object.keys(servers);
    const trustLabels = {
      unverified: "nicht verifiziert",
      pin_match: "Pin stimmt",
      pin_mismatch: "Pin weicht ab",
      pin_unavailable: "Pin nicht prüfbar",
      invalid_pins: "Pin ungültig",
    };
    $("#mcpServers")?.replaceChildren(...names.map((name) => {
      const info = servers[name] || {};
      const identity = info.provider_name
        ? `${info.provider_name}${info.provider_version ? ` ${info.provider_version}` : ""}`
        : "Serveridentität unbekannt";
      const manifest = info.tool_manifest_sha256
        ? `· Tools SHA-256 ${info.tool_manifest_sha256.slice(0, 12)}`
        : "· kein Tool-Fingerprint";
      const warnings = Array.isArray(info.discovery_warnings)
        ? info.discovery_warnings.filter((warning) => typeof warning === "string" && warning.trim())
        : [];
      const warningText = warnings.length ? `· Schemahinweise: ${warnings.join(" · ")}` : "";
      return parityRow(
        name,
        `${info.transport || "?"} · ${info.approval || "prompt"} · read_only: ${info.read_only ? "ja" : "nein"} · ${identity} · Vertrauen: ${trustLabels[info.trust_state] || info.trust_state || "unbekannt"} ${manifest} ${warningText}`,
        info.error || "",
      );
    }));
    if (!names.length) parityEmpty($("#mcpServers"), "Keine MCP-Server konfiguriert (.infliction/mcp.json).");
    const approved = Array.isArray(data?.approved) ? data.approved : [];
    $("#mcpApproved")?.replaceChildren(...approved.map((tool) => parityRow(tool, "freigegeben", "")));
    if (!approved.length) parityEmpty($("#mcpApproved"), "Keine Tools freigegeben.");
    paritySetStatus("#mcpStatus", `${names.length} Server · ${data?.tool_count || 0} Tools · ${approved.length} freigegeben`);
  } catch (e) {
    paritySetStatus("#mcpStatus", "Fehler: " + e.message, true);
  }
}

async function loadMcpEvents() {
  if (mcpEventsBusy) return;
  mcpEventsBusy = true;
  try {
    const list = $("#mcpEvents");
    if (!list) return;
    const workspace = $("#wsPath")?.textContent?.trim() || "";
    if (mcpEventWorkspace && workspace !== mcpEventWorkspace) {
      mcpEventCursor = 0;
      list.replaceChildren();
    }
    mcpEventWorkspace = workspace;
    let data = await api(`/api/mcp/events?since=${mcpEventCursor}&limit=100`);
    if (mcpEventStreamId && data?.stream_id && data.stream_id !== mcpEventStreamId) {
      mcpEventCursor = 0;
      list.replaceChildren();
      data = await api("/api/mcp/events?since=0&limit=100");
    }
    if (data?.stream_id) mcpEventStreamId = String(data.stream_id);
    list.querySelectorAll(".parity-empty").forEach((node) => node.remove());
    if (data?.gap) {
      const notice = document.createElement("div");
      notice.className = "parity-empty";
      notice.textContent = "Ältere MCP-Ereignisse wurden aus dem begrenzten Verlauf entfernt.";
      list.appendChild(notice);
    }
    const events = Array.isArray(data?.events) ? data.events : [];
    for (const event of events) {
      if (Number.isSafeInteger(event.seq) && event.seq <= mcpEventCursor) continue;
      const title = `${event.server || "MCP"} · ${event.method || "Ereignis"}`;
      const progress = Number.isFinite(event.progress)
        ? ` · ${event.progress}${Number.isFinite(event.total) ? `/${event.total}` : ""}` : "";
      const time = Number.isFinite(event.time)
        ? new Date(event.time * 1000).toLocaleTimeString() : "";
      list.appendChild(parityRow(title, `${event.level || "info"}${progress}${time ? ` · ${time}` : ""}`, event.message || ""));
      if (Number.isSafeInteger(event.seq)) mcpEventCursor = Math.max(mcpEventCursor, event.seq);
    }
    while (list.children.length > 200) list.firstElementChild?.remove();
    if (!list.children.length) parityEmpty(list, "Noch keine MCP-Ereignisse.");
  } catch (e) {
    paritySetStatus("#mcpStatus", "MCP-Ereignisabfrage fehlgeschlagen: " + e.message, true);
  } finally {
    mcpEventsBusy = false;
  }
}

function startMcpEventPolling() {
  if (mcpEventTimer) return;
  void loadMcpEvents();
  mcpEventTimer = setInterval(() => {
    if ($("#panel-mcp")?.classList.contains("active")) void loadMcpEvents();
  }, 1500);
}

async function approveMcpTool() {
  const tool = $("#mcpTool")?.value.trim();
  if (!tool) {
    paritySetStatus("#mcpStatus", "Toolnamen eingeben (mcp__server__tool).", true);
    return;
  }
  try {
    await api("/api/mcp/approve", {
      method: "POST",
      body: JSON.stringify({ tool }),
    });
    paritySetStatus("#mcpStatus", `Freigegeben: ${tool}`);
    await loadMcpStatus();
  } catch (e) {
    paritySetStatus("#mcpStatus", "Fehler: " + e.message, true);
  }
}

async function loadPlanStatus() {
  try {
    const data = await api("/api/plan/status");
    const area = $("#planText");
    if (area && data?.plan && area.value !== data.plan) area.value = data.plan;
    paritySetStatus(
      "#planState",
      `Status: ${data?.status || "off"} · aktiv: ${data?.active ? "ja" : "nein"} · ${data?.plan_path || ""}`,
    );
  } catch (e) {
    paritySetStatus("#planState", "Fehler: " + e.message, true);
  }
}

async function planRequest(action) {
  try {
    const body = { plan: $("#planText")?.value || "" };
    const data = await api(`/api/plan/${action}`, {
      method: "POST",
      body: JSON.stringify(body),
    });
    paritySetStatus("#planState", `${action}: ${data?.status || "ok"}`);
    await loadPlanStatus();
  } catch (e) {
    paritySetStatus("#planState", "Fehler: " + e.message, true);
  }
}

// ====================================== UI ACTIONS (Agent -> Renderer)
// Alle Werte aus dem Chat-Stream sind untrusted: nur Whitelists, textContent
// und escapeHtml. Nie rohe Event-Strings in innerHTML geben.
const UI_PANELS = new Set([
  "explorer", "search", "selfreview", "knowledge", "lab", "git", "companion",
  "settings", "chat", "projects", "browser", "agents", "checkpoints",
  "memory", "mcp", "plan", "tools", "debug", "platform", "terminal",
  "tasks", "schedule", "plugins", "profiles", "costs", "quality",
  "diff", "preview", "web", "shortcuts", "inspect",
]);
// Eigene Ergebnisansicht statt stiller Umleitung auf das Plattform-Panel.
const INSPECT_VIEWS = new Set(["diff", "preview", "web", "shortcuts"]);
const UI_ACTIONS = new Set([
  "open_panel", "open_file", "close_tab", "refresh_tree", "grep_search",
  "quick_open", "knowledge_search", "knowledge_playbook", "show_rea",
  "lab_panel", "projects_panel", "focus_chat", "set_status",
  "trigger_self_review", "show_self_review", "project_switch",
  "project_created", "project_renamed", "project_deleted", "show_browser",
  "agents", "show_agents", "subagent_start", "subagent_done",
  "checkpoint_created", "show_checkpoints", "rewind_done",
  "memory_updated", "show_memory", "mcp_status", "mcp_tools_changed",
  "show_plan", "plan_mode_changed", "hook_blocked", "show_commands",
  "show_tools", "show_run_log", "show_project_knowledge",
  "show_platform", "show_tasks", "show_schedule", "show_plugins",
  "show_profiles", "show_costs", "show_quality", "show_diff",
  "show_preview", "show_web", "show_shortcuts", "show_terminal",
  "platform_state", "webhook_fired", "quality_result", "cost_update",
]);
const BROWSER_ACTIONS = new Set([
  "profile", "list_tabs", "new_tab", "navigate", "activate_tab", "close_tab",
  "snapshot", "extract_text", "get_links", "get_title", "click",
  "forms", "fill", "type_text", "press", "wait_for", "search", "read_posts", "next_page",
  "scroll", "back", "forward", "wait", "console", "network", "screenshot",
  "stop",
]);
let lastBrowserResult = null;

function uiString(value, max = 500) {
  return typeof value === "string" ? value.slice(0, max) : "";
}

function uiId(value) {
  const id = uiString(value, 200).trim();
  return /^[A-Za-z0-9._:-]+$/.test(id) ? id : "";
}

function uiNote(text) {
  const clean = String(text).slice(0, 500);
  if (typeof traceLine === "function") traceLine("tr-note", escapeHtml(clean));
  else setStatus(clean);
  // Hinweise bleiben auch nach dem automatischen Ausblenden des Traces
  // sichtbar und nachvollziehbar (sonst war z. B. show_commands weg).
  const notes = $("#uiNotes");
  if (notes) {
    const row = document.createElement("div");
    row.className = "ui-note";
    row.textContent = clean;
    notes.prepend(row);
    while (notes.children.length > 8) notes.removeChild(notes.lastChild);
  }
}

function activatePanel(name) {
  if (!UI_PANELS.has(name)) return false;
  // Die neuen Plattformbereiche teilen sich ein Panel; ui_action nennt sie
  // trotzdem beim eigenen Namen, damit der Agent sie gezielt adressieren kann.
  const PLATFORM_ALIASES = new Set([
    "tasks", "schedule", "plugins", "profiles", "costs", "quality", "terminal",
  ]);
  if (INSPECT_VIEWS.has(name)) {
    const titles = {
      diff: "Diff · Änderungen", preview: "Vorschau",
      web: "Web · Fundstellen", shortcuts: "Tastenkürzel",
    };
    const title = $("#inspectTitle");
    if (title) title.textContent = titles[name] || name;
    name = "inspect";
  }
  if (PLATFORM_ALIASES.has(name) && !$$(".act").some((x) => x.dataset.panel === name)) {
    name = "platform";
  }
  // Strg+B / Strg+L koennen Bereiche ausgeblendet haben. Ein gezieltes
  // open_panel oder focus_chat muss sie wieder sichtbar machen, sonst greift
  // der Fokus auf ein display:none-Element ins Leere.
  $("#sidebar")?.classList.remove("collapsed");
  if (name === "chat") $("#chatPanel")?.classList.remove("collapsed");
  const button = $$(".act").find((x) => x.dataset.panel === name);
  if (button) button.click();
  if (name === "chat") $("#input")?.focus();
  if (name === "debug") void loadRunLog();
  if (name === "projects") {
    const list = $("#projectList");
    if (!list || list.classList.contains("hidden")) $("#projectCurrent")?.click();
  }
  return true;
}

function browserResultText(result) {
  if (result === undefined || result === null) return "Kein Ergebnis";
  if (typeof result === "string") return result;
  try { return JSON.stringify(result, null, 2); }
  catch (_) { return String(result); }
}

async function refreshCompanionStatus() {
  const status = $("#companionStatus");
  if (!status) return;
  const viewerReady = !!document.querySelector("#companionViewer")?.contentWindow;
  try {
    const active = await api("/api/companion/status", { timeoutMs: 1200, cache: "no-store" });
    if (active?.runtime === "gustavoscompanion" && active.connected) {
      const caps = active.capabilities || {};
      status.textContent = `GustavosCompanion aktiv · ${caps.morphs?.length || 0} Morphs · ${caps.outfits?.length || 0} Outfits`;
      status.classList.add("online");
      status.classList.remove("err");
      return;
    }
    if (active?.runtime === "gustavoscompanion") {
      status.textContent = "GustavosCompanion läuft · Unity-Avatar wird initialisiert …";
      status.classList.add("online");
      status.classList.remove("err");
      return;
    }
  } catch (_) { /* use the embedded viewer state below */ }
  status.textContent = viewerReady ? "Infliction VRM bereit · GustavosCompanion optional" : "3D-Viewer wird geladen…";
  status.classList.toggle("online", viewerReady);
  status.classList.remove("err");
}

let companionBlobUrl = null;
let companionModelLoadRequested = false;
let companionDisplayList = [];
let companionCapabilities = { loaded: false, morphs: [], materials: [], expressions: [], outfits: [], motions: [] };
const pendingAvatarGenerations = new Map();
const pendingAvatarExports = new Map();
const pendingAvatarLoads = new Map();
const pendingMotionSaves = new Map();
const pendingHeldPoses = new Map();
const pendingStudioScenes = new Map();
const pendingSculpts = new Map();
const pendingSculptMeasurements = new Map();
const pendingGarmentCommands = new Map();
let companionCapabilitiesPublished = Promise.resolve();
let desktopMouseInteractive = null;
let desktopAvatarHit = false;
let desktopToolbarHover = false;
let desktopToolbarFocus = false;
function updateDesktopMouseInteractive() {
  setDesktopMouseInteractive(desktopAvatarHit || desktopToolbarHover || desktopToolbarFocus);
}
function setDesktopMouseInteractive(interactive) {
  if (!document.body.classList.contains("avatar-overlay") || desktopMouseInteractive === interactive) return;
  desktopMouseInteractive = interactive;
  void window.infliction?.setCompanionMouseInteractive?.(interactive);
}
function sendCompanionCommand(command) {
  const frame = $("#companionViewer");
  if (!frame?.contentWindow) return false;
  frame.contentWindow.postMessage({ channel: "infliction-companion-command", ...command }, location.origin);
  return true;
}
async function sendAcknowledgedCompanionCommand(cmd, payload, event, timeoutMs = 15000) {
  const { sendAcknowledgedCompanionCommand: sendAcknowledged } =
    await import("./companion/command_ack.js");
  return sendAcknowledged({
    send:sendCompanionCommand, pending:pendingSculpts, cmd, payload, event,
    timeoutMs,
    setTimer:(callback, delay) => window.setTimeout(callback, delay),
    clearTimer:timer => window.clearTimeout(timer),
  });
}

function garmentCommand(command, payload, requestId) {
  return new Promise(resolve => {
    const timer = window.setTimeout(() => {
      pendingGarmentCommands.delete(requestId);
      resolve({ ok:false, error:"Zeitlimit beim Kleidungsimport." });
    }, 60000);
    pendingGarmentCommands.set(requestId, value => { window.clearTimeout(timer); resolve(value); });
    if (!sendCompanionCommand({ cmd:command, ...payload, requestId })) {
      window.clearTimeout(timer);
      pendingGarmentCommands.delete(requestId);
      resolve({ ok:false, error:"Avatar-Viewer ist nicht erreichbar." });
    }
  });
}

async function openCompanionAvatar() {
  try {
    const model = await window.infliction?.openAvatarModel?.();
    if (!model) return;
    loadCompanionModel(model);
  } catch (error) {
    const status = $("#companionStatus");
    if (status) { status.textContent = `Avatar konnte nicht geöffnet werden: ${error.message}`; status.classList.add("err"); }
  }
}

function loadCompanionModel(model, requestId = null) {
  if (!model?.base64) return false;
  const binary = Uint8Array.from(atob(model.base64), (char) => char.charCodeAt(0));
  if (companionBlobUrl) URL.revokeObjectURL(companionBlobUrl);
  companionBlobUrl = URL.createObjectURL(new Blob([binary], { type: "model/gltf-binary" }));
  const label = $("#companionAvatarLabel");
  if (label) label.textContent = `Lade ${model.name} …`;
  return sendCompanionCommand({ cmd: "loadVrm", url: companionBlobUrl, requestId,
    character:model.character || null, legacyGenerated:!!model.legacyGenerated, modelId:model.id });
}

async function publishCompanionDisplays(displays) {
  if(!Array.isArray(displays))return;
  companionDisplayList=displays;
  companionCapabilities.desktopDisplays=displays;
  await api("/api/companion/renderer/capabilities",{method:"POST",
    body:JSON.stringify({...companionCapabilities,viewerReady:true})}).catch(()=>{});
}
window.infliction?.onCompanionDisplaysChanged?.(displays=>void publishCompanionDisplays(displays));
async function loadSavedCompanionModel() {
  if (companionModelLoadRequested) return;
  companionModelLoadRequested = true;
  try { loadCompanionModel(await window.infliction?.getSavedAvatarModel?.()); }
  catch (_) { /* no saved avatar available */ }
}

function handleCompanionViewerMessage(event) {
  if (event.origin !== location.origin || event.source !== $("#companionViewer")?.contentWindow) return;
  const message = event.data;
  if (message?.channel !== "infliction-companion") return;
  if (message.event === "heldPoseChanged") {
    const resolve = pendingHeldPoses.get(message.requestId);
    pendingHeldPoses.delete(message.requestId);
    resolve?.(!!message.ok);
  }
  if (message.event === "studioSceneChanged") {
    const resolve = pendingStudioScenes.get(message.requestId);
    pendingStudioScenes.delete(message.requestId);
    resolve?.(!!message.ok);
  }
  if ((message.event === "outfitChanged" || message.event === "garmentVisibilityChanged") && message.capabilities) {
    companionCapabilities={...message.capabilities,desktopDisplays:companionDisplayList};
    void api("/api/companion/renderer/capabilities",{method:"POST",
      body:JSON.stringify({...companionCapabilities,viewerReady:true})}).catch(()=>{});
    if (message.requestId) {
      const resolve = pendingSculpts.get(message.requestId);
      pendingSculpts.delete(message.requestId);
      resolve?.(message.ok === true);
    }
  }
  if (message.event === "morphsChanged") {
    const resolve = pendingSculpts.get(message.requestId);
    pendingSculpts.delete(message.requestId);
    resolve?.(message.ok === true);
  }
  if (message.event === "tailoredChanged" || message.event === "clothChanged") {
    const resolve=pendingSculpts.get(message.requestId);
    pendingSculpts.delete(message.requestId);
    if(message.capabilities) {
      companionCapabilities={...message.capabilities,desktopDisplays:companionDisplayList};
      void api("/api/companion/renderer/capabilities",{method:"POST",
        body:JSON.stringify({...companionCapabilities,viewerReady:true})}).catch(()=>{});
    }
    if(message.message) setStatus(message.message);
    resolve?.(message.ok===true);
  }
  if (message.event === "materialsChanged") {
    const resolve=pendingSculpts.get(message.requestId);
    pendingSculpts.delete(message.requestId);
    resolve?.(message.ok === true);
  }
  if (message.event === "sculptChanged" || message.event === "skinToneChanged") {
    const resolve = pendingSculpts.get(message.requestId);
    pendingSculpts.delete(message.requestId);
    if (message.capabilities) {
      companionCapabilities = {...message.capabilities,desktopDisplays:companionDisplayList};
      companionCapabilitiesPublished = api("/api/companion/renderer/capabilities", {
        method:"POST", body:JSON.stringify({...companionCapabilities, viewerReady:true})
      }).catch(() => {});
    }
    if (message.message) setStatus((message.event === "skinToneChanged" ? "Hautfarbe: " : "Skulptur: ") + message.message);
    if (resolve) void companionCapabilitiesPublished.finally(() => resolve(!!message.ok));
  }
  if (message.event === "sculptMeasurements") {
    const resolve = pendingSculptMeasurements.get(message.requestId);
    pendingSculptMeasurements.delete(message.requestId);
    resolve?.(message.measurements || null);
  }
  if (message.event === "avatarPreferencesError") {
    const status = $("#companionStatus");
    if (status) { status.textContent = "Avatar-Einstellungen konnten nicht dauerhaft gespeichert oder geladen werden: " + (message.message || "Unbekannter Fehler"); status.classList.add("err"); }
  }
  if (message.event === "sceneImageError") setStatus("Szenenbild konnte nicht geladen werden: " + message.message);
  if (message.event === "sculptError") setStatus("Avatar-Form konnte nicht vollständig geladen werden: " + message.message);
  if (message.event === "ready") {
    if(message.capabilities) companionCapabilities = {...message.capabilities,desktopDisplays:companionDisplayList};
    if (document.body.classList.contains("avatar-overlay")) {
      sendCompanionCommand({ cmd:"setDesktopLayout", enabled:true });
      setDesktopMouseInteractive(false);
    }
    void refreshCompanionStatus();
    void api("/api/companion/renderer/capabilities", { method: "POST", body: JSON.stringify({ viewerReady: true, loaded: false }) }).catch(() => {});
    void pollCompanionCommands();
    void loadSavedCompanionModel();
    void window.infliction?.getCompanionDisplays?.().then(publishCompanionDisplays).catch(()=>{});
  }
  if (message.event === "desktopHit") {
    desktopAvatarHit = !!message.hit;
    updateDesktopMouseInteractive();
  }
  if (message.event === "desktopLayoutChanged" && message.layout) {
    companionCapabilities.desktopLayout = message.layout;
    companionCapabilitiesPublished = api("/api/companion/renderer/capabilities", {
      method:"POST", body:JSON.stringify({ ...companionCapabilities, viewerReady:true })
    }).catch(() => {});
  }
  if (["garmentWorn", "garmentRemoved", "garmentError"].includes(message.event)) {
    const pending = pendingGarmentCommands.get(message.requestId);
    pendingGarmentCommands.delete(message.requestId);
    if (message.capabilities) {
      companionCapabilities = {...message.capabilities,desktopDisplays:companionDisplayList};
      companionCapabilitiesPublished = api("/api/companion/renderer/capabilities", {
        method:"POST", body:JSON.stringify({ ...companionCapabilities, viewerReady:true })
      }).catch(() => {});
    }
    if (message.event === "garmentError") setStatus("Kleidungsimport fehlgeschlagen: " + message.message);
    if (pending) void companionCapabilitiesPublished.finally(() => pending({
      ok:message.event === "garmentWorn" || (message.event === "garmentRemoved" && message.ok),
      error:message.message || "Kleidungsstück wurde nicht gefunden."
    }));
  }
  if (message.event === "garmentRestoreError") setStatus("Kleidung konnte nicht wiederhergestellt werden: " + message.message);
  if (message.event === "vrmLoaded") {
    if(message.capabilities) companionCapabilities = {...message.capabilities,desktopDisplays:companionDisplayList};
    const status = $("#companionStatus");
    if (status) { status.textContent = "Avatar aktiv · Morphs " + (message.capabilities?.morphs?.length ?? 0) + " · Materialien " + (message.capabilities?.materials?.length ?? 0); status.classList.add("online"); }
    $("#companionAvatarLabel").textContent = "";
    companionCapabilitiesPublished = api("/api/companion/renderer/capabilities", { method: "POST", body: JSON.stringify({ ...(message.capabilities || {}), viewerReady: true }) }).catch(() => {});
    if (message.requestId && pendingAvatarLoads.has(message.requestId)) {
      const pending = pendingAvatarLoads.get(message.requestId);
      pendingAvatarLoads.delete(message.requestId);
      void companionCapabilitiesPublished.finally(() => pending(true));
    }
    if (companionBlobUrl) { URL.revokeObjectURL(companionBlobUrl); companionBlobUrl = null; }
  }
  if (message.event === "vrmError") {
    if (message.requestId && pendingAvatarLoads.has(message.requestId)) {
      const pending = pendingAvatarLoads.get(message.requestId);
      pendingAvatarLoads.delete(message.requestId);
      pending(false);
    }
    const status = $("#companionStatus");
    if (status) { status.textContent = `VRM konnte nicht geladen werden: ${message.message || "Unbekannter Fehler"}`; status.classList.add("err"); }
  }
  if (message.event === "motionLearned") {
    companionCapabilities.motions = [...new Set([...(companionCapabilities.motions || []), message.name])];
    const pending = message.requestId ? pendingMotionSaves.get(message.requestId) : null;
    if (message.requestId && pending) {
      pendingMotionSaves.delete(message.requestId);
    }
    const refs = $("#companionStudioRefs");
    if (refs && message.source === "bvh") refs.textContent = `BVH-Bewegung „${message.name}“ gelernt · ${message.frames} Keyframes · ${message.bones} Bones`;
    const status = $("#companionStatus");
    if (status) { status.textContent = `Bewegung „${message.name}“ wurde gespeichert und ist per Prompt/Voice abspielbar.`; status.classList.add("online"); }
    void api("/api/companion/renderer/capabilities", { method: "POST", body: JSON.stringify({ ...companionCapabilities, viewerReady: true }) })
      .catch(() => {})
      .finally(() => pending?.(true));
  }
  if (message.event === "motionSaveError") {
    if (message.requestId && pendingMotionSaves.has(message.requestId)) {
      const pending = pendingMotionSaves.get(message.requestId);
      pendingMotionSaves.delete(message.requestId);
      pending(false);
    }
    const status = $("#companionStatus");
    if (status) { status.textContent = `Bewegung „${message.name || ""}“ konnte nicht dauerhaft gespeichert werden: ${message.message || "Speicherfehler"}`; status.classList.add("err"); }
  }
  if (message.event === "motionImportError") {
    const status = $("#companionStatus");
    if (status) { status.textContent = `Motion-Import fehlgeschlagen: ${message.message || "Unbekannter Fehler"}`; status.classList.add("err"); }
  }
  if (message.event === "avatarExported" || message.event === "avatarExportError") {
    const pending = pendingAvatarExports.get(message.requestId);
    pendingAvatarExports.delete(message.requestId);
    pending?.(message);
  }
  if (message.event === "avatarGenerated" || message.event === "avatarGenerationError") {
    const pending = pendingAvatarGenerations.get(message.requestId);
    if (pending) {
      pendingAvatarGenerations.delete(message.requestId);
      if (message.event === "avatarGenerated") void companionCapabilitiesPublished.finally(() => pending(message));
      else pending(message);
    }
    if (message.event === "avatarGenerated") {
      const label = $("#companionAvatarLabel");
      if (label) label.textContent = message.model?.name ? `Erzeugt: ${message.model.name}` : "Avatar erzeugt";
    }
    if (message.event === "avatarGenerationError") {
      const status = $("#companionStatus");
      if (status) { status.textContent = `Avatar-Erzeugung fehlgeschlagen: ${message.message || "Unbekannter Fehler"}`; status.classList.add("err"); }
    }
  }
}

const COMPANION_BONES = new Set(["Hips","Spine","Chest","UpperChest","Neck","Head","LeftShoulder","RightShoulder","LeftUpperArm","RightUpperArm","LeftLowerArm","RightLowerArm","LeftHand","RightHand","LeftIndexDistal","LeftIndexIntermediate","LeftIndexProximal","RightIndexDistal","RightIndexIntermediate","RightIndexProximal","LeftThumbDistal","LeftThumbIntermediate","LeftThumbProximal","RightThumbDistal","RightThumbIntermediate","RightThumbProximal","LeftUpperLeg","RightUpperLeg","LeftLowerLeg","RightLowerLeg","LeftFoot","RightFoot","LeftToes","RightToes"]);
for (const side of ["Left","Right"]) for (const finger of ["Thumb","Index","Middle","Ring","Little"])
  for (const joint of finger === "Thumb" ? ["Metacarpal","Proximal","Distal"] : ["Proximal","Intermediate","Distal"])
    COMPANION_BONES.add(side+finger+joint);
async function validateCompanionMotion(args) {
  if (!companionCapabilities.loaded) return null;
  try {
    const { compileMotionKeyframes } = await import("./companion/motion_keyframes.js");
    return compileMotionKeyframes(args);
  } catch { return null; }
}

let companionVoiceRecognition = null;
let companionVoiceBusy = false;
let companionHandsFree = null;
function stopCompanionHandsFree() {
  if (!companionHandsFree) return;
  companionHandsFree.abort();
  void import("./companion/speech_output.js").then(({ stopSpeech }) => stopSpeech());
}
document.addEventListener("visibilitychange", () => {
  if (document.hidden) stopCompanionHandsFree();
});
window.addEventListener("beforeunload", () => stopCompanionHandsFree());

async function startCompanionHandsFree() {
  if (companionHandsFree) return;
  if (state.busy || companionVoiceRecognition) { setStatus("Bitte die laufende Eingabe zuerst abschließen."); return; }
  const session = new AbortController();
  companionHandsFree = session;
  const buttons = [$("#companionStudioVoice"), $("#companionOverlayVoice")].filter(Boolean);
  try {
    const status = await api("/api/companion/speech/status");
    if (!status.available) throw new Error("Lokales Whisper fehlt.");
    const { recordCommand } = await import("./companion/voice_capture.js");
    const { stopSpeech } = await import("./companion/speech_output.js");
    stopSpeech();
    buttons.forEach(button => button.classList.add("recording"));
    while (!session.signal.aborted) {
      setStatus("Freisprechen aktiv · Mikrofon hört zu. „Freisprechen aus“ beendet den Modus.");
      const recording = await recordCommand({ auto:true, signal:session.signal,
        onSpeech:() => setStatus("Sprache erkannt · Aufnahme läuft …") });
      companionVoiceRecognition = recording;
      const wav = await recording.finished;
      companionVoiceRecognition = null;
      if (session.signal.aborted) break;
      if (!wav) continue;
      setStatus("Whisper transkribiert lokal …");
      const language = (navigator.language || "auto").split("-")[0].toLowerCase();
      const result = await api("/api/companion/speech/transcribe?language=" + encodeURIComponent(language), {
        method:"POST", headers:{ "Content-Type":"audio/wav" }, body:wav, timeoutMs:125000
      });
      if (session.signal.aborted) break;
      const text = String(result.text || "").trim();
      if (!text) continue;
      if (/^(freisprechen aus|handsfree off)[.!]?$/i.test(text)) { session.abort(); break; }
      const prompt = document.body.classList.contains("avatar-overlay") ? $("#companionOverlayPrompt") : $("#companionStudioPrompt");
      if (!prompt) throw new Error("Companion-Eingabe fehlt.");
      prompt.value = text;
      await sendCompanionOverlayPrompt({ fromHandsFree:true, awaitSpeech:true });
    }
  } catch (error) {
    if (!session.signal.aborted) setStatus("Freisprechen fehlgeschlagen: " + (error?.message || String(error)));
  } finally {
    if (companionHandsFree === session) companionHandsFree = null;
    companionVoiceRecognition = null;
    buttons.forEach(button => button.classList.remove("recording"));
    if (session.signal.aborted) setStatus("Freisprechen beendet.");
  }
}
function companionSpeechEnabled() {
  return localStorage.getItem("inflictionCompanionSpeech") !== "off";
}
function sendCompanionOverlayPrompt(options = {}) {
  const prompt = document.body.classList.contains("avatar-overlay")
    ? $("#companionOverlayPrompt") : $("#companionStudioPrompt");
  const input = $("#input");
  if (!prompt?.value.trim() || !input) return;
  const command = prompt.value.trim().toLowerCase().replace(/[.!]$/, "");
  if (["stimme aus", "sprachausgabe aus", "/voice off"].includes(command) ||
      ["stimme an", "sprachausgabe an", "/voice on"].includes(command)) {
    const enabled = ["stimme an", "sprachausgabe an", "/voice on"].includes(command);
    localStorage.setItem("inflictionCompanionSpeech", enabled ? "on" : "off");
    if (!enabled) void import("./companion/speech_output.js").then(({ stopSpeech }) => stopSpeech());
    prompt.value = "";
    setStatus(enabled ? "Companion-Sprachausgabe aktiviert." : "Companion-Sprachausgabe deaktiviert.");
    return;
  }
  void import("./companion/speech_output.js").then(({ stopSpeech }) => stopSpeech());
  input.value = prompt.value.trim();
  prompt.value = "";
  if (prompt.id === "companionOverlayPrompt") prompt.placeholder = "Companion per Prompt steuern …";
  const refs = $("#companionStudioRefs");
  if (refs) refs.textContent = "Referenzen werden an den Agenten gesendet …";
  return sendMessage({ companionVoice:true, fromHandsFree:options.fromHandsFree === true, awaitSpeech:options.awaitSpeech === true });
}

async function loadCompanionVideoReference(file) {
  if (!file || file.size > 64 * 1024 * 1024) {
    setStatus("Videoreferenzen dürfen höchstens 64 MiB groß sein.");
    return;
  }
  if ((state.pendingImages?.length || 0) + (state.pendingImageLoads || 0) + (state.pendingVideoReservations || 0) >= 8) {
    setStatus("Für Video-Frames sind mindestens zwei freie Bildplätze erforderlich.");
    return;
  }
  const url = URL.createObjectURL(file);
  const video = document.createElement("video");
  video.muted = true;
  video.preload = "metadata";
  video.src = url;
  let reservedFrames = 0;
  try {
    await new Promise((resolve, reject) => {
      video.onloadedmetadata = resolve;
      video.onerror = () => reject(new Error("Video konnte nicht geöffnet werden."));
    });
    if (!Number.isFinite(video.duration) || video.duration <= 0 || video.duration > 120) {
      throw new Error("Videoclips müssen zwischen 0 und 120 Sekunden lang sein.");
    }
    const freeSlots = 8 - (state.pendingImages?.length || 0) - (state.pendingImageLoads || 0) - (state.pendingVideoReservations || 0);
    const frameCount = Math.min(8, freeSlots, Math.max(2, Math.ceil(video.duration / 2)));
    state.pendingVideoReservations = (state.pendingVideoReservations || 0) + frameCount;
    reservedFrames = frameCount;
    const canvas = document.createElement("canvas");
    const scale = Math.min(1, 1280 / (video.videoWidth || 1280), 720 / (video.videoHeight || 720));
    canvas.width = Math.max(1, Math.round((video.videoWidth || 1280) * scale));
    canvas.height = Math.max(1, Math.round((video.videoHeight || 720) * scale));
    const context = canvas.getContext("2d", { alpha: false });
    const startOrder = Math.max(state.pendingNextImageOrder || 0, state.pendingImages.length + (state.pendingImageLoads || 0));
    state.pendingNextImageOrder = startOrder + frameCount;
    for (let index = 0; index < frameCount; index += 1) {
      const time = video.duration * ((index + 0.5) / frameCount);
      await new Promise((resolve, reject) => {
        video.onseeked = resolve;
        video.onerror = () => reject(new Error("Video-Frame konnte nicht dekodiert werden."));
        video.currentTime = Math.min(video.duration - 0.001, time);
      });
      context.drawImage(video, 0, 0, canvas.width, canvas.height);
      const blob = await new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", 0.78));
      if (!blob) throw new Error("Video-Frame konnte nicht als Bild gespeichert werden.");
      loadImageFile(new File([blob], `${file.name}-frame-${String(index + 1).padStart(2, "0")}.jpg`, { type: "image/jpeg" }), startOrder + index, time, file);
      state.pendingVideoReservations = Math.max(0, state.pendingVideoReservations - 1);
      reservedFrames -= 1;
    }
    const refs = $("#companionStudioRefs");
    if (refs) refs.textContent = `${frameCount} geordnete Frames aus ${file.name} angehängt`;
    const prompt = document.body.classList.contains("avatar-overlay") ? $("#companionOverlayPrompt") : $("#companionStudioPrompt");
    if (prompt && !prompt.value.trim()) prompt.placeholder = "Videobewegung angehängt · beschreibe, was der Avatar nachmachen soll …";
    setStatus(`${frameCount} Videoframes lokal extrahiert und angehängt.`);
  } catch (error) {
    state.pendingVideoReservations = Math.max(0, (state.pendingVideoReservations || 0) - reservedFrames);
    setStatus(error?.message || "Videoreferenz fehlgeschlagen.");
  } finally {
    video.removeAttribute("src");
    video.load();
    URL.revokeObjectURL(url);
  }
}

async function captureCompanionScreen() {
  const status = $("#companionStatus");
  const prompt = document.body.classList.contains("avatar-overlay") ? $("#companionOverlayPrompt") : $("#companionStudioPrompt");
  if (status) { status.textContent = "Bildschirm wird einmalig aufgenommen …"; status.classList.remove("err"); }
  if (prompt?.id === "companionOverlayPrompt") prompt.placeholder = "Bildschirm wird einmalig aufgenommen …";
  try {
    const capture = await window.infliction?.captureCompanionScreen?.();
    if (!capture?.ok || !capture.base64) throw new Error(capture?.error || "Bildschirmaufnahme nicht verfügbar.");
    const bytes = Uint8Array.from(atob(capture.base64), (char) => char.charCodeAt(0));
    let blob = new Blob([bytes], { type: capture.mimeType || "image/png" });
    let name = capture.name || `desktop-${Date.now()}.png`;
    if (blob.size > 8 * 1024 * 1024) {
      const bitmap = await createImageBitmap(blob);
      const scale = Math.min(1, 1600 / bitmap.width, 900 / bitmap.height);
      const canvas = document.createElement("canvas");
      canvas.width = Math.max(1, Math.round(bitmap.width * scale));
      canvas.height = Math.max(1, Math.round(bitmap.height * scale));
      canvas.getContext("2d").drawImage(bitmap, 0, 0, canvas.width, canvas.height);
      bitmap.close();
      blob = await new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", 0.78));
      name = name.replace(/\.png$/i, ".jpg");
    }
    const order = state.pendingImages.length + (state.pendingImageLoads || 0);
    loadImageFile(new File([blob], name, { type: blob.type || "image/jpeg" }), order);
    const refs = $("#companionStudioRefs");
    if (refs) refs.textContent = `${state.pendingImages.length + (state.pendingImageLoads || 1)} Referenzbild(er) angehängt`;
    if (prompt && !prompt.value.trim()) prompt.placeholder = "Bild angehängt · beschreibe, was ich sehen oder ändern soll …";
    if (status) status.textContent = "Bildschirmaufnahme angehängt · wird nur mit deinem nächsten Prompt gesendet.";
  } catch (error) {
    if (status) { status.textContent = error?.message || "Bildschirmaufnahme fehlgeschlagen."; status.classList.add("err"); }
    if (prompt?.id === "companionOverlayPrompt") prompt.placeholder = error?.message || "Bildschirmaufnahme fehlgeschlagen.";
  }
}

async function startCompanionVoiceInput() {
  if (companionHandsFree) { stopCompanionHandsFree(); return; }
  if (companionVoiceRecognition) {
    companionVoiceRecognition.stop();
    return;
  }
  if (companionVoiceBusy) return;
  const prompt = document.body.classList.contains("avatar-overlay")
    ? $("#companionOverlayPrompt") : $("#companionStudioPrompt");
  const button = prompt?.id === "companionOverlayPrompt" ? $("#companionOverlayVoice") : $("#companionStudioVoice");
  if (!prompt) return;
  companionVoiceBusy = true;
  void import("./companion/speech_output.js").then(({ stopSpeech }) => stopSpeech());
  if (button) button.disabled = true;
  try {
    const status = await api("/api/companion/speech/status");
    if (!status.available) throw new Error("Lokales Whisper fehlt. Whisper-Pfade in der Backend-Konfiguration setzen.");
    setStatus("Mikrofon wird geöffnet …");
    const { recordCommand } = await import("./companion/voice_capture.js");
    const recording = await recordCommand();
    companionVoiceRecognition = recording;
    if (button) { button.disabled = false; button.classList.add("recording"); }
    setStatus("Aufnahme läuft · erneut auf das Mikrofon klicken zum Senden.");
    const wav = await recording.finished;
    if (button) button.disabled = true;
    setStatus("Whisper transkribiert lokal …");
    const language = (navigator.language || "auto").split("-")[0].toLowerCase();
    const result = await api("/api/companion/speech/transcribe?language=" + encodeURIComponent(language), {
      method:"POST", headers:{ "Content-Type":"audio/wav" }, body:wav, timeoutMs:125000
    });
    const text = String(result.text || "").trim();
    if (!text) { setStatus("Keine Sprache erkannt."); return; }
    prompt.value = [prompt.value.trim(), text].filter(Boolean).join(" ");
    sendCompanionOverlayPrompt();
  } catch (error) {
    setStatus("Spracheingabe fehlgeschlagen: " + (error?.message || String(error)));
  } finally {
    companionVoiceRecognition = null;
    companionVoiceBusy = false;
    if (button) { button.disabled = false; button.classList.remove("recording"); }
  }
}
let companionCommandLoop = false;
async function pollCompanionCommands() {
  if (companionCommandLoop) return;
  companionCommandLoop = true;
  while (companionCommandLoop) {
    try {
      const task = await api("/api/companion/renderer/next", { timeoutMs: 20000, cache: "no-store" });
      if (!task?.id) continue;
      let result;
      let failureReason = "";
      let resultDetails = {};
      let afterAck = null;
      const args = task.arguments || {};
      if (task.command === "avatar.set") {
        try {
          const model = await window.infliction?.loadAvatarPath?.(args.path);
          if (model) result = await new Promise((resolve) => {
            const requestId = task.id;
            const timer = window.setTimeout(() => { pendingAvatarLoads.delete(requestId); resolve(false); }, 35000);
            pendingAvatarLoads.set(requestId, (loaded) => { window.clearTimeout(timer); resolve(loaded); });
            if (!loadCompanionModel(model, requestId)) {
              window.clearTimeout(timer); pendingAvatarLoads.delete(requestId); resolve(false);
            }
          });
          else result = false;
        } catch (error) { result = false; }
      } else if (task.command === "avatar.generate") {
        const requestId = task.id;
        result = await new Promise((resolve) => {
          const timer = window.setTimeout(() => { pendingAvatarGenerations.delete(requestId); resolve({ event: "avatarGenerationError", message: "Zeitlimit bei der Avatar-Erzeugung." }); }, 240000);
          pendingAvatarGenerations.set(requestId, (message) => { window.clearTimeout(timer); resolve(message); });
          if (!sendCompanionCommand({ cmd: "generateAvatar", input: args.character || args.input || {}, options: args.options || {}, requestId })) {
            window.clearTimeout(timer); pendingAvatarGenerations.delete(requestId); resolve({ event: "avatarGenerationError", message: "Avatar-Viewer ist nicht erreichbar." });
          }
        });
        result = result?.event === "avatarGenerated";
      } else if (task.command === "avatar.export") {
        result = companionCapabilities.loaded && typeof args.path === "string" && await new Promise(resolve => {
          const timer = window.setTimeout(() => {
            pendingAvatarExports.delete(task.id); resolve(false);
          }, 120000);
          pendingAvatarExports.set(task.id, message => {
            window.clearTimeout(timer);
            if (message.event === "avatarExportError") failureReason = message.message || "GLB-Export fehlgeschlagen.";
            else resultDetails = {path:message.path, bytes:message.bytes};
            resolve(message.event === "avatarExported");
          });
          if (!sendCompanionCommand({cmd:"exportAvatar", path:args.path, requestId:task.id})) {
            window.clearTimeout(timer); pendingAvatarExports.delete(task.id); resolve(false);
          }
        });
      } else if (task.command === "avatar.sculpt") {
        const { updateSculpt } = await import("./companion/body_sculpt.js");
        result = companionCapabilities.loaded && !!updateSculpt({}, args) && await new Promise(resolve => {
          const timer = window.setTimeout(() => { pendingSculpts.delete(task.id); resolve(false); }, 60000);
          pendingSculpts.set(task.id, ok => { window.clearTimeout(timer); resolve(ok); });
          if (!sendCompanionCommand({cmd:"setBodySculpt", sculpt:args, requestId:task.id})) {
            window.clearTimeout(timer); pendingSculpts.delete(task.id); resolve(false);
          }
        });
      } else if (task.command === "avatar.scene") {
        const { DEFAULT_SCENE, updateSceneSettings } = await import("./companion/scene_settings.js");
        const scene = {...args};
        if ("backgroundImagePath" in scene) {
          try { scene.backgroundImage = await window.infliction?.importSceneImage?.(scene.backgroundImagePath); }
          catch (error) { failureReason = String(error.message || error); }
          delete scene.backgroundImagePath;
          if (!scene.backgroundImage) failureReason ||= "Szenenbild konnte nicht importiert werden.";
        }
        result = !failureReason && !!updateSceneSettings(DEFAULT_SCENE, scene) && companionCapabilities.loaded && await new Promise(resolve => {
          const timer = window.setTimeout(() => { pendingStudioScenes.delete(task.id); resolve(false); }, 10000);
          pendingStudioScenes.set(task.id, ok => { window.clearTimeout(timer); resolve(ok); });
          if (!sendCompanionCommand({ cmd:"setStudioScene", scene, requestId:task.id })) {
            window.clearTimeout(timer); pendingStudioScenes.delete(task.id); resolve(false);
          }
        });
      } else if (task.command === "avatar.pose") {
        const { validateHeldPose } = await import("./companion/held_pose.js");
        const pose = validateHeldPose(args);
        result = !!pose && companionCapabilities.loaded && await new Promise(resolve => {
          const timer = window.setTimeout(() => { pendingHeldPoses.delete(task.id); resolve(false); }, 10000);
          pendingHeldPoses.set(task.id, ok => { window.clearTimeout(timer); resolve(ok); });
          if (!sendCompanionCommand({ cmd:"setHeldPose", pose, requestId:task.id })) {
            window.clearTimeout(timer); pendingHeldPoses.delete(task.id); resolve(false);
          }
        });
      } else if (task.command === "avatar.gaze") {
        const target = String(args.target || "");
        const valid = ["camera", "cursor", "left", "right", "up", "down", "away"].includes(target) &&
          (args.duration == null || (Number.isFinite(args.duration) && args.duration >= 0.1 && args.duration <= 300));
        result = companionCapabilities.loaded && valid && sendCompanionCommand({ cmd:"setGaze", target, duration:args.duration });
      } else if (task.command === "avatar.emotion") {
        const supported = new Set(["idle", "happy", "sad", "thinking", "surprised", "talking"]);
        result = companionCapabilities.loaded && supported.has(String(args.emotion || "")) && sendCompanionCommand({ cmd: "setEmotion", emotion: args.emotion });
      } else if (task.command === "avatar.customize") {
        const morphs = args.morphs && typeof args.morphs === "object" ? args.morphs : {};
        const materials = args.materials && typeof args.materials === "object" ? args.materials : {};
        const morphNames = new Set((companionCapabilities.morphs || []).map((name) => name.toLowerCase()));
        const materialNames = new Set((companionCapabilities.materials || []).map((name) => name.toLowerCase()));
        const morphsValid = Object.entries(morphs).every(([name, value]) => morphNames.has(name.toLowerCase()) && typeof value === "number" && Number.isFinite(value) && value >= -1 && value <= 1);
        const materialsValid = Object.entries(materials).every(([name, value]) => materialNames.has(name.toLowerCase()) && /^#[0-9a-f]{6}$/i.test(String(value)));
        const hasTone = Object.hasOwn(args, "skinTone");
        const toneValid = !hasTone || (companionCapabilities.skinToneAvailable &&
          (args.skinTone === null || (typeof args.skinTone === "string" && /^#[0-9a-f]{6}$/i.test(args.skinTone))));
        result = companionCapabilities.loaded && Object.keys(morphs).length + Object.keys(materials).length + Number(hasTone) > 0 && morphsValid && materialsValid && toneValid;
        if (!result) failureReason = "Avatar oder gewünschte Morphs, Materialien oder Hautfarbe werden vom geladenen Modell nicht unterstützt.";
        if (result && hasTone) {
          result = await new Promise(resolve => {
            const timer = window.setTimeout(() => { pendingSculpts.delete(task.id); resolve(false); }, 15000);
            pendingSculpts.set(task.id, ok => { window.clearTimeout(timer); resolve(ok); });
            if (!sendCompanionCommand({cmd:"setSkinTone", tone:args.skinTone, requestId:task.id})) {
              window.clearTimeout(timer); pendingSculpts.delete(task.id); resolve(false);
            }
          });
          if (!result) failureReason = "Hautfarbe konnte nicht angewendet werden.";
        }
        if (result && Object.keys(morphs).length) {
          result = await sendAcknowledgedCompanionCommand("setMorphs", { morphs }, "morphsChanged");
          if (!result) failureReason = "Morph-Änderung wurde vom Viewer nicht bestätigt.";
        }
        if (result && Object.keys(materials).length) {
          result = await sendAcknowledgedCompanionCommand("setMaterial", { materials }, "materialsChanged");
          if (!result) failureReason = "Materialänderung wurde vom Viewer nicht bestätigt.";
        }
      } else if (task.command === "avatar.visibility") {
        const available = new Map((companionCapabilities.garmentMeshes || []).map((name) => [name.toLowerCase(), name]));
        const targets = Array.isArray(args.targets) ? args.targets.map((name) => available.get(String(name).toLowerCase())) : [];
        result = companionCapabilities.loaded && targets.length > 0 && targets.every(Boolean) && typeof args.visible === "boolean";
        if (result) {
          result = await sendAcknowledgedCompanionCommand(
            "setGarmentVisibility", { targets, visible:args.visible }, "garmentVisibilityChanged");
          if (!result) failureReason = "Kleidungs-Sichtbarkeit wurde vom Viewer nicht bestätigt.";
        }
      } else if (task.command === "avatar.cloth") {
        result=companionCapabilities.loaded && typeof args.enabled==="boolean" && await new Promise(resolve=>{
          const timer=window.setTimeout(()=>{pendingSculpts.delete(task.id);resolve(false);},15000);
          pendingSculpts.set(task.id,ok=>{window.clearTimeout(timer);resolve(ok);});
          if(!sendCompanionCommand({cmd:"setClothSimulation",enabled:args.enabled,requestId:task.id})) {
            window.clearTimeout(timer);pendingSculpts.delete(task.id);resolve(false);
          }
        });
      } else if (task.command === "avatar.tailor" || task.command === "avatar.untailor") {
        const {validateTailoring,GARMENT_STYLES}=await import("./companion/tailored_garment.js");
        const config=task.command==="avatar.tailor" ? validateTailoring(args) : null;
        const valid=task.command==="avatar.tailor" ? !!config : GARMENT_STYLES.includes(args.style);
        result=companionCapabilities.loaded && valid && await new Promise(resolve=>{
          const timer=window.setTimeout(()=>{pendingSculpts.delete(task.id);resolve(false);},60000);
          pendingSculpts.set(task.id,ok=>{window.clearTimeout(timer);resolve(ok);});
          if(!sendCompanionCommand({cmd:config?"tailorGarment":"removeTailoredGarment",
            config,style:args.style,requestId:task.id})) {
            window.clearTimeout(timer);pendingSculpts.delete(task.id);resolve(false);
          }
        });
      } else if (task.command === "avatar.wear") {
        try {
          const record = companionCapabilities.loaded && await window.infliction?.importGarment?.(args.path);
          if (!record) { result = false; failureReason = "Kein Avatar geladen oder Import nicht verfügbar."; }
          else {
            const response = await garmentCommand("wearGarment", { record }, task.id);
            result = response.ok;
            failureReason = response.error || "";
          }
        } catch (error) {
          failureReason = error?.message || String(error);
          setStatus("Kleidungsimport fehlgeschlagen: " + failureReason);
          result = false;
        }
      } else if (task.command === "avatar.unwear") {
        const id = String(args.id || args.name || "");
        const response = id ? await garmentCommand("removeGarment", { id }, task.id) : { ok:false, error:"Kleidungs-ID fehlt." };
        result = response.ok;
        failureReason = response.error || "";
      } else if (task.command === "avatar.learn_motion" || task.command === "avatar.create_motion") {
        let motion = null;
        try {
          motion = task.command === "avatar.create_motion"
            ? (await import("./companion/procedural_motion.js")).createProceduralMotion(args)
            : await validateCompanionMotion(args);
        } catch (error) {
          failureReason = String(error.message || error);
        }
        result = !!motion && await new Promise((resolve) => {
          const requestId = task.id;
          const timer = window.setTimeout(() => { pendingMotionSaves.delete(requestId); resolve(false); }, 30000);
          pendingMotionSaves.set(requestId, (saved) => { window.clearTimeout(timer); resolve(saved); });
          if (!sendCompanionCommand({ cmd: task.command === "avatar.create_motion" ? "learnProcedural" : "learnMotion", ...motion, requestId })) {
            window.clearTimeout(timer);
            pendingMotionSaves.delete(requestId);
            resolve(false);
          }
        });
        if (result && task.command === "avatar.create_motion" && args.play === true) {
          result = sendCompanionCommand({ cmd:"playMotion", name:motion.name });
        }
      } else if (task.command === "avatar.play_motion") {
        result = (companionCapabilities.motions || []).includes(String(args.name || "")) && sendCompanionCommand({ cmd: "playMotion", name: args.name });
      } else if (task.command === "avatar.outfit") {
        const supported = companionCapabilities.outfits || [];
        result = supported.includes(String(args.outfit || "").toLowerCase()) && sendCompanionCommand({ cmd: "setOutfit", outfit: args.outfit });
      } else if (task.command === "avatar.desktop_layout") {
        const layout = {};
        for (const [key, min, max] of [["x", 0, 1], ["y", 0, 1], ["height", 0.2, 0.9]]) {
          if (typeof args[key] === "number" && Number.isFinite(args[key]) && args[key] >= min && args[key] <= max) layout[key] = args[key];
        }
        const provided = ["x", "y", "height"].filter(key => key in args);
        const hasDisplay=Object.prototype.hasOwnProperty.call(args,"display");
        const validDisplay=!hasDisplay || Number.isInteger(args.display) && args.display>0;
        const validLayout=provided.every(key=>key in layout);
        result=validDisplay && validLayout && (hasDisplay || provided.length>0);
        if(result && hasDisplay) {
          const selected=await window.infliction?.selectCompanionDisplay?.(args.display);
          result=!!selected?.ok;
          if(result)await publishCompanionDisplays(selected.displays);
          else failureReason=selected?.error||"Monitor nicht verfügbar.";
        }
        if(result && provided.length)result=sendCompanionCommand({cmd:"setDesktopLayout",layout});
      } else if (task.command === "avatar.desktop_mode") {
        result = true;
        afterAck = () => {
          companionCommandLoop = false;
          window.setTimeout(async () => {
            await new Promise((resolve) => setTimeout(resolve, 1100));
            await window.infliction?.setCompanionDesktopMode?.(!!args.enabled);
          }, 300);
        };
      } else {
        result = false;
      }
      await api("/api/companion/renderer/ack", { method: "POST", body: JSON.stringify({ id: task.id, result: { ok: !!result, ...resultDetails, error: result ? undefined : failureReason || "Diese Aktion wird vom eingebetteten Viewer noch nicht unterstützt oder der Viewer ist nicht bereit." } }) });
      if (afterAck) afterAck();
    } catch (error) {
      await new Promise((resolve) => setTimeout(resolve, 1200));
    }
  }
}

function setBrowserStatus(text, isError = false) {
  const el = $("#browserStatus");
  if (!el) return;
  el.textContent = String(text).slice(0, 300);
  el.classList.toggle("err", !!isError);
}

function renderBrowserResult(result) {
  const el = $("#browserOutput");
  if (el) el.textContent = browserResultText(result);
}

async function runBrowserControl(payload) {
  const args = payload && typeof payload === "object" ? payload : {};
  const action = uiString(args.action, 60).trim();
  if (!BROWSER_ACTIONS.has(action)) {
    setBrowserStatus("Unbekannte Browser-Aktion.", true);
    renderBrowserResult("Unbekannte Browser-Aktion.");
    return null;
  }
  const body = { action };
  for (const key of ["url", "selector", "value"]) {
    if (typeof args[key] === "string") body[key] = args[key];
  }
  for (const key of ["seconds", "limit"]) {
    const raw = args[key];
    if (typeof raw === "number" && Number.isFinite(raw)) body[key] = raw;
    else if (typeof raw === "string" && raw.trim() && Number.isFinite(Number(raw))) {
      body[key] = Number(raw);
    }
  }
  setBrowserStatus(`Browser: ${action}...`);
  renderBrowserResult("Läuft...");
  try {
    const response = await api("/api/browser/control", {
      method: "POST",
      body: JSON.stringify(body),
    });
    const failed = !!response && response.ok === false;
    lastBrowserResult = response && typeof response === "object" && "result" in response
      ? response.result
      : response;
    setBrowserStatus(failed ? `Browser: ${action} fehlgeschlagen.` : `Browser: ${action} bereit`, failed);
    renderBrowserResult(lastBrowserResult);
    return lastBrowserResult;
  } catch (e) {
    const message = "Fehler: " + e.message;
    setBrowserStatus(message, true);
    renderBrowserResult(message);
    return null;
  }
}

function formatWorkerMemoryBytes(bytes) {
  if (!Number.isFinite(bytes) || bytes < 0) return "?";
  if (bytes >= 1073741824) return `${(bytes / 1073741824).toFixed(1)} GiB`;
  return `${(bytes / 1048576).toFixed(1)} MiB`;
}

const PRESSURE_ACTION_LABELS = {
  tool_result_cache_cleared: "Cache geleert",
  runtime_embedding_cache_cleared: "Embedding-Cache geleert",
  vector_index_jobs_cancelled: "Indexjobs abgebrochen",
  pressure_handler_error: "Reaktionsfehler",
};

function renderWorkerMemoryStatus(data) {
  const element = $("#workerMemoryStatus");
  if (!element) return;
  const system = data?.system || {};
  const used = Number.isFinite(system.used_percent)
    ? `${system.used_percent.toFixed(1)} %` : "?";
  const available = formatWorkerMemoryBytes(system.available_bytes);
  const peak = Number.isFinite(system.peak_used_percent)
    ? ` · Spitze ${system.peak_used_percent.toFixed(1)} %` : "";
  const base = `Worker-RAM: System-RAM ${used} (${available} frei)${peak} · Druck ${system.level || "unbekannt"}`;
  const workers = Array.isArray(data?.workers)
    ? data.workers.slice(0, 8).map((worker) => {
      const workerPeak = formatWorkerMemoryBytes(worker?.peak_rss_bytes);
      const shared = worker?.shared_process ? " (geteilt)" : "";
      const ended = worker?.state === "finished" ? " · beendet" : "";
      return `${worker?.label || worker?.worker_id || "Worker"}: Spitze ${workerPeak}${shared}${ended}`;
    }) : [];
  const pressure = Array.isArray(data?.pressure_actions)
    ? data.pressure_actions.slice(-3).map((row) => {
      const label = PRESSURE_ACTION_LABELS[row?.action] || row?.action || "Reaktion";
      return `${label}: ${row?.detail || ""}`.trim();
    }) : [];
  const pressureText = pressure.length ? ` · Druckreaktion ${pressure.join(" · ")}` : "";
  element.textContent = `${workers.length ? `${base} · ${workers.join(" · ")}` : `${base} · keine Worker`}${pressureText}`;
}

async function loadWorkerMemoryStatus() {
  const element = $("#workerMemoryStatus");
  if (!element) return;
  try {
    const data = await api("/api/worker-memory/status", { timeoutMs: 3500 });
    renderWorkerMemoryStatus(data);
  } catch (e) {
    element.textContent = `Worker-RAM: nicht abrufbar (${e.message}).`;
  }
}

async function loadPlatformState() {
  const out = $("#platformOutput");
  if (!out) return null;
  out.textContent = "Lade Plattformzustand ...";
  void loadWorkerMemoryStatus();
  try {
    const state = await api("/api/platform/state");
    const summary = {
      tasks: Object.keys(state.tasks || {}).length,
      schedules: Object.keys(state.schedule || {}).length,
      plugins: Object.keys(state.plugins || {}).length,
      profiles: Object.keys(state.profiles || {}).length,
      workflows: Object.keys(state.workflows || {}).length,
      costEntries: (state.cost || []).length,
    };
    out.textContent = JSON.stringify(summary, null, 2) + "\n\n" +
      JSON.stringify(state.tasks || {}, null, 2).slice(0, 6000);
    return state;
  } catch (e) {
    out.textContent = "Fehler: " + e.message;
    return null;
  }
}

async function handleUiAction(ev) {
  if (!ev || typeof ev !== "object") return;
  const action = uiString(ev.action, 80).trim();
  const args = ev.args && typeof ev.args === "object" && !Array.isArray(ev.args) ? ev.args : {};
  if (!UI_ACTIONS.has(action)) {
    uiNote("Unbekannte UI-Aktion ignoriert: " + (action || "(leer)"));
    return;
  }
  if (state.busy && DEFERRED_UI_ACTIONS.has(action)) {
    deferredUiActions.push(ev);
    uiNote(`UI-Aktion '${action}' nach Ende des Agentenlaufs ausgeführt.`);
    return;
  }

  switch (action) {
    case "open_panel": {
      const name = uiString(args.panel, 40).trim();
      if (!activatePanel(name)) uiNote("Unbekanntes Panel: " + (name || "(leer)"));
      break;
    }
    case "open_file": {
      const filePath = uiString(args.path, 1000).trim();
      if (!filePath) {
        uiNote("open_file ohne Pfad ignoriert.");
        break;
      }
      const line = Number.isInteger(args.line) && args.line > 0 ? args.line : null;
      const column = Number.isInteger(args.column) && args.column > 0 ? args.column : 1;
      await openFile(filePath);
      // Nur im wirklich aktiven Tab springen. openFile() kann nach Kontext-
      // wechsel/Fehler still zurueckkehren; dann waere ein Reveal in der
      // falschen Datei irrefuehrend (Runde 25).
      if (line && editor && state.active === filePath) {
        await ensureEditor();
        if (state.active !== filePath) break;
        editor.revealLineInCenter?.(line);
        editor.setPosition?.({ lineNumber: line, column });
      }
      break;
    }
    case "close_tab": {
      const filePath = uiString(args.path, 1000).trim();
      // Nie force: eine vom Agenten geschlossene Datei mit ungespeicherten
      // Aenderungen muss die Rueckfrage ausloesen statt Daten zu verwerfen.
      if (filePath) await closeTab(filePath);
      else uiNote("close_tab ohne Pfad ignoriert.");
      break;
    }
    case "refresh_tree":
      await refreshTree();
      break;
    case "grep_search": {
      const pattern = uiString(args.pattern, 500).trim();
      const glob = uiString(args.glob, 200).trim();
      if (!pattern) {
        uiNote("grep_search ohne Muster ignoriert.");
        break;
      }
      $("#grepPattern").value = pattern;
      $("#grepGlob").value = glob;
      activatePanel("search");
      await runGrep();
      break;
    }
    case "quick_open": {
      const query = uiString(args.query, 300);
      const shown = showQuickOpen();
      if (query) {
        $("#qoInput").value = query;
        renderQuickOpen(query);
      }
      await shown;
      if (query) renderQuickOpen(query);
      break;
    }
    case "knowledge_search": {
      const query = uiString(args.query, 500).trim();
      activatePanel("knowledge");
      $("#kbQuery").value = query;
      if (query) await searchKnowledge();
      break;
    }
    case "show_project_knowledge": {
      activatePanel("knowledge");
      const payload = args.payload && typeof args.payload === "object" ? args.payload : args;
      renderProjectKnowledge(payload);
      const hits = Array.isArray(payload.entries) ? payload.entries.length : 0;
      setStatus(`Projektwissen: ${hits} Treffer`);
      break;
    }
    case "knowledge_playbook": {
      const name = uiString(args.name, 300).trim();
      activatePanel("knowledge");
      const select = $("#kbPlaybook");
      const hasPlaybook = () => select && Array.from(select.options).some((o) => o.value === name);
      if (name && select && !hasPlaybook()) await refreshKnowledgePlaybooks();
      if (name && hasPlaybook()) {
        select.value = name;
        await loadKnowledgePlaybook();
      } else if (name) {
        uiNote("Playbook nicht gefunden: " + name);
      }
      break;
    }
    case "show_rea": {
      activatePanel("knowledge");
      const target = uiString(args.target, 200).trim();
      if (target && $("#reaTarget")) $("#reaTarget").value = target;
      const action = uiString(args.action, 60).trim();
      if (action && ["processes", "modules", "regions", "workflow"].includes(action)) {
        void runRea(action);
      }
      break;
    }
    case "lab_panel": {
      activatePanel("lab");
      const pid = uiString(args.pid, 100);
      const processName = uiString(args.process_name, 200);
      if (pid) $("#labPid").value = pid;
      if (processName) $("#labName").value = processName;
      break;
    }
    case "projects_panel":
      activatePanel("projects");
      break;
    case "focus_chat": {
      $("#sidebar")?.classList.remove("collapsed");
      $("#chatPanel")?.classList.remove("collapsed");
      $("#input")?.focus();
      const messages = $("#messages");
      if (messages) messages.scrollTop = messages.scrollHeight;
      break;
    }
    case "set_status": {
      const text = typeof args.text === "string" ? args.text : String(args.text ?? "");
      setStatus(text.slice(0, 300));
      break;
    }
    case "trigger_self_review": {
      activatePanel("selfreview");
      const requested = Array.isArray(args.files)
        ? args.files
          .filter((file) => typeof file === "string" && file.trim())
          .map((file) => file.trim()).slice(0, 40)
        : [];
      const targets = requested.length ? requested : (state.active ? [state.active] : []);
      if (targets.length) await runSelfReview(targets);
      else uiNote("trigger_self_review ohne Datei ignoriert.");
      break;
    }
    case "show_self_review": {
      activatePanel("selfreview");
      const payload = args.payload && typeof args.payload === "object" ? args.payload : null;
      renderSelfReviewResults(payload);
      const findings = payload?.counts?.findings;
      const count = Number.isFinite(Number(findings)) ? Number(findings) : 0;
      setStatus(`Self-Review: ${count} verifizierte Befunde`);
      break;
    }
    case "project_switch": {
      const pid = uiId(args.project_id);
      if (pid) await switchProject(pid);
      else uiNote("project_switch ohne gueltige ID ignoriert.");
      break;
    }
    case "project_created": {
      const pid = uiId(args.project_id);
      if (!pid) {
        uiNote("project_created ohne gueltige ID ignoriert.");
        break;
      }
      await loadProjects();
      await switchProject(pid);
      break;
    }
    case "project_renamed": {
      const pid = uiId(args.project_id);
      const name = uiString(
        typeof args.name === "string" ? args.name : String(args.name ?? ""), 200,
      ).trim();
      const wasActive = !!pid && proj.id === pid;
      await loadProjects();
      if (wasActive && name) {
        proj.name = name;
        $("#projectName").textContent = name;
        document.title = `Infliction - ${name}`;
        renderProjectList();
      }
      break;
    }
    case "project_deleted": {
      const pid = uiId(args.project_id);
      const wasActive = !!pid && proj.id === pid;
      const r = await loadProjects();
      if (wasActive) {
        // Das Backend aktiviert beim Loeschen des aktiven Projekts das erste
        // verbleibende Projekt und meldet es als `active`. blind `proj.id =
        // null` zu setzen liesse Renderer und Backend auseinanderlaufen
        // (Runde 21).
        const next = uiId(r && r.active);
        if (next && next !== pid && proj.list.some((p) => p.id === next)) {
          await switchProject(next, true, true);
        } else {
          proj.id = null;
          proj.name = "Kein Projekt";
          $("#projectName").textContent = "Kein Projekt";
          document.title = "Infliction - Kein Projekt";
          closeAllTabs();
          state.history = [];
          state.tree = [];
          renderTree();
          renderStoredMessages([]);
          renderProjectList();
        }
      }
      break;
    }
    case "show_browser": {
      // `ui_control(show_browser)` sendet leere Args und will nur das Panel
      // oeffnen; das vorhandene Ergebnis darf dadurch nicht verschwinden
      // (Runde 22).
      if (args.result !== undefined && args.result !== null) {
        lastBrowserResult = args.result;
      }
      activatePanel("browser");
      renderBrowserResult(lastBrowserResult);
      break;
    }
    case "agents":
    case "show_agents":
    case "subagent_start":
    case "subagent_done": {
      activatePanel("agents");
      if (args.summary) {
        paritySetStatus("#agentsStatus", `${uiString(args.role, 40) || "Subagent"}: ${cleanUiText(args.summary)}`);
      }
      await loadAgents();
      break;
    }
    case "checkpoint_created":
    case "show_checkpoints":
    case "rewind_done": {
      activatePanel("checkpoints");
      if (args.checkpoint_id || args.result) {
        paritySetStatus("#cpStatus", cleanUiText(args.result || args.checkpoint_id));
      }
      if (args.checkpoints) {
        const el = $("#cpList");
        el?.replaceChildren(...(Array.isArray(args.checkpoints) ? args.checkpoints : []).map((cp) => parityRow(
          cp.path,
          `${cp.id} · SHA ${String(cp.sha256 || "").slice(0, 12)}`,
          "",
        )));
      } else {
        await loadCheckpoints();
      }
      break;
    }
    case "memory_updated":
    case "show_memory": {
      activatePanel("memory");
      if (args.text) $("#memoryText").value = cleanUiText(args.text);
      paritySetStatus("#memoryStatus", cleanUiText(args.result || "Gedächtnis aktualisiert."));
      break;
    }
    case "mcp_status":
    case "mcp_tools_changed": {
      activatePanel("mcp");
      await loadMcpStatus();
      break;
    }
    case "show_plan":
    case "plan_mode_changed": {
      activatePanel("plan");
      await loadPlanStatus();
      if (args.plan) $("#planText").value = cleanUiText(args.plan);
      break;
    }
    case "show_tools": {
      activatePanel("tools");
      await loadToolCatalog();
      const query = uiString(args.query || args.filter, 120);
      if (query && $("#toolsFilter")) {
        $("#toolsFilter").value = query;
        renderToolCatalog();
      }
      break;
    }
    case "show_run_log": {
      activatePanel("debug");
      await loadRunLog();
      const query = uiString(args.query || args.filter || args.run_id, 120);
      if (query && $("#debugFilter")) {
        $("#debugFilter").value = query;
        renderRunLog();
      }
      break;
    }
    case "show_commands": {
      const name = uiString(args.name, 80);
      const source = uiString(args.source, 40);
      const text = cleanUiText(args.text || args.result || args.message || "");
      const list = Array.isArray(args.commands)
        ? args.commands.map((c) => `/${c.name}`)
        : [];
      if (Array.isArray(args.skills)) {
        list.push(...args.skills.map((s) => s.name));
      }
      const note = text || list.join(", ");
      if (note) {
        uiNote(`Befehle/Skills${name ? ` (${name}${source ? `, ${source}` : ""})` : ""}: ${note}`);
      }
      break;
    }
    case "show_platform":
    case "show_tasks":
    case "show_schedule":
    case "show_plugins":
    case "show_profiles":
    case "show_costs":
    case "show_quality":
    case "show_terminal":
    case "platform_state": {
      const target = action === "platform_state"
        ? "platform" : action.slice("show_".length);
      activatePanel(target === "tasks" || target === "schedule" ||
        target === "plugins" || target === "profiles" || target === "costs" ||
        target === "quality" || target === "terminal" ? "platform" : target);
      await loadPlatformState();
      const note = cleanUiText(args.text || args.result || "");
      if (note) uiNote(note.slice(0, 300));
      break;
    }
    case "show_diff":
    case "show_preview":
    case "show_web":
    case "show_shortcuts": {
      const view = action.startsWith("show_") ? action.slice("show_".length) : action;
      const note = cleanUiText(args.text || args.result || "");
      const body = $("#inspectBody");
      if (body) body.textContent = note || "Kein Inhalt übermittelt.";
      activatePanel(view);
      if (note) uiNote(`${view}: ${note.slice(0, 300)}`);
      break;
    }
    case "quality_result":
    case "cost_update":
    case "webhook_fired": {
      const note = cleanUiText(args.text || args.result || JSON.stringify(args));
      uiNote(`${action}: ${note.slice(0, 300)}`);
      await loadPlatformState();
      break;
    }
    case "hook_blocked": {
      const hook = uiString(args.hook || args.event, 80) || "Hook";
      const tool = uiString(args.tool, 80);
      const text = `Hook blockierte ${tool || "Aktion"} (${hook}): ${cleanUiText(args.reason || args.result || "")}`;
      uiNote(text);
      setStatus(text.slice(0, 300));
      break;
    }
  }
}

// ============================================================ INIT
function bindUI() {
  // Menü / Aktionen
  $$("[data-act]").forEach((b) =>
    b.addEventListener("click", (event) => {
      event.preventDefault();
      event.stopPropagation();
      void doAction(b.dataset.act);
    })
  );

  $("#companionRefresh")?.addEventListener("click", () => void refreshCompanionStatus());
  $("#companionLaunchGC")?.addEventListener("click", async () => {
    const status = $("#companionStatus");
    if (status) { status.textContent = "GustavosCompanion wird gestartet …"; status.classList.remove("err"); }
    const result = await window.infliction?.launchGustavosCompanion?.();
    if (!result?.ok) {
      if (result?.cancelled) { await refreshCompanionStatus(); return; }
      if (status) { status.textContent = result?.error || "GustavosCompanion konnte nicht gestartet werden."; status.classList.add("err"); }
      return;
    }
    for (const delay of [1000, 1800, 3000, 5000]) {
      await new Promise((resolve) => setTimeout(resolve, delay));
      await refreshCompanionStatus();
      if ($("#companionStatus")?.textContent.startsWith("GustavosCompanion aktiv")) return;
    }
    if (status && !status.textContent.startsWith("GustavosCompanion aktiv")) {
      status.textContent = "GC gestartet; wartet auf Unity-Verbindung. Inflictions VRM-Viewer bleibt verfügbar.";
      status.classList.add("online");
    }
  });
  $("#companionOpenAvatar")?.addEventListener("click", () => void openCompanionAvatar());
  $("#companionDesktopMode")?.addEventListener("click", async () => {
    companionCommandLoop = false;
    await new Promise((resolve) => setTimeout(resolve, 1100));
    await window.infliction?.setCompanionDesktopMode?.(true);
  });
  $("#companionOverlayReturn")?.addEventListener("click", async () => {
    companionCommandLoop = false;
    await new Promise((resolve) => setTimeout(resolve, 1100));
    await window.infliction?.setCompanionDesktopMode?.(false);
  });
  window.infliction?.onCompanionResumeCommands?.(() => {
    companionModelLoadRequested = false;
    void loadSavedCompanionModel();
    void pollCompanionCommands();
  });
  $("#companionOverlaySend")?.addEventListener("click", sendCompanionOverlayPrompt);
  $("#companionCaptureScreen")?.addEventListener("click", () => void captureCompanionScreen());
  $("#companionStudioCaptureScreen")?.addEventListener("click", () => void captureCompanionScreen());
  $("#companionOverlayImage")?.addEventListener("click", () => $("#companionOverlayImageFile")?.click());
  $("#companionOverlayImageFile")?.addEventListener("change", (event) => {
    const files = Array.from(event.target.files || []);
    event.target.value = "";
    void (async () => {
      for (const file of files) {
        if (file.type.startsWith("video/")) await loadCompanionVideoReference(file);
        else loadImageFile(file, state.pendingNextImageOrder || state.pendingImages.length + (state.pendingImageLoads || 0));
      }
    })();
  });
  $("#companionStudioImage")?.addEventListener("click", () => $("#companionStudioVideoFile")?.click());
  $("#companionStudioBvh")?.addEventListener("click", () => $("#companionStudioBvhFile")?.click());
  $("#companionStudioBvhFile")?.addEventListener("change", async (event) => {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) return;
    if (file.size > 8 * 1024 * 1024) { setStatus("BVH-Dateien dürfen höchstens 8 MiB groß sein."); return; }
    try {
      const text = await file.text();
      if (!sendCompanionCommand({ cmd: "learnBvh", name: file.name, text })) throw new Error("Avatar-Viewer ist nicht erreichbar.");
      setStatus(`BVH-Motion „${file.name}“ wird importiert …`);
    } catch (error) { setStatus(`Motion-Import fehlgeschlagen: ${error?.message || String(error)}`); }
  });
  $("#companionStudioPose")?.addEventListener("click", () => $("#companionStudioPoseFile")?.click());
  $("#companionStudioPoseFile")?.addEventListener("change", async (event) => {
    const files = Array.from(event.target.files || []);
    event.target.value = "";
    if (!files.length) return;
    if (!companionCapabilities.loaded) { setStatus("Lade zuerst einen Avatar für Pose Motion."); return; }
    const button = $("#companionStudioPose");
    if (button) button.disabled = true;
    try {
      const { capturePoseMotion, capturePoseImages } = await import("./companion/pose_capture.js");
      const motion = files.length === 1 && files[0].type.startsWith("video/")
        ? await capturePoseMotion(files[0], setStatus)
        : await capturePoseImages(files, setStatus);
      if (!sendCompanionCommand({ cmd:"learnPoseMotion", ...motion })) throw new Error("Avatar-Viewer ist nicht erreichbar.");
      setStatus(`Gelenke in ${motion.detected} von ${motion.sampled} Frames erkannt. Bewegung wird gespeichert …`);
    } catch (error) {
      setStatus(`Pose Motion fehlgeschlagen: ${error?.message || String(error)}`);
    } finally { if (button) button.disabled = false; }
  });
  $("#companionStudioVideoFile")?.addEventListener("change", async (event) => {
    const files = Array.from(event.target.files || []);
    event.target.value = "";
    for (const file of files) {
      if (file.type.startsWith("video/")) await loadCompanionVideoReference(file);
      else loadImageFile(file, state.pendingNextImageOrder || state.pendingImages.length + (state.pendingImageLoads || 0));
    }
  });
  $("#companionStudioVoice")?.addEventListener("click", startCompanionVoiceInput);
  $("#companionStudioSend")?.addEventListener("click", sendCompanionOverlayPrompt);
  $("#companionStudioPrompt")?.addEventListener("keydown", (event) => { if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) sendCompanionOverlayPrompt(); });
  $("#companionOverlayPrompt")?.addEventListener("keydown", (event) => { if (event.key === "Enter") sendCompanionOverlayPrompt(); });
  $("#companionOverlayVoice")?.addEventListener("click", startCompanionVoiceInput);
  const desktopHeading = $("#panel-companion .companion-heading");
  desktopHeading?.addEventListener("focusin",()=>{desktopToolbarFocus=true;updateDesktopMouseInteractive();});
  desktopHeading?.addEventListener("focusout",()=>{window.setTimeout(()=>{
    desktopToolbarFocus=!!desktopHeading.contains(document.activeElement);updateDesktopMouseInteractive();
  },0);});
  desktopHeading?.addEventListener("mouseenter", () => {
    desktopToolbarHover = true;
    updateDesktopMouseInteractive();
  });
  desktopHeading?.addEventListener("mouseleave", () => {
    desktopToolbarHover = false;
    updateDesktopMouseInteractive();
  });
  window.addEventListener("message", handleCompanionViewerMessage);

  // Activity navigation
  document.querySelectorAll("[data-activity-group]").forEach((button) => {
    button.addEventListener("click", () => {
      const group = button.dataset.activityGroup;
      selectActivityGroup(group);
      const activePanel = $(".act.active")?.dataset.panel;
      if (!ACTIVITY_GROUPS[group].includes(activePanel)) {
        document.querySelector(`[data-panel-group="${group}"] .act`)?.click();
      }
    });
  });

  $$(".act").forEach((b) =>
    b.addEventListener("click", () => {
      if (b.dataset.panel === "settings") {
        $("#designPanel")?.removeAttribute("hidden");
        document.body.classList.add("design-studio-open");
        $$(".act").forEach((x) => x.classList.remove("active"));
        b.classList.add("active");
        return;
      }
      // Strg+B kann die Sidebar ausgeblendet haben. Ein direkter Klick auf
      // die Activity Bar muss sie wieder sichtbar machen, sonst wechselt nur
      // die Auswahl, das Panel bleibt aber per display:none unsichtbar.
      $("#sidebar")?.classList.remove("collapsed");
      const group = activityGroupForPanel(b.dataset.panel);
      if (group) selectActivityGroup(group, false);
      const settingsChanged = state.settings.activePanel !== b.dataset.panel;
      state.settings.activePanel = b.dataset.panel;
      $$(".act").forEach((x) => x.classList.remove("active"));
      $$(".panel").forEach((x) => x.classList.remove("active"));
      b.classList.add("active");
      $("#panel-" + b.dataset.panel).classList.add("active");
      $("#designPanel")?.setAttribute("hidden", "");
      document.body.classList.remove("design-studio-open");
      if (settingsChanged) persistSettings();
      if (b.dataset.panel !== "lab") stopLabEvents();
      if (b.dataset.panel === "knowledge") {
        if (!knowledgeLoaded) {
          knowledgeLoaded = true;
          refreshKnowledgePlaybooks();
        }
        connectReaEvents();
      }
      if (b.dataset.panel === "lab") {
        startLabEvents();
      }
      if (b.dataset.panel === "companion") void refreshCompanionStatus();
      if (b.dataset.panel === "selfreview") {
        renderSelfReviewFiles();
      }
      if (b.dataset.panel === "agents") void loadAgents();
      if (b.dataset.panel === "checkpoints") void loadCheckpoints();
      if (b.dataset.panel === "memory") void loadMemory();
      if (b.dataset.panel === "mcp") void loadMcpStatus();
      if (b.dataset.panel === "mcp") void loadMcpEvents();
      if (b.dataset.panel === "plan") void loadPlanStatus();
      if (b.dataset.panel === "debug") void loadRunLog();
      if (b.dataset.panel === "tools") void loadToolCatalog();
      if (b.dataset.panel === "platform") void loadPlatformState();
    })
  );
  selectActivityGroup(state.settings.activityGroup, false);
  if (state.settings.activePanel === "settings") state.settings.activePanel = "explorer";
  const initialPanel = document.querySelector(`[data-panel="${state.settings.activePanel}"]`)
    || document.querySelector('[data-panel="explorer"]');
  initialPanel?.click();
  persistSettings();

  $("#btnShowTrace")?.addEventListener("click", () => reopenTrace());
  if ($("#outputSchema")) $("#outputSchema").value = state.settings.outputSchemaText;

  // REA (read-only Direktaktionen)
  $("#reaProzesse")?.addEventListener("click", () => void runRea("processes"));
  $("#reaModule")?.addEventListener("click", () => void runRea("modules"));
  $("#reaWrite")?.addEventListener("click", () => void runReaWrite());
  $("#reaRegionen")?.addEventListener("click", () => void runRea("regions"));
  $("#reaWorkflow")?.addEventListener("click", () => void runRea("workflow"));

  // Chat
  $("#btnPlatformReload")?.addEventListener("click", () => void loadPlatformState());
  $("#btnSend").addEventListener("click", sendMessage);
  $("#outputSchema")?.addEventListener("change", (event) => {
    state.settings.outputSchemaText = String(event.target.value || "").slice(0, 32768);
    event.target.value = state.settings.outputSchemaText;
    persistSettings();
  });
  $("#btnAttachImage").addEventListener("click", () => $("#imagePicker").click());
  $("#imagePicker").addEventListener("change", (event) => {
    const file = event.target.files?.[0];
    if (file) loadImageFile(file);
    event.target.value = "";
  });
  $("#imageRemove").addEventListener("click", () => {
    state.pendingImages = [];
    state.pendingImageBytes = 0;
    state.pendingImageLoads = 0;
    state.pendingImageGeneration += 1;
    renderPendingImage();
  });
  $("#input").addEventListener("input", (e) => {
    autoGrow();
    renderSlashMenu();
  });
  $("#input").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
      e.preventDefault();
      hideSlashMenu();
      sendMessage();
      return;
    }
    const menuOpen = $("#slashMenu") && !$("#slashMenu").classList.contains("hidden");
    if (menuOpen && (e.key === "ArrowDown" || e.key === "ArrowUp")) {
      e.preventDefault();
      const count = $$("#slashMenu .slash-item").length;
      if (count) slashIndex = (slashIndex + (e.key === "ArrowDown" ? 1 : -1) + count) % count;
      renderSlashMenu();
      return;
    }
    if (menuOpen && (e.key === "Enter" || e.key === "Tab") && !e.shiftKey) {
      e.preventDefault();
      const el = $$("#slashMenu .slash-item")[slashIndex];
      const name = el?.querySelector(".sl-name")?.textContent?.slice(1);
      if (name) insertSlashCommand(name);
      return;
    }
    if (menuOpen && e.key === "Escape") {
      e.preventDefault();
      hideSlashMenu();
    }
  });
  $("#btnStop").addEventListener("click", async () => {
    try {
      const result = await api("/api/chat/cancel", {
        method: "POST",
        body: JSON.stringify({ project_id: state.activeChatProjectId || proj.id }),
      });
      if (!result?.ok && state.abort) state.abort.abort();
    } catch {
      if (state.abort) state.abort.abort();
    }
  });
  $("#chatClear").addEventListener("click", clearChatHistory);
  // Immer sichtbarer Rueckweg, falls Strg+L das Chat-Panel eingeklappt hat.
  $("#chatToggle").addEventListener("click", () => {
    $("#designPanel")?.setAttribute("hidden", "");
    document.body.classList.remove("design-studio-open");
    document.querySelector('[data-panel="settings"]')?.classList.remove("active");
    document.querySelector(`[data-panel="${state.settings.activePanel}"]`)?.classList.add("active");
    $("#chatPanel").classList.toggle("collapsed");
  });
  $("#designPanelClose")?.addEventListener("click", () => {
    $("#designPanel")?.setAttribute("hidden", "");
    document.body.classList.remove("design-studio-open");
    document.querySelector('[data-panel="settings"]')?.classList.remove("active");
    document.querySelector(`[data-panel="${state.settings.activePanel}"]`)?.classList.add("active");
  });
  $("#chatModel").addEventListener("click", () => {
    $("#designPanel")?.setAttribute("hidden", "");
    document.body.classList.remove("design-studio-open");
    $("#sidebar")?.classList.remove("collapsed");
    selectActivityGroup("workspace", false);
    $$(".act").forEach((x) => x.classList.remove("active"));
    $$(".panel").forEach((x) => x.classList.remove("active"));
    document.querySelector('[data-panel="settings"]')?.classList.add("active");
    $("#panel-settings")?.classList.add("active");
    state.settings.activePanel = "settings";
    persistSettings();
  });

  // Trace ein-/ausklappen
  $(".trace-head").addEventListener("click", () => {
    $("#trace").classList.toggle("collapsed");
    $("#traceToggle").textContent = $("#trace").classList.contains("collapsed") ? "▸" : "▾";
  });

  // Quick Open
  $("#qoInput").addEventListener("input", (e) => renderQuickOpen(e.target.value));
  $("#qoInput").addEventListener("keydown", (e) => {
    const items = $$(".qo-item");
    let i = items.findIndex((x) => x.classList.contains("sel"));
    if (e.key === "ArrowDown") {
      e.preventDefault();
      items[i]?.classList.remove("sel");
      i = Math.min(i + 1, items.length - 1);
      items[i]?.classList.add("sel");
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      items[i]?.classList.remove("sel");
      i = Math.max(i - 1, 0);
      items[i]?.classList.add("sel");
    } else if (e.key === "Enter") {
      e.preventDefault();
      items[i]?.click();
    } else if (e.key === "Escape") hideQuickOpen();
  });
  $("#quickOpen").addEventListener("click", (e) => {
    if (e.target.id === "quickOpen") hideQuickOpen();
  });

  // Suche
  $("#grepRun").addEventListener("click", runGrep);
  $("#kbRefresh").addEventListener("click", refreshKnowledgePlaybooks);
  $("#kbSearch").addEventListener("click", searchKnowledge);
  $("#kbLoad").addEventListener("click", loadKnowledgePlaybook);
  $("#kbQuery").addEventListener("keydown", (event) => {
    if (event.key === "Enter") searchKnowledge();
  });
  $("#projKbList").addEventListener("click", loadProjectKnowledge);
  $("#projKbSearch").addEventListener("click", searchProjectKnowledge);
  $("#projKbAdd").addEventListener("click", addProjectKnowledge);
  $("#projKbQuery").addEventListener("keydown", (event) => {
    if (event.key === "Enter") searchProjectKnowledge();
  });

  // Self-Review (verifiziert, strikt lesend)
  $("#tabSelfReview").addEventListener("click", () => runSelfReviewActive());
  $("#srRefresh").addEventListener("click", () => {
    selfReviewSelection = null;
    renderSelfReviewFiles();
  });
  $("#srRun").addEventListener("click", () => void runSelfReview(selectedSelfReviewFiles()));
  $("#srActive").addEventListener("click", () => runSelfReviewActive());
  $("#srOwn").addEventListener("click", runSelfReviewOwn);

  // Lab (opt-in)
  $("#labOpen").addEventListener("click", openLabSession);
  $("#labRun").addEventListener("click", runLabAction);

  // Browser (CDP)
  $("#browserNew").addEventListener("click", () => void runBrowserControl({
    action: "new_tab",
    url: $("#browserUrl").value.trim(),
  }));
  $("#browserRun").addEventListener("click", () => {
    const value = $("#browserValue").value.trim();
    const payload = {
      action: $("#browserAction").value,
      url: $("#browserUrl").value.trim(),
      selector: $("#browserSelector").value.trim(),
      value,
    };
    // `wait` und `wait_for` lesen beide `seconds` aus dem Wertefeld; `value`
    // wird vom Backend fuer diese Aktionen ignoriert.
    if ((payload.action === "wait" || payload.action === "wait_for")
        && value !== "" && Number.isFinite(Number(value))) {
      payload.seconds = Number(value);
    }
    void runBrowserControl(payload);
  });

  // Parity panels
  $("#agentsRefresh")?.addEventListener("click", () => void loadAgents());
  $("#cpRefresh")?.addEventListener("click", () => void loadCheckpoints());
  $("#cpFilter")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") void loadCheckpoints();
  });
  $("#cpSnapshot")?.addEventListener("click", () => void snapshotActiveFile());
  $("#memoryRefresh")?.addEventListener("click", () => void loadMemory());
  $("#memorySave")?.addEventListener("click", () => void saveMemory("replace"));
  $("#memoryAppend")?.addEventListener("click", () => void saveMemory("append"));
  $("#toolsRefresh")?.addEventListener("click", () => void loadToolCatalog());
  $("#toolsFilter")?.addEventListener("input", renderToolCatalog);
  $("#debugRefresh")?.addEventListener("click", () => void loadRunLog());
  $("#debugFilter")?.addEventListener("input", renderRunLog);
  $("#debugExport")?.addEventListener("click", exportRunLog);
  $("#debugClear")?.addEventListener("click", () => void clearRunLog());
  $("#mcpRefresh")?.addEventListener("click", () => void loadMcpStatus());
  $("#mcpRefresh")?.addEventListener("click", () => void loadMcpEvents());
  $("#mcpApprove")?.addEventListener("click", () => void approveMcpTool());
  $("#planRefresh")?.addEventListener("click", () => void loadPlanStatus());
  $("#planActivate")?.addEventListener("click", () => void planRequest("activate"));
  $("#planSubmit")?.addEventListener("click", () => void planRequest("submit"));
  $("#planApprove")?.addEventListener("click", () => void planRequest("approve"));
  $("#planCancel")?.addEventListener("click", () => void planRequest("cancel"));

  $("#grepPattern").addEventListener("keydown", (e) => {
    if (e.key === "Enter") runGrep();
  });

  // Pfadleiste -> Ordner wechseln
  const wsBar = $("#wsBar");
  if (wsBar) wsBar.addEventListener("click", () => doAction("openFolder"));

  // Projekt-Auswahl
  $("#projectCurrent").addEventListener("click", toggleProjectList);
  $("#projectNew").addEventListener("click", createProject);
  $("#projectRenameBtn").addEventListener("click", () => renameProject());
  $("#projectDeleteBtn").addEventListener("click", () => deleteProject());
  document.addEventListener("click", (e) => {
    const list = $("#projectList");
    if (list && !list.classList.contains("hidden")
        && !e.target.closest(".project-bar") && !e.target.closest(".project-list")
        && !e.target.closest(".app-context-menu")) {
      list.classList.add("hidden");
    }
  });

  // Vault entsperren
  $("#unlockBtn").addEventListener("click", doUnlock);
  $("#unlockPw").addEventListener("keydown", (e) => {
    if (e.key === "Enter") doUnlock();
  });

  // Externe Links
  document.addEventListener("click", (e) => {
    const a = e.target.closest("a[data-url]");
    if (a) {
      e.preventDefault();
      if (window.infliction) window.infliction.openExternal(a.dataset.url);
    }
  });

  // Baum: Tab arrive am Container, Pfeil/Enter uebernimmt der erste Knoten.
  $("#tree").addEventListener("keydown", (e) => {
    if (e.target !== $("#tree")) return;
    if (!["ArrowDown", "ArrowUp", "Enter", " "].includes(e.key)) return;
    const first = $("#tree").querySelector(".node");
    if (first) {
      e.preventDefault();
      first.focus();
    }
  });

  // Tastatur
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      if (overlayVisible("#quickOpen")) {
        e.preventDefault();
        hideQuickOpen();
      }
      return;
    }
    // Overlays (Dialog, Vault, Quick Open) haben die Tastatur exklusiv.
    if (anyOverlayVisible()) return;
    const ctrl = e.ctrlKey || e.metaKey;
    if (!ctrl || e.altKey || e.shiftKey) return;
    // Strg+S muss auch im Monaco-Editor greifen: dessen Tastatur landet in
    // einem <textarea>, das isEditableTarget() als Eingabefeld markiert
    // (Runde 24). Die Toggle-Shortcuts bleiben dort weiterhin inert.
    if (e.key.toLowerCase() === "s") { e.preventDefault(); void saveActive(); return; }
    // Strg+B/L/P sind globale Shortcuts: nicht in Eingabefeldern und nicht
    // mit zusaetzlichen Modifikatoren ausloesen (sonst bricht z. B. Strg+Shift+P
    // die laufende Eingabe ab und toggle-Aktionen feuern ungewollt).
    if (isEditableTarget(e.target)) return;
    if (e.key.toLowerCase() === "p") { e.preventDefault(); void showQuickOpen(); }
    else if (e.key.toLowerCase() === "b") {
      e.preventDefault();
      $("#sidebar").classList.toggle("collapsed");
    }
    else if (e.key.toLowerCase() === "l") {
      e.preventDefault();
      $("#chatPanel").classList.toggle("collapsed");
    }
  });
}

async function init() {
  if (new URLSearchParams(location.search).has("avatar-overlay")) document.body.classList.add("avatar-overlay");
  bindUI();
  bindSettings();
  void loadSlashCommands();
  window.addEventListener("beforeunload", () => {
    stopAtmosphere();
    stopLabEvents();
    stopReaEvents();
    stopFsEvents();
    if (labApprovalTimer) clearInterval(labApprovalTimer);
    if (mcpElicitationTimer) clearInterval(mcpElicitationTimer);
    if (mcpEventTimer) clearInterval(mcpEventTimer);
    if (workerMemoryTimer) clearInterval(workerMemoryTimer);
    if (llamaStatusTimer) clearInterval(llamaStatusTimer);
    if (traceHideTimer) clearTimeout(traceHideTimer);
  });
  startLabApprovalPolling();
  startMcpEventPolling();
  workerMemoryTimer = setInterval(() => {
    if (state.settings.activePanel === "platform") void loadWorkerMemoryStatus();
  }, 5000);
  llamaStatusTimer = setInterval(() => {
    if (state.settings.activePanel === "settings") void loadLlamaCppStatus();
  }, 5000);
  // Zuerst Vault pruefen - falls gesperrt, erst Passwort verlangen
  const unlocked = await checkVault();
  await Promise.all([
    loadSettings(),
    unlocked ? loadProviders() : Promise.resolve(),
    unlocked ? loadLocalModels() : Promise.resolve(),
  ]);
  loadDrives();
  const backendReachable = Boolean(API);
  if (unlocked) {
    await initProjects();
  }
  setAgentState(!backendReachable ? "Backend nicht erreichbar"
    : !unlocked ? "Vault gesperrt"
    : proj.unreachable ? "Agent nicht erreichbar"
    : "Agent bereit", false);
  connectFsEvents();
  setStatus(proj.corrupt
    ? CORRUPT_INDEX_STATUS
    : !backendReachable ? "Backend nicht erreichbar; Infliction bitte neu starten"
    : proj.unreachable ? "Backend nicht erreichbar; bitte erneut versuchen"
    : unlocked ? "Infliction bereit" : "Vault gesperrt - Passwort eingeben");
}

init();
