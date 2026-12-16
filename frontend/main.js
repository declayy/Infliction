/**
 * INFLICTION - Electron Hauptprozess
 * Startet das Python-Backend und öffnet das Editor-Fenster.
 */
const { app, BrowserWindow, ipcMain, dialog, shell, Menu, screen, session, desktopCapturer, Notification } = require("electron");
const { spawn } = require("child_process");
const path = require("path");
const fs = require("fs");
const net = require("net");
const http = require("http");
const crypto = require("crypto");
const { bundledGcRuntime } = require("./gc_runtime.cjs");
const { deliverReminders } = require("./reminder_delivery.cjs");
const {describeDisplays,resolveOverlayDisplay,displayAtIndex}=require("./companion_displays.cjs");
const { stopBackendBeforeQuit } = require("./backend_shutdown.cjs");

let BACKEND_PORT = process.env.INFLICTION_PORT || "8377";
let BACKEND_URL;
const BACKEND_TOKEN = crypto.randomBytes(24).toString("hex");

// Im paketierten Build ist der Programmordner schreibgeschuetzt -
// dann den Benutzerordner als Standard-Projekt nehmen.
const PACKAGED = app.isPackaged;
const WORKSPACE =
  process.env.INFLICTION_WORKSPACE ||
  (PACKAGED
    ? path.join(app.getPath("documents"), "Infliction")
    : path.dirname(app.getAppPath()));

let mainWindow = null;
let companionOverlay = null;
let companionDisplayId;
function loadCompanionDisplay() {
  if(companionDisplayId!==undefined)return;
  try {companionDisplayId=JSON.parse(fs.readFileSync(path.join(app.getPath("userData"),"companion-display.json"),"utf8")).id;}
  catch (_) {companionDisplayId=null;}
}
function companionDisplays() {
  loadCompanionDisplay();
  return describeDisplays(screen.getAllDisplays(),screen.getPrimaryDisplay().id,companionDisplayId);
}
function notifyCompanionDisplays() {
  const displays=companionDisplays();
  for(const win of [mainWindow,companionOverlay]) if(win&&!win.isDestroyed())
    win.webContents.send("companion:displaysChanged",displays);
}
function selectedCompanionDisplay() {
  loadCompanionDisplay();
  return resolveOverlayDisplay(screen.getAllDisplays(),screen.getPrimaryDisplay().id,companionDisplayId);
}
let avatarModelPath = null;
let avatarCharacter = null;
let avatarLegacyGenerated = false;
let gcRuntimeProc = null;
let backendProc = null;
const hasInstanceLock = app.requestSingleInstanceLock();

if (!hasInstanceLock) {
  app.quit();
} else {
  app.on("second-instance", () => {
    if (!mainWindow || mainWindow.isDestroyed()) return;
    if (mainWindow.isMinimized()) mainWindow.restore();
    mainWindow.focus();
  });
}

function claimablePort(port) {
  return new Promise((resolve) => {
    const server = net.createServer();
    server.once("error", () => resolve(false));
    server.listen(Number(port), "127.0.0.1", () => {
      const selected = String(server.address().port);
      server.close(() => resolve(selected));
    });
  });
}

async function resolveBackendPort() {
  if (process.env.INFLICTION_PORT) return process.env.INFLICTION_PORT;
  return (await claimablePort(BACKEND_PORT)) || (await claimablePort(0));
}

