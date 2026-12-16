const assert = require("node:assert/strict");
const { createRequire } = require("node:module");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const projectRequire = createRequire(path.join(__dirname, "..", "package.json"));
const mainPath = path.join(__dirname, "..", "main.js");
const mainSource = fs.readFileSync(mainPath, "utf8");

function loadMainHarness(dirname = path.dirname(mainPath)) {
  const handlers = {};
  const externalCalls = [];
  const electron = {
    app: {
      isPackaged: false,
      requestSingleInstanceLock: () => true,
      on: () => {},
      whenReady: () => new Promise(() => {}),
      getAppPath: () => path.dirname(mainPath),
      getPath: (name) => name === "userData" ? dirname : path.dirname(mainPath),
      quit: () => {},
    },
    BrowserWindow: class BrowserWindow {},
    ipcMain: { handle: (name, fn) => { handlers[name] = fn; } },
    dialog: {},
    shell: { openExternal: (url) => externalCalls.push(url) },
    Menu: {},
  };
  const sandbox = {
    require: (name) => name === "electron" ? electron : projectRequire(name),
    module: { exports: {} },
    __dirname: dirname,
    process,
    console,
    URL,
    fetch: async () => { throw new Error("backend offline"); },
    setTimeout: () => 0,
  };
vm.runInNewContext(`${mainSource}\nmodule.exports.__resolveBackendCmd = resolveBackendCmd;\nmodule.exports.__resolveReaRuntime = resolveReaRuntime;\nmodule.exports.__runFallback = async (target) => {\n  mainWindow = target;\n  BACKEND_URL = "http://127.0.0.1:19432";\n  await loadBackend(301);\n};\nmodule.exports.__runLoad = async (target, retry = 0) => {\n  mainWindow = target;\n  BACKEND_URL = "http://127.0.0.1:19432";\n  await loadBackend(retry);\n};\nmodule.exports.__setFetch = (fn) => { fetch = fn; };\nmodule.exports.__backendToken = () => BACKEND_TOKEN;\nmodule.exports.__closeWindow = () => { mainWindow = null; };\nmodule.exports.__safeExternalUrl = safeExternalUrl;`, sandbox, { filename: mainPath });
  const api = sandbox.module.exports;
  api.__handlers = handlers;
  api.__externalCalls = externalCalls;
  return api;
}

test("development backend spawn keeps a script path with spaces intact", () => {
  const dirname = fs.mkdtempSync(path.join(os.tmpdir(), "infliction path "));
  try {
    const backendDir = path.join(dirname, "backend");
    fs.mkdirSync(backendDir);
    const script = path.join(backendDir, "server.py");
    fs.writeFileSync(script, "");
    const main = loadMainHarness(dirname);
    const target = main.__resolveBackendCmd();
    assert.equal(target.cmd, "python");
    assert.equal(target.args.length, 1);
    assert.equal(target.args[0], script);
    assert.equal(target.shell, false);
  } finally {
    fs.rmSync(dirname, { recursive: true, force: true });
  }
});

test("REA runtime resolves from the per-user app data directory", () => {
  const dirname = fs.mkdtempSync(path.join(os.tmpdir(), "infliction-rea-runtime-"));
  try {
    const runtime = path.join(dirname, "rea_runtime");
    fs.mkdirSync(path.join(runtime, "node_modules", "rea-agents", "scripts"), { recursive: true });
    fs.writeFileSync(path.join(runtime, "node.exe"), "node");
    fs.writeFileSync(path.join(runtime, "node_modules", "rea-agents", "scripts", "rea.mjs"), "");
    const main = loadMainHarness(dirname);
    const resolved = main.__resolveReaRuntime();
    assert.equal(resolved?.node, path.join(runtime, "node.exe"));
    assert.equal(resolved?.entry, path.join(runtime, "node_modules", "rea-agents", "scripts", "rea.mjs"));
  } finally {
    fs.rmSync(dirname, { recursive: true, force: true });
  }
});

test("offline Electron fallback does not pass an unverified backend URL to the renderer", async () => {
  const main = loadMainHarness();
  let loadFileArgs;
  await main.__runFallback({
    isDestroyed: () => false,
    loadFile: async (...args) => { loadFileArgs = args; },
  });

  assert.equal(loadFileArgs.length, 1);
  assert.equal(path.basename(loadFileArgs[0]), "index.html");
});

test("backend load aborts cleanly if the window closes during the health check", async () => {
  const main = loadMainHarness();
  main.__setFetch(async () => {
    main.__closeWindow();
    return { ok: true, headers: { get: () => main.__backendToken() } };
  });
  let loaded = false;
  await main.__runLoad({
    isDestroyed: () => false,
    loadURL: async () => { loaded = true; },
    loadFile: async () => { loaded = true; },
  }, 0);
  assert.equal(loaded, false);
});

test("offline fallback aborts cleanly if the window closes during the health check", async () => {
  const main = loadMainHarness();
  main.__setFetch(async () => {
    main.__closeWindow();
    throw new Error("backend offline");
  });
  let loaded = false;
  await main.__runLoad({
    isDestroyed: () => false,
    loadFile: async () => { loaded = true; },
  }, 61);
  assert.equal(loaded, false);
});

test("externe Links erlauben nur http(s)", async () => {
  const main = loadMainHarness();
  const handler = main.__handlers["shell:openExternal"];
  assert.equal(typeof handler, "function");

  await handler(null, "https://example.com/doku?x=1");
  await handler(null, "http://127.0.0.1:8080/hilfe");
  await handler(null, "file:///C:/Windows/win.ini");
  await handler(null, "javascript:alert(1)");
  await handler(null, "mailto:test@example.com");
  await handler(null, "not-a-url");

  assert.deepEqual(main.__externalCalls, [
    "https://example.com/doku?x=1",
    "http://127.0.0.1:8080/hilfe",
  ]);
  assert.equal(main.__safeExternalUrl("FILE:///C:/x"), null);
});