// ----------------------------------------------------------- Backend
function resolveBackendCmd() {
  // 1) Mitgelieferte .exe (paketerter Build) - liegt in resources/
  const candidates = [];
  if (process.resourcesPath) {
    candidates.push(path.join(process.resourcesPath, "Infliction-Backend.exe"));
  }
  candidates.push(
    path.join(__dirname, "Infliction-Backend.exe"),
    path.join(__dirname, "backend", "Infliction-Backend.exe"),
    path.join(__dirname, "dist", "Infliction-Backend.exe"),
  );
  for (const exe of candidates) {
    try {
      if (exe && fs.existsSync(exe)) return { cmd: exe, args: [], shell: false };
    } catch (_) {
      /* Pfad ungültig - ignorieren */
    }
  }

  // 2) Entwicklung: python backend/server.py
  const serverCandidates = [
    path.join(__dirname, "..", "backend", "server.py"),
    path.join(__dirname, "backend", "server.py"),
  ];
  const serverPy = serverCandidates.find((candidate) => fs.existsSync(candidate));
  if (serverPy) {
    // Kein shell:true: cmd.exe zerlegt einen absoluten Pfad mit Leerzeichen
    // (z. B. "Default Project") in mehrere Argumente. Direkter Spawn ueber
    // CreateProcess behandeltden Pfad als ein Argument.
    return { cmd: "python", args: [serverPy], shell: false };
  }
  return null;
}

function resolveReaRuntime() {
  const roots = [
    process.resourcesPath && path.join(process.resourcesPath, "rea_runtime"),
    path.join(app.getPath("userData"), "rea_runtime"),
    path.join(__dirname, "vendor", "rea_runtime"),
  ].filter(Boolean);
  for (const root of roots) {
    const node = path.join(root, "node.exe");
    const entry = path.join(root, "node_modules", "rea-agents", "scripts", "rea.mjs");
    if (fs.existsSync(node) && fs.existsSync(entry)) return { node, entry };
  }
  return null;
}

function startBackend() {
  try {
    fs.mkdirSync(WORKSPACE, { recursive: true });
  } catch (e) {
    console.error(`[backend] workspace konnte nicht angelegt werden: ${e.message}`);
  }
  const target = resolveBackendCmd();
  if (!target) {
    console.error("[backend] weder .exe noch server.py gefunden");
    return;
  }

  const env = {
    ...process.env,
    INFLICTION_PORT: BACKEND_PORT,
    INFLICTION_TOKEN: BACKEND_TOKEN,
    INFLICTION_WORKSPACE: WORKSPACE,
    PYTHONUTF8: "1",
  };
  const reaRuntime = resolveReaRuntime();
  if (reaRuntime) {
    env.INFLICTION_REA_NODE = reaRuntime.node;
    env.INFLICTION_REA_ENTRY = reaRuntime.entry;
  }

  backendProc = spawn(target.cmd, target.args, {
    env,
    cwd: path.dirname(target.args[0] || target.cmd),
    windowsHide: true,
    shell: target.shell,
  });

  console.log(`[backend] starte: ${target.cmd}`);
  backendProc.stdout?.on("data", (d) => process.stdout.write(`[backend] ${d}`));
  backendProc.stderr?.on("data", (d) => process.stderr.write(`[backend] ${d}`));
  backendProc.on("error", (e) => console.error("[backend] spawn error:", e));
  backendProc.on("exit", (code) => console.log(`[backend] exit ${code}`));
}

// Externe Links koennen aus Modellantworten stammen. Nur http(s) darf an
// die Shell gehen - sonst koennen file:// oder benutzerdefinierte Protocols
// lokale Dateien oder fremde Programme oeffnen.
function safeExternalUrl(raw) {
  try {
    const url = new URL(String(raw || ""));
    return url.protocol === "http:" || url.protocol === "https:"
      ? url.href
      : null;
  } catch (_) {
    return null;
  }
}

function requestBackendShutdown() {
  if (!BACKEND_PORT || !BACKEND_TOKEN) return Promise.resolve();
  return new Promise((resolve, reject) => {
    const req = http.request({
      host: "127.0.0.1",
      port: Number(BACKEND_PORT),
      method: "POST",
      path: "/api/shutdown",
      headers: { "X-Infliction-Shutdown": BACKEND_TOKEN },
    }, (res) => {
      res.resume();
      if (res.statusCode === 200) resolve();
      else reject(new Error(`Backend shutdown returned HTTP ${res.statusCode}`));
    });
    req.setTimeout(2000, () => req.destroy(new Error("Backend shutdown timed out")));
    req.once("error", reject);
    req.end();
  });
}

function openExternalSafe(raw) {
  const url = safeExternalUrl(raw);
  if (url) shell.openExternal(url);
}

// ------------------------------------------------------------- Window
function createWindow() {
  mainWindow = new BrowserWindow({
    width: 1500,
    height: 950,
    minWidth: 980,
    minHeight: 600,
    show: true,
    backgroundColor: "#07050c",
    icon: path.join(__dirname, "assets", "infliction.ico"),
    title: "Infliction",
    autoHideMenuBar: true,
    titleBarStyle: "default",
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
      spellcheck: false,
      autoplayPolicy: "no-user-gesture-required",
    },
  });

  // Frontend wird vom Backend ausgeliefert (http statt file://),
  // damit Monacos Web-Workers funktionieren.
  const startupPage = `<!doctype html><meta charset="utf-8"><title>Infliction startet</title>
  <body style="margin:0;background:#07050c;color:#eee8f5;font:16px system-ui;display:grid;place-items:center;height:100vh">
  <div style="text-align:center"><h1 style="letter-spacing:.25em">INFLICTION</h1>
  <p>Backend und Desktop-Companion werden gestartet …</p></div></body>`;
  mainWindow.loadURL("data:text/html;charset=utf-8," + encodeURIComponent(startupPage))
    .then(() => loadBackend()).catch(() => loadBackend());
  mainWindow.on("closed", () => (mainWindow = null));

  // Externe Links nie im Editor öffnen
  mainWindow.webContents.setWindowOpenHandler(({ url }) => {
    openExternalSafe(url);
    return { action: "deny" };
  });
}

function liveMainWindow() {
  return mainWindow && !mainWindow.isDestroyed() ? mainWindow : null;
}

function isTrustedAppSender(sender) {
  try { return new URL(sender.getURL()).origin === BACKEND_URL; }
  catch (_) { return false; }
}

async function loadAvatarFile(filePath) {
  const extension = typeof filePath === "string" ? path.extname(filePath).toLowerCase() : "";
  if (![".vrm", ".glb"].includes(extension)) throw new Error("Es werden .vrm- und .glb-Modelle unterstützt.");
  const stat = await fs.promises.stat(filePath);
  if (!stat.isFile() || stat.size > 250 * 1024 * 1024) throw new Error("VRM-Datei fehlt oder überschreitet 250 MB.");
  const bytes = await fs.promises.readFile(filePath);
  const id = require("node:crypto").createHash("sha256").update(bytes).digest("hex");
  let character = null, legacyGenerated = false;
  const generated = path.resolve(path.dirname(filePath)).toLowerCase() ===
    path.resolve(app.getPath("userData"), "companion-avatars").toLowerCase();
  if (generated) {
    try {
      const metadata = JSON.parse(await fs.promises.readFile(filePath + ".json", "utf8"));
      if (metadata.id === id && metadata.character && typeof metadata.character === "object") character = metadata.character;
    } catch (_) { legacyGenerated = true; }
  }
  avatarModelPath = filePath;
  avatarCharacter = character;
  avatarLegacyGenerated = legacyGenerated;
  await fs.promises.writeFile(path.join(app.getPath("userData"), "companion-model.json"),
    JSON.stringify({ path:filePath, character, legacyGenerated }), "utf8");
  return { name: path.basename(filePath), base64: bytes.toString("base64"), format: extension.slice(1), id, character, legacyGenerated };
}

async function loadBackend(retry = 0) {
  if (!liveMainWindow()) return;
  try {
    const res = await fetch(`${BACKEND_URL}/api/health`);
    if (res.ok && res.headers.get("x-infliction-instance") === BACKEND_TOKEN) {
      // `closed` setzt mainWindow waehrend des awaits auf null.
      const win = liveMainWindow();
      if (!win) return;
      await win.loadURL(BACKEND_URL);
      return;
    }
  } catch (_) {
    /* noch nicht bereit */
  }
  if (retry > 300) {
    // Ohne erfolgreichen Instanz-Handshake bekommt der Offline-Fallback keine API-Adresse.
    const win = liveMainWindow();
    if (!win) return;
    await win.loadFile(path.join(__dirname, "renderer", "index.html"));
    return;
  }
  setTimeout(() => loadBackend(retry + 1), 400);
}

// ---------------------------------------------------------- IPC: Dialoge
ipcMain.handle("dialog:openFolder", async () => {
  const r = await dialog.showOpenDialog(mainWindow, {
    properties: ["openDirectory", "createDirectory"],
    title: "Projektordner öffnen",
  });
  return r.canceled ? null : r.filePaths[0];
});

ipcMain.handle("dialog:openFile", async () => {
  const r = await dialog.showOpenDialog(mainWindow, {
    properties: ["openFile"],
    title: "Datei öffnen",
  });
  return r.canceled ? null : r.filePaths[0];
});

ipcMain.handle("dialog:openAvatarModel", async () => {
  const owner = liveMainWindow();
  if (!owner) return null;
  const result = await dialog.showOpenDialog(owner, {
    properties: ["openFile"],
    title: "VRM-Avatar öffnen",
    filters: [{ name: "3D Avatar", extensions: ["vrm", "glb"] }],
  });
  if (result.canceled || !result.filePaths[0]) return null;
  return loadAvatarFile(result.filePaths[0]);
});

ipcMain.handle("avatar:loadPath", async (_event, filePath) => loadAvatarFile(filePath));

ipcMain.handle("avatar:importGarment", async (event, filePath) => {
  if (!isTrustedAppSender(event.sender)) throw new Error("Untrusted garment request.");
  if (typeof filePath !== "string" || path.extname(filePath).toLowerCase() !== ".glb") throw new Error("Eine GLB-Datei ist erforderlich.");
  const stat = await fs.promises.stat(filePath);
  if (!stat.isFile() || stat.size > 100 * 1024 * 1024) throw new Error("Kleidung darf höchstens 100 MiB groß sein.");
  const bytes = await fs.promises.readFile(filePath);
  if (bytes.length < 20 || bytes.toString("ascii", 0, 4) !== "glTF") throw new Error("Ungültige GLB-Datei.");
  const id = require("node:crypto").createHash("sha256").update(bytes).digest("hex");
  const root = path.join(app.getPath("userData"), "companion-wardrobe");
  await fs.promises.mkdir(root, { recursive:true });
  await fs.promises.writeFile(path.join(root, id + ".glb"), bytes);
  return { id, name:path.basename(filePath, path.extname(filePath)).slice(0, 80), base64:bytes.toString("base64") };
});

ipcMain.handle("avatar:getGarment", async (event, id) => {
  if (!isTrustedAppSender(event.sender) || typeof id !== "string" || !/^[a-f0-9]{64}$/.test(id)) throw new Error("Ungültige Kleidung.");
  const file = path.join(app.getPath("userData"), "companion-wardrobe", id + ".glb");
  const stat = await fs.promises.stat(file);
  if (!stat.isFile() || stat.size > 100 * 1024 * 1024) throw new Error("Kleidungsdatei fehlt oder ist zu groß.");
  return { id, base64:(await fs.promises.readFile(file)).toString("base64") };
});

ipcMain.handle("avatar:export", async (event, payload) => {
  if (!isTrustedAppSender(event.sender)) throw new Error("Untrusted avatar export request.");
  return require("./avatar_export_file.cjs").writeAvatarExport(payload?.path, payload?.base64);
});

ipcMain.handle("avatar:saveGenerated", async (event, payload) => {
  if (!isTrustedAppSender(event.sender)) throw new Error("Untrusted avatar generation request.");
  if (!payload || typeof payload.base64 !== "string" || payload.base64.length > 360 * 1024 * 1024) throw new Error("Ungültiger oder zu großer Avatar.");
  const bytes = Buffer.from(payload.base64, "base64");
  if (!bytes.length || bytes.length > 250 * 1024 * 1024) throw new Error("Avatar-Datei überschreitet 250 MB.");
  if (bytes.length < 12 || bytes.toString("ascii", 0, 4) !== "glTF") throw new Error("Ara3D hat keine gültige GLB-Datei erzeugt.");
  const root = path.join(app.getPath("userData"), "companion-avatars");
  await fs.promises.mkdir(root, { recursive: true });
  const safeName = String(payload.name || "Infliction Avatar").replace(/[^\p{L}\p{N}_ -]/gu, "").trim().slice(0, 60) || "Infliction Avatar";
  const id = require("node:crypto").createHash("sha256").update(bytes).digest("hex");
  const filePath = path.join(root, `${safeName}-${id.slice(0, 16)}.glb`);
  const character = payload.character && typeof payload.character === "object" &&
    !Array.isArray(payload.character) && JSON.stringify(payload.character).length <= 262144 ? payload.character : null;
  if(payload.preferences!=null && (typeof payload.preferences!=="object" || Array.isArray(payload.preferences)))
    throw new Error("Ungültige Avatar-Einstellungen.");
  await fs.promises.writeFile(filePath, bytes);
  await fs.promises.writeFile(filePath + ".json", JSON.stringify({ id, character }), "utf8");
  if(payload.preferences)await avatarPreferences.save(id,payload.preferences);
  await fs.promises.writeFile(path.join(app.getPath("userData"), "companion-model.json"), JSON.stringify({ path: filePath, character }), "utf8");
  avatarModelPath = filePath;
  avatarCharacter = character;
  avatarLegacyGenerated = false;
  return { name: path.basename(filePath), format: "glb", id };
});

const avatarPreferences = require("./avatar_preferences.cjs").createAvatarPreferenceStore(() => app.getPath("userData"));
const sceneImages = require("./scene_images.cjs").createSceneImageStore(() => app.getPath("userData"));
ipcMain.handle("avatar:importSceneImage", async (event, filePath) => {
  if (!isTrustedAppSender(event.sender)) throw new Error("Untrusted avatar request.");
  return sceneImages.add(filePath);
});
ipcMain.handle("avatar:getSceneImage", async (event, id) => {
  if (!isTrustedAppSender(event.sender)) throw new Error("Untrusted avatar request.");
  return sceneImages.get(id);
});
ipcMain.handle("avatar:getPreferences", async (event, id) => {
  if (!isTrustedAppSender(event.sender)) throw new Error("Untrusted avatar request.");
  return avatarPreferences.get(id);
});
ipcMain.handle("avatar:savePreferences", async (event, id, preferences) => {
  if (!isTrustedAppSender(event.sender)) throw new Error("Untrusted avatar request.");
  return avatarPreferences.save(id, preferences);
});

ipcMain.handle("avatar:getSavedModel", async () => {
  if (!avatarModelPath) return null;
  try {
    const stat = await fs.promises.stat(avatarModelPath);
    if (!stat.isFile() || stat.size > 250 * 1024 * 1024) return null;
    const bytes = await fs.promises.readFile(avatarModelPath);
    const id = require("node:crypto").createHash("sha256").update(bytes).digest("hex");
    return { name: path.basename(avatarModelPath), base64: bytes.toString("base64"), id, character:avatarCharacter, legacyGenerated:avatarLegacyGenerated };
  } catch (_) { return null; }
});

function closeCompanionOverlay(restoreMain = true) {
  const overlay = companionOverlay;
  companionOverlay = null;
  if (overlay && !overlay.isDestroyed()) overlay.destroy();
  if (restoreMain && mainWindow && !mainWindow.isDestroyed()) {
    mainWindow.webContents.send("companion:resumeCommands");
    mainWindow.show();
    mainWindow.focus();
  }
}

function openCompanionOverlay() {
  if (companionOverlay && !companionOverlay.isDestroyed()) {
    companionOverlay.show();
    companionOverlay.focus();
    return;
  }
  if (!BACKEND_URL || !mainWindow || mainWindow.isDestroyed()) return;
  const display = selectedCompanionDisplay();
  if(!display)return;
  const bounds = display.workArea;
  companionOverlay = new BrowserWindow({
    x: bounds.x, y: bounds.y, width: bounds.width, height: bounds.height,
    show: false, frame: false, transparent: true, backgroundColor: "#00000000",
    alwaysOnTop: true, skipTaskbar: true, resizable: false,
    webPreferences: { preload: path.join(__dirname, "preload.js"), contextIsolation: true, nodeIntegration: false, spellcheck: false, autoplayPolicy: "no-user-gesture-required" },
  });
  companionOverlay.setAlwaysOnTop(true, "screen-saver");
  companionOverlay.setVisibleOnAllWorkspaces(true, { visibleOnFullScreen: true });
  companionOverlay.once("ready-to-show", () => { companionOverlay?.show(); mainWindow?.hide(); });
  companionOverlay.on("closed", () => {
    companionOverlay = null;
    if (mainWindow && !mainWindow.isDestroyed()) { mainWindow.webContents.send("companion:resumeCommands"); mainWindow.show(); }
  });
  const updateOverlayBounds = () => {
    if (companionOverlay && !companionOverlay.isDestroyed()) {
      const display=selectedCompanionDisplay();
      if(display)companionOverlay.setBounds(display.workArea);
    }
  };
  screen.on("display-metrics-changed", updateOverlayBounds);
  screen.on("display-added", updateOverlayBounds);
  screen.on("display-removed", updateOverlayBounds);
  companionOverlay.once("closed", () => {
    screen.removeListener("display-metrics-changed", updateOverlayBounds);
    screen.removeListener("display-added", updateOverlayBounds);
    screen.removeListener("display-removed", updateOverlayBounds);
  });
  companionOverlay.webContents.setWindowOpenHandler(({ url }) => { openExternalSafe(url); return { action: "deny" }; });
  companionOverlay.loadURL(`${BACKEND_URL}/?avatar-overlay=1`);
}

app.whenReady().then(()=>{
  for(const event of ["display-added","display-removed","display-metrics-changed"])
    screen.on(event,notifyCompanionDisplays);
});
ipcMain.handle("companion:displays",event=>{
  if(!isTrustedAppSender(event.sender))return [];
  return companionDisplays();
});
ipcMain.handle("companion:selectDisplay",async(event,index)=>{
  if(!isTrustedAppSender(event.sender))return {ok:false};
  const display=displayAtIndex(screen.getAllDisplays(),index);
  if(!display)return {ok:false};
  try {
    await fs.promises.writeFile(path.join(app.getPath("userData"),"companion-display.json"),JSON.stringify({id:String(display.id)}),"utf8");
  } catch(error) {return {ok:false,error:error.message};}
  companionDisplayId=String(display.id);
  if(companionOverlay&&!companionOverlay.isDestroyed())companionOverlay.setBounds(display.workArea);
  notifyCompanionDisplays();
  return {ok:true,displays:companionDisplays()};
});

ipcMain.handle("companion:mouseInteractive", (event, interactive) => {
  if (!companionOverlay || companionOverlay.isDestroyed() ||
      event.sender !== companionOverlay.webContents || !isTrustedAppSender(event.sender)) return false;
  if (interactive) companionOverlay.setIgnoreMouseEvents(false);
  else companionOverlay.setIgnoreMouseEvents(true, { forward: true });
  return true;
});

function probeGustavosCompanion() {
  return new Promise((resolve) => {
    const req = http.get("http://127.0.0.1:8378/status", (res) => {
      let body = "";
      res.setEncoding("utf8");
      res.on("data", (chunk) => { body += chunk; if (body.length > 256_000) req.destroy(); });
      res.on("end", () => {
        try { resolve(JSON.parse(body)); } catch (_) { resolve(null); }
      });
    });
    req.setTimeout(500, () => req.destroy());
    req.on("error", () => resolve(null));
  });
}

ipcMain.handle("companion:desktopMode", async (_event, enabled) => {
  if (enabled) openCompanionOverlay();
  else closeCompanionOverlay(true);
  return true;
});

ipcMain.handle("companion:captureScreen", async (event, target = "active") => {
  if (!isTrustedAppSender(event.sender)) return {ok:false,error:"Bildschirmaufnahme ist nur aus Infliction verfügbar."};
  if (typeof target !== "string" || !/^(active|primary|all|[1-9]\d?)$/.test(target))
    return {ok:false,error:"Ungültige Monitorauswahl."};
  try {
    const {orderedDisplays,selectDisplays}=require("./screen_displays.cjs");
    const displays=orderedDisplays(screen.getAllDisplays());
    const primary=screen.getPrimaryDisplay(), active=screen.getDisplayNearestPoint(screen.getCursorScreenPoint());
    const selected=selectDisplays(displays,target,primary.id,active.id);
    if(!selected.length || selected.length>8) return {ok:false,error:"Monitorauswahl nicht verfügbar oder zu groß."};
    const sources=await desktopCapturer.getSources({types:["screen"],thumbnailSize:{width:1920,height:1080},fetchWindowIcons:false});
    const items=[];
    for(const display of selected) {
      const source=sources.find(item=>String(item.display_id)===String(display.id));
      if(!source || source.thumbnail.isEmpty()) return {ok:false,error:"Ausgewählter Monitor konnte nicht aufgenommen werden."};
      const index=displays.findIndex(d=>d.id===display.id)+1;
      const bytes=source.thumbnail.toJPEG(82);
      items.push({name:`monitor-${index}-${Date.now()}.jpg`,mimeType:"image/jpeg",base64:bytes.toString("base64"),index});
    }
    return {ok:true,items,...items[0]};
  } catch(error) { return {ok:false,error:`Bildschirmaufnahme fehlgeschlagen: ${error.message}`}; }
});

ipcMain.handle("companion:launchGC", async (event) => {
  if (!isTrustedAppSender(event.sender)) return { ok: false, error: "Runtime-Start ist nur aus Infliction verfügbar." };
  if (process.platform !== "win32") return { ok: false, error: "GustavosCompanion WPF/Unity-Runtime ist derzeit nur unter Windows verfügbar." };
  if (gcRuntimeProc && gcRuntimeProc.exitCode === null && !gcRuntimeProc.killed) return { ok: true, running: true };
  const existing = await probeGustavosCompanion();
  if (existing?.service === "GustavosCompanion") return { ok: true, running: true, ready: !!existing.connected };
  const configPath = path.join(app.getPath("userData"), "gustavos-companion-runtime.json");
  const bundled = bundledGcRuntime(process.resourcesPath, PACKAGED ? null : __dirname);
  let executable = bundled?.executable || null;
  try {
    const saved = JSON.parse(await fs.promises.readFile(configPath, "utf8"));
    if (!executable && typeof saved.path === "string" && path.extname(saved.path).toLowerCase() === ".exe") executable = saved.path;
  } catch (_) { /* no saved GC runtime path */ }
  if (!executable || !fs.existsSync(executable)) {
    const owner = liveMainWindow();
    if (!owner) return { ok: false, error: "Infliction-Fenster ist nicht verfügbar." };
    const selected = await dialog.showOpenDialog(owner, {
      properties: ["openFile"],
      title: "GustavosCompanion Runtime auswählen",
      filters: [{ name: "Windows-Anwendung", extensions: ["exe"] }],
    });
    if (selected.canceled || !selected.filePaths[0]) return { ok: false, cancelled: true };
    executable = selected.filePaths[0];
    await fs.promises.writeFile(configPath, JSON.stringify({ path: executable }), "utf8");
  }
  try {
    gcRuntimeProc = spawn(executable, [], { cwd: path.dirname(executable), detached: true, stdio: "ignore", windowsHide: false });
    gcRuntimeProc.once("error", (error) => {
      console.error(`[companion] GC konnte nicht gestartet werden: ${error.message}`);
      gcRuntimeProc = null;
    });
    gcRuntimeProc.once("exit", () => { gcRuntimeProc = null; });
    gcRuntimeProc.unref();
    return { ok: true, started: true };
  } catch (error) {
    gcRuntimeProc = null;
    return { ok: false, error: `GustavosCompanion konnte nicht gestartet werden: ${error.message}` };
  }
});

ipcMain.handle("shell:openExternal", (_e, url) => openExternalSafe(url));

// ------------------------------------------------------------ Lifecycle
if (hasInstanceLock) app.whenReady().then(async () => {
  BACKEND_PORT = await resolveBackendPort();
  BACKEND_URL = `http://127.0.0.1:${BACKEND_PORT}`;
  session.defaultSession.setPermissionRequestHandler((webContents, permission, callback, details) => {
    let trustedAppOrigin = false;
    try { trustedAppOrigin = new URL(webContents.getURL()).origin === BACKEND_URL; } catch (_) {}
    const audioOnly = Array.isArray(details?.mediaTypes) && details.mediaTypes.includes("audio") && !details.mediaTypes.includes("video");
    callback(permission === "media" && trustedAppOrigin && audioOnly);
  });
  try {
    const saved = JSON.parse(await fs.promises.readFile(path.join(app.getPath("userData"), "companion-model.json"), "utf8"));
    if (typeof saved.path === "string" && [".vrm", ".glb"].includes(path.extname(saved.path).toLowerCase())) {
      avatarModelPath = saved.path;
      avatarCharacter = saved.character && typeof saved.character === "object" ? saved.character : null;
      avatarLegacyGenerated = !avatarCharacter && saved.legacyGenerated !== false && path.resolve(path.dirname(saved.path)).toLowerCase() ===
        path.resolve(app.getPath("userData"), "companion-avatars").toLowerCase();
    }
  } catch (_) { /* no saved avatar */ }
  try { if (!avatarModelPath || !(await fs.promises.stat(avatarModelPath)).isFile()) avatarModelPath = null; }
  catch (_) { avatarModelPath = null; }
  if (!avatarModelPath) {
    const bundledAvatar = path.join(__dirname, "renderer", "companion", "models", "yuki.vrm");
    if (fs.existsSync(bundledAvatar)) avatarModelPath = bundledAvatar;
  }
  try { if (!avatarModelPath || !(await fs.promises.stat(avatarModelPath)).isFile()) avatarModelPath = null; }
  catch (_) { avatarModelPath = null; }
  if (!avatarModelPath) {
    const bundledAvatar = path.join(__dirname, "renderer", "companion", "models", "yuki.vrm");
    if (fs.existsSync(bundledAvatar)) avatarModelPath = bundledAvatar;
  }
  if (process.platform === "win32") app.setAppUserModelId("com.infliction.desktop");
  startBackend();
  createWindow();
  let deliveringReminders = false;
  const pollReminders = async () => {
    if (deliveringReminders || !Notification.isSupported()) return;
    deliveringReminders = true;
    try {
      await deliverReminders({url:BACKEND_URL, token:BACKEND_TOKEN, notify: text => {
        new Notification({title:"Infliction · Companion", body:text}).show();
        return true;
      }});
    } catch (_) { /* Backend may still be starting. */ }
    finally { deliveringReminders = false; }
  };
  const reminderTimer = setInterval(pollReminders, 15000);
  reminderTimer.unref();
  void pollReminders();
  app.once("before-quit", () => clearInterval(reminderTimer));

  app.on("activate", () => {
    if (BrowserWindow.getAllWindows().length === 0) createWindow();
  });
});

app.on("window-all-closed", () => {
  if (process.platform !== "darwin") app.quit();
});

app.on("before-quit", (event) => {
  stopBackendBeforeQuit({
    app, event, child: backendProc,
    spawnProcess: spawn,
    platform: process.platform,
    gracefulShutdown: requestBackendShutdown,
  });
});
